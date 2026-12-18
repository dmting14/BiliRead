"""Read only the requested, independently decodable fragments of indexed DASH video."""
import re
import struct

from subtitles import ContentError, receive


class FragmentMap(dict):
    """Map part-relative seconds to byte ranges or files, retaining the track's PTS origin."""

    def __init__(self, origin, *args):
        super().__init__(*args)
        self.origin = origin


def fragment_ranges(index, offset, times):
    """Parse a single flat MP4 sidx. Return None for unsupported layouts."""
    if len(index) < 32 or index[4:8] != b"sidx" or index[8] not in (0, 1):
        return None
    size, _, scale = struct.unpack_from(">I8xII", index)
    cursor = 40 if index[8] else 32
    if size != len(index) or size < cursor or not scale:
        return None
    first_pts, gap = struct.unpack_from(">QQ" if index[8] else ">II", index, 20)
    count, = struct.unpack_from(">H", index, cursor-2)
    if cursor + 12 * count != size:
        return None
    start = offset + size + gap
    # Match the full-track -ss seek, which counts from the beginning of the track.
    found = FragmentMap(first_pts / scale)
    pts = 0
    for length, ticks, sap in struct.iter_unpack(">III", index[cursor:]):
        if not ticks or not 0 < length < 2**31 or start + length >= 2**63:
            return None
        for t in times:
            if pts / scale <= t < (pts + ticks) / scale:
                if not sap >> 31:
                    return None
                found[t] = (start, start + length - 1)
        pts += ticks
        start += length
    return found if len(found) == len(times) else None


async def download_fragments(client, url, stream, times, target, limit):
    """Return (paths or None, bytes used). Share one file for times in the same fragment."""
    base = stream.get("SegmentBase") or stream.get("segment_base")
    if not isinstance(base, dict):
        return None, 0
    span = base.get("indexRange") or base.get("index_range")
    init = base.get("Initialization") or base.get("initialization")
    if not isinstance(span, str) or not re.fullmatch(r"[0-9]{1,6}-[0-9]{1,6}", span):
        return None, 0
    first, last = map(int, span.split("-"))
    if not 0 < first < last < min(limit, 256 * 1024) or init != f"0-{first-1}":
        return None, 0
    header = await receive(client, url, limit, byte_range=(0, last))
    if header is None:
        return None, 0
    ranges = fragment_ranges(header[first:], first, times)
    if not ranges:
        return None, len(header)
    unique = list(dict.fromkeys(ranges.values()))
    used = len(header) + sum(b-a+1 for a, b in unique)
    if used > limit:
        raise ContentError("size_limit", "请求的媒体片段超出 64 MiB")
    files = {}
    for i, bounds in enumerate(unique):
        path = target.with_name(f"fragment-{i}.m4s")
        with path.open("wb") as out:
            out.write(header[:first])
            if await receive(client, url, limit, file=out, byte_range=bounds) is None:
                raise ContentError("invalid_range", "媒体服务器未按请求返回片段")
        files[bounds] = path
    return FragmentMap(ranges.origin, {t: files[ranges[t]] for t in times}), used
