"""How the DLMS/COSEM decoder treats unusual, truncated or damaged frames.

The captures in tests/fixtures/raw/ cover what real meters send. These tests cover what the
decoder must do with data that is cut off or does not follow the expected structure; the
behavior does not depend on any meter's payload, so small hand-built frames are enough.
"""
from __future__ import annotations

import struct

import pytest

from custom_components.tibber_pulse_mqtt.parsers import dlms_cosem as dlms
from tests.test_dlms_kaifa import _kaifa_frame, _octet, _u32

HEAD = b"\x7e\x00\xe6\xe7\x00\x0f\x00\x00\x00\x00"
NO_CLOCK = HEAD + b"\x00"
CLOCK_12 = HEAD + b"\x0c" + b"\x00" * 12


def obis(a=1, b=0, c=1, d=7, e=0) -> bytes:
    return bytes((0x09, 6, a, b, c, d, e, 0xFF))


def structure(*members: bytes) -> bytes:
    return bytes((0x02, len(members))) + b"".join(members)


def scaler_unit(scaler: int, unit: int) -> bytes:
    return b"\x02\x02\x0f" + struct.pack(">b", scaler) + b"\x16" + bytes((unit,))


def array_frame(*items: bytes, head: bytes = CLOCK_12) -> bytes:
    return head + bytes((0x01, len(items))) + b"".join(items)


# --------------------------------- numeric values -----------------------------


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"\x0f\xfe", -2.0),
        (b"\x11\xc8", 200.0),
        (b"\x16\x05", 5.0),
        (b"\x10" + struct.pack(">h", -300), -300.0),
        (b"\x12" + struct.pack(">H", 60000), 60000.0),
        (b"\x05" + struct.pack(">i", -70000), -70000.0),
        (b"\x06" + struct.pack(">I", 4000000000), 4000000000.0),
        (b"\x14" + struct.pack(">q", -(2**40)), -(2.0**40)),
        (b"\x15" + struct.pack(">Q", 2**40), 2.0**40),
        (b"\x17" + struct.pack(">f", 1.5), 1.5),
        (b"\x18" + struct.pack(">d", 2.25), 2.25),
    ],
)
def test_every_numeric_type_is_decoded(data, expected):
    value, position = dlms._read_numeric(data, 0)
    assert value == expected and position == len(data)


@pytest.mark.parametrize("tag", [0x0F, 0x11, 0x16, 0x10, 0x12, 0x05, 0x06, 0x14, 0x15, 0x17, 0x18])
def test_a_numeric_value_cut_short_is_refused(tag):
    assert dlms._read_numeric(bytes((tag,)), 0) is None


def test_numeric_values_that_are_missing_or_unknown_are_refused():
    assert dlms._read_numeric(b"", 0) is None
    assert dlms._read_numeric(b"\x99\x00", 0) is None


@pytest.mark.parametrize("data", [b"", b"\x0a\x01a", b"\x09", b"\x09\x05ab"])
def test_an_octet_string_that_is_not_complete_is_refused(data):
    assert dlms._read_octet_string(data, 0) is None


def test_an_octet_string_is_read_with_its_end():
    assert dlms._read_octet_string(b"\x09\x02ab!", 0) == (b"ab", 4)


# --------------------------------- skipping elements --------------------------


@pytest.mark.parametrize(
    ("data", "end"),
    [
        (b"\x0f\x01", 2),
        (b"\x12\x00\x01", 3),
        (b"\x06\x00\x00\x00\x01", 5),
        (b"\x0c" + b"\x00" * 12, 13),
        (b"\x09\x02ab", 4),
        (b"\x0a\x02ab", 4),
        (b"\x01\x02\x0f\x01\x0f\x02", 6),
        (b"\x02\x01\x02\x01\x0f\x01", 6),
    ],
)
def test_elements_are_skipped_by_their_size(data, end):
    assert dlms._skip_element(data, 0) == end


