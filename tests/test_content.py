import asyncio
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

import httpx

import cache_store
from content import ASRProgress, get_transcript_segment, get_video_content, get_video_frames, page_number
from media import download_dash, process
from subtitles import ContentError, asset_url, classify, receive, segments_from
from test_video_info import BV, fixture
from video_info import Page


def track(flag, lang):
    return {"ai_type": flag, "lan": lang, "subtitle_url": "//subtitle.bilibili.com/" + lang}


class ContentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = root.name
        env = patch.dict(os.environ, {"BILIREAD_CACHE": self.root, "BILIREAD_ASR": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.tracks = []
        self.locked = False
        self.status = 200
        self.code = 0
        self.calls = []
        self.body = [{"from": 1.1, "to": 2.5, "content": "测试"},
                     {"from": 5.0, "to": 7.0, "content": "第二段"}]
        self.timeout = False
        self.Client = httpx.AsyncClient

    def handler(self, req):
        self.calls.append(req)
        if req.url.path.endswith("web-interface/view"):
            return httpx.Response(200, json=fixture())
        if req.url.path.endswith("player/v2"):
            if self.timeout:
                raise httpx.ReadTimeout("secret")
            return httpx.Response(self.status, json={"code": self.code, "data": {
                "cid": int(req.url.params["cid"]), "need_login_subtitle": self.locked,
                "subtitle": {"subtitles": self.tracks}}})
        return httpx.Response(200, json={"body": self.body})

    async def read(self, **kwargs):
        def client(**kwargs):
            return self.Client(transport=httpx.MockTransport(self.handler))
        with patch("content.httpx.AsyncClient", side_effect=client):
            return await get_video_content(BV, **kwargs)

    async def test_choose_human_then_ai_without_asr(self):
        self.tracks = [track(1, "ai-zh"), track(0, "zh-CN")]
        with patch("content.run_asr", new_callable=AsyncMock) as asr:
            human = await self.read(part=2, limit=1)
            self.assertTrue(human["ok"])
            self.assertEqual((human["content_source"], human["cid"], human["next_offset"]),
                             ("human_subtitle", 102, 1))
            self.assertEqual(human["segments"][0]["start"], 1.1)
            ai = await self.read(prefer="ai")
            self.assertEqual(ai["content_source"], "bilibili_ai")
            asr.assert_not_awaited()

    async def test_only_ai_and_pagination_cache(self):
        self.tracks = [track(1, "ai-zh")]
        await self.read(limit=1)
        result = await self.read(offset=1, limit=1)
        self.assertTrue(result["cached"])
        self.assertEqual(result["segments"][0]["text"], "第二段")
        self.assertIsNone(result["next_offset"])
        self.assertEqual(sum(r.url.path.endswith("player/v2") for r in self.calls), 1)

    async def test_missing_track_falls_back_and_caches(self):
        payload = {"content_source": "local_asr", "language": "zh", "segments": segments_from(self.body)}
        with patch("content.run_asr", new_callable=AsyncMock, return_value=payload) as asr:
            for _ in range(2):
                result = await self.read()
                self.assertTrue(result["ok"])
                self.assertEqual(result["subtitle_diagnostic"]["kind"], "no_visible_tracks")
            asr.assert_awaited_once()

    async def test_empty_ai_body_reports_fallback_reason(self):
        self.tracks = [track(1, "ai-zh")]
        self.body = []
        with patch.dict(os.environ, {"BILIREAD_ASR": "0"}):
            self.assertEqual((await self.read())["error"]["kind"], "empty_subtitle")

    async def test_restrictions_never_launch_media(self):
        with patch("content.run_asr", new_callable=AsyncMock) as asr:
            for self.status, self.code, self.locked, kind in [
                (403, 0, False, "http_forbidden"), (412, 0, False, "http_precondition"),
                (200, -352, False, "risk_control"), (200, -101, False, "login_required")]:
                result = await self.read()
                self.assertEqual(result["error"]["kind"], kind)
            self.timeout = True
            self.assertEqual((await self.read())["error"]["kind"], "timeout")
            asr.assert_not_awaited()

    async def test_subtitle_login_flag_allows_only_public_audio_attempt(self):
        self.locked = True
        with patch("content.run_asr", side_effect=ContentError("media_unavailable", "音频无法访问")) as asr:
            result = await self.read()
            asr.assert_awaited_once()
            self.assertEqual(result["subtitle_diagnostic"]["kind"], "subtitle_login_required")
            self.assertEqual(result["error"]["kind"], "media_unavailable")

    async def test_light_install_ignores_model_from_other_environment(self):
        marker = Path(self.root) / "am" / "final.mdl"
        marker.parent.mkdir()
        marker.touch()
        with patch.dict(os.environ, {"BILIREAD_MODEL": self.root, "BILIREAD_ASR": "",
                                     "BILIREAD_ASR_PYTHON": ""}), \
                patch("content.importlib.util.find_spec", return_value=None), \
                patch("content.run_asr") as asr:
            result = await self.read()
            self.assertEqual(result["asr"], "disabled")
            self.assertEqual(result["error"]["kind"], "no_visible_tracks")
            asr.assert_not_called()

    async def test_missing_model_before_download(self):
        with patch.dict(os.environ, {"BILIREAD_MODEL": self.root}):
            self.assertEqual((await self.read())["error"]["kind"], "model_missing")
            self.assertFalse(any("playurl" in r.url.path for r in self.calls))

    async def test_pending_job_and_offline_page(self):
        proceed = asyncio.Event()
        ready = asyncio.Event()

        async def slow_asr(client, bv, page, progress):
            progress.enter("transcribing", 900)
            progress.audio(160000, 640000)
            ready.set()
            await proceed.wait()
            return {"content_source": "local_asr", "language": "zh", "segments": segments_from(self.body)}
        with patch("content.run_asr", side_effect=slow_asr) as worker, patch("content.WAIT_SECONDS", 0):
            first = await self.read(offset=1, limit=1)
            self.assertEqual(first["status"], "processing")
            self.assertEqual(first["next_tool"], "get_transcript_segment")
            self.assertEqual(first["next_args"], dict(handle=first["handle"], offset=1, limit=1, wait_seconds=20))
            await asyncio.wait_for(ready.wait(), 2)
            count = len(self.calls)
            pending = await get_transcript_segment(first["handle"])
            self.assertEqual(pending["status"], "processing")
            self.assertEqual(pending["stage"], "transcribing")
            self.assertEqual(pending["audio_percent"], 25)
            self.assertEqual(pending["audio_processed_seconds"], 10)
            self.assertEqual(pending["stage_timeout_seconds"], 900)
            self.assertNotIn("error", pending)
            cancelled = asyncio.create_task(get_transcript_segment(**first["next_args"]))
            await asyncio.sleep(0)
            cancelled.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await cancelled
            second = asyncio.create_task(get_transcript_segment(**first["next_args"]))
            await asyncio.sleep(0)
            self.assertFalse(second.done())
            proceed.set()
            second = await asyncio.wait_for(second, 2)
            self.assertEqual(second["segments"][0]["text"], "第二段")
            self.assertIn("elapsed_seconds", second)
            worker.assert_awaited_once()
            self.assertEqual(len(self.calls), count)

    async def test_long_poll_timeout_and_final_error(self):
        proceed = asyncio.Event()

        async def stalled(client, bv, page, progress):
            progress.enter("downloading", 120)
            progress.downloaded(65536)
            await proceed.wait()
            raise ContentError("download_timeout", "媒体下载超过 120 秒")

        with patch("content.run_asr", side_effect=stalled), patch("content.WAIT_SECONDS", 0):
            first = await self.read()
            pending = await get_transcript_segment(first["handle"], wait_seconds=1)
            self.assertEqual(pending["downloaded_bytes"], 65536)
            self.assertGreaterEqual(pending["elapsed_seconds"], 0)
            self.assertNotIn("audio_percent", pending)
            proceed.set()
            failed = await get_transcript_segment(**pending["next_args"])
            self.assertEqual(failed["status"], "failed")
            self.assertEqual(failed["stage"], "downloading")
            self.assertEqual(failed["stage_timeout_seconds"], 120)
            self.assertEqual(failed["error"]["kind"], "download_timeout")
            self.assertNotIn("next_args", failed)

    async def test_invalid_wait_and_unexpected_failure(self):
        for value in [-1, True, 1.5, 21]:
            bad = await get_transcript_segment("a"*64, wait_seconds=value)
            self.assertEqual(bad["error"]["kind"], "invalid_options")
        with patch("content.run_asr", side_effect=RuntimeError("private path")):
            failed = await self.read()
            self.assertEqual(failed["error"]["kind"], "asr_internal")
            self.assertNotIn("private path", str(failed))

    async def test_progress_stream_separate_from_transcript(self):
        progress = ASRProgress()
        progress.enter("transcribing", 900)
        code = ("import sys; print('BILIREAD_PROGRESS 80000 320000', file=sys.stderr); "
                "print('BILIREAD_PROGRESS 99 0', file=sys.stderr); "
                "print('private path', file=sys.stderr); print('x'*80000)")
        out = await process([sys.executable, "-c", code], 10, "asr_failed", on_audio=progress.audio)
        self.assertEqual(out.strip(), b"x"*80000)
        self.assertEqual(progress.snapshot()["audio_percent"], 25)
        self.assertNotIn("private path", str(progress.snapshot()))

    async def test_stage_clocks_and_worker_timeout(self):
        with patch("content.time.monotonic", side_effect=[10, 10, 13, 17, 22]):
            progress = ASRProgress()
            progress.enter("transcribing", 900)
            progress.audio(80000, 160000)
            state = progress.snapshot()
        self.assertEqual((state["elapsed_seconds"], state["stage_elapsed_seconds"],
                          state["seconds_since_update"]), (12, 9, 5))
        with self.assertRaises(ContentError) as error:
            await process([sys.executable, "-c", "import time;time.sleep(5)"],
                          0.2, "asr_failed", on_audio=progress.audio)
        self.assertEqual(error.exception.kind, "processing_timeout")

    async def test_frames_are_mcp_image_blocks(self):
        client = self.Client(transport=httpx.MockTransport(self.handler))
        with patch("content.httpx.AsyncClient", return_value=client), patch(
            "content.extract_frames", new_callable=AsyncMock, return_value=[(3, b"image fixture")]
        ):
            blocks = await get_video_frames(BV)
        self.assertIn("3s", blocks[0].text)
        self.assertEqual((blocks[1].type, blocks[1].mimeType), ("image", "image/jpeg"))

    def test_ttl_budget(self):
        with patch.object(cache_store, "CAPACITY", 10):
            cache_store.cache_access("a", "12345")
            cache_store.cache_access("b", "56789")
            self.assertIsNone(cache_store.cache_access("a"))
            self.assertEqual(cache_store.cache_access("b"), "56789")
            with patch.object(cache_store, "TTL", -1):
                self.assertIsNone(cache_store.cache_access("b"))

    def test_selection_and_validation(self):
        self.assertEqual(page_number("https://www.bilibili.com/video/x?p=2", None), 2)
        self.assertEqual(page_number("https://www.bilibili.com/watchlater/#/av123/p3", None), 3)
        self.assertEqual(classify({"lan_doc": "AI 字幕"}), "platform_unknown")
        for url in ("https://evil.test/a", "https://hdslb.com@evil.test/a", "file:///tmp/model"):
            with self.assertRaises(ContentError):
                asset_url(url, ("hdslb.com",))
        with self.assertRaises(ContentError):
            segments_from([{"from": 9, "to": 1, "content": "x"}])

    async def test_long_media_rejected_without_network(self):
        page = Page.model_validate({"page": 1, "part": "", "duration": 3601, "cid": 1})
        async with self.Client(transport=httpx.MockTransport(self.handler)) as client:
            with self.assertRaises(ContentError) as raised:
                await download_dash(client, BV, page, "audio", Path(self.root)/"audio")
        self.assertEqual(raised.exception.kind, "duration_limit")
        self.assertFalse(self.calls)

    async def test_bounded_response(self):
        async with self.Client(transport=httpx.MockTransport(
                lambda req: httpx.Response(200, content=b"123456"))) as client:
            with self.assertRaises(ContentError) as raised:
                await receive(client, "https://example.org", 5)
            self.assertEqual(raised.exception.kind, "size_limit")
