"""Quality scale rules that hassfest does not check for this integration, checked in the code."""
from __future__ import annotations

import ast
import json
import string
from pathlib import Path

import pytest
from homeassistant import exceptions as ha_exceptions
from homeassistant.components.sensor import AMBIGUOUS_UNITS, DEVICE_CLASS_STATE_CLASSES, DEVICE_CLASS_UNITS
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform

from custom_components.tibber_pulse_mqtt.coordinator import TibberLocalHub, TibberPulseConfigEntry
from custom_components.tibber_pulse_mqtt.obis.full_db import mbus_device_types, obis_meta

COMPONENT = Path(__file__).parent.parent / "custom_components" / "tibber_pulse_mqtt"
TYPED_ENTRY = "TibberPulseConfigEntry"

# The functions Home Assistant calls with the config entry, and the position of the
# entry argument (1-based), as hassfest's runtime-data check lists them.
ENTRY_FUNCTIONS: dict[str, dict[str, int]] = {
    "__init__": {
        "async_migrate_entry": 2,
        "async_remove_config_entry_device": 2,
        "async_remove_entry": 2,
        "async_setup_entry": 2,
        "async_unload_entry": 2,
    },
    "diagnostics": {
        "async_get_config_entry_diagnostics": 2,
        "async_get_device_diagnostics": 2,
    },
    **{platform.value: {"async_setup_entry": 2} for platform in Platform},
}


def _module(name: str) -> ast.Module | None:
    path = COMPONENT / f"{name}.py"
    return ast.parse(path.read_text(encoding="utf-8")) if path.exists() else None


def _annotation(function: ast.FunctionDef | ast.AsyncFunctionDef, position: int) -> str | None:
    annotation = function.args.args[position - 1].annotation
    return annotation.id if isinstance(annotation, ast.Name) else None


def test_the_typed_entry_holds_the_hub() -> None:
    assert TibberPulseConfigEntry.__value__ == ConfigEntry[TibberLocalHub]


def _entry_functions() -> list[tuple[str, str, int]]:
    found = []
    for module_name, functions in ENTRY_FUNCTIONS.items():
        module = _module(module_name)
        if module is None:
            continue
        for item in module.body:
            if isinstance(item, ast.AsyncFunctionDef) and item.name in functions:
                found.append((module_name, item.name, functions[item.name]))
    return found


def test_the_entry_functions_are_found() -> None:
    """The check below must not pass by finding nothing."""
    names = {(module, function) for module, function, _ in _entry_functions()}
    assert {("__init__", "async_setup_entry"), ("button", "async_setup_entry"), ("sensor", "async_setup_entry"), ("switch", "async_setup_entry")} <= names


@pytest.mark.parametrize(("module_name", "function_name", "position"), _entry_functions())
def test_entry_functions_use_the_typed_entry(module_name: str, function_name: str, position: int) -> None:
    """Quality scale rule runtime-data: the config entry is typed with its runtime data."""
    module = _module(module_name)
    function = next(
        item for item in module.body if isinstance(item, ast.AsyncFunctionDef) and item.name == function_name
    )
    assert _annotation(function, position) == TYPED_ENTRY


@pytest.mark.parametrize("function_name", ["async_setup_entry", "async_unload_entry", "async_migrate_entry"])
def test_entry_functions_return_none_and_raise_on_failure(function_name: str) -> None:
    """Home Assistant no longer wants a boolean from these; a failure is raised instead."""
    function = next(
        item
        for item in _module("__init__").body
        if isinstance(item, ast.AsyncFunctionDef) and item.name == function_name
    )
    assert isinstance(function.returns, ast.Constant) and function.returns.value is None
    returns = [node for node in ast.walk(function) if isinstance(node, ast.Return)]
    assert all(node.value is None for node in returns), "return without a value"


