"""Orchestrate one video part; return bounded pages of actual speech."""
import asyncio
import base64
import importlib.util
from datetime import datetime, timezone
import json
import os
import re
import sqlite3
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

import httpx
from mcp.types import ImageContent, TextContent

from cache_store import cache_access, cache_key
from media import extract_frames, frame_mode, model_path, run_asr
from pydantic import StrictFloat, StrictInt
from subtitles import ContentError, platform_transcript
from video_info import read_video

MEDIA_SLOT = asyncio.Semaphore(1)
HEADERS = {"User-Agent": "BiliRead/0.2", "Referer": "https://www.bilibili.com/"}
JOBS = {}
WAIT_SECONDS = 8


def cached(key, value=None):
    try:
        return cache_access(key, value)
    except (OSError, sqlite3.Error, ValueError):
        # A read-only profile or corrupt cache must not prevent fresh reads.
        return None


def page_number(value, part):
    if part is not None:
        return part
    parsed = urlsplit(value)
    query = parse_qs(parsed.query)
    if "p" in query:
        raw = query["p"][0]
        if not re.fullmatch(r"[1-9][0-9]{0,5}", raw):
            raise ContentError("invalid_part", "p 必须是有效的分 P 编号")
        return int(raw)
    tail = re.search(r"/p([1-9][0-9]{0,5})/?$", parsed.fragment)
    return int(tail[1]) if tail else 1


async def transcript(client, video, page, hints, language, prefer, force_asr):
    key = cache_key(1, video.bvid, page.cid, language, prefer)
    identity = {"bvid": video.bvid, "cid": page.cid, "part": page.number, "title": video.title,
                "part_title": page.title, "duration": page.duration_seconds,
                "read_at": datetime.now(timezone.utc).isoformat()}
    fallback = None
    if not force_asr:
        hit = cached(key)
        if hit:
            return {**hit, "cached": True}
        try:
            result = await platform_transcript(client, video.bvid, page, hints, language, prefer)
            result.update(identity, handle=key)
            cached(key, result)
            return {**result, "cached": False}
        except ContentError as exc:
            if exc.kind not in {"no_visible_tracks", "track_unreadable", "empty_subtitle", "subtitle_login_required",
                                "incomplete_subtitle", "invalid_subtitle"}:
                raise
            fallback = exc.fields()
            enabled = os.getenv("BILIREAD_ASR")
            if enabled == "0" or (enabled != "1" and (
                    not (model_path() / "am/final.mdl").is_file() or
                    not (os.getenv("BILIREAD_ASR_PYTHON") or importlib.util.find_spec("vosk")))):
                return {"error": fallback, "asr": "disabled",
                        "setup": "本地转写已关闭" if enabled == "0" else "尚未完成语音识别安装，请重新运行 install.ps1"}
    if language and language.lower() not in {"zh", "zh-cn", "zh-hans", "ai-zh"}:
        raise ContentError("language_unavailable", "本地后端仅支持中文")
    model = model_path()
    marker = model / "am" / "final.mdl"
    signature = marker.stat().st_mtime_ns if marker.is_file() else None
    asr_key = cache_key(1, video.bvid, page.cid, "vosk", str(model), signature)
    hit = cached(asr_key)
    if hit:
        return {**hit, "cached": True, "subtitle_diagnostic": fallback}

    async def transcribe():
        try:
            async with MEDIA_SLOT, httpx.AsyncClient(headers=HEADERS, timeout=10) as worker_client:
                result = await run_asr(worker_client, video.bvid, page)
            result.update(identity, handle=asr_key)
            cached(asr_key, result)
            return {**result, "cached": False, "subtitle_diagnostic": fallback}
        except ContentError as exc:
            return {**identity, "error": exc.fields(), "subtitle_diagnostic": fallback}
        except (OSError, ValueError):
            return {**identity, "error": ContentError("asr_failed", "本地转写或临时文件处理失败").fields()}

    job = JOBS.get(asr_key)
    if job is None or job.done():
        if any(not active.done() for active in JOBS.values()):
            raise ContentError("asr_busy", "已有转写正在执行，请稍后重试")
        JOBS.clear()
        job = JOBS[asr_key] = asyncio.create_task(transcribe())
    done, _ = await asyncio.wait({job}, timeout=WAIT_SECONDS)
    if done:
        return dict(job.result())
    return {**identity, "status": "processing", "handle": asr_key, "subtitle_diagnostic": fallback,
            "next_tool": "get_transcript_segment"}


def paginate(data, offset, limit):
    result = dict(data)
    rows = result.pop("segments", [])
    if "error" in result or result.get("status") == "processing":
        return {**result, "ok": False}
    end = min(len(rows), offset + limit)
    return {**result, "ok": True, "segments": rows[offset:end], "total_segments": len(rows),
            "next_offset": end if end < len(rows) else None}


