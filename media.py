"""Optional public DASH audio/video and bounded local processing."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

from cache_store import app_dir
from subtitles import ContentError, api_data, asset_url, receive

MAX_SECONDS = 3600
MEDIA_LIMIT = 64 * 1024 * 1024


def model_path():
    return Path(os.environ.get("BILIREAD_MODEL", app_dir() / "models" / "vosk-model-small-cn-0.22"))


def ffmpeg():
    binary = os.environ.get("BILIREAD_FFMPEG") or shutil.which("ffmpeg")
    if not binary and importlib.util.find_spec("imageio_ffmpeg"):
        import imageio_ffmpeg
        try:
            binary = imageio_ffmpeg.get_ffmpeg_exe()
        except RuntimeError:
            binary = None
    if not binary or not Path(binary).is_file():
        raise ContentError("ffmpeg_missing", "请配置 FFmpeg 或安装可选 imageio-ffmpeg")
    return binary


async def process(args, timeout, kind):
    try:
        proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        raise ContentError(kind, "无法启动本地处理程序") from None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        raise ContentError("processing_timeout", "本地处理超时") from None
    finally:
        if proc.returncode is None:
            if os.name == "nt":
                # A venv python.exe can be a launcher with a separate native worker.
                killer = await asyncio.create_subprocess_exec(
                    "taskkill.exe", "/PID", str(proc.pid), "/T", "/F",
                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL)
                await killer.wait()
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            await proc.wait()
    if proc.returncode:
        raise ContentError(kind, "本地处理失败，请运行环境诊断")
    return out


async def download_dash(client, bvid, page, mode, target):
    if page.duration_seconds > MAX_SECONDS:
        raise ContentError("duration_limit", "单个分 P 超过 60 分钟")
    data = await api_data(client, "/x/player/playurl", {
        "bvid": bvid, "cid": page.cid, "fnval": 16, "qn": 16
    })
    if data.get("is_drm") or data.get("drm_tech_type"):
        raise ContentError("protected_media", "媒体标记了播放保护")
    dash = data.get("dash")
    streams = dash.get(mode) if isinstance(dash, dict) else None
    if not isinstance(streams, list):
        streams = []
    choices = [s for s in streams if isinstance(s, dict) and s.get("mimeType", s.get("mime_type")) == mode + "/mp4"
               and type(s.get("bandwidth")) is int and s["bandwidth"] > 0
               and not s.get("ContentProtection") and not s.get("drm")]
    if not choices:
        raise ContentError("media_unavailable", "匿名响应未提供独立可读的 " + mode + " 流", 200, 0)
    stream = min(choices, key=lambda s: s["bandwidth"])
    if stream["bandwidth"] * page.duration_seconds / 8 > MEDIA_LIMIT:
        raise ContentError("size_limit", "所选最低码率流预计超出 64 MiB")
    url = asset_url(stream.get("baseUrl") or stream.get("base_url"),
                    ("bilivideo.com", "bilivideo.cn", "upos-hz-mirrorakam.akamaized.net"))
    try:
        with target.open("wb") as out:
            await asyncio.wait_for(receive(client, url, MEDIA_LIMIT, file=out), 120)
    except asyncio.TimeoutError:
        raise ContentError("download_timeout", "媒体下载超过 120 秒") from None


async def run_asr(client, bvid, page):
    model = model_path()
    if not (model / "am" / "final.mdl").is_file():
        raise ContentError("model_missing", "找不到中文语音模型，请检查模型目录或重新运行 install.ps1")
    python = os.environ.get("BILIREAD_ASR_PYTHON", sys.executable)
    if python == sys.executable and not importlib.util.find_spec("vosk"):
        raise ContentError("asr_missing", "语音识别组件不完整，请重新运行 install.ps1")
    decoder = ffmpeg()
    with tempfile.TemporaryDirectory(prefix="biliread-") as tmp:
        media, wav = Path(tmp) / "audio.m4s", Path(tmp) / "audio.wav"
        await download_dash(client, bvid, page, "audio", media)
        await process([decoder, "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
                       "-f", "mov", "-i", str(media), "-t", str(MAX_SECONDS), "-vn", "-ac", "1",
                       "-ar", "16000", "-c:a", "pcm_s16le", str(wav)], 180, "decode_failed")
        raw = await process([python, str(Path(__file__).with_name("asr_worker.py")), str(model), str(wav)],
                            900, "asr_failed")
        rows = json.loads(raw)
        if not rows:
            raise ContentError("no_speech", "模型未识别出语音")
        return {"content_source": "local_asr", "model": "vosk", "language": "zh", "segments": rows}


async def extract_frames(client, bvid, page, count):
    decoder = ffmpeg()
    frames = []
    with tempfile.TemporaryDirectory(prefix="biliread-") as tmp:
        media = Path(tmp) / "video.m4s"
        await download_dash(client, bvid, page, "video", media)
        for index in range(count):
            at = int(index * page.duration_seconds / count)
            image = Path(tmp) / f"{index}.jpg"
            await process([decoder, "-nostdin", "-v", "error", "-ss", str(at), "-protocol_whitelist",
                           "file,pipe", "-f", "mov", "-i", str(media), "-frames:v", "1", "-vf",
                           "scale=640:360:force_original_aspect_ratio=decrease", "-q:v", "5", str(image)],
                          30, "frame_failed")
            if not image.exists() or not 0 < image.stat().st_size <= 160000:
                raise ContentError("frame_failed", "未得到指定大小范围的 JPEG")
            frames.append((at, image.read_bytes()))
    return frames
