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
    assert dispatcher.sends_dlms(PULSE_ID)
    assert dispatcher.decode_counters(PULSE_ID)["err"] == 0


@pytest.mark.parametrize("packed", [
    sync_flush(FRAME)[:-1],
    sync_flush(FRAME)[:30],
    zlib.compress(FRAME)[:-1],
    zlib.compress(FRAME) + b"extra",
    sync_flush(FRAME[:-1]),
    sync_flush(FRAME[:2] + b"\xa7" + FRAME[3:]),
    sync_flush(FRAME[:-3] + b"\x00\x00\x7e"),
    # Alter the address, then recompute only the frame CRC, leaving a bad header CRC.
    sync_flush(FRAME[:3] + b"\x40" + FRAME[4:-3] + b"\x9a\xa7\x7e"),
    # Valid checksums, but the array declares six entries and carries seven.
    sync_flush(FRAME[:19] + b"\x06" + FRAME[20:-3] + b"\xe8\xcd\x7e"),
    zlib.compress(FRAME + bytes(256 * 1024)),
], ids=["short-flush", "cut-stream", "short-trailer", "trailing-data", "short-frame",
        "wrong-length", "bad-fcs", "bad-hcs", "wrong-count", "oversize"])
def test_damaged_binary_data_never_publishes_partial_readings(tmp_path, packed):
    dispatcher, manager = make_dispatcher(tmp_path)
    dispatcher._process_payload_sync("abc", TOPIC, STATUS)
    dispatcher._process_payload_sync("abc", TOPIC, chunked([packed]))
    assert not manager.reading_updates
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
