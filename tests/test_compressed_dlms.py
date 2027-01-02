"""A Pulse P1 on a meter that sends DLMS, compressed or not: real captures, and batches made of their telegrams."""
import base64
import json
import zlib

import pytest

from tests.test_dispatcher import PULSE_ID, STATUS, TOPIC, first_record, make_dispatcher
from tests.test_pulse_envelope import chunked, length_delimited
from tests.test_raw_fixtures import RAW_FIXTURE_DIR

PACKED, UNBATCHED, PLAIN = "TLC01-eb6e66df22.jsonl", "TLC01-1e5451f5b9.jsonl", "TLC01-2942cf3ea6.jsonl"  # Aidon 6534
FRAME = first_record(UNBATCHED)  # one telegram, as the meter sends it


def sync_flush(data):
    compressor = zlib.compressobj(level=2, wbits=11)
    return compressor.compress(data) + compressor.flush(zlib.Z_SYNC_FLUSH)


@pytest.mark.parametrize(
    ("name", "settings", "packed", "raw", "answers"),
    [(PACKED, (1, 1), 64, 22, 2), (UNBATCHED, (0, 1), 0, 88, 0), (PLAIN, (1, 0), 18, 30, 5)],
    ids=["compressed", "batching-off", "uncompressed"],
)
def test_every_message_of_the_captures_is_read(tmp_path, name, settings, packed, raw, answers):
    """The answers of the Pulse to commands are in the captures too, and are not decode failures."""
    lines = (RAW_FIXTURE_DIR / name).read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines]
    payloads = [base64.b64decode(record["payload"]) for record in records if record["message_type"] == "data"]
    assert sum(payload.startswith(b"\x7e") for payload in payloads) == raw
    assert len(payloads) == packed + raw + answers
    statuses = [json.loads(base64.b64decode(r["payload"]))["status"] for r in records if r["message_type"] == "status"]
    assert settings in {(status["mdb"], status["mdb_zlib"]) for status in statuses}

    dispatcher, manager = make_dispatcher(tmp_path)
    for record in records:
        dispatcher._process_payload_sync("abc", TOPIC, base64.b64decode(record["payload"]))
    (pulse_id,) = manager.readings
    counters = dispatcher.decode_counters(pulse_id)
    assert (counters["ok"], counters["err"]) == (len(records) - answers, 0)
    assert len(manager.readings[pulse_id]) == 26
    assert len(manager.reading_updates) == 26 * (packed + raw)
    assert manager.units["1-0:1.8.0"] == "Wh" and manager.units["1-0:32.7.0"] == "V"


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
    assert len(manager.reading_updates) == 26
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
    assert len(manager.reading_updates) == 26


def test_a_truncated_inner_protobuf_field_is_rejected(tmp_path):
    packed = sync_flush(FRAME)
    inner = length_delimited(2, b"P1") + length_delimited(3, packed + b"x")[:-1]
    dispatcher, manager = make_dispatcher(tmp_path)
    dispatcher._process_payload_sync("abc", TOPIC, STATUS)
    dispatcher._process_payload_sync("abc", TOPIC, length_delimited(2, inner))
    assert not manager.reading_updates
