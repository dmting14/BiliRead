from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import httpx

from dash_ranges import fragment_ranges
from media import download_dash, extract_frames, ffmpeg
from subtitles import ContentError


def index(version=0, sap=1 << 31, first_pts=0):
    size = 56 + version * 8
    head = struct.pack(">I4sIII", size, b"sidx", version << 24, 1, 1000)
    times = struct.pack(">QQ" if version else ">II", first_pts, 0)
    return head + times + struct.pack(">HH", 0, 2) + struct.pack(">III", 4, 5000, sap) * 2


class RangeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.target = Path(tmp.name) / "video.m4s"
        self.raw = b"init" + index() + b"aaaabbbb"
        self.calls = []
        self.stream = {"SegmentBase": {"Initialization": "0-3", "indexRange": "4-59"},
                       "mimeType": "video/mp4", "bandwidth": 500,
                       "baseUrl": "https://test.bilivideo.com/video"}

    async def fetch(self, handler, times):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with patch("media.api_data", return_value={"dash": {"video": [self.stream]}}):
                return await download_dash(client, "bv", SimpleNamespace(cid=1, duration_seconds=10),
                                           "video", self.target, timestamps=times)

    def test_index_bounds_and_versions(self):
        for version in [0, 1]:
            data = index(version)
            start = 4 + len(data)
            self.assertEqual(fragment_ranges(data, 4, [5]), {5: (start+4, start+7)})
            for bad in [data[:-1], data + b"x", b"", index(version, 0)]:
                self.assertIsNone(fragment_ranges(bad, 4, [5]))
            self.assertIsNone(fragment_ranges(data, 4, [10]))
            shifted = fragment_ranges(index(version, first_pts=40), 4, [0, 4.999, 5])
            self.assertEqual(shifted.origin, 0.04)
            self.assertEqual(shifted[0], shifted[4.999])
            self.assertEqual(shifted[5], (start+4, start+7))

    async def test_uniform_reuses_fragments_and_keeps_relative_labels(self):
        self.raw = b"init" + index(first_pts=40) + b"aaaabbbb"
        filters = []

        def serve(req):
            span = req.headers["range"].split("=")[1]
            self.calls.append(span)
            a, b = map(int, span.split("-"))
            return httpx.Response(206, headers={"Content-Range": f"bytes {span}/68"},
                                  content=self.raw[a:b+1])

        async def decode(args, *_):
            filters.append(args[args.index("-vf")+1])
            Path(args[-1]).write_bytes(Path(args[args.index("-i")+1]).read_bytes())

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            with (patch("media.api_data", return_value={"dash": {"video": [self.stream]}}),
                  patch("media.ffmpeg", return_value="ffmpeg"), patch("media.process", decode)):
                page = SimpleNamespace(cid=1, duration_seconds=10)
                shots = await extract_frames(client, "bv", page, 4, mode="uniform")
                self.assertEqual(self.calls, ["0-59", "60-63", "64-67"])
                self.assertEqual(shots, [(0, b"initaaaa"), (2, b"initaaaa"),
                                         (5, b"initbbbb"), (7, b"initbbbb")])
                for (t, _), expression in zip(shots, filters):
                    self.assertIn(f"{t+0.04:.9f})", expression)

    async def test_uniform_falls_back_once_without_range_support(self):
        def serve(req):
            self.calls.append(req.headers.get("range"))
            return httpx.Response(200, content=self.raw)

        async def decode(args, *_):
            self.assertIn("-ss", args)
            Path(args[-1]).write_bytes(b"frame")

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            with (patch("media.api_data", return_value={"dash": {"video": [self.stream]}}),
                  patch("media.ffmpeg", return_value="ffmpeg"), patch("media.process", decode)):
                page = SimpleNamespace(cid=1, duration_seconds=10)
                shots = await extract_frames(client, "bv", page, 3)
                self.assertEqual([t for t, img in shots], [0, 3, 6])
                self.assertEqual(self.calls, ["bytes=0-59", None])

    async def test_only_requested_fragment_even_for_large_stream(self):
        self.stream["bandwidth"] = 100_000_000

        def serve(req):
            span = req.headers["range"].split("=")[1]
            self.calls.append(span)
            a, b = map(int, span.split("-"))
            return httpx.Response(206, headers={"Content-Range": f"bytes {span}/68"},
                                  content=self.raw[a:b+1])

        paths = await self.fetch(serve, [9.75, 5])
        self.assertEqual(self.calls, ["0-59", "64-67"])
        self.assertEqual(paths[5], paths[9.75])
        self.assertEqual(paths[5].read_bytes(), b"initbbbb")
        self.assertFalse(self.target.exists())

    async def test_range_not_supported(self):
        def serve(req):
            self.calls.append(req.headers.get("range"))
            return httpx.Response(200, content=self.raw)

        self.assertIsNone(await self.fetch(serve, [2]))
        self.assertEqual(self.calls, ["bytes=0-59", None])
        self.assertEqual(self.target.read_bytes(), self.raw)

    async def test_fragment_end_with_real_decoder(self):
        try:
            decoder = ffmpeg()
        except ContentError:
            self.skipTest("Optional FFmpeg absent")
        # At 29.97 fps the second fragment ends at 10.010, last PTS 9.97663.
        # Alternate brightness so the adjacent frames are distinguishable.
        raw = b"".join(bytes([40 + 100*(i % 2)]) * (48*28) for i in range(330))
        subprocess.run([decoder, "-v", "error", "-f", "rawvideo", "-pix_fmt", "gray",
                        "-s", "48x28", "-r", "30000/1001", "-i", "pipe:0", "-c:v", "mpeg4",
                        "-g", "150", "-sc_threshold", "1000000000", "-bf", "0", "-movflags",
                        "+frag_keyframe+empty_moov+default_base_moof+global_sidx", "-f", "mp4", str(self.target)],
                       input=raw, check=True, timeout=15)
        body = bytearray(self.target.read_bytes())
        start = body.index(b"sidx") - 4
        end = start + struct.unpack_from(">I", body, start)[0]
        self.stream["SegmentBase"] = {"Initialization": f"0-{start-1}", "indexRange": f"{start}-{end-1}"}
        page = SimpleNamespace(cid=1, duration_seconds=12)

        def serve(req):
            span = req.headers["range"].split("=")[1]  # no unbounded GET
            self.calls.append(span)
            a, b = map(int, span.split("-"))
            return httpx.Response(206, headers={"Content-Range": f"bytes {span}/{len(body)}"},
                                  content=bytes(body[a:b+1]))

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            with patch("media.api_data", return_value={"dash": {"video": [self.stream]}}) as api:
                times = [10, 9.96, 9.94]
                shots = await extract_frames(client, "bv", page, 3, timestamps=times)
                api.assert_awaited_once()
                bounds = fragment_ranges(body[start:end], start, times)[10]
                self.assertEqual(self.calls, [f"0-{end-1}", f"{bounds[0]}-{bounds[1]}"])
                self.assertEqual([t for t, _ in shots], times)
                self.assertEqual(shots[0][1], shots[1][1])
                self.assertNotEqual(shots[1][1], shots[2][1])

                # Extend the second sidx entry without adding frames. The last
                # PTS is 9.97663, so the tolerance falls between these two times.
                scale = struct.unpack_from(">I", body, start+16)[0]
                duration_offset = end - 24 + 4
                ticks = struct.unpack_from(">I", body, duration_offset)[0]
                struct.pack_into(">I", body, duration_offset, ticks + scale)
                close = await extract_frames(client, "bv", page, 1, timestamps=[10.226])
                self.assertEqual(close[0][1], shots[0][1])
                self.calls.clear()
                with self.assertRaises(ContentError) as failure:
                    await extract_frames(client, "bv", page, 1, timestamps=[10.227])
                self.assertEqual(failure.exception.kind, "frame_failed")
                self.assertEqual(len(self.calls), 2)

    async def test_never_retry_restrictions_or_wrong_range(self):
        for status, span, kind in [(403, "", "http_forbidden"), (206, "bytes 1-60/68", "invalid_range"),
                                   (206, "bytes 0-59/68", "invalid_range")]:
            def serve(req):
                self.calls.append(req)
                return httpx.Response(status, headers={"Content-Range": span}, content=b"x")
            self.calls.clear()
            with self.assertRaises(ContentError) as exc:
                await self.fetch(serve, [1])
            self.assertEqual(exc.exception.kind, kind)
            self.assertEqual(len(self.calls), 1)
