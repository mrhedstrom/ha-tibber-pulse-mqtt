"""The EV charger load balancing blueprint, validated and run with Home Assistant's own code."""
from __future__ import annotations

import asyncio
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

pytest.importorskip("homeassistant.components.blueprint")

from homeassistant import bootstrap, config_entries, loader  # noqa: E402
from homeassistant.components.automation.config import (  # noqa: E402
    AUTOMATION_BLUEPRINT_SCHEMA,
    PLATFORM_SCHEMA,
)
from homeassistant.components.blueprint.models import Blueprint, BlueprintInputs  # noqa: E402
from homeassistant.core import Event, HassJob, HomeAssistant, ServiceCall  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402
from homeassistant.helpers import frame, template  # noqa: E402
from homeassistant.util import dt as dt_util, yaml as yaml_util  # noqa: E402

BLUEPRINT = (
    Path(__file__).parent.parent
    / "blueprints"
    / "automation"
    / "tibber_pulse_mqtt"
    / "ev_charger_load_balancing.yaml"
)
REPO_URL = "https://github.com/mrhedstrom/ha-tibber-pulse-mqtt/blob/main/"

MAINS = ["sensor.pulse_current_l1", "sensor.pulse_current_l2", "sensor.pulse_current_l3"]
CHARGER = ["sensor.charger_current_l1", "sensor.charger_current_l2", "sensor.charger_current_l3"]
LIMIT = "number.charger_max_current"
LIMIT_HELPER = "input_number.charger_max_current"

# Only the entities; every other input keeps its default
# (16 A fuse, 1 A margin, 6 A minimum, 0.5 A threshold, 60 s delay, 120 s timeout).
INPUTS = {
    "mains_l1": MAINS[0],
    "mains_l2": MAINS[1],
    "mains_l3": MAINS[2],
    "charger_l1": CHARGER[0],
    "charger_l2": CHARGER[1],
    "charger_l3": CHARGER[2],
    "limit_entity": LIMIT,
}


def _load_blueprint() -> Blueprint:
    data = yaml_util.load_yaml(str(BLUEPRINT))
    return Blueprint(
        data, path=str(BLUEPRINT), expected_domain="automation", schema=AUTOMATION_BLUEPRINT_SCHEMA
    )


def _run_in_hass(test: Callable[[HomeAssistant], Any]) -> Any:
    """Run test inside the event loop of a real, otherwise empty Home Assistant."""

    async def runner() -> Any:
        hass = HomeAssistant(tempfile.mkdtemp())
        try:
            return test(hass)
        finally:
            await hass.async_stop(force=True)

    return asyncio.run(runner())


