import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from content import get_video_frames
from media import (PREVIEW_BYTES, SCAN_LIMIT, extract_frames, ffmpeg, frame_mode,
                   scan_scenes, scene_times)
from subtitles import ContentError


def slide(level):
    return bytes([level, 240]) * (PREVIEW_BYTES // 2)


class FrameTests(unittest.IsolatedAsyncioTestCase):
    def test_modes(self):
        self.assertEqual(frame_mode(None, 3, None), "uniform")
        self.assertEqual(frame_mode(None, 3, [11.999, 0], 12), "timestamp")
        self.assertEqual(frame_mode("timestamp", 1, [0, 1, 3, 4]), "timestamp")
        with self.assertRaises(ContentError):
            frame_mode(None, 3, [12], 12)

    async def test_rejects_before_network(self):
        options = [{"mode": "scene", "timestamps": [1]}, {"mode": "timestamp"},
                   {"mode": "bad"}, {"count": 5}, {"count": 0}]
        options.extend({"timestamps": x} for x in
                       ([], [True], [0, 0.0], [-1], [0.1234], [3600], [1, 2, 3, 4, 5],
                        [float("inf")], [float("nan")], ["1"]))
        with patch("content.read_video") as read:
            for args in options:
                with self.subTest(args=args):
                    result = await get_video_frames("BV1234567890", **args)
                    self.assertEqual(json.loads(result[0].text)["error"]["kind"], "invalid_options")
            read.assert_not_called()

    def test_scene_coverage_flash_and_repeat(self):
        a, b, c, d = map(slide, (10, 100, 50, 170))
        raw = a*20 + bytes(PREVIEW_BYTES) + a*23 + b*6 + c*56 + d*14
        self.assertEqual(scene_times(raw, 0.5, 4), [11, 23.5, 39, 56.5])
        self.assertEqual(len(scene_times(a*6+b*6+a*6, 0.5, 4)), 2)
        self.assertEqual(len(scene_times(raw, 0.5, 2)), 2)

    def test_no_changes_and_bad_scan(self):
        self.assertEqual(scene_times(slide(40)*20, 0.5, 4), [5])
        self.assertEqual(scene_times(bytes(PREVIEW_BYTES), 0.5, 4), [0])
        with self.assertRaises(ContentError):
            scene_times(b"bad", 1, 3)

    async def test_scan_budget(self):
        with patch("media.process", return_value=slide(40)*SCAN_LIMIT) as proc:
            times = await scan_scenes("ffmpeg", "sample.mp4", 3600, 4)
            command, timeout, _ = proc.await_args.args
            self.assertIn("nokey", command)
            self.assertEqual(command[command.index("-frames:v")+1], str(SCAN_LIMIT))
            self.assertLessEqual(timeout, 15)
            self.assertEqual(times, [1800])

    async def test_duration_before_download(self):
        with patch("media.download_dash") as download:
            with self.assertRaises(ContentError):
                await extract_frames(None, "", SimpleNamespace(duration_seconds=4), 3, timestamps=[4])
            download.assert_not_called()

    async def test_uniform_plans_ranges_before_downloading(self):
        for duration, count, expected in [(109, 4, [0, 27, 54, 81]), (260, 3, [0, 86, 173]),
                                          (2, 4, [0, 1]), (1, 4, [0]), (3600, 1, [0])]:
            with (self.subTest(duration=duration, count=count),
                  patch("media.ffmpeg", return_value="ffmpeg"),
                  patch("media.download_dash", side_effect=ContentError("stop", "planned")) as download):
                with self.assertRaises(ContentError):
                    await extract_frames(None, "", SimpleNamespace(duration_seconds=duration), count)
                download.assert_awaited_once()
                self.assertEqual(download.await_args.kwargs["timestamps"], expected)

    async def test_ffmpeg_end_to_end(self):
        try:
            decoder = ffmpeg()
        except ContentError:
            self.skipTest("Optional FFmpeg absent")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"fixture.mp4"
            data = slide(10)*44 + slide(100)*6 + slide(50)*56 + slide(170)*14
            subprocess.run([decoder, "-v", "error", "-f", "rawvideo", "-pix_fmt", "gray",
                            "-s", "48x27", "-r", "2", "-i", "pipe:0", "-vf", "scale=192:108",
                            "-c:v", "mpeg4", "-q:v", "2", str(path)], input=data, check=True)

            async def local(client, bv, page, kind, dest, **kwargs):
                dest.write_bytes(path.read_bytes())

            args = (None, "", SimpleNamespace(duration_seconds=60), 4)
            with patch("media.download_dash", side_effect=local) as download:
                shots = await extract_frames(*args, mode="scene")
                self.assertIsNone(download.await_args.kwargs["timestamps"])
                self.assertEqual([t for t, _ in shots], [11, 23.5, 39, 56.5])
                with patch("media.scan_scenes") as scan:
                    even = await extract_frames(*args)
                    self.assertEqual([t for t, _ in even], [0, 15, 30, 45])
                    exact = await extract_frames(*args, timestamps=[39, 23.5])
                    self.assertEqual(exact, [shots[2], shots[1]])
                    scan.assert_not_called()
                self.assertEqual(download.await_count, 3)
                self.assertEqual(len({jpg for _, jpg in shots}), 4)
                for _, jpg in shots:
                    self.assertTrue(jpg.startswith(b"\xff\xd8") and jpg.endswith(b"\xff\xd9"))
