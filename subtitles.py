"""Anonymous platform subtitle discovery, selection and bounded downloads."""
import json
import math
import re
from urllib.parse import urlsplit

import httpx

from video_info import ReadFailure, check_http, network_error


class ContentError(ReadFailure):
    def __init__(self, kind, message, http_status=None, api_code=None):
        super().__init__(kind, message)
        self.http_status = http_status
        self.api_code = api_code
        self.tracks = None

    def fields(self):
        result = {"kind": self.kind, "message": str(self), "http_status": self.http_status,
                  "api_code": self.api_code}
        if self.tracks is not None:
            result["tracks"] = self.tracks
        return result


def asset_url(raw, domains):
    if not isinstance(raw, str):
        raise ContentError("invalid_asset", "资源地址无效")
    value = "https:" + raw if raw.startswith("//") else raw
    if value.startswith("http://"):
        value = "https://" + value[7:]
    try:
        p = urlsplit(value)
        valid = (p.scheme == "https" and p.hostname and p.netloc == p.hostname
                 and not any(c.isspace() or c == chr(92) for c in value)
                 and any(p.hostname == domain or p.hostname.endswith("." + domain) for domain in domains))
    except ValueError:
        valid = False
    if not valid:
        raise ContentError("invalid_asset", "资源不是允许的 HTTPS 平台地址")
    return value


async def receive(client, url, limit, params=None, file=None, *, byte_range=None, on_bytes=None):
    data = bytearray()
    size = 0
    headers = {}
    if byte_range is not None:
        first, last = byte_range
        headers = {"Range": f"bytes={first}-{last}", "Accept-Encoding": "identity"}
    try:
        async with client.stream("GET", url, params=params, headers=headers, follow_redirects=False) as r:
            try:
                check_http(r)
            except ReadFailure as exc:
                raise ContentError(exc.kind, str(exc), r.status_code) from None
            if byte_range is not None:
                if r.status_code == 200:
                    return None  # Range unsupported. Do not consume the full body here.
                if (r.status_code != 206 or r.headers.get("content-encoding", "identity") != "identity"
                        or not re.fullmatch(rf"bytes {first}-{last}/(?:[0-9]+|\*)", r.headers.get("content-range", ""))):
                    raise ContentError("invalid_range", "媒体服务器返回的片段范围不符", r.status_code)
                limit = min(limit, last-first+1)
            async for chunk in r.aiter_bytes(65536):
                size += len(chunk)
                if size > limit:
                    raise ContentError("size_limit", "响应超出大小上限", r.status_code)
                if file is None:
                    data.extend(chunk)
                else:
                    file.write(chunk)
                    if on_bytes:
                        on_bytes(size)
            if byte_range is not None and size != last-first+1:
                raise ContentError("invalid_range", "媒体片段不完整", r.status_code)
    except httpx.RequestError as exc:
        error = network_error(exc)
        raise ContentError(error.kind, error.message) from None
    return data


async def get_json(client, url, params=None):
    raw = await receive(client, url, 4 * 1024 * 1024, params)
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return obj
    except (ValueError, UnicodeError):
        pass
    raise ContentError("invalid_response", "服务未返回有效 JSON 对象")


async def api_data(client, path, params):
    obj = await get_json(client, "https://api.bilibili.com" + path, params)
    code = obj.get("code")
    if type(code) is not int:
        raise ContentError("invalid_response", "缺少业务码")
    if code:
        kind = {-101: "login_required", -403: "permission", -352: "risk_control",
                -412: "risk_control", -404: "not_found"}.get(code, "api_error")
        raise ContentError(kind, "平台请求未成功", 200, code)
    if not isinstance(obj.get("data"), dict):
        raise ContentError("invalid_response", "缺少 data", 200, code)
    return obj["data"]


