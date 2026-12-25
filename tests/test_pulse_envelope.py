"""Tests for the protobuf and deflate helpers that unpack Pulse P1 envelopes.

The captures in tests/fixtures/raw/ cover the normal paths through the dispatcher. These
tests cover how the helpers treat damaged or unusual input, which a capture cannot show
without being damaged by hand.
"""
from __future__ import annotations

import gzip
import logging
import zlib

import pytest

from custom_components.tibber_pulse_mqtt.parsers import pulse_envelope as pe


def varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def field(number: int, wire_type: int, payload: bytes = b"") -> bytes:
    return varint(number << 3 | wire_type) + payload


def length_delimited(number: int, data: bytes) -> bytes:
    return field(number, 2, varint(len(data)) + data)


TEXT = b"/XYZ5\\1\r\n\r\n1-0:1.8.0(1*kWh)\r\n!ABCD\r\n"


# ------------------------------ protobuf walking ------------------------------


def walk(buf: bytes, max_depth: int = 8):
    return [(depth, data) for depth, _start, _length, data in pe.iter_len_delimited(buf, 0, max_depth)]


def test_nested_fields_are_found_at_every_depth():
    inner = length_delimited(1, b"abc")
    buf = length_delimited(2, inner)
    assert walk(buf) == [(0, inner), (1, b"abc")]


def test_the_depth_limit_stops_the_descent():
    buf = length_delimited(2, length_delimited(1, b"abc"))
    assert [depth for depth, _data in walk(buf, max_depth=0)] == [0]


def test_other_wire_types_are_skipped_over():
    buf = field(1, 0, varint(300)) + field(2, 1, b"\x00" * 8) + field(3, 5, b"\x00" * 4) + length_delimited(4, b"xy")
    assert walk(buf) == [(0, b"xy")]


@pytest.mark.parametrize(
    "buf",
    [
        b"\x80",  # key varint cut off
        b"\x80" * 11,  # key varint too long
        field(1, 0),  # value varint missing
        field(1, 2),  # length missing
        field(1, 2, varint(50) + b"abc"),  # length longer than the data
        field(1, 1, b"\x00" * 4),  # 64-bit value cut off
        field(1, 5, b"\x00" * 2),  # 32-bit value cut off
        field(1, 3),  # unsupported wire type
    ],
    ids=["key-eof", "key-too-long", "no-varint", "no-length", "overrun", "short-64", "short-32", "group"],
)
def test_damaged_protobuf_ends_the_walk_without_an_error(buf):
    assert walk(buf) == []


def test_a_damaged_tail_keeps_the_fields_before_it():
    buf = length_delimited(1, b"good") + field(2, 2, varint(50) + b"x")
    assert walk(buf) == [(0, b"good")]


def test_a_varint_longer_than_ten_bytes_is_rejected():
    with pytest.raises(ValueError):
        pe._read_varint(b"\x80" * 11, 0, 11)
    with pytest.raises(ValueError):
        pe._read_varint(b"\x80", 0, 1)
    assert pe._read_varint(b"\xac\x02", 0, 2) == (300, 2)


# ------------------------------- the message envelope -------------------------


def test_the_blob_is_taken_from_the_envelope_fields():
    payload = field(1, 0, varint(7)) + length_delimited(2, b"the blob") + field(3, 0, varint(1)) + field(5, 0, varint(2))
    assert pe.extract_envelope_blob(payload) == b"the blob"


def test_the_last_blob_wins_when_it_is_repeated():
    payload = length_delimited(2, b"first") + length_delimited(2, b"second")
    assert pe.extract_envelope_blob(payload) == b"second"


def test_fields_the_envelope_does_not_know_are_skipped():
    payload = (
        field(7, 1, b"\x00" * 8)
        + field(8, 5, b"\x00" * 4)
        + length_delimited(9, b"other")
        + length_delimited(2, b"blob")
    )
    assert pe.extract_envelope_blob(payload) == b"blob"