def _automation(inputs: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the automation config with the inputs substituted and validated."""
    config = {"use_blueprint": {"path": BLUEPRINT.name, "input": {**INPUTS, **(inputs or {})}}}
    blueprint_inputs = BlueprintInputs(_load_blueprint(), config)
    blueprint_inputs.validate()
    return PLATFORM_SCHEMA(blueprint_inputs.async_substitute())


# A short stability time, so that the automation tests run in real time.
STABILITY = 0.5

BATCHING = "select.pulse_batching"
# Stands in for the clock of the trigger that checks again every quarter of an hour
RECHECK = "input_boolean.recheck"
RECHECK_CLOCK = "now().minute % 15 < 12"
NOT_CHARGING_TIME = "minutes: 10"
# As an entity in the list of changes: the regular 30-second run
REGULAR_RUN = "regular run"


class FakeBatching:
    """The batching list of a Pulse, which takes a while to confirm or fails."""

    def __init__(self, state: str, *, delay: float = 0, fails: bool = False) -> None:
        self.state = state
        self.delay = delay
        self.fails = fails
        self.calls: list[str] = []

    def setup(self, hass: HomeAssistant) -> None:
        async def select_option(call: ServiceCall) -> None:
            assert call.data["entity_id"] == [BATCHING]
            self.calls.append(call.data["option"])
            await asyncio.sleep(self.delay)
            if self.fails:
                raise HomeAssistantError("The Pulse did not confirm the command")
            hass.states.async_set(BATCHING, call.data["option"])

        hass.services.async_register("select", "select_option", select_option)
        hass.states.async_set(BATCHING, self.state)

# The timer of the blueprint's time pattern trigger, which follows the wall clock.
TIME_PATTERN_TIMER = "homeassistant.components.homeassistant.triggers.time_pattern.async_track_time_change"


def _run_automation(
    config_dir: Path,
    inputs: dict[str, Any],
    states: dict[str, str],
    changes: list[tuple[float, str, str]],
    *,
    limit: str = "6",
    limit_entity: str = LIMIT,
    settle: float = 0,
    batching: FakeBatching | None = None,
    recheck: str = "off",
) -> tuple[list[str], list[tuple[float, Any]]]:
    """Set up the blueprint as a real automation, apply the changes and report what ran.

    Each change is (seconds to wait before it, entity_id, state); after the last
    one, the test waits settle seconds. REGULAR_RUN as the entity runs the time
    pattern, and RECHECK turns the quarter-hour check on or off. Returns the trigger sources of the runs
    and the set_value calls for limit_entity as (seconds since the first change, value).
    """

    regular_runs: list[Callable[[], None]] = []

    def capture_timer(hass: HomeAssistant, action: Callable[..., Any], **_: Any) -> Callable[[], None]:
        regular_runs.append(lambda: hass.async_run_hass_job(HassJob(action), dt_util.now()))
        return lambda: None

    async def runner() -> tuple[list[str], list[tuple[float, Any]]]:
        target = config_dir / "blueprints" / "automation" / "tibber_pulse_mqtt"
        target.mkdir(parents=True)
        text = BLUEPRINT.read_text(encoding="utf-8")
        # Real time as well, so the 10 minutes without charging are shortened
        for old, new, count in (
            (NOT_CHARGING_TIME, f"seconds: {STABILITY}", 2),
            (RECHECK_CLOCK, f"is_state('{RECHECK}', 'on')", 1),
        ):
            assert text.count(old) == count
            text = text.replace(old, new)
        (target / BLUEPRINT.name).write_text(text, encoding="utf-8")

        hass = HomeAssistant(str(config_dir))
        loader.async_setup(hass)
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        assert await bootstrap.async_load_base_functionality(hass)

        calls: list[tuple[float, Any]] = []
        sources: list[str] = []
        loop = asyncio.get_running_loop()
        start = loop.time()

        async def set_value(call: ServiceCall) -> None:
            assert call.data["entity_id"] == [limit_entity]
            calls.append((loop.time() - start, call.data["value"]))
            hass.states.async_set(limit_entity, str(call.data["value"]), {"min": 0, "max": 16})

        def triggered(event: Event) -> None:
            sources.append(event.data["source"])

        # Only in the domain of the entity, so a call to another domain fails
        hass.services.async_register(limit_entity.split(".")[0], "set_value", set_value)
        hass.bus.async_listen("automation_triggered", triggered)
        hass.states.async_set(limit_entity, limit, {"min": 0, "max": 16})
        for entity_id, state in states.items():
            hass.states.async_set(entity_id, state)
        hass.states.async_set(RECHECK, recheck)
        if batching is not None:
            batching.setup(hass)

        config = {
            "automation": [
                {
                    "id": "load_balancing",
                    "use_blueprint": {
                        "path": f"tibber_pulse_mqtt/{BLUEPRINT.name}",
                        "input": {"limit_entity": limit_entity, "up_delay": STABILITY, **inputs},
                    },
                }
            ]
        }
        try:
            assert await async_setup_component(hass, "automation", config)
            await hass.async_start()
            await hass.async_block_till_done()
            start = loop.time()
            for wait, entity_id, state in changes:
                await asyncio.sleep(wait)
                if entity_id == REGULAR_RUN:
                    for run in regular_runs:
                        run()
                else:
                    hass.states.async_set(entity_id, state)
            await asyncio.sleep(settle)
            await hass.async_block_till_done()
        finally:
            await hass.async_stop(force=True)
            # The bootstrap sets up the frame helper for the whole process. Left in
            # place, it makes later tests report deprecated usage as errors.
            frame._hass.hass = None  # noqa: SLF001
        return sources, calls

    # A time pattern run that starts while Home Assistant starts up is awaited by
    # async_block_till_done, so it sets the limit from the initial states before the
    # first change, and the result would depend on the time of day. So the tests decide
    # when it runs; the trigger itself is checked in the configuration test.
    with patch(TIME_PATTERN_TIMER, capture_timer):
        return asyncio.run(runner())


def _evaluate(
    hass: HomeAssistant,
    mains: list[str],
    charger: list[str | None],
    limit: str,
    *,
    limit_max: float = 32,
    mains_age: float = 0,
    inputs: dict[str, Any] | None = None,
) -> tuple[int, bool]:
    """Set the states, render the variables and return the target and whether the action runs.

    A charger phase of None is left out of the inputs, as for a single-phase charger.
    """
    inputs = {
        **{f"charger_l{i}": "" for i, state in enumerate(charger, 1) if state is None},
        **(inputs or {}),
    }
    now = time.time()
    for entity_id, state in zip(MAINS, mains):
        hass.states.async_set(entity_id, state, timestamp=now - mains_age)
    for entity_id, state in zip(CHARGER, charger):
        if state is not None:
            hass.states.async_set(entity_id, state, timestamp=now)
    hass.states.async_set(LIMIT, limit, {"min": 0, "max": limit_max})

    config = _automation(inputs)
    variables = config["variables"].async_render(hass, None)
    condition = config["conditions"][0]["value_template"]
    runs = template.render_complex(condition, variables)
    return variables["target"], runs


def test_blueprint_is_valid() -> None:
    blueprint = _load_blueprint()

    assert blueprint.metadata["source_url"] == REPO_URL + BLUEPRINT.relative_to(
        BLUEPRINT.parents[3]
    ).as_posix()
    # Every input is used, so none of them is a setting without effect.
    assert yaml_util.extract_inputs(blueprint.data) == set(blueprint.inputs)


def test_inputs_are_grouped_in_sections() -> None:
    sections = _load_blueprint().data["blueprint"]["input"]

    assert list(sections) == ["main_meter", "charger", "limits", "advanced"]
    # Every input with a default, so a collapsed section needs no attention.
    assert sections["advanced"]["collapsed"] is True
    assert all("default" in field for field in sections["advanced"]["input"].values())


def test_automation_is_valid() -> None:
    config = _run_in_hass(lambda hass: _automation())

    branches = config["actions"][1]
    # Both the decrease and the increase end in setting the limit.
    for branch in (branches["then"], branches["else"]):
        assert branch[-1]["action"].template.endswith(".set_value")
    # Both compare with the limit as it is when they run, so that a queued run
    # never sends a value the limit already has.
    for branch in (branches["then"], branches["else"]):
        checks = [step for step in branch if step.get("condition") == "template"]
        assert any("states(limit_entity)" in step["value_template"].template for step in checks)
    # Queued, so that a decrease is not dropped while an increase waits.
    assert config["mode"] == "queued"
    # The schema stores the trigger type as "platform".
    assert [trigger["platform"] for trigger in config["triggers"]] == [
        "event",
        "event",
        "event",
        "time_pattern",
        "template",
        "template",
    ]
    assert [trigger["for"] for trigger in config["triggers"][-2:]] == [{"minutes": 10}] * 2


def test_raises_limit_when_there_is_capacity() -> None:
    # Household 4/2/3 A on a 16 A fuse with 1 A margin leaves 11 A.
    result = _run_in_hass(lambda hass: _evaluate(hass, ["10", "8", "9"], ["6", "6", "6"], "6"))

    assert result == (11, True)


def test_lowers_limit_immediately_at_overload() -> None:
    # L1 is 3 A above 15 A: the 10 A the car draws is lowered by 3 A, even though
    # the limit just changed.
    result = _run_in_hass(
        lambda hass: _evaluate(hass, ["18", "12", "12"], ["10", "10", "10"], "10")
    )

    assert result == (7, True)


def test_does_not_lower_limit_without_overload() -> None:
    # The estimate (7 A) is below the limit, but no phase is above the fuse minus the margin.
    result = _run_in_hass(lambda hass: _evaluate(hass, ["8", "2", "2"], ["0", "0", "0"], "16"))

    assert result == (7, False)


def test_pauses_below_minimum_charge_current() -> None:
    # L1 is 2 A above 15 A: 6 A - 2 A leaves 4 A, below the 6 A minimum.
    result = _run_in_hass(
        lambda hass: _evaluate(hass, ["17", "8", "8"], ["6", "6", "6"], "6")
    )

    assert result == (0, True)


def test_pauses_when_main_meter_data_is_stale() -> None:
    result = _run_in_hass(
        lambda hass: _evaluate(hass, ["6", "6", "6"], ["6", "6", "6"], "6", mains_age=300)
    )

    assert result == (0, True)


def test_pauses_when_main_meter_is_unavailable() -> None:
    result = _run_in_hass(
        lambda hass: _evaluate(hass, ["unavailable", "6", "6"], ["6", "6", "6"], "6")
    )

    assert result == (0, True)


def test_limit_never_exceeds_fuse_or_charger_maximum() -> None:
    by_fuse = _run_in_hass(
        lambda hass: _evaluate(hass, ["0", "0", "0"], ["0", "0", "0"], "6", inputs={"margin": 0})
    )
    by_charger = _run_in_hass(
        lambda hass: _evaluate(hass, ["0", "0", "0"], ["0", "0", "0"], "6", limit_max=10)
    )

    assert by_fuse == (16, True)
    assert by_charger == (10, True)


@pytest.mark.parametrize(
    ("mains", "charger", "limit", "inputs", "expected"),
    [
        # An empty house on a 25 A fuse leaves 24 A
        ("0", "0", "6", {}, (24, True)),
        ("0", "0", "6", {"max_charge": 16}, (16, True)),
        # The room is less than the maximum
        ("20", "6", "6", {"max_charge": 16}, (10, True)),
        # At the maximum nothing is sent
        ("16", "16", "16", {"max_charge": 16}, (16, False)),
        # A limit set too high by something else is lowered, but only while charging
        ("20", "20", "20", {"max_charge": 16}, (16, True)),
        ("0", "0", "20", {"max_charge": 16}, (16, False)),
        # The household load seems to leave only 9 A, but there is no overload
        ("23", "8", "20", {"max_charge": 16}, (16, True)),
        # Overload: 32 A - 8 A is still above the maximum
        ("32", "32", "32", {"max_charge": 16}, (16, True)),
        ("28", "16", "16", {"max_charge": 16}, (12, True)),
        # Below the minimum charge current: paused, and not raised again
        ("10", "10", "10", {"max_charge": 6, "min_charge": 8}, (0, True)),
        ("0", "0", "0", {"max_charge": 6, "min_charge": 8}, (0, False)),
    ],
)
def test_maximum_charge_current(
    mains: str, charger: str, limit: str, inputs: dict[str, Any], expected: tuple[int, bool]
) -> None:
    result = _run_in_hass(
        lambda hass: _evaluate(
            hass, [mains] * 3, [charger] * 3, limit, inputs={"fuse": "25", **inputs}
        )
    )

    assert result == expected


def test_limit_above_the_maximum_is_lowered_once(tmp_path: Path) -> None:
    _, calls = _run_automation(
        tmp_path,
        {"mains_l1": MAINS[0], "charger_l1": CHARGER[0], "max_charge": 10},
        {MAINS[0]: "12", CHARGER[0]: "12"},
        [(0, MAINS[0], "13"), (0.1, MAINS[0], "12.5")],
        limit="16",
        settle=STABILITY * 2,
    )

    assert [value for _, value in calls] == [10]


def test_larger_fuse_input() -> None:
    # Household 14 A on L1 of a 25 A fuse leaves 10 A. On a 16 A fuse L1 would be overloaded.
    result = _run_in_hass(
        lambda hass: _evaluate(
            hass, ["20", "10", "10"], ["6", "6", "6"], "6", inputs={"fuse": "25"}
        )
    )

    assert result == (10, True)


def test_charger_phases_are_optional() -> None:
    blueprint = _load_blueprint()

    for phase in ("charger_l1", "charger_l2", "charger_l3"):
        assert blueprint.inputs[phase]["default"] == ""


def test_single_phase_charger_only_uses_its_phase() -> None:
    # Charger on L2 only: household 4 A on L2 leaves 11 A, the 15 A on L1 and L3 do not count.
    single = _run_in_hass(
        lambda hass: _evaluate(hass, ["15", "10", "15"], [None, "6", None], "6")
    )
    # On a three-phase charger, L1 and L3 leave no room, so the limit is not raised.
    three = _run_in_hass(
        lambda hass: _evaluate(hass, ["15", "10", "15"], ["0", "6", "0"], "6")
    )

    assert single == (11, True)
    assert three == (0, False)


def test_single_phase_charger_lowers_at_overload() -> None:
    # Charger on L3, which is 3 A above 15 A: 6 A - 3 A is below the minimum.
    result = _run_in_hass(
        lambda hass: _evaluate(hass, ["2", "2", "18"], [None, None, "6"], "10")
    )

    assert result == (0, True)


def test_no_charger_phase_does_nothing() -> None:
    result = _run_in_hass(
        lambda hass: _evaluate(hass, ["2", "2", "2"], [None, None, None], "6")
    )

    assert result == (0, False)


# The charger and the main meter report at different times, and the phases of the
# charger may not report together either. These are the moments in between.


@pytest.mark.parametrize(
    "charger",
    [["0", "11", "11"], ["0", "0", "11"], ["0", "0", "0"]],
    ids=["one-phase-reported", "two-phases-reported", "all-phases-reported"],
)
def test_charger_reports_stop_before_main_meter(charger: list[str]) -> None:
    # The car stopped drawing 11 A, but the meter still shows it on top of 3 A
    # household. The estimate says 1 A, but nothing is above the fuse, so the
    # limit stays.
    result = _run_in_hass(lambda hass: _evaluate(hass, ["14", "14", "14"], charger, "11"))

    assert result == (0, False)


def test_main_meter_reports_stop_before_charger() -> None:
    # The meter shows 3 A household only, the charger still says 11 A. The
    # estimate is too high, but the limit is already at the charger maximum.
    result = _run_in_hass(
        lambda hass: _evaluate(hass, ["3", "3", "3"], ["11", "11", "11"], "16", limit_max=16)
    )

    assert result == (15, False)


def test_charger_reports_start_before_main_meter() -> None:
    # The charger says 11 A, the meter still shows 3 A household. The estimate is
    # too high and the limit is raised from 6 A to 15 A, at most once per delay.
    raised = _run_in_hass(lambda hass: _evaluate(hass, ["3", "3", "3"], ["11", "11", "11"], "6"))
    # When the car then draws 15 A, the meter shows 18 A and the limit is lowered
    # at once, from the 11 A the charger still reports.
    lowered = _run_in_hass(
        lambda hass: _evaluate(hass, ["18", "18", "18"], ["11", "11", "11"], "15")
    )

    assert raised == (15, True)
    assert lowered == (8, True)


def test_overload_while_charger_still_reports_zero() -> None:
    # The car started at the 11 A limit, but the charger has not reported yet.
    # Nothing is lowered until it does.
    result = _run_in_hass(lambda hass: _evaluate(hass, ["17", "17", "17"], ["0", "0", "0"], "11"))

    assert result == (0, False)


def test_overload_from_household_without_charging() -> None:
    # Household 18 A on L2 while the car is not charging: neither lowered nor raised.
    result = _run_in_hass(lambda hass: _evaluate(hass, ["5", "18", "5"], ["0", "0", "0"], "6"))

    assert result == (0, False)


def test_does_not_pause_when_main_meter_is_stale_and_not_charging() -> None:
    result = _run_in_hass(
        lambda hass: _evaluate(hass, ["2", "2", "2"], ["0", "0", "0"], "6", mains_age=300)
    )

    assert result == (0, False)


def test_raises_limit_when_not_charging() -> None:
    # Household 5 A on L1 leaves 10 A; raising needs no charging car.
    result = _run_in_hass(lambda hass: _evaluate(hass, ["5", "2", "2"], ["0", "0", "0"], "6"))

    assert result == (10, True)


@pytest.mark.parametrize(
    ("charger", "expected"),
    [
        # One phase at 11 A on a three-phase charger: L1 is 2 A over.
        (["11", "0", "0"], (9, True)),
        # Switched to three phases, one of them not reported yet.
        (["11", "11", "0"], (9, True)),
    ],
    ids=["single-phase", "switching-to-three-phases"],
)
def test_charger_switching_phases(charger: list[str], expected: tuple[int, bool]) -> None:
    result = _run_in_hass(lambda hass: _evaluate(hass, ["17", "14", "3"], charger, "11"))

    assert result == expected


def test_overload_on_a_phase_without_charger_draw() -> None:
    # The car draws 11 A on L1 only, L3 is 2 A over from household load. A lower
    # limit would not help L3, so it is neither lowered nor raised.
    result = _run_in_hass(lambda hass: _evaluate(hass, ["14", "3", "17"], ["11", "0", "0"], "11"))

    assert result == (0, False)


def test_single_phase_charging_raises_with_room_on_every_phase() -> None:
    # The car draws 6 A on L1 only. L1 has room for 12 A, but L2 only for 10 A,
    # which the charger needs if it switches to three phases.
    result = _run_in_hass(lambda hass: _evaluate(hass, ["9", "5", "2"], ["6", "0", "0"], "6"))

    assert result == (10, True)


def test_phase_not_yet_reported_after_switching_to_three_phases() -> None:
    # The charger switched to three phases, but L2 still reports 0 A. The
    # overload on L2 is not lowered for until the charger reports it; once it
    # does, the limit is lowered at once.
    before = _run_in_hass(lambda hass: _evaluate(hass, ["14", "17", "14"], ["11", "0", "0"], "11"))
    after = _run_in_hass(
        lambda hass: _evaluate(hass, ["14", "17", "14"], ["11", "11", "11"], "11")
    )

    assert before == (0, False)
    assert after == (9, True)



def test_waits_for_the_car_to_follow_a_decrease() -> None:
    # The limit was just lowered from 16 A to 12 A, but the car still draws 16 A
    # and L1 is still 4 A over. The same overload gives the same 12 A, so the
    # limit is not lowered again before the car has followed.
    result = _run_in_hass(
        lambda hass: _evaluate(hass, ["19", "19", "19"], ["16", "16", "16"], "12")
    )

    assert result == (12, False)


def test_lowers_again_when_overload_remains_after_the_car_followed() -> None:
    # The car follows the 12 A limit, but the household load grew: L1 is still 2 A over.
    result = _run_in_hass(
        lambda hass: _evaluate(hass, ["17", "10", "10"], ["12", "12", "12"], "12")
    )

    assert result == (10, True)



@pytest.mark.parametrize(
    ("mains", "charger", "limit", "expected"),
    [
        # Only L2 is overloaded, by 3 A, and the car draws 10 A on it
        (["15", "18", "12"], ["16", "10", "10"], "16", (7, True)),
        # The same overload gives the same limit until the car has followed
        (["15", "18", "12"], ["16", "10", "10"], "7", (7, False)),
        # L1 is the most overloaded (16 - 4 = 12 A), but L2 needs a lower limit (10 - 2 = 8 A)
        (["19", "17", "12"], ["16", "10", "10"], "16", (8, True)),
        # The other way around: L1 needs 9 - 2 = 7 A, L2 16 - 4 = 12 A
        (["17", "19", "12"], ["9", "16", "9"], "16", (7, True)),
        # The phase with the lowest current is not overloaded, so it does not count
        (["18", "10", "10"], ["16", "7", "7"], "16", (13, True)),
        # Even the minimum charge current does not help L2, so charging is paused
        (["10", "16", "10"], ["10", "4", "10"], "10", (0, True)),
        # The same current on every phase: the largest overload decides
        (["18", "16", "12"], ["12", "12", "12"], "12", (9, True)),
    ],
)
def test_decrease_is_calculated_per_phase(
    mains: list[str], charger: list[str], limit: str, expected: tuple[int, bool]
) -> None:
    result = _run_in_hass(lambda hass: _evaluate(hass, mains, charger, limit))

    assert result == expected


def test_charger_phase_without_meter_phase_pauses_while_charging() -> None:
    # Charger L2 is given, but meter L2 is left empty: treated as missing meter data.
    result = _run_in_hass(
        lambda hass: _evaluate(
            hass, ["5", "5", "5"], ["6", "6", "6"], "6", inputs={"mains_l2": ""}
        )
    )

    assert result == (0, True)


# The blueprint set up as a real automation: which meter phases trigger it.
# The runs are told apart by their source; _run_automation leaves the time pattern out.


@pytest.mark.parametrize("phase", [0, 1, 2], ids=["L1", "L2", "L3"])
def test_each_given_meter_phase_triggers(tmp_path: Path, phase: int) -> None:
    inputs = {
        **{f"mains_l{i}": MAINS[i - 1] for i in (1, 2, 3)},
        f"charger_l{phase + 1}": CHARGER[phase],
    }
    states = {**{entity_id: "5" for entity_id in MAINS}, CHARGER[phase]: "0"}

    # Household 4 A on the charger's phase leaves 11 A.
    sources, calls = _run_automation(
        tmp_path, inputs, states, [(0, MAINS[phase], "4")], settle=2 * STABILITY
    )

    assert any("state_changed" in source for source in sources)
    assert [value for _, value in calls] == [11]


def test_single_phase_meter_with_empty_phases(tmp_path: Path) -> None:
    # Only meter L1 and charger L1 are given; L2 and L3 are left empty.
    inputs = {"mains_l1": MAINS[0], "charger_l1": CHARGER[0]}
    states = {MAINS[0]: "5", CHARGER[0]: "0"}

    sources, calls = _run_automation(
        tmp_path, inputs, states, [(0, MAINS[0], "4")], settle=2 * STABILITY
    )

    assert any("state_changed" in source for source in sources)
    assert [value for _, value in calls] == [11]


def test_other_entities_do_not_trigger(tmp_path: Path) -> None:
    inputs = {"mains_l1": MAINS[0], "charger_l1": CHARGER[0]}
    states = {MAINS[0]: "5", CHARGER[0]: "0", MAINS[1]: "5"}

    # The meter's L2 sensor exists but is not given, so a change on it does not count.
    sources, _ = _run_automation(
        tmp_path, inputs, states, [(0, MAINS[1], "4")], settle=2 * STABILITY
    )

    assert not any("state_changed" in source for source in sources)



# The stability time: an increase only goes to what lasted for the whole time.

SINGLE_PHASE = {"mains_l1": MAINS[0], "charger_l1": CHARGER[0]}


def test_raises_after_the_room_lasted(tmp_path: Path) -> None:
    # Household 4 A leaves 11 A, and it stays that way.
    _, calls = _run_automation(
        tmp_path,
        SINGLE_PHASE,
        {MAINS[0]: "5", CHARGER[0]: "0"},
        [(0, MAINS[0], "4")],
        settle=2 * STABILITY,
    )

    assert [value for _, value in calls] == [11]
    assert calls[0][0] >= STABILITY


@pytest.mark.parametrize("limit_entity", [LIMIT, LIMIT_HELPER], ids=["number", "helper"])
@pytest.mark.parametrize(
    ("load", "limit", "expected"), [("18", "10", 7), ("10", "6", 11)], ids=["lower", "raise"]
)
def test_limit_can_be_a_number_entity_or_a_helper(
    tmp_path: Path, limit_entity: str, load: str, limit: str, expected: int
) -> None:
    # The car draws its whole limit. 18 A is 3 A above the 15 A, and 10 A with a
    # car that draws 6 A leaves room for 11 A.
    _, calls = _run_automation(
        tmp_path,
        {"mains_l1": MAINS[0], "charger_l1": CHARGER[0]},
        {MAINS[0]: "12", CHARGER[0]: limit},
        [(0, MAINS[0], load)],
        limit=limit,
        limit_entity=limit_entity,
        settle=STABILITY * 2,
    )

    assert [value for _, value in calls] == [expected]


def test_limit_selector_offers_number_entities_and_helpers() -> None:
    selector = _load_blueprint().inputs["limit_entity"]["selector"]

    assert selector["entity"]["filter"] == [{"domain": ["number", "input_number"]}]


def test_load_that_rises_during_the_stability_time_lowers_the_increase(tmp_path: Path) -> None:
    # Household 4 A leaves 11 A, but rises to 8 A before the stability time is up.
    # The increase starts over and only goes to the 7 A that lasted.
    _, calls = _run_automation(
        tmp_path,
        SINGLE_PHASE,
        {MAINS[0]: "5", CHARGER[0]: "0"},
        [(0, MAINS[0], "4"), (STABILITY / 2, MAINS[0], "8")],
        settle=2 * STABILITY,
    )

    assert [value for _, value in calls] == [7]


def test_the_wall_clock_does_not_change_the_result(tmp_path: Path) -> None:
    # The test above failed now and then: when the clock passed :00 or :30 during
    # startup, a time pattern run raised the limit to the 10 A of the initial states.
    # Here the time pattern fires as soon as it is set up, as it did then.
    def fire_at_once(hass: HomeAssistant, action: Callable[..., Any], **_: Any) -> Callable[[], None]:
        hass.loop.call_soon(action, dt_util.now())
        return lambda: None

    with patch(TIME_PATTERN_TIMER, fire_at_once):
        sources, calls = _run_automation(
            tmp_path,
            SINGLE_PHASE,
            {MAINS[0]: "5", CHARGER[0]: "0"},
            [(0, MAINS[0], "4"), (STABILITY / 2, MAINS[0], "8")],
            settle=2 * STABILITY,
        )

    assert [value for _, value in calls] == [7]
    assert not any("time pattern" in source for source in sources)


def test_load_that_only_dips_does_not_raise(tmp_path: Path) -> None:
    # Household 5 A leaves 10 A, and drops to 2 A for a moment only.
    _, calls = _run_automation(
        tmp_path,
        SINGLE_PHASE,
        {MAINS[0]: "5", CHARGER[0]: "0"},
        [(0, MAINS[0], "2"), (STABILITY / 2, MAINS[0], "5")],
        settle=2 * STABILITY,
    )

    assert [value for _, value in calls] == [10]


def test_overload_during_a_pending_increase_is_lowered_at_once(tmp_path: Path) -> None:
    # The car draws 6 A and an increase is pending, when L1 goes 3 A over: the
    # wait ends and the decrease runs at once, before the stability time is up.
    _, calls = _run_automation(
        tmp_path,
        SINGLE_PHASE,
        {MAINS[0]: "8", CHARGER[0]: "6"},
        [(0, MAINS[0], "7"), (STABILITY / 5, MAINS[0], "18")],
        settle=2 * STABILITY,
    )

    assert [value for _, value in calls] == [0]
    assert calls[0][0] < STABILITY


def test_increase_given_up_sends_nothing(tmp_path: Path) -> None:
    # The limit is 11 A. Household 3 A leaves room for 12 A, but goes back to
    # 4 A before the stability time is up: the increase is given up, and the
    # 11 A the limit already has is not sent again.
    _, calls = _run_automation(
        tmp_path,
        SINGLE_PHASE,
        {MAINS[0]: "4", CHARGER[0]: "0"},
        [(0, MAINS[0], "3"), (STABILITY / 2, MAINS[0], "4")],
        limit="11",
        settle=2 * STABILITY,
    )

    assert calls == []


# Batching: off while the car is charging and on again afterwards, changed only in
# off only in the regular run and never before the limit.

WITH_BATCHING = {**SINGLE_PHASE, "batching_list": BATCHING}
# The limit is 11 A and household 4 A leaves room for just that, so it needs no change.
CHARGING = {MAINS[0]: "15", CHARGER[0]: "11"}
NOT_CHARGING = {MAINS[0]: "4", CHARGER[0]: "0"}


def _regular_run(
    tmp_path: Path,
    states: dict[str, str],
    batching: FakeBatching,
    *,
    inputs: dict[str, Any] = WITH_BATCHING,
) -> list[tuple[float, Any]]:
    """Do one regular run while the limit needs no change, and return the limit calls."""
    _, calls = _run_automation(
        tmp_path, inputs, states, [(0, REGULAR_RUN, "")], limit="11", batching=batching
    )
    return calls


def test_batching_list_is_optional(tmp_path: Path) -> None:
    batching = FakeBatching("enabled")

    calls = _regular_run(tmp_path, CHARGING, batching, inputs=SINGLE_PHASE)

    assert _load_blueprint().inputs["batching_list"]["default"] == ""
    assert (batching.calls, calls) == ([], [])


@pytest.mark.parametrize("mode", ["enabled", "paused"])
def test_batching_is_turned_off_when_charging_starts(tmp_path: Path, mode: str) -> None:
    batching = FakeBatching(mode)

    calls = _regular_run(tmp_path, CHARGING, batching)

    assert (batching.calls, calls) == (["disabled"], [])


def _batching_after(
    tmp_path: Path,
    batching: FakeBatching,
    states: dict[str, str],
    changes: list[tuple[float, str, str]],
    *,
    settle: float,
    recheck: str = "off",
) -> tuple[list[str], list[tuple[float, Any]]]:
    """Apply the changes with batching off, and return the options chosen and the limit calls."""
    _, calls = _run_automation(
        tmp_path,
        WITH_BATCHING,
        states,
        changes,
        limit="11",
        settle=settle,
        batching=batching,
        recheck=recheck,
    )
    return batching.calls, calls


STOPS = [(0, MAINS[0], "4"), (0, CHARGER[0], "0")]


def test_batching_is_turned_on_after_charging(tmp_path: Path) -> None:
    result = _batching_after(
        tmp_path, FakeBatching("disabled"), CHARGING, STOPS, settle=1.5 * STABILITY
    )

    assert result == (["enabled"], [])


def test_noise_below_the_threshold_does_not_start_the_time_over(tmp_path: Path) -> None:
    # The sensor changes all the time, also just before the time is up.
    noise = [(STABILITY / 5, CHARGER[0], state) for state in ("0.02", "0.4", "0.01", "0.03")]

    chosen, _ = _batching_after(
        tmp_path, FakeBatching("disabled"), CHARGING, [*STOPS, *noise], settle=STABILITY / 2
    )

    assert chosen == ["enabled"]


def test_batching_stays_off_during_short_pauses(tmp_path: Path) -> None:
    # Two pauses that together are longer than the time.
    pauses = [
        *STOPS,
        (0.7 * STABILITY, CHARGER[0], "11"),
        (0, CHARGER[0], "0"),
        (0.7 * STABILITY, CHARGER[0], "11"),
    ]

    chosen, _ = _batching_after(
        tmp_path, FakeBatching("disabled"), CHARGING, pauses, settle=1.5 * STABILITY
    )

    assert chosen == []


def test_batching_is_turned_on_if_charging_ended_before_a_restart(tmp_path: Path) -> None:
    # The car is not charging from the start, so only the quarter-hour check sees it.
    chosen, _ = _batching_after(
        tmp_path,
        FakeBatching("disabled"),
        NOT_CHARGING,
        [(0, RECHECK, "on")],
        settle=1.5 * STABILITY,
    )

    assert chosen == ["enabled"]


def test_quarter_hour_check_also_needs_the_whole_time(tmp_path: Path) -> None:
    chosen, _ = _batching_after(
        tmp_path,
        FakeBatching("disabled"),
        CHARGING,
        [(0, RECHECK, "on"), *STOPS],
        settle=STABILITY / 2,
    )

    assert chosen == []


def test_batching_is_turned_on_once_when_both_checks_run(tmp_path: Path) -> None:
    chosen, _ = _batching_after(
        tmp_path,
        FakeBatching("disabled", delay=STABILITY / 5),
        CHARGING,
        [(0, RECHECK, "on"), *STOPS],
        settle=2 * STABILITY,
    )

    assert chosen == ["enabled"]


def test_turning_batching_on_is_tried_again(tmp_path: Path) -> None:
    batching = FakeBatching("disabled", fails=True)

    chosen, _ = _batching_after(
        tmp_path,
        batching,
        CHARGING,
        [*STOPS, (1.5 * STABILITY, RECHECK, "on")],
        settle=1.5 * STABILITY,
    )

    assert chosen == ["enabled", "enabled"]


def test_batching_stays_off_if_charging_starts_while_the_change_waits(tmp_path: Path) -> None:
    # An increase to 13 A is pending when the time is up, and the car starts before it is done.
    changes = [
        *STOPS,
        (0.8 * STABILITY, MAINS[0], "2"),
        (0.6 * STABILITY, CHARGER[0], "6"),
        (0, MAINS[0], "8"),
    ]

    chosen, calls = _batching_after(
        tmp_path, FakeBatching("disabled"), CHARGING, changes, settle=1.5 * STABILITY
    )

    assert chosen == []
    assert [value for _, value in calls] == [13]


@pytest.mark.parametrize(
    ("states", "mode"),
    [
        (CHARGING, "disabled"),
        (CHARGING, "unavailable"),
        (NOT_CHARGING, "enabled"),
        # The Tibber app pauses batching when it is opened; that ends by itself.
        (NOT_CHARGING, "paused"),
        (NOT_CHARGING, "unavailable"),
    ],
)
def test_batching_list_is_left_alone(tmp_path: Path, states: dict[str, str], mode: str) -> None:
    batching = FakeBatching(mode)

    _run_automation(
        tmp_path,
        WITH_BATCHING,
        states,
        [(0, REGULAR_RUN, ""), (0, RECHECK, "on")],
        limit="11",
        settle=2 * STABILITY,
        batching=batching,
    )

    assert batching.calls == []


def test_meter_reading_does_not_change_batching(tmp_path: Path) -> None:
    batching = FakeBatching("enabled")

    sources, _ = _run_automation(
        tmp_path, WITH_BATCHING, CHARGING, [(0, MAINS[0], "14.9")], limit="11", batching=batching
    )

    assert (sources, batching.calls) == ([], [])


def test_limit_is_lowered_before_batching_is_changed(tmp_path: Path) -> None:
    # L1 is 2 A over at the first regular run, which only lowers the limit.
    batching = FakeBatching("enabled")

    _, calls = _run_automation(
        tmp_path,
        WITH_BATCHING,
        {MAINS[0]: "17", CHARGER[0]: "11"},
        [(0, REGULAR_RUN, "")],
        limit="11",
        batching=batching,
    )

    assert [value for _, value in calls] == [9]
    assert batching.calls == []


def test_batching_waits_for_a_pending_increase(tmp_path: Path) -> None:
    # Household 2 A starts an increase. It is back at 4 A in the regular run, when the
    # increase has just been given up or still runs, so batching waits for the next one.
    batching = FakeBatching("enabled")
    states = {MAINS[0]: "15", CHARGER[0]: "11"}

    _, calls = _run_automation(
        tmp_path,
        WITH_BATCHING,
        states,
        [(0, MAINS[0], "13"), (STABILITY / 5, REGULAR_RUN, "")],
        limit="11",
        settle=2 * STABILITY,
        batching=batching,
    )

    assert [value for _, value in calls] == [13]
    assert batching.calls == []


def test_batching_is_not_changed_while_another_run_is_active(tmp_path: Path) -> None:
    # The Pulse has not confirmed the first change yet, so the list still says enabled.
    batching = FakeBatching("enabled", delay=STABILITY)

    _run_automation(
        tmp_path,
        WITH_BATCHING,
        CHARGING,
        [(0, REGULAR_RUN, ""), (STABILITY / 5, REGULAR_RUN, "")],
        limit="11",
        settle=2 * STABILITY,
        batching=batching,
    )

    assert batching.calls == ["disabled"]


def test_overload_while_batching_is_changed_is_lowered_after_it(tmp_path: Path) -> None:
    # Every phase goes over while the Pulse confirms the change. No run is dropped, so
    # the limit follows the most loaded phase, the last one to report.
    batching = FakeBatching("enabled", delay=STABILITY)
    inputs = {**INPUTS, "batching_list": BATCHING}

    sources, calls = _run_automation(
        tmp_path,
        inputs,
        {**{entity_id: "15" for entity_id in MAINS}, **{entity_id: "11" for entity_id in CHARGER}},
        [
            (0, REGULAR_RUN, ""),
            (STABILITY / 5, MAINS[0], "16"),
            (0, MAINS[1], "17"),
            (0, MAINS[2], "18"),
        ],
        limit="11",
        settle=2 * STABILITY,
        batching=batching,
    )

    assert batching.calls == ["disabled"]
    assert len(sources) == 4
    assert [value for _, value in calls] == [10, 9, 8]
    # As soon as the change is done
    assert calls[-1][0] < 1.6 * STABILITY


def test_failed_batching_change_does_not_stop_the_load_balancing(tmp_path: Path) -> None:
    batching = FakeBatching("enabled", fails=True)

    _, calls = _run_automation(
        tmp_path,
        WITH_BATCHING,
        CHARGING,
        [(0, REGULAR_RUN, ""), (0.1, REGULAR_RUN, ""), (0.1, MAINS[0], "17")],
        limit="11",
        settle=0.1,
        batching=batching,
    )

    # Tried again in the next regular run, and the overload is still lowered for.
    assert batching.calls == ["disabled", "disabled"]
    assert [value for _, value in calls] == [9]
