"""Tests for the per-device deflate stream handling of P1 envelopes."""
from __future__ import annotations

import logging
import zlib

import pytest

from custom_components.tibber_pulse_mqtt.obis.streaming import ObisStream, ObisStreamManager
from custom_components.tibber_pulse_mqtt.parsers.pulse_envelope import MAX_INFLATED_BYTES

DEV = "dev"
LOGGER = logging.getLogger("streaming-test")


def telegram(index: int, filler: int = 60) -> str:
    """A fake OBIS telegram long enough to be recognised as one."""
    return f"/XYZ5\\{index}\r\n\r\n1-0:1.8.0({index}*kWh)\r\n0-0:96.1.1({'0' * filler})\r\n!ABCD\r\n"


def frame(index: int) -> str:
    """The part of a telegram the stream hands out: up to and including the '!'."""
    return telegram(index)[: telegram(index).index("!") + 1]


def break_stream(manager: ObisStreamManager) -> None:
    """Leave the running stream of DEV in the state a corrupted blob would."""
    stream = manager._streams[DEV]
    with pytest.raises(zlib.error):
        stream.z.decompress(b"\xff" * 20)


class Sender:
    """What a Pulse does: one raw-deflate stream, flushed once per message."""

    def __init__(self) -> None:
        self._compressor = zlib.compressobj(wbits=-15)

    def blob(self, text: str, prefix: bytes = b"") -> bytes:
        data = self._compressor.compress(text.encode()) + self._compressor.flush(zlib.Z_SYNC_FLUSH)
        return prefix + data


def test_unterminated_telegram_cannot_grow_across_messages_without_limit():
    sender = Sender()
    stream = ObisStream(DEV)
    stream.off = 0
    stream.z = zlib.decompressobj(-15)
    assert stream.continue_decompress(sender.blob("x" * MAX_INFLATED_BYTES))[0] == "ok"
    assert stream.continue_decompress(sender.blob("!"))[0] == "exception"
    assert not stream.buf and not stream.has_stream()


@pytest.fixture
def manager() -> ObisStreamManager:
    return ObisStreamManager(LOGGER, log_obis_frames=False, force_cont_fail_threshold=3, debug=False)


def test_the_first_blob_primes_the_stream_and_later_blobs_continue_it(manager):
    sender = Sender()
    frames, skip, off = manager.feed_blob(DEV, sender.blob(telegram(1)))
    assert frames == [frame(1)] and skip is False and off == 0

    frames, skip, off = manager.feed_blob(DEV, sender.blob(telegram(2)))
    assert frames == [frame(2)] and off == 0


def test_a_blob_without_deflate_is_not_counted_as_a_miss(manager):
    frames, skip, off = manager.feed_blob(DEV, b"P1" + b"\x00" * 30)
    assert (frames, off) == ([], None)
    assert manager.consume_skip_bump(DEV) is False


def test_consuming_the_skip_flag_clears_it(manager):
    sender = Sender()
    manager.feed_blob(DEV, sender.blob(telegram(1)))
    frames, skip, _off = manager.feed_blob(DEV, b"")
    assert frames == [] and skip is True
    assert manager.consume_skip_bump(DEV) is True
    assert manager.consume_skip_bump(DEV) is False


def test_garbage_on_a_running_stream_is_skipped_and_debug_logged(caplog):
    manager = ObisStreamManager(LOGGER, debug=True)
    sender = Sender()
    manager.feed_blob(DEV, sender.blob(telegram(1)))
    with caplog.at_level(logging.DEBUG, logger=LOGGER.name):
        frames, skip, _off = manager.feed_blob(DEV, b"\xff" * 40)
    assert frames == [] and skip is True
    assert "Decompress exception" in caplog.text


def test_a_new_stream_replaces_a_broken_one(manager):
    manager.feed_blob(DEV, Sender().blob(telegram(1)))
    break_stream(manager)
    second = Sender()
    frames, _skip, off = manager.feed_blob(DEV, second.blob(telegram(2)))
    assert frames == [frame(2)] and off == 0
    frames, _skip, _off = manager.feed_blob(DEV, second.blob(telegram(3)))
    assert frames == [frame(3)]


def test_an_offset_that_changed_resets_the_failure_count(manager):
    manager.feed_blob(DEV, Sender().blob(telegram(1)))
    break_stream(manager)
    manager._streams[DEV].cont_fail = 2
    manager._last_off[DEV] = 99
    manager.feed_blob(DEV, Sender().blob(telegram(2)))
    assert manager._streams[DEV].cont_fail == 0


def test_repeated_restarts_at_the_same_offset_enable_force_mode(manager):
    manager.feed_blob(DEV, Sender().blob(telegram(0)))
    for index in range(1, 4):
        break_stream(manager)
        manager.feed_blob(DEV, Sender().blob(telegram(index)))
    assert manager._streams[DEV].force_mode is True


