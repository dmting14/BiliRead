import socket
import unittest
from unittest.mock import patch

import httpx
from jsonschema import Draft202012Validator

from server import server
from video import parse_video_id
from video_info import API, read_video


BV = "BV1234567890"
PAGE = {"page": 1, "cid": 101, "part": "第一部分", "duration": 12}


def fixture():
    return {"code": 0, "data": {
        "bvid": BV, "aid": 123, "title": "离线样本", "desc": "", "duration": 27,
        "owner": {"mid": 9, "name": "示例"}, "pic": "https://example.org/cover.jpg",
        "videos": 2, "pages": [PAGE, {**PAGE, "page": 2, "cid": 102, "duration": 15}],
    }}


class InputTests(unittest.TestCase):
    def test_identifiers(self):
        for value in (BV, f"https://www.bilibili.com/video/{BV}/?p=2",
                      f"https://www.bilibili.com/list/watchlater?bvid={BV}",
                      f"https://www.bilibili.com/watchlater/#/{BV}/p2",
                      f"https://www.bilibili.com/medialist/play/watchlater/{BV}"):
            with self.subTest(value=value):
                self.assertEqual(parse_video_id(value), BV)
        self.assertEqual(parse_video_id("https://www.bilibili.com/watchlater/#/av123/p1"), "av123")

    def test_invalid(self):
        for value in ("invalid", "https://www.bilibili.com/watchlater/",
                      f"https://evil.test/video/{BV}", f"https://bilibili.com@evil.test/video/{BV}"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_video_id(value)


class InfoTests(unittest.IsolatedAsyncioTestCase):
    async def fetch(self, handler, url=BV):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await read_video(url, client)

    async def test_short_link_and_metadata(self):
        requests = []

        def handler(request):
            requests.append(str(request.url))
            self.assertNotIn("cookie", request.headers)
            if request.url.host == "b23.tv":
                return httpx.Response(302, headers={"Location": f"https://www.bilibili.com/video/{BV}"})
            return httpx.Response(200, json=fixture())

        result = await self.fetch(handler, "https://b23.tv/abc?tracking=private")
        self.assertEqual(requests, ["https://b23.tv/abc", f"{API}?bvid={BV}"])
        self.assertTrue(result.ok)
        self.assertEqual(result.data.model_dump(), {
            "bvid": BV, "title": "离线样本", "uploader": {"name": "示例", "uid": 9},
            "description": "", "duration_seconds": 27, "cover_url": "https://example.org/cover.jpg",
            "page_count": 2, "pages": [
                {"number": 1, "cid": 101, "title": "第一部分", "duration_seconds": 12},
                {"number": 2, "cid": 102, "title": "第一部分", "duration_seconds": 15},
            ],
        })
        self.assertEqual((result.source, result.http_status, result.api_code), (API, 200, 0))
        self.assertIsNotNone(result.read_at.tzinfo)

    async def test_offsite_redirect(self):
        visited = []

        def handler(request):
            visited.append(request.url.host)
            return httpx.Response(302, headers={"Location": "https://example.org/video/" + BV})

        self.assertFalse((await self.fetch(handler, "https://b23.tv/abc")).ok)
        self.assertEqual(visited, ["b23.tv"])

    async def test_status_and_business_code(self):
        for status, code, kind in ((403, None, "http_forbidden"), (412, -352, "http_precondition"),
                                   (200, -404, "not_found"), (200, -101, "login_required"),
                                   (200, -403, "permission"), (200, -352, "risk_control"),
                                   (200, 1234, "api_error"), (200, None, "invalid_response")):
            with self.subTest(status=status, code=code):
                def handler(request):
                    if code is None:
                        return httpx.Response(status, text="<html>blocked</html>")
                    return httpx.Response(status, json={"code": code})

                result = await self.fetch(handler)
                self.assertFalse(result.ok)
                self.assertIsNone(result.data)
                self.assertEqual((result.error.kind, result.http_status, result.api_code), (kind, status, code))

    async def test_bad_fields(self):
        for change in ({"pages": []}, {"duration": None}, {"bvid": "BV0000000000"}, {"videos": 3}):
            with self.subTest(change=change):
                data = fixture()
                data["data"].update(change)
                result = await self.fetch(lambda req: httpx.Response(200, json=data))
                self.assertEqual(result.error.kind, "invalid_data")
                self.assertEqual((result.http_status, result.api_code), (200, 0))

    async def test_transport_failures(self):
        dns = httpx.ConnectError("private proxy URL")
        dns.__cause__ = socket.gaierror(11001, "unknown host")
        for exc, kind in ((dns, "dns"), (httpx.ProxyError("secret"), "proxy"),
                          (httpx.ReadTimeout("secret"), "timeout"), (httpx.ConnectError("secret"), "network")):
            with self.subTest(kind=kind):
                def fail(request):
                    raise exc
                result = await self.fetch(fail)
                self.assertEqual(result.error.kind, kind)
                self.assertIsNone(result.http_status)
                self.assertIsNone(result.api_code)
                self.assertNotIn("secret", result.model_dump_json())

    async def test_successful_mcp_dispatch(self):
        payload = fixture()
        del payload["data"]["owner"]
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=payload)))
        with patch("video_info.httpx.AsyncClient", return_value=client):
            _, structured = await server.call_tool("get_video_info", {"url": "av123"})
        self.assertTrue(structured["ok"])
        tool = next(t for t in await server.list_tools() if t.name == "get_video_info")
        Draft202012Validator(tool.outputSchema).validate(structured)
        self.assertEqual(structured["data"]["bvid"], BV)
        self.assertIsNone(structured["data"]["uploader"])
