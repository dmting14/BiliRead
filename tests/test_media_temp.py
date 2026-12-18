import asyncio
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from media_temp import cleanup_media, media_workspace


class MediaTempTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "biliread-media-v1"
        temp = patch("media_temp.tempfile.gettempdir", return_value=tmp.name)
        temp.start()
        self.addCleanup(temp.stop)
        self.env = dict(os.environ, TEMP=tmp.name, TMP=tmp.name, TMPDIR=tmp.name)
        self.project = Path(__file__).resolve().parents[1]

    def test_success_error_and_cancellation(self):
        with media_workspace() as job:
            for name in ("audio.m4s", "audio.wav", "video.m4s", "fragment-3.m4s", "3.jpg"):
                (job / name).touch()
        self.assertFalse(job.exists())
        for error in (ValueError, asyncio.CancelledError):
            with self.assertRaises(error):
                with media_workspace() as job:
                    (job / "audio.wav").touch()
                    raise error()
            self.assertFalse(job.exists())

    def test_separate_process_skips_live_jobs(self):
        with media_workspace() as job:
            sample = job / "video.m4s"
            sample.write_bytes(b"in-use")
            subprocess.run([sys.executable, "-c", "from media_temp import cleanup_media; cleanup_media()"],
                           env=self.env, cwd=self.project, check=True, timeout=15)
            self.assertEqual(sample.read_bytes(), b"in-use")
        self.assertFalse(job.exists())

    def crash(self):
        script = """
import os
from media_temp import media_workspace
with media_workspace() as job:
    (job / "fragment-0.m4s").write_bytes(b"video")
    (job / "0.jpg").write_bytes(b"picture")
    os._exit(23)
"""
        result = subprocess.run([sys.executable, "-c", script], env=self.env, cwd=self.project, timeout=15)
        self.assertEqual(result.returncode, 23)
        job, = self.root.iterdir()
        self.assertTrue((job / "0.jpg").is_file())
        return job

    def test_restart_after_crash(self):
        job = self.crash()
        subprocess.run([sys.executable, "server.py"], cwd=self.project, input=b"",
                       env=self.env, timeout=30, check=True)
        self.assertFalse(job.exists())

    def test_next_job_retries_busy_files(self):
        with patch.object(Path, "unlink", side_effect=PermissionError):
            with media_workspace() as job:
                (job / "1.jpg").touch()
        self.assertTrue((job / "1.jpg").is_file())
        with media_workspace():
            self.assertFalse(job.exists())

    def test_no_guessing_from_temp_names_or_unknown_contents(self):
        job = self.crash()
        (job / "keep.txt").touch()
        legacy = self.base / "biliread-ab12cd34"
        legacy.mkdir()
        other = self.root / ("job-" + "0"*32)
        other.mkdir()
        for path in (legacy, other):
            (path / "audio.wav").touch()
        cleanup_media()
        (other / ".owner").write_bytes(b"unrelated")
        cleanup_media()
        for path in (legacy, other):
            self.assertTrue((path / "audio.wav").exists())
        self.assertTrue((job / "keep.txt").exists())
        self.assertTrue((job / "0.jpg").exists())

    def test_reparse_point_is_not_followed(self):
        from media_temp import _plain
        info = unittest.mock.Mock(st_mode=0o40700, st_file_attributes=0x400)
        with patch.object(Path, "lstat", return_value=info):
            self.assertFalse(_plain(self.root, lambda mode: True))
