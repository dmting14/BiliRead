from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

import httpx

from dash_ranges import fragment_ranges
from media import download_dash
from subtitles import ContentError


def index(version=0, sap=1 << 31):
    size = 56 + version * 8
    head = struct.pack(">I4sIII", size, b"sidx", version << 24, 1, 1000)
    times = struct.pack(">QQ" if version else ">II", 0, 0)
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
