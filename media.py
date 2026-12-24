"""Optional public DASH audio/video and bounded local processing."""
import asyncio
import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import sys

from cache_store import app_dir
from dash_ranges import download_fragments
from media_temp import media_workspace
from subtitles import ContentError, api_data, asset_url, receive

MAX_SECONDS = 3600
MEDIA_LIMIT = 64 * 1024 * 1024
FRAGMENT_TOLERANCE = 0.250
DOWNLOAD_TIMEOUT = 120
DECODE_TIMEOUT = 180
ASR_TIMEOUT = 900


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


async def process(args, timeout, kind, *, on_audio=None):
    try:
        proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE if on_audio else asyncio.subprocess.DEVNULL)
    except OSError:
        raise ContentError(kind, "无法启动本地处理程序") from None

    async def read_progress():
        # Drain native diagnostics without exposing paths or untrusted text to the caller.
        async for line in proc.stderr:
            fields = line.split()
            if (len(fields) == 3 and fields[0] == b"BILIREAD_PROGRESS"
                    and all(x.isdigit() and len(x) <= 10 for x in fields[1:])):
                done, total = map(int, fields[1:])
                if 0 <= done <= total and total:
                    on_audio(done, total)

    async def collect():
        if on_audio is None:
            return (await proc.communicate())[0]
        out, _, _ = await asyncio.gather(proc.stdout.read(), read_progress(), proc.wait())
        return out

    try:
        out = await asyncio.wait_for(collect(), timeout)
    except asyncio.TimeoutError:
        raise ContentError("processing_timeout", f"本地处理超过 {timeout} 秒") from None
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


async def download_dash(client, bvid, page, mode, target, *, timestamps=None, progress=None):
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
    url = asset_url(stream.get("baseUrl") or stream.get("base_url"),
                    ("bilivideo.com", "bilivideo.cn", "upos-hz-mirrorakam.akamaized.net"))

    async def transfer():
        used = 0
        if timestamps:
            paths, used = await download_fragments(client, url, stream, timestamps, target, MEDIA_LIMIT)
            if paths:
                return paths
        if stream["bandwidth"] * page.duration_seconds / 8 > MEDIA_LIMIT - used:
            raise ContentError("size_limit", "所选最低码率流预计超出 64 MiB")
        if progress:
            progress.enter("downloading", DOWNLOAD_TIMEOUT)
        with target.open("wb") as out:
            await receive(client, url, MEDIA_LIMIT - used, file=out,
                          on_bytes=progress.downloaded if progress else None)

    try:
        return await asyncio.wait_for(transfer(), DOWNLOAD_TIMEOUT)
    except asyncio.TimeoutError:
        raise ContentError("download_timeout", f"媒体下载超过 {DOWNLOAD_TIMEOUT} 秒") from None


async def run_asr(client, bvid, page, progress=None):
    model = model_path()
    if not (model / "am" / "final.mdl").is_file():
        raise ContentError("model_missing", "找不到中文语音模型，请检查模型目录或重新运行 install.ps1")
    python = os.environ.get("BILIREAD_ASR_PYTHON", sys.executable)
    if python == sys.executable and not importlib.util.find_spec("vosk"):
        raise ContentError("asr_missing", "语音识别组件不完整，请重新运行 install.ps1")
    decoder = ffmpeg()
    with media_workspace() as tmp:
        media, wav = tmp / "audio.m4s", tmp / "audio.wav"
        await download_dash(client, bvid, page, "audio", media, progress=progress)
        if progress:
            progress.enter("decoding", DECODE_TIMEOUT)
        await process([decoder, "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
                       "-f", "mov", "-i", str(media), "-t", str(MAX_SECONDS), "-vn", "-ac", "1",
                       "-ar", "16000", "-c:a", "pcm_s16le", str(wav)], DECODE_TIMEOUT, "decode_failed")
        if progress:
            progress.enter("transcribing", ASR_TIMEOUT)
        raw = await process([python, str(Path(__file__).with_name("asr_worker.py")), str(model), str(wav)],
                            ASR_TIMEOUT, "asr_failed", on_audio=progress.audio if progress else None)
        rows = json.loads(raw)
        if not rows:
            raise ContentError("no_speech", "模型未识别出语音")
        return {"content_source": "local_asr", "model": "vosk", "language": "zh", "segments": rows}


def frame_mode(mode, count, timestamps, duration=None):
    """Validate before requesting metadata, then check the selected part's bounds."""
    if type(count) is not int or not 1 <= count <= 4:
        raise ContentError("invalid_options", "count 必须为 1–4")
    if mode is None:
        mode = "timestamp" if timestamps is not None else "uniform"
    if mode not in ("uniform", "scene", "timestamp"):
        raise ContentError("invalid_options", "mode 应为 uniform、scene 或 timestamp")
    if mode == "timestamp":
        if (not isinstance(timestamps, list) or not 1 <= len(timestamps) <= 4
                or any(type(t) not in (int, float) or not 0 <= t < MAX_SECONDS
                       or round(t, 3) != t for t in timestamps)
                or len(set(timestamps)) != len(timestamps)):
            raise ContentError("invalid_options", "timestamps 需要 1–4 个不重复的非负秒数，最多三位小数，须小于 3600")
        if duration is not None and any(t >= duration for t in timestamps):
            raise ContentError("invalid_options", f"时间点须小于该分 P 时长 {duration} 秒")
    elif timestamps is not None:
        raise ContentError("invalid_options", "指定 timestamps 时请省略 mode 或使用 timestamp")
    return mode


