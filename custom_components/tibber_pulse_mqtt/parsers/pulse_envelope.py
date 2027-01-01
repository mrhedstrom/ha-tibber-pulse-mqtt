from __future__ import annotations
from typing import Optional, Iterable, Tuple
import zlib
import logging

_LOGGER = logging.getLogger(__name__)

# -------------------------
# Protobuf wire helpers
# -------------------------

def _read_varint(buf: bytes, i: int, n: int):
    shift = 0
    result = 0
    while i < n:
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if (b & 0x80) == 0:
            return result, i
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")
    raise ValueError("unexpected EOF in varint")

_MAX_FIELD_NUMBER = 2**29 - 1  # largest field number protobuf accepts


def extract_envelope_blob(payload: bytes) -> Optional[bytes]:
    """Return the blob (field 2) of a Pulse message envelope, or None.

    The envelope has the fields ``a`` (1), ``blob`` (2), ``b`` (3) and ``meta`` (5), see
    protobuf/pulse.proto. Only the blob is used. Like a protobuf parser this reads every
    field, takes the last value if the blob occurs more than once and gives None for data
    that is not a well-formed message, so text and DLMS frames are not mistaken for one.
    The obsolete group wire types are not supported and also give None.
    """
    blob: Optional[bytes] = None
    i, n = 0, len(payload)
    try:
        while i < n:
            key, i = _read_varint(payload, i, n)
            wire_type, number = key & 0x7, key >> 3
            if number == 0 or number > _MAX_FIELD_NUMBER:
                return None
            if wire_type == 0:
                _, i = _read_varint(payload, i, n)
            elif wire_type == 1:
                i += 8
            elif wire_type == 2:
                length, i = _read_varint(payload, i, n)
                end = i + length
                if end > n:
                    return None
                if number == 2:
                    blob = payload[i:end]
                i = end
            elif wire_type == 5:
                i += 4
            else:
                return None
            if i > n:
                return None
    except ValueError:
        return None
    return blob


def iter_len_delimited(buf: bytes, depth: int = 0, max_depth: int = 8) -> Iterable[Tuple[int, int, int, bytes]]:
    """
    Yield (depth, start, length, field_bytes) for all length-delimited (wire_type=2) fields,
    recursively up to max_depth. We recurse even if inner blobs are not protobuf – we’re hunting for deflate streams.
    """
    i, n = 0, len(buf)
    while i < n:
        try:
            key, i = _read_varint(buf, i, n)
        except Exception:
            break
        wt = key & 0x7
        if wt == 0:  # varint
            try:
                _, i = _read_varint(buf, i, n)
            except Exception:
                break
        elif wt == 1:  # 64-bit
            i += 8
            if i > n:
                break
        elif wt == 2:  # length-delimited
            try:
                length, i2 = _read_varint(buf, i, n)
            except Exception:
                break
            start = i2
            end = start + length
            if end > n:
                break
            field_bytes = buf[start:end]
            i = end
            yield (depth, start, length, field_bytes)
            if depth < max_depth and length >= 2:
                yield from iter_len_delimited(field_bytes, depth + 1, max_depth)
        elif wt == 5:  # 32-bit
            i += 4
            if i > n:
                break
        else:
            break

# -------------------------
# Decompress helpers
# -------------------------

# Try multiple wbits (auto zlib/gzip, zlib, raw-deflate, gzip)
_WBITS_TRY = (47, 15, -15, 31)

# Allow large text batches but never inflate an arbitrary MQTT payload without a limit.
MAX_INFLATED_BYTES = 256 * 1024


def inflate_bounded(stream, data: bytes, buffered: int = 0) -> bytes:
    remaining = MAX_INFLATED_BYTES - buffered
    out = stream.decompress(data, remaining + 1)
    if len(out) > remaining:
        raise ValueError("Pulse decompression limit exceeded")
    return out


def _try_decompress_once(blob: bytes):
    """Try to decompress blob from offset 0 with several wbits."""
    for w in _WBITS_TRY:
        try:
            stream = zlib.decompressobj(w)
            out = inflate_bounded(stream, blob)
            if stream.eof:
                return (0, w, out)
        except (ValueError, zlib.error):
            continue
    return None

def _scan_offsets_and_decompress(buf: bytes, max_offset: int = 512):
    """
    Slide through offsets 0..max_offset (clamped to len-8) and try several wbits.
    Return first hit: (offset, wbits, out) or None.
    """
    n = len(buf)
    if n < 16:
        return None
    scan_upto = min(max_offset, max(0, n - 8))
    for off in range(0, scan_upto + 1):
        if hit := _try_decompress_once(buf[off:]):
            return off, hit[1], hit[2]
    return None

