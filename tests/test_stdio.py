import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os
from cache_store import cache_access

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class ProtocolTests(unittest.TestCase):
    def test_real_stdio(self):
        anyio.run(self.exchange)

    async def exchange(self):
        script = Path(__file__).resolve().parents[1] / "server.py"
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        handle = "a" * 64
        with patch.dict(os.environ, {"BILIREAD_CACHE": tmp.name}):
            cache_access(handle, {"bvid": "BV1234567890", "content_source": "bilibili_ai",
                                  "segments": [{"start": 1, "end": 2, "text": "离线样本"}]})
        params = StdioServerParameters(command=sys.executable, args=[str(script)],
                                       env={"BILIREAD_CACHE": tmp.name})
        with anyio.fail_after(30):
            async with stdio_client(params) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    cached = await session.call_tool("get_transcript_segment", {"handle": handle})
                    self.assertFalse(cached.isError)
                    self.assertEqual(cached.structuredContent["segments"][0]["text"], "离线样本")
                    tools = (await session.list_tools()).tools
                    self.assertEqual({tool.name for tool in tools}, {
                        "echo_video_url", "get_video_info", "get_video_content",
                        "get_video_transcript", "get_video_frames", "get_transcript_segment"})
                    for tool in tools:
                        self.assertTrue(tool.annotations.readOnlyHint)
                        arg = "handle" if tool.name == "get_transcript_segment" else "url"
                        self.assertEqual(tool.inputSchema["required"], [arg])
                        self.assertEqual(tool.inputSchema["properties"][arg]["type"], "string")
                    failed = await session.call_tool("get_video_info", {"url": "invalid"})
                    self.assertFalse(failed.isError)
                    self.assertFalse(failed.structuredContent["ok"])
                    self.assertEqual(failed.structuredContent["error"]["kind"], "invalid_url")
                    missing = await session.call_tool("get_video_info", {})
                    self.assertTrue(missing.isError)
                    frames = next(t for t in tools if t.name == "get_video_frames")
                    self.assertIn("timestamps", frames.inputSchema["properties"])
                    self.assertIn("mode", frames.inputSchema["properties"])
                    invalid_times = await session.call_tool("get_video_frames", {
                        "url": "invalid", "timestamps": [1, 2.5, 1]})
                    self.assertIn("invalid_options", invalid_times.content[0].text)
                    content = await session.call_tool("get_video_content", {"url": "invalid"})
                    self.assertEqual(content.structuredContent["error"]["kind"], "invalid_url")
                    for bv in ("BV12Wkqz6Eto", "BV1234567890"):
                        result = await session.call_tool("echo_video_url", {
                            "url": f"https://www.bilibili.com/video/{bv}"
                        })
                        self.assertFalse(result.isError)
                        self.assertEqual(result.content[0].text, f"已收到视频链接，BV号：{bv}")
                    invalid = await session.call_tool("echo_video_url", {"url": "invalid"})
                    self.assertTrue(invalid.isError)
