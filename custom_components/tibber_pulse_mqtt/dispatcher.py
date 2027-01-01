from __future__ import annotations

import json
import logging
import asyncio
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Dict, Any, Optional

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

try:
    from homeassistant.core import callback
except ImportError:
    def callback(func):
        return func

from .const import CONF_LOG_MISSED_BASE64, CONF_LOG_OBIS

from .parsers.pulse_envelope import (
    decode_multi_chunk_stream,
    extract_envelope_blob,
    pick_best_candidate_from_blob,
    split_obis_frames,
)
from .parsers.obis_text import parse_obis_text
from .parsers.dlms_cosem import iter_dlms_frames_in_blob, parse_compressed_hdlc, parse_dlms
from .parsers.pulse_debug import parse_batching_answer, parse_pulse_debug_text

from .obis.full_db import mbus_channel
from .obis.streaming import ObisStreamManager
from .util.diagnostics import DiagnosticsRegistry
from .util.status import status_get
from .ha.invoke import call_sm_threadsafe, call_sm_on_loop
from .raw_capture import RawMessageCapture
from .raw_capture_manager import RawCaptureManager

from urllib.parse import urlencode

from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.network import get_url
from homeassistant.loader import async_get_integration

_LOGGER = logging.getLogger(__name__)


def _latest_readings(telegrams: list[Dict[str, Any]]) -> Dict[str, Any]:
    """The latest reading of each OBIS code in the telegrams of one message.

    Not just the last telegram: the telegrams of a HAN meter can hold different codes.
    """
    latest: Dict[str, Any] = {}
    for telegram in telegrams:
        for key, value in telegram.items():
            if key in ("_units", "_buffers"):
                latest[key] = {**latest.get(key, {}), **value}
            else:
                latest[key] = value
    return latest