def force_mode(manager, debug=False):
    manager._debug = debug
    manager.feed_blob(DEV, Sender().blob(telegram(0)))
    stream = manager._streams[DEV]
    stream.force_mode = True
    return stream


def test_force_mode_ends_when_the_stream_continues_again(manager, caplog):
    manager._debug = True
    sender = Sender()
    manager.feed_blob(DEV, sender.blob(telegram(1)))
    stream = manager._streams[DEV]
    stream.force_mode = True
    with caplog.at_level(logging.DEBUG, logger=LOGGER.name):
        frames, _skip, _off = manager.feed_blob(DEV, sender.blob(telegram(2)))
    assert frames == [frame(2)] and stream.force_mode is False
    assert "Force-prime active" in caplog.text


def test_force_mode_restarts_on_a_new_stream(manager):
    stream = force_mode(manager)
    break_stream(manager)
    frames, _skip, off = manager.feed_blob(DEV, Sender().blob(telegram(5)))
    assert frames == [frame(5)] and off == 0 and stream.force_no_deflate == 0


def test_force_mode_gives_up_after_repeated_blobs_without_deflate(manager, caplog):
    stream = force_mode(manager)
    with caplog.at_level(logging.DEBUG, logger=LOGGER.name):
        for _ in range(3):
            frames, skip, _off = manager.feed_blob(DEV, b"\xff" * 40)
            assert frames == [] and skip is True
    assert stream.force_mode is False
    assert "Disable force-prime" in caplog.text


SHORT = "/AB\\1\r\n1-0:1.8.0(1*kWh)\r\n!1234\r\n"


def test_force_mode_skips_a_blob_it_cannot_prime(manager):
    stream = force_mode(manager)
    break_stream(manager)
    frames, skip, _off = manager.feed_blob(DEV, Sender().blob(SHORT))
    assert frames == [] and skip is True and stream.force_no_deflate == 0


def test_a_short_telegram_is_found_by_the_probe_but_cannot_prime(manager):
    manager.feed_blob(DEV, Sender().blob(telegram(0)))
    break_stream(manager)
    frames, skip, _off = manager.feed_blob(DEV, Sender().blob(SHORT))
    assert frames == [] and skip is True


def test_the_last_known_offset_is_tried_first_when_priming_again(manager):
    manager.feed_blob(DEV, Sender().blob(telegram(1)))
    manager._streams[DEV].reset()
    frames, _skip, off = manager.feed_blob(DEV, Sender().blob(telegram(2)))
    assert frames == [frame(2)] and off == 0


def test_a_wrong_last_offset_falls_back_to_scanning(manager):
    manager.feed_blob(DEV, Sender().blob(telegram(1)))
    manager._streams[DEV].reset()
    manager._last_off[DEV] = 1
    frames, _skip, off = manager.feed_blob(DEV, Sender().blob(telegram(2)))
    assert frames == [frame(2)] and off == 0


def test_priming_at_a_later_offset_is_logged_in_debug(caplog):
    manager = ObisStreamManager(LOGGER, debug=True)
    with caplog.at_level(logging.DEBUG, logger=LOGGER.name):
        _frames, _skip, off = manager.feed_blob(DEV, Sender().blob(telegram(1), prefix=b"\x00"))
    assert off is not None
    assert "Primed zlib at REAL offset" in caplog.text


def test_a_telegram_split_over_two_blobs_is_completed_by_the_second(manager):
    sender = Sender()
    manager.feed_blob(DEV, sender.blob(telegram(1)))
    text = telegram(2)
    cut = text.index("!") - 3
    frames, _skip, _off = manager.feed_blob(DEV, sender.blob(text[:cut]))
    assert frames == []
    frames, _skip, _off = manager.feed_blob(DEV, sender.blob(text[cut:]))
    assert frames == [frame(2)]


def test_telegrams_are_logged_when_asked_to(caplog):
    manager = ObisStreamManager(LOGGER, log_obis_frames=True)
    with caplog.at_level(logging.DEBUG, logger=LOGGER.name):
        manager.feed_blob(DEV, Sender().blob(telegram(1)))
    assert "OBIS FRAME" in caplog.text


def test_a_stream_knows_whether_it_is_running():
    stream = ObisStream(DEV)
    assert not stream.has_stream()
    stream.off, stream.z = 0, zlib.decompressobj(-15)
    stream.buf.extend(b"x")
    assert stream.has_stream()
    stream.reset()
    assert not stream.has_stream() and not stream.buf


def test_skipping_is_never_requested_for_an_unknown_device(manager):
    assert manager.consume_skip_bump("never-seen") is False


def test_enabling_force_mode_is_logged_in_debug(caplog):
    manager = ObisStreamManager(LOGGER, debug=True)
    manager.feed_blob(DEV, Sender().blob(telegram(0)))
    with caplog.at_level(logging.DEBUG, logger=LOGGER.name):
        for index in range(1, 4):
            break_stream(manager)
            manager.feed_blob(DEV, Sender().blob(telegram(index)))
    assert "Enable force-prime" in caplog.text
