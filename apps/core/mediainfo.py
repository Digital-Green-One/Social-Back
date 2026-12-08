"""Read a video's length from its container header, in pure Python (no ffmpeg), so it works in the slim production image
and in tests. Only the few header boxes/elements that hold the duration are read, never the media data, so a 50 MB upload
costs a handful of small reads.

    MP4 / MOV : the `mvhd` box inside `moov` (timescale + duration). `moov` may be at the end of the file; boxes are skipped
                by their size, not scanned.
    WebM      : the `Duration` and `TimecodeScale` elements of the `Info` section of the Matroska/EBML `Segment`.

Returns seconds as a float, or None when the length cannot be read (damaged file, or a stream such as a browser recording
that was written without a duration). Callers decide what None means: a reel is refused, an ordinary post still goes through.
This reads what the file *says*; it is a length check for the product rule, not proof the video decodes. Transcoding and
thumbnails are the next step (see docs/adr/0012-reels.md)."""
import struct

MAX_BOXES = 2000        # a sane file has a handful of top-level boxes; never loop on a crafted one

# Matroska / WebM element ids
EBML_HEADER, SEGMENT, INFO, CLUSTER = 0x1A45DFA3, 0x18538067, 0x1549A966, 0x1F43B675
TIMECODE_SCALE, DURATION = 0x2AD7B1, 0x4489


def video_duration(f):
    """Seconds of video in the open file `f` (any seekable file object), or None. The position is restored to the start."""
    try:
        f.seek(0, 2)
        size = f.tell()
        f.seek(0)
        head = f.read(12)
        if head[4:8] == b'ftyp':
            return _mp4(f, size)
        if head[:4] == b'\x1a\x45\xdf\xa3':
            return _webm(f, size)
        return None
    except (struct.error, ValueError, OSError, OverflowError):
        return None
    finally:
        try:
            f.seek(0)
        except (ValueError, OSError):
            pass


# ---- MP4 / MOV ----------------------------------------------------------------------------------------------------
def _boxes(f, start, end):
    """Yield (type, body_start, box_end) for the boxes laid end to end in [start, end)."""
    pos, seen = start, 0
    while pos + 8 <= end and seen < MAX_BOXES:
        f.seek(pos)
        header = f.read(8)
        if len(header) < 8:
            return
        size, kind = struct.unpack('>I4s', header)
        body = pos + 8
        if size == 1:                                   # 64-bit size follows the type
            size = struct.unpack('>Q', f.read(8))[0]
            body = pos + 16
        elif size == 0:                                 # the box runs to the end of the file
            size = end - pos
        if size < body - pos:
            return
        yield kind, body, min(pos + size, end)
        pos += size
        seen += 1


def _mp4(f, size):
    for kind, body, end in _boxes(f, 0, size):
        if kind != b'moov':
            continue
        for sub, sub_body, _ in _boxes(f, body, end):
            if sub != b'mvhd':
                continue
            f.seek(sub_body)
            version = f.read(4)[0]                      # version byte + 3 flag bytes
            if version == 1:
                f.read(16)                              # created, modified (64-bit each)
                timescale, duration = struct.unpack('>IQ', f.read(12))
            else:
                f.read(8)                               # created, modified (32-bit each)
                timescale, duration = struct.unpack('>II', f.read(8))
            return duration / timescale if timescale else None
    return None


# ---- WebM / Matroska ----------------------------------------------------------------------------------------------
def _vint(f, keep_marker):
    """One EBML variable-length integer: (value, is_unknown_size). Ids keep their length marker bit, sizes drop it."""
    first = f.read(1)
    if not first:
        raise ValueError('end of file')
    first = first[0]
    length, mask = 1, 0x80
    while length <= 8 and not first & mask:
        mask >>= 1
        length += 1
    if length > 8:
        raise ValueError('bad EBML number')
    value = first if keep_marker else first & (mask - 1)
    rest = f.read(length - 1)
    if len(rest) != length - 1:
        raise ValueError('truncated')
    for byte in rest:
        value = (value << 8) | byte
    unknown = not keep_marker and value == (1 << (7 * length)) - 1
    return value, unknown


def _element(f):
    """Header of the next element: (id, data_size or None when unknown, data_start)."""
    eid, _ = _vint(f, True)
    size, unknown = _vint(f, False)
    return eid, (None if unknown else size), f.tell()


def _webm(f, size):
    pos, seen = 0, 0
    while pos < size and seen < MAX_BOXES:
        f.seek(pos)
        eid, length, start = _element(f)
        seen += 1
        if eid == SEGMENT:
            return _webm_segment(f, start, size if length is None else min(start + length, size))
        if length is None:
            return None
        pos = start + length
    return None


def _webm_segment(f, pos, end):
    seen = 0
    while pos < end and seen < MAX_BOXES:
        f.seek(pos)
        eid, length, start = _element(f)
        seen += 1
        if eid == INFO and length is not None:
            return _webm_info(f, start, min(start + length, end))
        if eid == CLUSTER or length is None:            # Info always comes before the first cluster
            return None
        pos = start + length
    return None


def _webm_info(f, pos, end):
    scale, duration = 1_000_000, None                   # TimecodeScale defaults to 1 ms (in nanoseconds)
    while pos < end:
        f.seek(pos)
        eid, length, start = _element(f)
        if length is None:
            return None
        if eid == TIMECODE_SCALE:
            scale = int.from_bytes(f.read(length), 'big')
        elif eid == DURATION and length in (4, 8):
            duration = struct.unpack('>f' if length == 4 else '>d', f.read(length))[0]
        pos = start + length
    if duration is None or duration != duration or duration < 0:      # missing, NaN or negative
        return None
    return duration * scale / 1e9