@pytest.mark.parametrize(
    "data",
    [b"", b"\x0f", b"\x09", b"\x09\x05a", b"\x01", b"\x01\x02\x0f\x01", b"\x99"],
    ids=["empty", "short-int", "no-length", "short-string", "no-count", "short-member", "unknown-tag"],
)
def test_elements_that_cannot_be_skipped_give_none(data):
    assert dlms._skip_element(data, 0) is None


# ------------------------------------ framing ---------------------------------


@pytest.mark.parametrize(
    "blob",
    [
        b"",
        b"\x00" + CLOCK_12[1:],
        b"\x7e\x00\x00\x00",
        b"\x7e\x00\xe6\xe7\x00\x10",
        b"\x7e\x00\xe6\xe7\x00\x0f\x00\x00\x00\x00",
        b"\x7e\x00\xe6\xe7\x00\x0f\x00\x00\x00\x00\x09",
        NO_CLOCK,
    ],
    ids=["empty", "no-flag", "no-llc", "not-notification", "no-time", "time-cut-off", "nothing-after-time"],
)
def test_frames_that_do_not_reach_a_payload_give_nothing(blob):
    assert dlms._dlms_app_start(blob) is None
    assert dlms.parse_dlms(blob) is None
    assert dlms.parse_dlms_cosem(blob) is None


@pytest.mark.parametrize(
    ("head", "container_at"),
    [(NO_CLOCK, len(NO_CLOCK)), (CLOCK_12, len(CLOCK_12)), (HEAD + b"\x09\x02ab", len(HEAD) + 4)],
    ids=["absent", "12-byte-clock", "octet-string-clock"],
)
def test_the_start_of_the_payload_is_found_after_each_kind_of_clock(head, container_at):
    assert dlms._dlms_app_start(head + b"\x01\x00") == container_at


def test_frames_are_found_inside_nested_protobuf_fields_once():
    frame = b"\x7e\xa0\x01\x7e"
    inner = b"\x0a" + bytes((len(frame),)) + frame
    outer = inner + inner
    assert list(dlms.iter_dlms_frames_in_blob(outer)) == [frame]


# ----------------------------- containers in parse_dlms -----------------------


def test_a_payload_that_is_neither_array_nor_structure_is_ignored():
    assert dlms.parse_dlms(CLOCK_12 + b"\x06\x00\x00\x00\x01") is None


def test_an_array_is_decoded_through_parse_dlms():
    frame = array_frame(structure(obis(), b"\x06\x00\x00\x00\x2a", scaler_unit(0, 27)))
    assert dlms.parse_dlms(frame)["1-0:1.7.0"] == 42.0


def test_a_flat_structure_with_a_value_that_follows_its_code_is_decoded():
    frame = CLOCK_12 + structure(obis(), b"\x06\x00\x00\x00\x2a")
    assert dlms.parse_dlms(frame) == {"1-0:1.7.0": 42.0, "_units": {"1-0:1.7.0": "W"}}


def test_a_flat_structure_inside_the_cosem_decoder_is_accepted():
    frame = CLOCK_12 + structure(obis(), b"\x06\x00\x00\x00\x2a")
    assert dlms.parse_dlms_cosem(frame)["1-0:1.7.0"] == 42.0


def test_a_flat_structure_without_values_is_not_guessed():
    assert dlms.parse_dlms(CLOCK_12 + structure(_octet(b"abc"), _octet(b"def"))) is None


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\x01\x01",
        b"\x02",
        b"\x02\x03" + obis(),
        b"\x02\x01\x99",
        structure(_octet(b"x") + b"\x06"),
        b"\x02\x03" + obis() + b"\x06\x00\x00\x00\x01",
    ],
    ids=["empty", "not-a-structure", "no-count", "members-missing", "unknown-member", "member-cut-off", "ends-early"],
)
def test_a_flat_structure_that_is_damaged_gives_nothing(data):
    assert dlms._parse_flat_structure(data, 0) is None


def test_an_unknown_obis_code_in_a_flat_structure_keeps_its_value_without_a_unit():
    result, units = dlms._parse_flat_structure(structure(obis(9, 2, 200, 7, 0), b"\x06\x00\x00\x00\x07"), 0)
    assert result == {"9-2:200.7.0": 7.0} and units == {}


# ------------------------------ arrays of structures --------------------------