def test_the_options_flow_factory_uses_the_typed_entry() -> None:
    config_flow = _module("config_flow")
    factories = [
        item
        for node in config_flow.body
        if isinstance(node, ast.ClassDef)
        for item in node.body
        if isinstance(item, ast.FunctionDef) and item.name == "async_get_options_flow"
    ]
    assert factories, "async_get_options_flow not found"
    assert all(_annotation(factory, 1) == TYPED_ENTRY for factory in factories)


# ------------------------------ entity device class ------------------------------

# Reactive power and energy: disabled by default, and shown with outline icons so that they do
# not look like active power and energy, which have the same device class icons
REACTIVE_CODES = {
    "1-0:3.8.0", "1-0:4.8.0",
    "1-0:3.7.0", "1-0:4.7.0", "1-0:23.7.0", "1-0:24.7.0",
    "1-0:43.7.0", "1-0:44.7.0", "1-0:63.7.0", "1-0:64.7.0",
}


def _ha_unit(unit: str) -> str:
    """The unit as Home Assistant reads it: it rewrites some spellings, such as VAr to var."""
    return AMBIGUOUS_UNITS.get(unit, unit)


def _device_classes_for(unit: str) -> set:
    return {device_class for device_class, units in DEVICE_CLASS_UNITS.items() if _ha_unit(unit) in units}


@pytest.mark.parametrize(
    "obis_code", [code for code, meta in obis_meta.items() if meta.get("device_class")]
)
def test_device_classes_accept_the_unit_and_state_class(obis_code: str) -> None:
    """Home Assistant ignores a device class whose unit or state class it does not accept."""
    meta = obis_meta[obis_code]
    device_class = meta["device_class"]
    assert _ha_unit(meta["unit"]) in DEVICE_CLASS_UNITS[device_class]
    if "state_class" in meta:
        assert meta["state_class"] in DEVICE_CLASS_STATE_CLASSES[device_class]


@pytest.mark.parametrize(
    "obis_code",
    [
        code
        for code, meta in obis_meta.items()
        if meta.get("unit") and not meta.get("attribute_only") and _device_classes_for(meta["unit"])
    ],
)
def test_a_unit_with_a_device_class_gets_one(obis_code: str) -> None:
    """Quality scale rule entity-device-class."""
    assert obis_meta[obis_code].get("device_class") is not None


# M-Bus sub-meters whose readings are not a single kind of quantity: steam is sent as
# mass or as energy, and a heat cost allocator counts units without a physical unit
MBUS_TYPES_WITHOUT_DEVICE_CLASS = {"steam", "heat_cost_allocator"}


@pytest.mark.parametrize("device_type", sorted(mbus_device_types))
def test_every_mbus_reading_gets_a_device_class_that_accepts_its_state_class(device_type: int) -> None:
    """Quality scale rule entity-device-class, for readings of gas, water and heat meters."""
    info = mbus_device_types[device_type]
    if info["key"] in MBUS_TYPES_WITHOUT_DEVICE_CLASS:
        assert "device_class" not in info
        return
    assert obis_meta["0-0:24.2.1"]["state_class"] in DEVICE_CLASS_STATE_CLASSES[info["device_class"]]


def test_only_the_reactive_sensors_are_disabled_by_default() -> None:
    """Quality scale rule entity-disabled-by-default: the values few users need start disabled."""
    disabled = {code for code, meta in obis_meta.items() if meta.get("entity_registry_enabled_default") is False}
    assert disabled == REACTIVE_CODES


def test_only_the_reactive_sensors_replace_the_icon_of_their_device_class() -> None:
    """A sensor with a device class keeps its icon; reactive ones get outline icons instead."""
    with_icon = {key for key in _icons()["entity"]["sensor"]}
    with_device_class = {
        code.replace(":", "_").replace(".", "_") for code, meta in obis_meta.items() if meta.get("device_class")
    }
    assert with_icon & with_device_class == {code.replace(":", "_").replace(".", "_") for code in REACTIVE_CODES}


# ------------------------------- icon translations -------------------------------


def _icons() -> dict:
    return json.loads((COMPONENT / "icons.json").read_text(encoding="utf-8"))