async def get_transcript_segment(handle: str, offset: int = 0, limit: int = 40) -> dict[str, Any]:
    """按上次结果的 handle 读取下一页或查询转写进度；此工具不访问 B 站。"""
    if not re.fullmatch(r"[a-f0-9]{64}", handle) or offset < 0 or not 1 <= limit <= 100:
        return {"ok": False, "error": {"kind": "invalid_options", "message": "句柄或分页参数无效"}}
    job = JOBS.get(handle)
    if job is not None:
        if not job.done():
            return {"ok": False, "status": "processing", "handle": handle, "retry_after_seconds": 10}
        return paginate(job.result(), offset, limit)
    data = cached(handle)
    if data is None:
        return {"ok": False, "error": {"kind": "expired", "message": "结果已过期，请重新提交视频"}}
    return paginate(data, offset, limit)


async def read_content(url, part, language, prefer, force_asr, offset, limit, include_info):
    result = {"ok": False, "read_at": datetime.now(timezone.utc).isoformat()}
    try:
        if offset < 0 or not 1 <= limit <= 100 or prefer not in {"human", "ai"}:
            raise ContentError("invalid_options", "offset ≥ 0，limit 为 1–100，prefer 为 human 或 ai")
        async with httpx.AsyncClient(headers=HEADERS, timeout=10) as client:
            context = {}
            info = await read_video(url, client, context=context)
            if not info.ok:
                result["error"] = {**info.error.model_dump(), "http_status": info.http_status, "api_code": info.api_code}
                return result
            video = info.data
            number = page_number(context["url"], part)
            page = next((p for p in video.pages if p.number == number), None)
            if page is None:
                raise ContentError("invalid_part", "视频没有请求的分 P")
            result.update(bvid=video.bvid, title=video.title, part=number, cid=page.cid,
                          part_title=page.title, duration=page.duration_seconds)
            if include_info:
                result["metadata"] = video.model_dump()
                result["frames"] = {"available_tool": "get_video_frames", "requested": False}
            hints = context["tracks"] if context["cid"] == page.cid else []
            data = await transcript(client, video, page, hints, language, prefer, force_asr)
            result.update(paginate(data, offset, limit))
    except ContentError as exc:
        result["error"] = exc.fields()
    except OSError:
        result["error"] = ContentError("local_io", "本地文件或运行环境不可用").fields()
    return result


async def get_video_transcript(url: str, part: int | None = None, language: str = "",
                               prefer: str = "human", force_asr: bool = False,
                               offset: int = 0, limit: int = 40) -> dict[str, Any]:
    """读取一页带秒时间戳的真实字幕。prefer=ai 可优先 AI；显式 force_asr 可本地重转写。"""
    return await read_content(url, part, language, prefer, force_asr, offset, limit, False)


async def get_video_content(url: str, part: int | None = None, language: str = "",
                            prefer: str = "human", force_asr: bool = False,
                            offset: int = 0, limit: int = 40) -> dict[str, Any]:
    """先尝试平台字幕，再按配置转写；元数据和语音分别返回。next_offset 可继续读取。"""
    return await read_content(url, part, language, prefer, force_asr, offset, limit, True)


async def get_video_frames(url: str, part: int | None = None, count: StrictInt = 3,
                           mode: Literal["uniform", "scene", "timestamp"] | None = None,
                           timestamps: list[StrictFloat] | None = None) -> list:
    """按需返回带时间标记的 JPEG。默认 uniform 均匀取图；scene 检测镜头变化并去重，最多 count 张（1–4）。
    已知时间请传 timestamps，例如 [50, 59.5]，按所选分 P 的秒数顺序取图（1–4 个，不受 count 影响）。
    传 timestamps 时 mode 可省略或设为 timestamp。时间是采样目标，不是逐帧 PTS。"""
    try:
        mode = frame_mode(mode, count, timestamps)
        async with httpx.AsyncClient(headers=HEADERS, timeout=10) as client:
            context = {}
            info = await read_video(url, client, context=context)
            if not info.ok:
                raise ContentError(info.error.kind, info.error.message, info.http_status, info.api_code)
            number = page_number(context["url"], part)
            page = next((p for p in info.data.pages if p.number == number), None)
            if not page:
                raise ContentError("invalid_part", "分 P 不存在")
            if MEDIA_SLOT.locked():
                raise ContentError("media_busy", "当前正在处理媒体，请稍后抽帧")
            async with MEDIA_SLOT:
                frames = await extract_frames(client, info.data.bvid, page, count, mode=mode, timestamps=timestamps)
            blocks = []
            for seconds, image in frames:
                stamp = f"{seconds:.3f}".rstrip("0").rstrip(".")
                label = f"{info.data.bvid} P{number} {stamp}s"
                if mode != "uniform":
                    label += f" [{mode}]"
                blocks.append(TextContent(type="text", text=label))
                blocks.append(ImageContent(type="image", data=base64.b64encode(image).decode(), mimeType="image/jpeg"))
            return blocks
    except ContentError as exc:
        return [TextContent(type="text", text=json.dumps({"ok": False, "error": exc.fields()}, ensure_ascii=False))]
    except OSError:
        return [TextContent(type="text", text='{"ok":false,"error":{"kind":"local_io"}}')]