PREVIEW_BYTES = 48 * 27
SCAN_LIMIT = 600


def scene_times(raw, step, count):
    """Pick distinct, settled shots from a bounded grayscale preview."""
    if not raw or len(raw) % PREVIEW_BYTES:
        raise ContentError("scene_failed", "未得到完整的场景预览")
    samples = [raw[i:i+PREVIEW_BYTES] for i in range(0, len(raw), PREVIEW_BYTES)]

    def difference(a, b):
        return sum(abs(x-y) for x, y in zip(a, b)) / PREVIEW_BYTES

    # Require the change to persist across two samples, ignoring one-frame flashes.
    changes = [0] + [difference(a, b) for a, b in zip(samples, samples[1:])]
    cuts = [0]
    for i in range(1, len(samples)-1):
        if (i - cuts[-1] >= 2 and changes[i] >= 14
                and changes[i+1] < 0.7 * changes[i]
                and difference(samples[i-2], samples[i]) >= 7
                and difference(samples[i-1], samples[i+1]) >= 12):
            cuts.append(i)

    candidates = []
    for start, stop in zip(cuts, cuts[1:] + [len(samples)]):
        # Avoid transition frames. Prefer still frames near the shot midpoint.
        mid = (start + stop) // 2
        best = min(range(min(start+1, stop-1), stop),
                   key=lambda i: changes[i] + 8 * abs(i-mid) / (stop-start))
        if max(samples[best])-min(samples[best]) >= 12:
            candidates.append(best)
    if not candidates:
        return [0]
    # Spread picks out in time and suppress near-identical slides.
    selected = [candidates[0]]
    while len(selected) < count and candidates:
        last = samples[selected[-1]]
        candidates = [i for i in candidates if difference(samples[i], last) >= 7]
        if candidates:
            selected.append(max(candidates, key=lambda i: min(abs(i-j) for j in selected)))
    return [i * step for i in sorted(selected)]


async def scan_scenes(decoder, media, duration, count):
    step = max(1, math.ceil(duration * 2 / SCAN_LIMIT)) / 2
    # Long videos decode only keyframes. Limit both output bytes and CPU concurrency.
    skip = ["-skip_frame", "nokey"] if duration > 300 else []
    raw = await process([decoder, "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
                         "-threads", "1", "-filter_threads", "1", *skip, "-f", "mov", "-i", str(media),
                         "-an", "-sn", "-dn", "-t", str(duration), "-frames:v", str(SCAN_LIMIT),
                         "-vf", f"fps=2/{int(step*2)}:start_time=0:round=up,scale=48:27:flags=area,format=gray",
                         "-threads", "1", "-f", "rawvideo", "pipe:1"], 15, "scene_failed")
    return scene_times(raw, step, count)


async def extract_frames(client, bvid, page, count, *, mode=None, timestamps=None):
    duration = page.duration_seconds
    mode = frame_mode(mode, count, timestamps, duration)
    # Uniform targets are known before fetching media. Keep the original whole
    # seconds and collapse repeats for very short videos.
    times = timestamps
    if mode == "uniform":
        times = list(dict.fromkeys(i * duration // count for i in range(count)))
    decoder = ffmpeg()
    frames = []
    with media_workspace() as tmp:
        media = tmp / "video.m4s"
        fragments = await download_dash(client, bvid, page, "video", media, timestamps=times)
        if mode == "scene":
            times = await scan_scenes(decoder, media, duration, count)
        for index, at in enumerate(times):
            image = tmp / f"{index}.jpg"
            # Isolated fragments keep their original presentation timestamps.
            seek = ["-copyts"] if fragments else ["-ss", str(at)]
            select = ""
            if fragments:
                # -copyts retains the original track clock, unlike -ss.
                target = at + fragments.origin
                # The last frame may still be on screen at the requested time.
                # Only let a nearby frame reach tpad. It repeats the final image
                # at EOF only, so a real frame at/after the target always wins.
                earliest = max(0, target - FRAGMENT_TOLERANCE)
                select = (f"select=gte(t\\,{earliest:.9f}),"
                          "tpad=stop_mode=clone:stop_duration=1,"
                          f"select=gte(t\\,{target:.9f}),")
            source = fragments[at] if fragments else media
            await process([decoder, "-nostdin", "-v", "error", *seek, "-protocol_whitelist",
                           "file,pipe", "-threads", "1", "-filter_threads", "1", "-f", "mov", "-i", str(source),
                           "-frames:v", "1", "-vf", select + "scale=640:360:force_original_aspect_ratio=decrease",
                           "-threads", "1", "-q:v", "5", str(image)],
                          30, "frame_failed")
            if not image.exists() or not 0 < image.stat().st_size <= 160000:
                raise ContentError("frame_failed", f"{at} 秒未得到可用 JPEG，请换用稍早的时间点")
            frames.append((at, image.read_bytes()))
    return frames
