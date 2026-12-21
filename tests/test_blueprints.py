"""The EV charger load balancing blueprint, validated and run with Home Assistant's own code."""
from __future__ import annotations

import asyncio
import shutil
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
from homeassistant.core import Event, HomeAssistant, ServiceCall  # noqa: E402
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

# The timer of the blueprint's time pattern trigger, which follows the wall clock.
TIME_PATTERN_TIMER = "homeassistant.components.homeassistant.triggers.time_pattern.async_track_time_change"


def _run_automation(
    config_dir: Path,
    inputs: dict[str, Any],
    states: dict[str, str],
    changes: list[tuple[float, str, str]],
    *,
    limit: str = "6",
    settle: float = 0,
) -> tuple[list[str], list[tuple[float, Any]]]:
    """Set up the blueprint as a real automation, apply the changes and report what ran.

    Each change is (seconds to wait before it, entity_id, state); after the last
    one, the test waits settle seconds. Returns the trigger sources of the runs
    and the number.set_value calls as (seconds since the first change, value).
    """

    async def runner() -> tuple[list[str], list[tuple[float, Any]]]:
        target = config_dir / "blueprints" / "automation" / "tibber_pulse_mqtt"
        target.mkdir(parents=True)
        shutil.copy(BLUEPRINT, target / BLUEPRINT.name)

        hass = HomeAssistant(str(config_dir))
        loader.async_setup(hass)
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        assert await bootstrap.async_load_base_functionality(hass)

        calls: list[tuple[float, Any]] = []
        sources: list[str] = []
        loop = asyncio.get_running_loop()
        start = loop.time()

        async def set_value(call: ServiceCall) -> None:
            assert call.data["entity_id"] == [LIMIT]
            calls.append((loop.time() - start, call.data["value"]))
            hass.states.async_set(LIMIT, str(call.data["value"]), {"min": 0, "max": 16})

        def triggered(event: Event) -> None:
            sources.append(event.data["source"])

        hass.services.async_register("number", "set_value", set_value)
        hass.bus.async_listen("automation_triggered", triggered)
        hass.states.async_set(LIMIT, limit, {"min": 0, "max": 16})
        for entity_id, state in states.items():
            hass.states.async_set(entity_id, state)

        config = {
            "automation": [
                {
                    "id": "load_balancing",
                    "use_blueprint": {
                        "path": f"tibber_pulse_mqtt/{BLUEPRINT.name}",
                        "input": {"limit_entity": LIMIT, "up_delay": STABILITY, **inputs},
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
    # first change, and the result would depend on the time of day. The tests drive
    # the automation by state changes only; the trigger itself is checked in the
    # configuration test.
    with patch(TIME_PATTERN_TIMER, return_value=lambda: None):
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

    branches = config["actions"][0]
    # Both the decrease and the increase end in setting the limit.
    assert branches["then"][-1]["action"] == "number.set_value"
    assert branches["else"][-1]["action"] == "number.set_value"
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
    ]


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
