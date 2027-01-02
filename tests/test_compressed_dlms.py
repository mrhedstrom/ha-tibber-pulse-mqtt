"""Synthetic P1 envelope with a binary DLMS DataNotification, as on a TLC01."""
import zlib

import pytest

from tests.test_dispatcher import PULSE_ID, STATUS, TOPIC, make_dispatcher
from tests.test_pulse_envelope import chunked, length_delimited

# Seven numeric fields, no meter identifiers, timestamps or energy totals.
FRAME = bytes.fromhex("""
    7e a0a841088313 d98f e6e700 0f4000000000 0107
    020309060100010700ff06000012d902020f00161b
    0203090601001f0700ff060000006e02020fff1621
    020309060100330700ff060000000c02020fff1621
    020309060100470700ff060000005b02020fff1621
    020309060100200700ff060000091502020fff1623
    020309060100340700ff060000092602020fff1623
    020309060100480700ff060000091802020fff1623
    f77c 7e
""")


def sync_flush(data):
    compressor = zlib.compressobj(level=2, wbits=11)
    return compressor.compress(data) + compressor.flush(zlib.Z_SYNC_FLUSH)


@pytest.mark.parametrize("compress", [sync_flush, zlib.compress])
def test_binary_measurements_in_a_single_p1_fragment(tmp_path, compress):
    dispatcher, manager = make_dispatcher(tmp_path)
    dispatcher._process_payload_sync("abc", TOPIC, STATUS)
    dispatcher._process_payload_sync("abc", TOPIC, chunked([compress(FRAME)]))
    assert manager.readings[PULSE_ID] == pytest.approx({
        "1-0:1.7.0": 4825,
        "1-0:31.7.0": 11.0, "1-0:51.7.0": 1.2, "1-0:71.7.0": 9.1,
        "1-0:32.7.0": 232.5, "1-0:52.7.0": 234.2, "1-0:72.7.0": 232.8,
    })
    assert manager.units["1-0:1.7.0"] == "W"
    assert manager.units["1-0:31.7.0"] == "A"
    assert manager.units["1-0:32.7.0"] == "V"
    assert dispatcher.decode_counters(PULSE_ID)["err"] == 0


def frame_with_power(watts):
    """FRAME with another power reading, 1-0:1.7.0. The checksum is not verified, so it is left."""
    at = FRAME.index(bytes.fromhex("0100010700ff06")) + 7
    return FRAME[:at] + watts.to_bytes(4, "big") + FRAME[at + 4:]


def one_stream(frames):
    """One fragment per telegram in a stream that goes on, as in the captures of compressed OBIS text."""
    compressor = zlib.compressobj(level=2, wbits=11)
    return [compressor.compress(frame) + compressor.flush(zlib.Z_SYNC_FLUSH) for frame in frames]


def replay(tmp_path, payload):
    """Power readings of every telegram in the message, and the dispatcher and its readings."""
    dispatcher, manager = make_dispatcher(tmp_path)
    telegrams = []
    decoded = dispatcher._decoded
    dispatcher._decoded = lambda dev_id, found: (telegrams.extend(found), decoded(dev_id, found))
    dispatcher._process_payload_sync("abc", TOPIC, STATUS)
    dispatcher._process_payload_sync("abc", TOPIC, payload)
    return [telegram["1-0:1.7.0"] for telegram in telegrams], dispatcher, manager


BATCH = [frame_with_power(watts) for watts in (100, 200, 300)]


@pytest.mark.parametrize("parts", [
    one_stream(BATCH),
    [sync_flush(b"".join(BATCH))],
    [sync_flush(BATCH[0] + BATCH[1][1:] + BATCH[2][1:])],
    BATCH,
], ids=["fragment-per-telegram", "one-fragment", "shared-flags", "uncompressed"])
def test_every_telegram_of_a_batch_is_read_and_the_latest_is_shown(tmp_path, parts):
    powers, dispatcher, manager = replay(tmp_path, chunked(parts))
    assert powers == [100, 200, 300]
    assert len(manager.reading_updates) == 7
    assert manager.readings[PULSE_ID]["1-0:1.7.0"] == 300
    assert dispatcher.decode_counters(PULSE_ID) == {"total": 2, "ok": 2, "err": 0}


@pytest.mark.parametrize(("frames", "expected"), [
    ([BATCH[0], BATCH[1][:-20]], [100]),
    ([BATCH[0], b"garbage", BATCH[2]], [100]),
], ids=["cut-off", "not-a-frame"])
def test_a_damaged_telegram_does_not_take_the_earlier_ones_with_it(tmp_path, frames, expected):
    powers, dispatcher, _manager = replay(tmp_path, chunked(one_stream(frames)))
    assert powers == expected
    assert dispatcher.decode_counters(PULSE_ID)["err"] == 0


@pytest.mark.parametrize("packed", [
    sync_flush(FRAME)[:30],
    sync_flush(FRAME[:-1]),
    sync_flush(FRAME[:2] + b"\xa7" + FRAME[3:]),
    zlib.compress(FRAME + bytes(256 * 1024)),
], ids=["cut-stream", "short-frame", "wrong-length", "oversize"])
def test_damaged_binary_data_never_publishes_partial_readings(tmp_path, packed):
    powers, dispatcher, manager = replay(tmp_path, chunked([packed]))
    assert powers == [] and not manager.reading_updates
    assert dispatcher.decode_counters(PULSE_ID)["err"] == 1
    dispatcher._process_payload_sync("abc", TOPIC, chunked([sync_flush(FRAME)]))
    assert len(manager.reading_updates) == 7


def test_a_truncated_inner_protobuf_field_is_rejected(tmp_path):
    packed = sync_flush(FRAME)
    inner = length_delimited(2, b"P1") + length_delimited(3, packed + b"x")[:-1]
    dispatcher, manager = make_dispatcher(tmp_path)
    dispatcher._process_payload_sync("abc", TOPIC, STATUS)
    dispatcher._process_payload_sync("abc", TOPIC, length_delimited(2, inner))
    assert not manager.reading_updates