class TibberDispatcher:
    """Receives MQTT payloads, decodes Tibber Pulse messages and pushes OBIS to SensorManager."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry):
        self.hass = hass
        self.entry = entry
        self.cfg = {**entry.data, **entry.options}
        self.debug = _LOGGER.isEnabledFor(logging.DEBUG)

        # Device state / mappings
        self._devices: Dict[str, Dict[str, Any]] = {}
        self._topic_to_pulse: Dict[str, str] = {}
        self._pulse_topics: Dict[str, str] = {}  # pulse_id -> MQTT topic its STATUS arrived on
        # Set by the hub; called on the event loop the first time a Pulse sends STATUS.
        self.on_pulse_discovered: Optional[Callable[[str, str], None]] = None
        # Set by the hub; called on the event loop with the Pulse ID and the topic at every
        # STATUS, and with the Pulse ID (None before the Pulse's first STATUS), the topic
        # and the text of every "Debug: ..." message.
        self.on_status: Optional[Callable[[str, str], None]] = None
        self.on_pulse_text: Optional[Callable[[Optional[str], str, str], None]] = None
        # Called with the Pulse ID and whether batching is on, when a Pulse answers a batching command
        self.on_batching_answer: Optional[Callable[[str, bool], None]] = None
        self._pending_by_topic: Dict[str, list] = {}
        self._dlms_by_topic: Dict[str, bool] = {}  # topic key -> whether its data is DLMS or OBIS text

        # RawCaptureManager
        self._capture_manager = RawCaptureManager(
            hass,
            entry,
            self._devices,
        )

        # Async worker infrastructure
        self._queues: dict[str, asyncio.Queue[tuple[str, str, bytes]]] = {}
        self._workers: dict[str, asyncio.Task] = {}
        self._stop_event = asyncio.Event()

        # Stream manager for deflate/OBIS stream handling
        self._streams = ObisStreamManager(
            logger=_LOGGER,
            log_obis_frames=bool(self.cfg.get(CONF_LOG_OBIS, False) and self.debug),
            force_cont_fail_threshold=3,
            debug=self.debug,
        )

        # Diagnostics for OK/MISS counters and base64 logging of missed payloads
        di_cfg = dict(self.cfg)
        di_cfg["log_missed_base64"] = bool(self.cfg.get(CONF_LOG_MISSED_BASE64, False))
        self._diag = DiagnosticsRegistry(_LOGGER, di_cfg, self.debug)

    @property
    def capture_manager(self) -> RawCaptureManager:
        """Return raw capture manager."""
        return self._capture_manager

    @property
    def discovered_pulses(self) -> Dict[str, Dict[str, Any]]:
        """Pulse devices that have sent a STATUS message: pulse_id -> topic and STATUS."""
        return {
            pulse_id: {
                "topic": topic,
                "status": dict(self._devices.get(pulse_id, {}).get("status") or {}),
            }
            for pulse_id, topic in dict(self._pulse_topics).items()
        }

    def pulse_for_topic(self, topic: str) -> Optional[str]:
        """The Pulse whose STATUS arrived on this topic, or None if none has yet."""
        return next(
            (pulse_id for pulse_id, known in dict(self._pulse_topics).items() if known == topic),
            None,
        )

    def forget_pulse(self, pulse_id: str) -> None:
        """Forget a Pulse whose device the user deleted; its next STATUS discovers it again."""
        self._pulse_topics.pop(pulse_id, None)
        self._devices.pop(pulse_id, None)
        for topic_key in [key for key, known in self._topic_to_pulse.items() if known == pulse_id]:
            del self._topic_to_pulse[topic_key]
            self._devices.pop(topic_key, None)
            self._dlms_by_topic.pop(topic_key, None)

    def sends_dlms(self, pulse_id: str) -> Optional[bool]:
        """Whether a Pulse sends DLMS (Pulse HAN), or None before its first decoded data."""
        formats = [
            dlms
            for topic_key, dlms in dict(self._dlms_by_topic).items()
            if self._topic_to_pulse.get(topic_key) == pulse_id
        ]
        return any(formats) if formats else None

    def decode_counters(self, pulse_id: str) -> Dict[str, int]:
        """Decoded and failed data messages of a Pulse, summed over the topics it publishes on."""
        totals = {"total": 0, "ok": 0, "err": 0}
        for topic_key, counters in self._diag.counters.items():
            if self._topic_to_pulse.get(topic_key) == pulse_id:
                for name in totals:
                    totals[name] += counters.get(name, 0)
        return totals

    def _notify_pulse_discovered(self, pulse_id: str, topic: str) -> None:
        if self.on_pulse_discovered is None:
            return
        try:
            self.on_pulse_discovered(pulse_id, topic)
        except Exception:
            _LOGGER.exception("Pulse discovery listener failed")

    def _notify_status(self, pulse_id: str, topic: str) -> None:
        if self.on_status is None:
            return
        try:
            self.on_status(pulse_id, topic)
        except Exception:
            _LOGGER.exception("Pulse STATUS listener failed")

    def _notify_pulse_text(self, pulse_id: Optional[str], topic: str, text: str) -> None:
        if self.on_pulse_text is None:
            return
        try:
            self.on_pulse_text(pulse_id, topic, text)
        except Exception:
            _LOGGER.exception("Pulse text listener failed")

    def _notify_batching_answer(self, pulse_id: str, enabled: bool) -> None:
        if self.on_batching_answer is None:
            return
        try:
            self.on_batching_answer(pulse_id, enabled)
        except Exception:
            _LOGGER.exception("Pulse batching listener failed")

    # ----------------------------- Lifecycle -----------------------------------

    async def async_start(self) -> None:
        """Prepare dispatcher to start receiving work."""
        self._stop_event.clear()
        await self._capture_manager.async_initialize()

    async def async_stop(self) -> None:
        """Cancel and await all workers; drain queues and clear references."""
        self._stop_event.set()
        for t in list(self._workers.values()):
            if not t.done():
                t.cancel()
        if self._workers:
            await asyncio.gather(*self._workers.values(), return_exceptions=True)
        self._workers.clear()
        self._queues.clear()

    # ----------------------------- SensorManager helpers -----------------------

    def _sensor_manager_ready(self) -> bool:
        hub = getattr(self.entry, "runtime_data", None)
        return bool(hub and getattr(hub, "sensor_manager", None))

    def _get_sensor_manager(self):
        return self.entry.runtime_data.sensor_manager

    # ------------------------------- MQTT layer --------------------------------

    @callback
    def on_mqtt_message(self, topic: str, payload: bytes):
        """Entry point for incoming MQTT messages."""
        if self.debug:
            _LOGGER.debug("MQTT %s len=%d head=%s", topic, len(payload), payload[:16].hex())

        dev_id = "unknown"
        try:
            if "/publish" in topic and "tibber-pulse-" in topic:
                dev_id = topic.split("tibber-pulse-", 1)[1].split("/", 1)[0]
            elif topic:
                dev_id = topic
        except Exception:
            pass

        self._ensure_worker(dev_id)
        q = self._queues[dev_id]

        if q.full():
            try:
                q.get_nowait()
                q.task_done()
            except Exception:
                pass

        q.put_nowait((dev_id, topic, payload))

    # ---------------------------- Worker / Executor ----------------------------

    def _ensure_worker(self, dev_id: str):
        if dev_id in self._workers:
            return

        q = self._queues.setdefault(dev_id, asyncio.Queue(maxsize=200))

        async def _worker():
            try:
                while not self._stop_event.is_set():
                    try:
                        # Periodic timeout so we can check for shutdown
                        item = await asyncio.wait_for(q.get(), timeout=5.0)
                    except asyncio.TimeoutError:
                        continue
                    except asyncio.CancelledError:
                        break

                    dev_id_work, topic, payload = item
                    try:
                        # Offload sync parsing to a threadpool
                        await self.hass.async_add_executor_job(
                            self._process_payload_sync, dev_id_work, topic, payload
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        _LOGGER.exception("Worker error for %s", dev_id_work)
                    finally:
                        q.task_done()
            except asyncio.CancelledError:
                # Normal cancellation
                pass
            except Exception:
                _LOGGER.exception("Worker crashed for %s", dev_id)
            finally:
                # Drain queue to avoid unbalanced unfinished_tasks
                try:
                    while True:
                        _ = q.get_nowait()
                        q.task_done()
                except asyncio.QueueEmpty:
                    pass
        
        task = self.hass.async_create_background_task(
            _worker(),
            name=f"tibber_dispatcher_worker:{dev_id}"
        )

        def _done_cb(t: asyncio.Task):
            try:
                _ = t.result()
            except asyncio.CancelledError:
                pass
            except Exception:
                _LOGGER.exception("Worker task failed for %s", dev_id)

        task.add_done_callback(_done_cb)
        self._workers[dev_id] = task

    # ------------------------------- Main logic --------------------------------

    def _process_payload_sync(self, dev_id: str, topic: str, payload: bytes):
        """Runs in a threadpool. Must use thread-safe hops to call HA loop APIs."""

        capture = self._capture_manager.capture()
        if capture and self._capture_manager.should_capture(dev_id):
            is_status = payload.startswith(b"{") and b'"status"' in payload
            capture.record(dev_id, topic, payload, is_status=is_status)

        # 1) STATUS JSON
        try:
            if payload.startswith(b"{") and b'"status"' in payload:
                s = payload.decode("utf-8")
                d = self._devices.setdefault(dev_id, {"status": {}, "sensors": {}, "has_status": False})
                obj = json.loads(s)
                d["status"] = obj.get("status", {}) or {}
                if capture and self._capture_manager.should_capture(dev_id):
                    capture.set_status(dev_id, d["status"], topic, payload)

                # Extract pulse_id from STATUS
                pulse_id = str(status_get(d["status"], "ID") or "").strip()

                if pulse_id:
                    d["has_status"] = True
                    self._topic_to_pulse[dev_id] = pulse_id
                    # Also cache STATUS under pulse_id (used for device_info). Done before the
                    # listeners below are told, so that they never read the previous STATUS.
                    dp = self._devices.setdefault(pulse_id, {"status": {}, "sensors": {}, "has_status": True})
                    dp["status"] = d["status"]
                    dp["has_status"] = True

                    first_status = pulse_id not in self._pulse_topics
                    self._pulse_topics[pulse_id] = topic
                    if first_status:
                        self.hass.loop.call_soon_threadsafe(
                            self._notify_pulse_discovered, pulse_id, topic
                        )
                    self.hass.loop.call_soon_threadsafe(self._notify_status, pulse_id, topic)

                    # Flush pending OBIS for this topic
                    pend = self._pending_by_topic.pop(dev_id, [])
                    for (obis, _st_cached) in pend:
                        self.hass.loop.call_soon_threadsafe(self._apply_obis_with_pulse_id, pulse_id, obis)

                    # Push STATUS to SensorManager
                    if self._sensor_manager_ready():
                        sm = self._get_sensor_manager()
                        if hasattr(sm, "update_status_for_device"):
                            call_sm_threadsafe(self.hass, sm.update_status_for_device, pulse_id, d["status"])

                if self.debug:
                    _LOGGER.debug("STATUS UPDATE %s", s)

                self._bump_decode(dev_id, True, topic=topic, payload=payload, offset=None, had_blob=None, zerr=None)
                return
        except Exception:
            pass

        # 1.5) PULSE DEBUG TEXT ("Debug: ...", "Hello"): not meter data and not a decode
        # failure, so it is neither counted as OK nor as MISS.
        pulse_text = parse_pulse_debug_text(payload)
        if pulse_text is not None:
            if self.debug:
                _LOGGER.debug(
                    "Message from the Tibber Pulse device itself (not the integration) dev=%s: %r",
                    dev_id, pulse_text,
                )
            self.hass.loop.call_soon_threadsafe(
                self._notify_pulse_text, self._topic_to_pulse.get(dev_id), topic, pulse_text
            )
            return

        # 1.6) The answer to a batching command, ours or Tibber Cloud's. Not meter data either.
        batching = parse_batching_answer(payload)
        if batching is not None:
            if self.debug:
                _LOGGER.debug(
                    "The Tibber Pulse device dev=%s says that batching is %s",
                    dev_id, "enabled" if batching else "paused",
                )
            pulse_id = self._topic_to_pulse.get(dev_id)
            if pulse_id is not None:
                self.hass.loop.call_soon_threadsafe(self._notify_batching_answer, pulse_id, batching)
            return

        # 2) PROTOBUF ENVELOPE
        blob = extract_envelope_blob(payload)

        if blob:
            # DLMS/COSEM binary path (Aidon V2 and similar HAN meters).
            # Checked before feed_blob to avoid wasted deflate attempts on binary frames.
            try:
                telegrams = []
                for hdlc_frame in iter_dlms_frames_in_blob(payload):
                    try:
                        obis = parse_dlms(hdlc_frame)
                    except Exception:
                        continue
                    if obis:
                        telegrams.append(obis)
                if telegrams:
                    self._decoded(dev_id, telegrams, dlms=True)
                    self._bump_decode(dev_id, True, topic=topic, payload=payload, offset=None, had_blob=True, zerr=None)
                    return
            except Exception:
                pass

            try:
                decoded_batch = decode_multi_chunk_stream(payload)
            except ValueError as exc:
                self._bump_decode(dev_id, False, topic=topic, payload=payload, had_blob=True, zerr=str(exc))
                return
            if decoded_batch and decoded_batch.startswith(b"\x7e"):
                obis = parse_compressed_hdlc(decoded_batch)
                if obis:
                    self._decoded(dev_id, [obis], dlms=True)
                self._bump_decode(dev_id, bool(obis), topic=topic, payload=payload, had_blob=True)
                return
            if decoded_batch:
                obis_frames = split_obis_frames(decoded_batch)
                telegrams = []
                for frame in obis_frames:
                    obis = parse_obis_text(frame.decode("utf-8", errors="ignore"))
                    if obis:
                        telegrams.append(obis)
                if telegrams:
                    self._decoded(dev_id, telegrams, dlms=False)
                    if self.debug:
                        _LOGGER.debug(
                            "multi-chunk decode OK for %s (%d bytes, %d frames)",
                            dev_id, len(decoded_batch), len(obis_frames)
                        )
                    self._bump_decode(dev_id, True, topic=topic, payload=payload, offset=None, had_blob=True)
                    return

            if self.debug:
                try:
                    cand = pick_best_candidate_from_blob(blob)
                    if cand:
                        _LOGGER.debug(
                            "Envelope blob best-candidate len=%d head=%s",
                            len(cand),
                            cand[:16].hex()
                        )
                except Exception as exc:
                    _LOGGER.debug("Error picking candidate: %s", exc)

            frames, skip_bump, off_used = self._streams.feed_blob(dev_id, blob)

            # Non-deflate blob ⇒ do NOT bump MISS
            if not frames and skip_bump:
                if self.debug:
                    _LOGGER.debug("Blob had no deflate for %s — skipping MISS bump", dev_id)
                    self._diag.maybe_log_payload_as_base64(payload)
                self._streams.consume_skip_bump(dev_id)
                return

            if frames:
                telegrams = []
                for frame in frames:
                    obis = parse_obis_text(frame)
                    if obis:
                        telegrams.append(obis)
                        self._bump_decode(dev_id, True, topic=topic, payload=payload, offset=off_used, had_blob=True)
                if telegrams:
                    self._decoded(dev_id, telegrams, dlms=False)
                return

            if self._streams.consume_skip_bump(dev_id):
                if self.debug:
                    _LOGGER.debug("Blob had no deflate for %s — skipping MISS bump (tail)", dev_id)
                    self._diag.maybe_log_payload_as_base64(payload)
                return

            self._bump_decode(dev_id, False, topic=topic, payload=payload, offset=off_used, had_blob=True)
            return

        # 2.5) RAW DLMS/COSEM FRAME (not protobuf-wrapped)
        # Some Pulse variants publish the HDLC/DLMS frame directly (starts 0x7E),
        # without a protobuf Envelope. Decode it here so it isn't lost as UNKNOWN.
        if payload[:1] == b"\x7e":
            try:
                obis = parse_dlms(payload)
                if obis:
                    self._decoded(dev_id, [obis], dlms=True)
                    self._bump_decode(dev_id, True, topic=topic, payload=payload, offset=None, had_blob=False)
                    if self.debug:
                        _LOGGER.debug("RAW DLMS decoded for %s: %d codes", dev_id, len(obis) - 1)
                    return
            except Exception:
                _LOGGER.exception("RAW DLMS parse error for %s", dev_id)

        # 3) RAW OBIS FALLBACK
        try:
            if (b"/" in payload) and (b"!" in payload):
                s = payload.decode("utf-8", errors="ignore")
                obis = parse_obis_text(s)
                if obis:
                    self._decoded(dev_id, [obis], dlms=False)
                    self._bump_decode(dev_id, True, topic=topic, payload=payload, offset=None, had_blob=False)
                    if self.debug and self.cfg.get(CONF_LOG_OBIS, False):
                        _LOGGER.debug("RAW OBIS:\n%s", s)
                    return
        except Exception:
            pass

        # UNKNOWN PAYLOAD
        if self._streams.consume_skip_bump(dev_id):
            if self.debug:
                _LOGGER.debug("Unknown payload for %s — skipping MISS bump due to skip_bump", dev_id)
                self._diag.maybe_log_payload_as_base64(payload)
            return

        self._bump_decode(dev_id, False, topic=topic, payload=payload, offset=None, had_blob=False)

    # ------------------------ Logging and raw captures -------------------------

    def _bump_decode(self, dev_id: str, success: bool, **kwargs: Any) -> None:
        """Update diagnostics and enable a capture if decoding fails too often."""
        self._diag.bump(dev_id, success, **kwargs)

        self._capture_manager.record_decode_result(
            dev_id,
            success,
        )

    # ------------------------------ Apply to HA --------------------------------

    def _decoded(self, dev_id: str, telegrams: list[Dict[str, Any]], *, dlms: bool) -> None:
        """Remember the data format of the topic and apply the readings of one message.

        Home Assistant would store every telegram of a batch with the time the message
        arrived, so only the latest reading of each OBIS code is applied.
        """
        self._dlms_by_topic[dev_id] = dlms
        self.hass.loop.call_soon_threadsafe(self._apply_obis, dev_id, _latest_readings(telegrams))

    def _apply_obis(self, dev_id_topic: str, obis: Dict[str, Any]):
        """Apply OBIS for a given inbound topic key (may not yet be mapped to pulse_id)."""
        d = self._devices.setdefault(dev_id_topic, {"status": {}, "sensors": {}, "has_status": False})
        if not d.get("has_status"):
            self._pending_by_topic.setdefault(dev_id_topic, []).append((obis, d["status"]))
            return

        pulse_id = self._topic_to_pulse.get(dev_id_topic)
        if not pulse_id:
            self._pending_by_topic.setdefault(dev_id_topic, []).append((obis, d["status"]))
            return

        self._apply_obis_with_pulse_id(pulse_id, obis)

    def _apply_obis_with_pulse_id(self, pulse_id: str, obis: Dict[str, Any]):
        """
        Apply OBIS to the SensorManager under the canonical pulse_id device key.
        SensorManager calls are scheduled thread-safely because decoding may run in an executor.
        """
        if pulse_id not in self._devices:
            self._devices[pulse_id] = {"status": {}, "sensors": {}, "has_status": False}
        status = self._devices[pulse_id].get("status")

        sm = self._get_sensor_manager() if self._sensor_manager_ready() else None
        if sm and hasattr(sm, "set_obis_units"):
            call_sm_threadsafe(self.hass, sm.set_obis_units, obis.get("_units", {}))

        if not self._sensor_manager_ready():
            return

        # Event buffers before the readings, so the sensor has its entries when it is created
        if sm and hasattr(sm, "set_obis_buffers") and obis.get("_buffers"):
            call_sm_threadsafe(self.hass, sm.set_obis_buffers, pulse_id, obis["_buffers"])

        # Device types first, so a reading is named by its type whatever the line order is
        if sm and hasattr(sm, "set_mbus_device_types"):
            device_types = {
                channel: int(value)
                for code, value in obis.items()
                if (channel := mbus_channel(code, "device_type")) is not None
                and isinstance(value, (int, float))
            }
            if device_types:
                call_sm_threadsafe(self.hass, sm.set_mbus_device_types, pulse_id, device_types)

        for code, value in obis.items():
            if code in ("_units", "_buffers"):
                continue
            if sm and hasattr(sm, "add_or_update"):
                call_sm_threadsafe(self.hass, sm.add_or_update, pulse_id, code, value, status)