def test_icons_belong_to_translated_entities_and_states() -> None:
    """Quality scale rule icon-translations: icons.json only names keys that exist."""
    entities = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))["entity"]
    for platform, keys in _icons()["entity"].items():
        for key, icon in keys.items():
            assert key in entities.get(platform, {}), f"{platform}.{key} has no translation"
            assert icon["default"].startswith("mdi:")
            states = set(icon.get("state", {}))
            known = set(entities[platform][key].get("state", {})) | ({"on", "off"} if platform == "switch" else set())
            assert states <= known, f"{platform}.{key}: unknown states {states - known}"


# M-Bus readings that keep their own icon although they have a device class: the volume icon
# does not show what an oil or compressed air meter measures
MBUS_KEYS_WITH_OWN_ICON = {"oil", "compressed_air"}


def _key(obis_code: str) -> str:
    return obis_code.replace(":", "_").replace(".", "_")


def test_every_sensor_without_a_device_class_has_an_icon() -> None:
    """Quality scale rule icon-translations: an entity without a device class gets its icon here.

    A sensor for an unknown OBIS code (unknown_obis) has no device class either.
    """
    names = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))["entity"]["sensor"]
    with_device_class = {_key(code) for code, meta in obis_meta.items() if meta.get("device_class")}
    with_device_class |= {
        f"{_key('0-0:24.2.1')}_{info['key']}"
        for info in mbus_device_types.values()
        if info.get("device_class") and info["key"] not in MBUS_KEYS_WITH_OWN_ICON
    }
    assert set(names) - with_device_class - set(_icons()["entity"]["sensor"]) == set()


def test_every_button_without_a_device_class_has_an_icon() -> None:
    """The restart button keeps the icon of its device class."""
    from custom_components.tibber_pulse_mqtt.button import BUTTONS

    without = {button.translation_key for button in BUTTONS if button.device_class is None}
    assert set(_icons()["entity"]["button"]) == without


@pytest.mark.parametrize("platform", ["select", "switch"])
def test_every_switch_and_list_has_an_icon(platform: str) -> None:
    names = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))["entity"][platform]
    assert set(_icons()["entity"][platform]) == set(names)


def test_every_state_of_the_connection_sensor_has_an_icon() -> None:
    from custom_components.tibber_pulse_mqtt.const import CLOUD_STATES

    assert set(_icons()["entity"]["sensor"]["cloud_connection"]["state"]) == set(CLOUD_STATES)


def test_no_entity_sets_its_icon_in_code() -> None:
    """Icons come from icons.json, so they are not set with _attr_icon or an icon property."""
    found = []
    for path in sorted(COMPONENT.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.Attribute, ast.Name)) and getattr(node, "attr", getattr(node, "id", "")) == "_attr_icon":
                found.append(f"{path.name}:{node.lineno}")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "icon":
                found.append(f"{path.name}:{node.lineno}")
    assert found == []


# --------------------------------- repair issues ---------------------------------


def _created_issues() -> list[tuple[str, int, ast.Call]]:
    found = []
    for path in sorted(COMPONENT.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "async_create_issue":
                found.append((path.relative_to(COMPONENT).as_posix(), node.lineno, node))
    return found


def test_the_created_issues_are_found() -> None:
    """The check below must not pass by finding nothing."""
    assert len(_created_issues()) >= 5


@pytest.mark.parametrize(
    "call", [call for _, _, call in _created_issues()], ids=[f"{f}:{n}" for f, n, _ in _created_issues()]
)
def test_every_issue_belongs_to_its_entry(call: ast.Call) -> None:
    """Quality scale rule repair-issues: an issue is hidden with a disabled entry and removed with it."""
    assert _keyword(call, "config_entry_id") is not None


# ---------------------------- translated exceptions ----------------------------


def _translated_exceptions() -> list[tuple[str, int, ast.Call]]:
    """Every call with translation_domain: the exceptions with a translated message."""
    found = []
    for path in sorted(COMPONENT.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and any(kw.arg == "translation_domain" for kw in node.keywords):
                found.append((path.relative_to(COMPONENT).as_posix(), node.lineno, node))
    return found


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    return next((kw.value for kw in call.keywords if kw.arg == name), None)


def _exception_messages() -> dict[str, str]:
    strings = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))
    return {key: value["message"] for key, value in strings.get("exceptions", {}).items()}