def pick_best_candidate_from_blob(blob: bytes) -> bytes | None:
    # Prefer the first candidate that decompresses at offset 0..64; else return the largest candidate (excluding 'P1').
    best = None
    best_len = -1
    for depth, start, length, cand in iter_len_delimited(blob, 0, 6):
        if length == 2 and cand == b"P1":
            continue
        if length > best_len:
            best = cand; best_len = length
        # quick probe
        r0 = _try_decompress_once(cand)
        if r0 is not None:
            return cand
        r = _scan_offsets_and_decompress(cand, max_offset=64)
        if r is not None:
            return cand
    return best

# -------------------------
# Multi-chunk stream decoder
# -------------------------

def _read_varint_simple(buf: bytes, pos: int):
    """Simple varint reader for the multi-chunk decoder."""
    return _read_varint(buf, pos, len(buf))

def _read_field_simple(buf: bytes, pos: int):
    """Read one protobuf field. Returns (field_number, wire_type, value, new_pos) or None."""
    if pos >= len(buf):
        return None
    try:
        tag, pos = _read_varint_simple(buf, pos)
    except ValueError:
        return None
    wt, fn = tag & 7, tag >> 3
    try:
        if wt == 0:
            v, pos = _read_varint_simple(buf, pos)
            return fn, wt, v, pos
        elif wt == 1:
            return fn, wt, buf[pos:pos + 8], pos + 8
        elif wt == 2:
            length, pos = _read_varint_simple(buf, pos)
            return fn, wt, buf[pos:pos + length], pos + length
        elif wt == 5:
            return fn, wt, buf[pos:pos + 4], pos + 4
    except Exception:
        return None
    return None


def decode_multi_chunk_stream(payload: bytes) -> Optional[bytes]:
    """
    Decode a batched Tibber Pulse P1 MQTT payload.
    The chunks hold either the pieces of one Zlib stream or, when compression is turned
    off in the Pulse, one plain-text telegram each.
    Return text telegrams or a binary HDLC frame, even when labelled P1.
    """
    # Step 1: Collect all outer Field-2 chunks (the repeated blobs)
    outer_chunks = []
    pos = 0
    while pos < len(payload):
        field = _read_field_simple(payload, pos)
        if field is None:
            break
        fn, wt, val, pos = field
        if fn == 2 and wt == 2:
            outer_chunks.append(val)

    if not outer_chunks:
        return None

    # Step 2: From each chunk extract the data fragment (Field 3, not "P1")
    fragments = []
    for chunk in outer_chunks:
        marker = None
        parts = []
        cpos = 0
        while cpos < len(chunk):
            field = _read_field_simple(chunk, cpos)
            if field is None:
                return None
            fn, wt, val, cpos = field
            if cpos > len(chunk) or not 0 < fn <= _MAX_FIELD_NUMBER:
                return None
            if fn == 2 and wt == 2:
                marker = val
            if fn == 3 and wt == 2:
                parts.append(val)
        if marker == b"P1":
            fragments.extend(parts)

    if not fragments:
        return None

    combined = b"".join(fragments)

    # Not compressed: a telegram starts with "/", which no Zlib stream does. Unlike a
    # compressed batch, a single telegram is enough.
    if combined.startswith(b"/") and b"!" in combined:
        return combined

    # A P1-labelled chunk can contain binary DLMS. A sync flush emits all
    # bytes but leaves the zlib stream open, so HDLC must verify integrity.
    try:
        stream = zlib.decompressobj()
        out = inflate_bounded(stream, combined)
    except zlib.error as exc:
        _LOGGER.debug("decode_multi_chunk_stream: zlib failed: %s", exc)
        return None

    if out.startswith(b"\x7e"):
        if stream.unused_data or not (stream.eof or combined.endswith(b"\x00\x00\xff\xff")):
            raise ValueError("Incomplete or trailing compressed HDLC data")
        return out
    if len(fragments) >= 2 and out:
        return out
    return None


def split_obis_frames(buf: bytes) -> list[bytes]:
    """
    Split a decompressed byte buffer into individual OBIS telegrams.
    """
    frames: list[bytes] = []
    b = bytearray(buf)
    while True:
        start = b.find(b"/")
        if start < 0:
            break
        end = b.find(b"!", start + 1)
        if end < 0:
            break
        frames.append(bytes(b[start:end + 1]))
        del b[:end + 1]
    return frames