def classify(track):
    flag = track.get("ai_type")
    if (type(flag) is int and flag == 1) or str(track.get("lan", "")).startswith("ai-"):
        return "bilibili_ai"
    if type(flag) is int and flag == 0:
        return "human_subtitle"
    return "platform_unknown"


def segments_from(body):
    if not isinstance(body, list):
        raise ContentError("invalid_subtitle", "字幕缺少 body 数组")
    segments = []
    for row in body:
        if not isinstance(row, dict):
            raise ContentError("incomplete_subtitle", "字幕条目格式异常")
        start, end, text = row.get("from"), row.get("to"), row.get("content")
        if not (type(start) in (int, float) and type(end) in (int, float)
                and math.isfinite(start) and math.isfinite(end) and 0 <= start < end
                and isinstance(text, str) and text.strip()):
            raise ContentError("incomplete_subtitle", "字幕文字或时间戳缺失")
        segments.append({"start": start, "end": end, "text": text.strip()})
    if not segments:
        raise ContentError("empty_subtitle", "字幕正文为空")
    return sorted(segments, key=lambda s: s["start"])


async def platform_transcript(client, bvid, page, hints, language, prefer):
    data = await api_data(client, "/x/player/v2", {"bvid": bvid, "cid": page.cid})
    if data.get("cid") != page.cid or data.get("bvid", bvid) != bvid:
        raise ContentError("identity_mismatch", "字幕响应与请求分 P 不符")
    subtitle = data.get("subtitle")
    if not isinstance(subtitle, dict) or not isinstance(subtitle.get("subtitles"), list):
        raise ContentError("invalid_response", "未返回字幕轨道列表")
    tracks = [t for t in subtitle["subtitles"] + hints if isinstance(t, dict)]
    inventory = [{"source": classify(t), "language": t.get("lan"), "has_url": bool(t.get("subtitle_url")),
                  "ai_type": t.get("ai_type"), "ai_status": t.get("ai_status")} for t in tracks[:64]]
    locked = subtitle.get("need_login_subtitle") or data.get("need_login_subtitle")
    if language:
        tracks = [t for t in tracks if t.get("lan") == language]
        if not tracks and not locked:
            raise ContentError("language_unavailable", "未发现所选语言的轨道")
    order = ["bilibili_ai", "human_subtitle"] if prefer == "ai" else ["human_subtitle", "bilibili_ai"]
    order.append("platform_unknown")
    tracks.sort(key=lambda t: (order.index(classify(t)), "zh" not in str(t.get("lan", ""))))
    last = None
    tried = set()
    for track in tracks:
        url = track.get("subtitle_url")
        if not url or not isinstance(url, str) or url in tried:
            continue
        if len(tried) >= 4:
            break
        tried.add(url)
        source = classify(track)
        try:
            obj = await get_json(client, asset_url(url, ("hdslb.com", "bilibili.com", "bilibili.tv")))
            rows = segments_from(obj.get("body"))
            last_end = max(row["end"] for row in rows)
            if last_end > page.duration_seconds + 3:
                raise ContentError("incomplete_subtitle", "字幕时间轴超出当前分 P")
            return {"content_source": source, "language": track.get("lan"), "tracks": inventory,
                    "first_start": rows[0]["start"], "last_end": last_end, "segments": rows}
        except ContentError as exc:
            if exc.kind not in {"empty_subtitle", "incomplete_subtitle", "invalid_subtitle"}:
                exc.tracks = inventory
                raise
            last = exc
    if last:
        last.tracks = inventory
        raise last
    if locked:
        exc = ContentError("subtitle_login_required", "平台标记字幕需要登录", 200, 0)
        exc.tracks = inventory
        raise exc
    if tracks:
        exc = ContentError("track_unreadable", "有轨道元数据，但匿名响应没有可读的字幕地址", 200, 0)
        exc.tracks = inventory
        raise exc
    raise ContentError("no_visible_tracks", "该分 P 的匿名响应中没有可用轨道；无法推断登录后的状态", 200, 0)
