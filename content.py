"""Orchestrate one video part; return bounded pages of actual speech."""
import asyncio
import base64
import importlib.util
from datetime import datetime, timezone
import json
import os
import re
import sqlite3
import time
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


class ASRProgress:
    """One in-memory snapshot per job, shared by callers of the same handle."""

    labels = {"queued": "等待本地媒体任务", "preparing": "检查环境和获取音频地址",
              "downloading": "下载音频", "decoding": "解码音频", "transcribing": "本地语音识别",
              "saving": "保存转写结果"}

    def __init__(self):
        self.started = time.monotonic()
        self.enter("queued")

    def enter(self, stage, timeout=None):
        self.stage, self.timeout = stage, timeout
        self.since = self.updated = time.monotonic()
        self.metrics = {}

    def downloaded(self, size):
        self.metrics["downloaded_bytes"] = size
        self.updated = time.monotonic()

    def audio(self, done, total):
        self.metrics = {"audio_processed_seconds": round(done / 16000, 2),
                        "audio_total_seconds": round(total / 16000, 2),
                        "audio_percent": done * 100 // total}
        self.updated = time.monotonic()

    def snapshot(self):
        now = time.monotonic()
        label = self.labels[self.stage]
        if self.stage == "transcribing" and not self.metrics:
            label = "启动识别进程并加载模型"
        result = {"stage": self.stage, "stage_label": label, "elapsed_seconds": int(now-self.started),
                  "stage_elapsed_seconds": int(now-self.since),
                  "seconds_since_update": int(now-self.updated), **self.metrics}
        if self.timeout:
            result["stage_timeout_seconds"] = self.timeout
        return result


def pending(handle, progress, offset, limit):
    return {"status": "processing", "ok": False, "handle": handle, **progress.snapshot(),
            "next_tool": "get_transcript_segment",
            "next_args": {"handle": handle, "offset": offset, "limit": limit, "wait_seconds": 20},
            "retry_after_seconds": 10,
            "message": "任务仍在运行。直接用 next_args 查询，无需另等 10 秒。继续至取得 segments 或 error，勿重复提交视频。"}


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


async def transcript(client, video, page, hints, language, prefer, force_asr, offset, limit):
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

    async def transcribe(progress):
        try:
            async with MEDIA_SLOT, httpx.AsyncClient(headers=HEADERS, timeout=10) as worker_client:
                progress.enter("preparing")
                result = await run_asr(worker_client, video.bvid, page, progress)
            progress.enter("saving")
            result.update(identity, handle=asr_key)
            cached(asr_key, result)
            return {**result, "cached": False, "subtitle_diagnostic": fallback,
                    "elapsed_seconds": int(time.monotonic() - progress.started)}
        except ContentError as exc:
            error = exc.fields()
        except (OSError, ValueError):
            error = ContentError("asr_failed", "本地转写或临时文件处理失败").fields()
        except Exception:
            # Do not expose signed URLs, local paths or subprocess output.
            error = ContentError("asr_internal", "转写任务异常结束").fields()
        return {**identity, **progress.snapshot(), "status": "failed", "error": error,
                "subtitle_diagnostic": fallback}

    entry = JOBS.get(asr_key)
    if entry is None or entry[0].done():
        if any(not active.done() for active, _ in JOBS.values()):
            raise ContentError("asr_busy", "已有转写正在执行，请稍后重试")
        JOBS.clear()
        progress = ASRProgress()
        entry = JOBS[asr_key] = (asyncio.create_task(transcribe(progress)), progress)
    data = await job_result(entry, asr_key, WAIT_SECONDS, offset, limit)
    return {**identity, "subtitle_diagnostic": fallback, **data}


async def job_result(entry, handle, wait_seconds, offset, limit):
    job, progress = entry
    if not job.done() and wait_seconds:
        # Expiring or cancelling a poll must not cancel the shared worker.
        await asyncio.wait({job}, timeout=wait_seconds)
    if not job.done():
        return pending(handle, progress, offset, limit)
    if job.cancelled():
        return {"status": "failed", **progress.snapshot(),
                "error": ContentError("asr_cancelled", "本地转写已取消").fields()}
    return job.result()


def paginate(data, offset, limit):
    result = dict(data)
    rows = result.pop("segments", [])
    if "error" in result or result.get("status") == "processing":
        return {**result, "ok": False}
    end = min(len(rows), offset + limit)
    return {**result, "ok": True, "segments": rows[offset:end], "total_segments": len(rows),
            "next_offset": end if end < len(rows) else None}


async def get_transcript_segment(handle: str, offset: int = 0, limit: int = 40,
                                 wait_seconds: StrictInt = 0) -> dict[str, Any]:
    """本地查询进度或分页，不访问 B 站。wait_seconds 为 0–20 秒，任务完成立即返回。
    processing 是中间状态，即使 ok=false 也应按 next_args 继续查询，直到返回 segments 或 error。"""
    if (not re.fullmatch(r"[a-f0-9]{64}", handle) or offset < 0 or not 1 <= limit <= 100
            or type(wait_seconds) is not int or not 0 <= wait_seconds <= 20):
        return {"ok": False, "error": {"kind": "invalid_options", "message": "检查句柄、分页和等待秒数（0–20）"}}
    entry = JOBS.get(handle)
    if entry is not None:
        return paginate(await job_result(entry, handle, wait_seconds, offset, limit), offset, limit)
    data = cached(handle)
    if data is None:
        return {"ok": False, "error": {"kind": "expired", "message": "当前服务找不到任务或缓存。请确认仍在原会话，服务重启或缓存过期后需重新提交。"}}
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
            data = await transcript(client, video, page, hints, language, prefer, force_asr, offset, limit)
            result.update(paginate(data, offset, limit))
    except ContentError as exc:
        result["error"] = exc.fields()
    except OSError:
        result["error"] = ContentError("local_io", "本地文件或运行环境不可用").fields()
    return result


async def get_video_transcript(url: str, part: int | None = None, language: str = "",
                               prefer: str = "human", force_asr: bool = False,
                               offset: int = 0, limit: int = 40) -> dict[str, Any]:
    """读取带时间戳的字幕。prefer=ai 优先 AI，force_asr 选择本地转写。
    processing 时用 next_args 继续调用 get_transcript_segment，直至有 segments 或 error。"""
    return await read_content(url, part, language, prefer, force_asr, offset, limit, False)


async def get_video_content(url: str, part: int | None = None, language: str = "",
                            prefer: str = "human", force_asr: bool = False,
                            offset: int = 0, limit: int = 40) -> dict[str, Any]:
    """先尝试平台字幕，再按配置转写。processing 时用 next_args 继续调用 get_transcript_segment，直至有 segments 或 error。next_offset 可翻页。"""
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