def test_a_blob_field_of_the_wrong_type_is_not_a_blob():
    assert pe.extract_envelope_blob(field(2, 0, varint(5))) is None


def test_an_empty_envelope_or_blob_gives_nothing_to_decode():
    assert pe.extract_envelope_blob(b"") is None
    assert pe.extract_envelope_blob(length_delimited(2, b"")) == b""


@pytest.mark.parametrize(
    "payload",
    [
        b"/XYZ5\\1\r\n1-0:1.8.0(1*kWh)\r\n!ABCD\r\n",
        b"\x7e\xa0\x2a\x00\x02\x00\x23\x03\x13\x7e",
        b"\x00",
        b"\x80",
        b"\x80" * 11,
        field(2, 2, varint(50) + b"short"),
        field(2, 2),
        field(1, 0),
        field(7, 1, b"\x00" * 4),
        field(7, 5, b"\x00" * 2),
        field(7, 3),
        varint((2**29) << 3),
    ],
    ids=[
        "text", "dlms-frame", "field-zero", "key-eof", "key-too-long", "length-overrun", "no-length",
        "no-value", "short-64", "short-32", "group", "field-number-too-large",
    ],
)
def test_data_that_is_not_a_message_gives_none(payload):
    assert pe.extract_envelope_blob(payload) is None


# -------------------------------- decompression -------------------------------


@pytest.mark.parametrize("compress", [zlib.compress, gzip.compress], ids=["zlib", "gzip"])
def test_the_usual_containers_are_recognised(compress):
    offset, _wbits, out = pe._try_decompress_once(compress(TEXT * 3))
    assert offset == 0 and out == TEXT * 3


def test_a_blob_that_is_no_container_is_not_decompressed():
    assert pe._try_decompress_once(b"not compressed at all") is None


def test_the_offset_scan_finds_a_stream_behind_a_header():
    blob = b"\x07\x07\x07" + zlib.compress(TEXT * 3)
    offset, _wbits, out = pe._scan_offsets_and_decompress(blob)
    assert offset == 3 and out == TEXT * 3


def test_the_offset_scan_gives_up_on_short_or_plain_data():
    assert pe._scan_offsets_and_decompress(b"short") is None
    assert pe._scan_offsets_and_decompress(b"x" * 100) is None


# --------------------------- picking a blob candidate -------------------------


def test_the_candidate_that_decompresses_is_picked():
    packed = zlib.compress(TEXT * 3)
    blob = length_delimited(1, b"P1") + length_delimited(2, b"filler data") + length_delimited(3, packed)
    assert pe.pick_best_candidate_from_blob(blob) == packed


def test_a_candidate_behind_a_header_is_picked_by_the_offset_scan():
    packed = b"\x07\x07\x07" + zlib.compress(TEXT * 3)
    assert pe.pick_best_candidate_from_blob(length_delimited(3, packed)) == packed


def test_the_largest_candidate_is_the_fallback():
    blob = length_delimited(1, b"P1") + length_delimited(2, b"short one") + length_delimited(3, b"a longer plain one")
    assert pe.pick_best_candidate_from_blob(blob) == b"a longer plain one"


def test_a_blob_without_fields_has_no_candidate():
    assert pe.pick_best_candidate_from_blob(b"") is None


# ------------------------------ multi-chunk streams ---------------------------


def chunked(parts: list[bytes], *, marker: bytes = b"P1") -> bytes:
    """A payload of chunks that each carry the 'P1' marker and a piece of one deflate stream."""
    return b"".join(
        length_delimited(2, length_delimited(2, marker) + length_delimited(3, part)) for part in parts
    )


def split_stream(text: bytes, pieces: int = 2) -> list[bytes]:
    packed = zlib.compress(text)
    size = len(packed) // pieces + 1
    return [packed[i : i + size] for i in range(0, len(packed), size)]


def test_chunks_of_one_stream_are_joined_and_decompressed():
    assert pe.decode_multi_chunk_stream(chunked(split_stream(TEXT * 4))) == TEXT * 4