def numeric_item(code: bytes = None, value: bytes = b"\x06\x00\x00\x00\x2a", scale=scaler_unit(0, 27)) -> bytes:
    return structure(code or obis(), value, scale)


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
@pytest.mark.parametrize("scaled", [True, False])
def test_a_value_that_is_not_a_finite_number_is_left_out(value, scaled):
    number = b"\x17" + struct.pack(">f", value)
    other = obis(1, 0, 2, 7, 0)
    bad = numeric_item(other, number) if scaled else structure(other, number)
    assert dlms.parse_dlms_cosem(array_frame(bad, numeric_item())) == {"1-0:1.7.0": 42.0, "_units": {"1-0:1.7.0": "W"}}


@pytest.mark.parametrize("item", [b"\x06\x00\x00\x00\x01", b"\x02\x01" + obis(), b"\x02\x02\x06\x00"])
def test_the_values_before_an_unexpected_item_are_kept(item):
    assert dlms.parse_dlms_cosem(array_frame(numeric_item(), item))["1-0:1.7.0"] == 42.0


def test_scaled_values_get_their_unit_and_scale():
    result = dlms.parse_dlms_cosem(array_frame(numeric_item(value=b"\x06\x00\x00\x03\xe8", scale=scaler_unit(-1, 35))))
    assert result == {"1-0:1.7.0": pytest.approx(100.0), "_units": {"1-0:1.7.0": "V"}}


def test_a_unit_code_that_is_not_known_gives_a_value_without_unit():
    assert dlms.parse_dlms_cosem(array_frame(numeric_item(scale=scaler_unit(0, 99)))) == {
        "1-0:1.7.0": 42.0,
        "_units": {},
    }


def test_two_member_items_carry_a_value_or_a_text():
    value_item = structure(obis(), b"\x06\x00\x00\x00\x05")
    text_item = structure(obis(0, 0, 1, 0, 0), b"\x09\x02ab")
    string_item = structure(obis(0, 0, 96, 1, 1), b"\x0a\x02cd")
    result = dlms.parse_dlms_cosem(array_frame(text_item, string_item, value_item))
    assert result == {"1-0:1.7.0": 5.0, "_units": {"1-0:1.7.0": "W"}}


@pytest.mark.parametrize(
    "items",
    [
        [b"\x01"],
        [b"\x02"],
        [b"\x02\x01"],
        [b"\x02\x02\x06"],
        [b"\x02\x02\x09"],
        [b"\x02\x02\x09\x05"],
        [b"\x02\x02\x09\x06\x01\x00"],
        [b"\x02\x02" + obis()],
        [b"\x02\x02" + obis() + b"\x09"],
        [b"\x02\x02" + obis() + b"\x09\x05"],
    ],
    ids=[
        "not-a-structure", "no-member-count", "one-member", "no-code-tag", "code-not-octet",
        "no-code-length", "code-cut-off", "no-value", "text-without-length", "text-cut-off",
    ],
)
def test_items_that_end_early_stop_the_array_without_values(items):
    assert dlms.parse_dlms_cosem(array_frame(*items)) is None


@pytest.mark.parametrize(
    "tail",
    [
        b"\x99",
        b"\x06\x00\x00\x00\x2a",
        b"\x06\x00\x00\x00\x2a\x01",
        b"\x06\x00\x00\x00\x2a\x02\x03",
        b"\x06\x00\x00\x00\x2a\x02\x02",
        b"\x06\x00\x00\x00\x2a\x02\x02\x0f",
        b"\x06\x00\x00\x00\x2a\x02\x02\x16\x00",
        b"\x06\x00\x00\x00\x2a\x02\x02\x0f\x00",
        b"\x06\x00\x00\x00\x2a\x02\x02\x0f\x00\x15",
        b"\x06\x00\x00\x00\x2a\x02\x02\x0f\x00\x16",
    ],
    ids=[
        "unknown-value", "no-scaler-unit", "scaler-unit-not-structure", "scaler-unit-wrong-size",
        "scaler-missing", "scaler-cut-off", "scaler-wrong-type", "unit-missing", "unit-wrong-type",
        "unit-cut-off",
    ],
)
def test_a_three_member_item_that_does_not_end_properly_is_not_trusted(tail):
    item = b"\x02\x03" + obis() + tail
    assert dlms.parse_dlms_cosem(array_frame(item)) is None


