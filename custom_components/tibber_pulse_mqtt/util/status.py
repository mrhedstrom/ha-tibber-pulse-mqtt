"""Case-insensitive access to the fields of a Pulse STATUS message.

Pulse firmware versions do not agree on the case of the STATUS keys: most send ``ID``,
``Build`` and ``Hw``, while a Pulse KM (firmware 171-bf0ceecb) sends ``id``. The STATUS
data itself is kept as received; only the lookups ignore case.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping


def status_get(status: Mapping[str, Any] | None, *names: str) -> Any:
    """Return the first non-empty STATUS value among ``names``, ignoring key case.

    ``names`` are tried in order, so ``status_get(status, "hwmodel", "Hw")`` prefers
    ``hwmodel`` and falls back to ``Hw``. Returns None when none of them has a value.
    """
    if not status:
        return None
    lowered = {str(key).casefold(): value for key, value in status.items()}
    for name in names:
        value = lowered.get(name.casefold())
        if value:
            return value
    return None


def status_int(status: Mapping[str, Any] | None, name: str) -> int | None:
    """Return a STATUS field as a number, ignoring key case, or None if it is missing or no number.

    Unlike ``status_get`` this tells ``0`` from a field the firmware does not send.
    """
    for key, value in (status or {}).items():
        if str(key).casefold() == name.casefold():
            try:
                return int(value)
            except (TypeError, ValueError):
                return None
    return None


DEFAULT_PULSE_MODEL = "Pulse"


def pulse_model(status: Mapping[str, Any] | None) -> str:
    """Return the model of a Pulse: ``hwmodel``, else ``product``, else "Pulse".

    A Pulse P1 sends ``hwmodel`` and a Pulse KM ``product``; a Pulse HAN sends neither.
    ``Hw`` is the hardware revision (such as "C" or "F"), not a model: it is the device's
    hardware version.
    """
    return str(status_get(status, "hwmodel", "product") or DEFAULT_PULSE_MODEL)


def filter_status(status: Mapping[str, Any] | None, allowed: Iterable[str]) -> dict[str, Any]:
    """Return the STATUS fields named in ``allowed``, ignoring key case.

    The result uses the spelling from ``allowed`` so attribute names stay the same
    whatever case the firmware sends.
    """
    if not status:
        return {}
    canonical = {name.casefold(): name for name in allowed}
    return {
        canonical[str(key).casefold()]: value
        for key, value in status.items()
        if str(key).casefold() in canonical
    }
