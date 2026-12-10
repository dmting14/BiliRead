"""BiliRead 的纯 Python 核心。"""

import re
from urllib.parse import parse_qs, urlsplit


BVID = r"BV[A-Za-z0-9]{10}"
VIDEO_ID = rf"(?:{BVID}|av[1-9][0-9]{{0,18}})"
VIDEO_HOSTS = {"bilibili.com", "www.bilibili.com", "m.bilibili.com"}


def parse_video_id(value: str) -> str:
    """读取裸编号、视频地址或含明确视频编号的稍后再看地址。"""
    value = value.strip()
    if re.fullmatch(VIDEO_ID, value):
        return value
    parts = urlsplit(value)
    if parts.scheme in {"http", "https"} and parts.netloc.lower() in VIDEO_HOSTS:
        path = parts.path.rstrip("/")
        match = re.fullmatch(rf"/(?:video|medialist/play/watchlater)/({VIDEO_ID})", path)
        if match:
            return match[1]
        if path in {"/watchlater", "/list/watchlater", "/medialist/play/watchlater"}:
            query = parse_qs(parts.query)
            for bvid in query.get("bvid", []):
                if re.fullmatch(BVID, bvid):
                    return bvid
            for aid in query.get("aid", []):
                if re.fullmatch(r"[1-9][0-9]{0,18}", aid):
                    return "av" + aid
            match = re.fullmatch(rf"/?({VIDEO_ID})(?:/p[0-9]+)?/?", parts.fragment)
            if match:
                return match[1]
    raise ValueError("需要视频编号或包含视频编号的 B 站视频链接")


def echo_video_url(url: str) -> str:
    """从 B 站视频长链接中提取 BV 号并回显。"""
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or parts.netloc.lower() not in {
        "www.bilibili.com", "bilibili.com"
    }:
        raise ValueError("请输入 bilibili.com 的 HTTPS 视频长链接")
    match = re.fullmatch(rf"/video/({BVID})/?", parts.path)
    if match is None:
        raise ValueError("视频路径应为 /video/ 加 BV 号")
    return f"已收到视频链接，BV号：{match.group(1)}"