def test_the_translated_exceptions_are_found() -> None:
    """The check below must not pass by finding nothing."""
    assert len(_translated_exceptions()) >= 6


@pytest.mark.parametrize(
    "call", [call for _, _, call in _translated_exceptions()], ids=[f"{f}:{n}" for f, n, _ in _translated_exceptions()]
)
def test_translated_exceptions_have_a_message_with_the_same_placeholders(call: ast.Call) -> None:
    domain = _keyword(call, "translation_domain")
    key = _keyword(call, "translation_key")
    assert isinstance(domain, ast.Name) and domain.id == "DOMAIN"
    assert isinstance(key, ast.Constant), "translation_key must be a string literal"
    messages = _exception_messages()
    assert key.value in messages, f"exceptions.{key.value} is missing in strings.json"

    placeholders = _keyword(call, "translation_placeholders")
    given: set[str] = set()
    if placeholders is not None:
        assert isinstance(placeholders, ast.Dict), "translation_placeholders must be a dict literal"
        assert all(isinstance(name, ast.Constant) for name in placeholders.keys)
        given = {name.value for name in placeholders.keys}
    used = {field for _, field, _, _ in string.Formatter().parse(messages[key.value]) if field}
    assert given == used


def _home_assistant_errors() -> set[str]:
    """The exception classes of Home Assistant that it shows to the user."""
    return {
        name
        for name, value in vars(ha_exceptions).items()
        if isinstance(value, type) and issubclass(value, ha_exceptions.HomeAssistantError)
    }


def _raised_home_assistant_errors() -> list[tuple[str, int, ast.Call | None]]:
    """Every raise of a Home Assistant error, with its call (None if raised without one)."""
    errors = _home_assistant_errors()
    found = []
    for path in sorted(COMPONENT.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Raise) or node.exc is None:
                continue
            call = node.exc if isinstance(node.exc, ast.Call) else None
            target = call.func if call is not None else node.exc
            name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", None)
            if name in errors:
                found.append((path.relative_to(COMPONENT).as_posix(), node.lineno, call))
    return found


def test_the_raised_home_assistant_errors_are_found() -> None:
    """The check below must not pass by finding nothing."""
    assert len(_raised_home_assistant_errors()) >= 9


@pytest.mark.parametrize(
    "call",
    [call for _, _, call in _raised_home_assistant_errors()],
    ids=[f"{f}:{n}" for f, n, _ in _raised_home_assistant_errors()],
)
def test_every_raised_home_assistant_error_is_translated(call: ast.Call | None) -> None:
    """Quality scale rule exception-translations: the user sees these messages."""
    assert call is not None, "raise the error with a translation_key, not as a bare class"
    assert _keyword(call, "translation_domain") is not None, "the message must come from strings.json"
    assert not call.args, "a translated error takes no message argument"


def test_every_exception_message_is_used() -> None:
    used = {_keyword(call, "translation_key").value for _, _, call in _translated_exceptions()}
    assert set(_exception_messages()) == used


def test_the_hub_itself_can_be_reconfigured() -> None:
    """Quality scale rule reconfiguration-flow.

    hassfest looks for async_step_reconfigure anywhere in config_flow.py, so the
    Tibber Cloud forwarding subentry flow would satisfy it on its own.
    """
    config_flow = _module("config_flow")
    hub_flow = next(
        node for node in config_flow.body if isinstance(node, ast.ClassDef) and node.name == "TibberLocalConfigFlow"
    )
    steps = {item.name for item in hub_flow.body if isinstance(item, ast.AsyncFunctionDef)}
    assert "async_step_reconfigure" in steps
