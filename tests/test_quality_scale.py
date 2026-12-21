"""Quality scale rules that hassfest does not check for this integration, checked in the code."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform

from custom_components.tibber_pulse_mqtt.coordinator import TibberLocalHub, TibberPulseConfigEntry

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
    assert {("__init__", "async_setup_entry"), ("sensor", "async_setup_entry"), ("switch", "async_setup_entry")} <= names


@pytest.mark.parametrize(("module_name", "function_name", "position"), _entry_functions())
def test_entry_functions_use_the_typed_entry(module_name: str, function_name: str, position: int) -> None:
    """Quality scale rule runtime-data: the config entry is typed with its runtime data."""
    module = _module(module_name)
    function = next(
        item for item in module.body if isinstance(item, ast.AsyncFunctionDef) and item.name == function_name
    )
    assert _annotation(function, position) == TYPED_ENTRY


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
