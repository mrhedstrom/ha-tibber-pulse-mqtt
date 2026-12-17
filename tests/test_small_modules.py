"""Tests for the small helper modules: thread-safe invoke, download view, diagnostics."""
from __future__ import annotations

import asyncio
import base64
import logging
from types import SimpleNamespace

import pytest
from aiohttp import web

from custom_components.tibber_pulse_mqtt.ha.invoke import call_sm_on_loop, call_sm_threadsafe
from custom_components.tibber_pulse_mqtt.protobuf import pulse_pb2
from custom_components.tibber_pulse_mqtt.util.diagnostics import DiagnosticsRegistry
from custom_components.tibber_pulse_mqtt.views import RawCaptureDownloadView


class LoopHass:
    """A hass whose loop runs scheduled callbacks at once and records created tasks."""

    def __init__(self) -> None:
        self.tasks: list = []
        self.loop = SimpleNamespace(
            call_soon=lambda func, *args: func(*args),
            call_soon_threadsafe=lambda func, *args: func(*args),
        )

    def async_create_task(self, coro) -> None:
        self.tasks.append(coro)


class Target:
    def __init__(self) -> None:
        self.calls: list = []

    def sync(self, *args) -> None:
        self.calls.append(("sync", args))

    async def coro(self, *args) -> None:
        self.calls.append(("async", args))


@pytest.mark.parametrize("invoke", [call_sm_on_loop, call_sm_threadsafe])
def test_a_missing_function_is_ignored(invoke):
    hass = LoopHass()
    invoke(hass, None, 1)
    assert hass.tasks == []


@pytest.mark.parametrize("invoke", [call_sm_on_loop, call_sm_threadsafe])
def test_a_sync_function_runs_on_the_loop(invoke):
    hass, target = LoopHass(), Target()
    invoke(hass, target.sync, 1, 2)
    assert target.calls == [("sync", (1, 2))]
    assert hass.tasks == []


@pytest.mark.parametrize("invoke", [call_sm_on_loop, call_sm_threadsafe])
def test_a_coroutine_function_becomes_a_task(invoke):
    hass, target = LoopHass(), Target()
    invoke(hass, target.coro, 3)
    assert len(hass.tasks) == 1
    asyncio.run(hass.tasks[0])
    assert target.calls == [("async", (3,))]


def _view(tmp_path) -> RawCaptureDownloadView:
    hass = SimpleNamespace(config=SimpleNamespace(path=lambda *parts: str(tmp_path.joinpath(*parts))))
    return RawCaptureDownloadView(hass)  # type: ignore[arg-type]


def test_a_capture_is_served_as_an_uncached_download(tmp_path):
    raw = tmp_path / "www" / "tibber_pulse_mqtt" / "raw"
    raw.mkdir(parents=True)
    (raw / "capture.jsonl").write_text("{}", encoding="utf-8")
    response = asyncio.run(_view(tmp_path).get(None, "capture.jsonl"))  # type: ignore[arg-type]
    assert response.headers["Cache-Control"].startswith("no-store")
    assert response.headers["Content-Disposition"] == 'attachment; filename="capture.jsonl"'


def test_a_missing_capture_is_not_found(tmp_path):
    with pytest.raises(web.HTTPNotFound):
        asyncio.run(_view(tmp_path).get(None, "missing.jsonl"))  # type: ignore[arg-type]


def test_the_protobuf_envelope_round_trips():
    envelope = pulse_pb2.Envelope(a=1, blob=b"\x01\x02", b=2, meta=3)
    parsed = pulse_pb2.Envelope.FromString(envelope.SerializeToString())
    assert (parsed.a, parsed.blob, parsed.b, parsed.meta) == (1, b"\x01\x02", 2, 3)


def test_diagnostics_count_results_and_reset_the_error_streak(caplog):
    registry = DiagnosticsRegistry(logging.getLogger("diag"), {}, debug=False)
    registry.bump("dev", False)
    registry.bump("dev", False)
    registry.bump("dev", True)
    assert registry.counters["dev"] == {"total": 3, "ok": 1, "err": 2, "consec_err": 0}


def test_diagnostics_warn_at_fixed_error_streaks(caplog):
    registry = DiagnosticsRegistry(logging.getLogger("diag"), {}, debug=False)
    with caplog.at_level(logging.WARNING, logger="diag"):
        for _ in range(5):
            registry.bump("dev", False)
    assert "consecutive decode errors for dev" in caplog.text


def test_diagnostics_debug_logs_ok_and_miss_details(caplog):
    registry = DiagnosticsRegistry(logging.getLogger("diag"), {"log_missed_base64": True}, debug=True)
    payload = b"\x01\x02\x03"
    with caplog.at_level(logging.DEBUG, logger="diag"):
        registry.bump("dev", True)
        registry.bump("dev", False, topic="t", payload=payload, offset=4, had_blob=True, zerr="boom")
        registry.bump("dev", False)
    assert "OBIS OK dev=dev" in caplog.text
    assert "len=3 head=010203 topic=t offset=4 had_blob=True zerr=boom" in caplog.text
    assert f"Base64 payload={base64.b64encode(payload).decode()}" in caplog.text
    assert "len=- head=- topic=None" in caplog.text


def test_diagnostics_survive_a_payload_that_cannot_be_encoded(monkeypatch):
    registry = DiagnosticsRegistry(logging.getLogger("diag"), {"log_missed_base64": True}, debug=True)

    def broken(_payload):
        raise ValueError("bad")

    monkeypatch.setattr(base64, "b64encode", broken)
    registry.maybe_log_payload_as_base64(b"abc")