@pytest.mark.parametrize(
    "frame",
    [CLOCK_12 + b"\x01", CLOCK_12 + b"\x03\x00", CLOCK_12 + b"\x02"],
    ids=["array-without-count", "not-a-container", "structure-cut-off"],
)
def test_a_container_that_is_cut_off_gives_nothing(frame):
    assert dlms.parse_dlms_cosem(frame) is None


# ---------------------------- positional (list id) frames ---------------------


def kaifa_members(count: int = 9) -> list[bytes]:
    members = [_octet(b"KFM_001"), _octet(b"6970631401753985"), _octet(b"MA304H3E")]
    members += [_u32(1000 + index) for index in range(count - 3)]
    return members


def test_a_registered_list_is_decoded_with_its_scales():
    result = dlms.parse_dlms(_kaifa_frame(kaifa_members()))
    assert result["0-0:96.1.7"] == "MA304H3E" and result["1-0:1.7.0"] == 1000
    assert result["1-0:31.7.0"] == pytest.approx(1.004)
    assert result["_units"]["1-0:31.7.0"] == "A"


def test_text_where_a_number_is_expected_is_left_out():
    members = kaifa_members()
    members[3] = _octet(b"text")
    result = dlms.parse_dlms(_kaifa_frame(members))
    assert "1-0:1.7.0" not in result and "1-0:2.7.0" in result


def test_a_list_id_that_is_not_text_is_refused():
    members = kaifa_members()
    members[0] = _octet(b"\xff\xfe\xfd")
    assert dlms._parse_positional_dlms(_kaifa_frame(members)) is None


def test_a_list_with_fewer_members_than_announced_is_refused():
    frame = _kaifa_frame(kaifa_members())
    assert dlms._parse_positional_dlms(frame[:-12]) is None


def cut_list(members: list[bytes], tail: bytes) -> bytes:
    """A Kaifa frame that ends after ``members`` and ``tail``, with the full member count announced."""
    frame = _kaifa_frame(kaifa_members())
    prefix = frame[: frame.index(bytes((0x02, 9))) + 2]
    return prefix + b"".join(members) + tail


def test_a_list_that_ends_before_its_last_member_is_refused():
    assert dlms._parse_positional_dlms(cut_list(kaifa_members()[:-1], b"")) is None


def test_a_list_cut_off_inside_a_member_is_refused():
    assert dlms._parse_positional_dlms(cut_list(kaifa_members()[:-1], b"\x06\x00")) is None


def test_an_octet_string_that_runs_past_the_frame_is_refused():
    members = kaifa_members()
    members[1] = b"\x09\x7f" + b"x" * 4
    assert dlms._parse_positional_dlms(_kaifa_frame(members)) is None


def test_a_list_with_nothing_to_report_gives_nothing():
    members = [_octet(b"KFM_001"), _u32(1), _u32(2)] + [_octet(b"text")] * 6
    assert dlms._parse_positional_dlms(_kaifa_frame(members)) is None


def test_a_positional_decoder_refuses_a_frame_that_is_no_dlms_frame():
    assert dlms._parse_positional_dlms(b"not a frame") is None


def test_a_single_member_list_without_a_list_id_is_decoded():
    frame = HEAD + b"\x0c" + b"\x00" * 12 + b"\x02\x01\x06\x00\x00\x00\x07"
    assert dlms._parse_positional_dlms(frame) == {"1-0:1.7.0": 7.0, "_units": {"1-0:1.7.0": "W"}}


@pytest.mark.parametrize(
    "frame",
    [HEAD + b"\x0c" + b"\x00" * 12 + b"\x03", HEAD + b"\x0c" + b"\x00" * 12 + b"\x02"],
    ids=["not-a-structure", "no-member-count"],
)
def test_a_positional_frame_without_a_structure_is_refused(frame):
    assert dlms._parse_positional_dlms(frame) is None