@pytest.mark.parametrize("count", [1, 2, 3])
def test_uncompressed_telegrams_are_returned_as_they_are(count):
    # With compression turned off, each chunk holds one telegram that ends with a NUL.
    telegram = TEXT + b"\x00"
    text = pe.decode_multi_chunk_stream(chunked([telegram] * count))
    assert text == telegram * count
    assert len(pe.split_obis_frames(text)) == count


def test_an_uncompressed_telegram_without_an_end_gives_nothing():
    assert pe.decode_multi_chunk_stream(chunked([TEXT[: TEXT.index(b"!")]])) is None


def test_other_field_types_between_the_chunks_are_ignored():
    parts = split_stream(TEXT * 4)
    payload = field(1, 0, varint(7)) + field(4, 1, b"\x00" * 8) + chunked(parts) + field(5, 5, b"\x00" * 4)
    assert pe.decode_multi_chunk_stream(payload) == TEXT * 4


def test_chunks_without_the_marker_are_skipped():
    payload = chunked(split_stream(TEXT * 4)) + chunked([b"other"], marker=b"XX")
    assert pe.decode_multi_chunk_stream(payload) == TEXT * 4


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        field(1, 0, varint(7)),
        chunked([b"x" * 10, b"y" * 10], marker=b"XX"),
        length_delimited(2, length_delimited(2, b"P1")),
        chunked([zlib.compress(TEXT)]),
        chunked([b"\xff" * 10, b"\xff" * 10]),
        chunked([b"\x78", b"\x9c"]),
    ],
    ids=["empty", "no-chunk", "no-marker", "no-fragment", "single-fragment", "corrupt", "empty-output"],
)
def test_payloads_that_are_not_a_multi_chunk_stream_give_nothing(payload):
    assert pe.decode_multi_chunk_stream(payload) is None


def test_a_payload_cut_off_in_the_middle_gives_nothing_without_failing():
    good = chunked(split_stream(TEXT * 4))
    assert pe.decode_multi_chunk_stream(good + b"\x12\xff") == TEXT * 4
    cut_inside_chunk = length_delimited(2, length_delimited(2, b"P1") + b"\x80")
    assert pe.decode_multi_chunk_stream(cut_inside_chunk) is None


def test_a_failing_decompression_is_only_logged_in_debug(caplog):
    with caplog.at_level(logging.DEBUG, logger=pe.__name__):
        assert pe.decode_multi_chunk_stream(chunked([b"\xff" * 10, b"\xff" * 10])) is None
    assert "zlib failed" in caplog.text


@pytest.mark.parametrize(
    ("buf", "expected"),
    [
        (b"\x08", None),  # key without a value
        (b"\x80", None),  # key cut off
        (b"", None),
        (field(1, 0, varint(5)), (1, 0, 5, 2)),
        (field(1, 1, b"12345678"), (1, 1, b"12345678", 9)),
        (field(1, 5, b"1234"), (1, 5, b"1234", 5)),
        (field(1, 3), None),
    ],
)
def test_single_fields_are_read_or_refused(buf, expected):
    assert pe._read_field_simple(buf, 0) == expected


def test_a_varint_cut_off_by_the_end_of_the_data_is_an_error():
    with pytest.raises(ValueError):
        pe._read_varint_simple(b"\x80", 0)


# --------------------------------- OBIS frames --------------------------------


def test_a_buffer_is_split_into_its_telegrams():
    second = TEXT.replace(b"1*kWh", b"2*kWh")
    assert pe.split_obis_frames(b"junk" + TEXT + b"\r\n" + second + b"/unfinished") == [
        TEXT[: TEXT.index(b"!") + 1],
        second[: second.index(b"!") + 1],
    ]


@pytest.mark.parametrize("buf", [b"", b"no markers", b"!before/after", b"/started but never ended"])
def test_a_buffer_without_a_complete_telegram_gives_none(buf):
    assert pe.split_obis_frames(buf) == []
