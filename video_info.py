"""匿名读取 B 站元数据。此模块可以独立于 MCP 使用。"""

import asyncio
from datetime import datetime, timezone
import logging
import re
import socket
from urllib.parse import urljoin, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from video import BVID, parse_video_id


API = "https://api.bilibili.com/x/web-interface/view"
SHORT = "https://b23.tv"
log = logging.getLogger(__name__)


class Page(BaseModel):
    model_config = ConfigDict(strict=True, json_schema_mode_override="serialization")
    number: int = Field(validation_alias="page", gt=0)
    cid: int = Field(gt=0)
    title: str = Field(validation_alias="part")
    duration_seconds: int = Field(validation_alias="duration", ge=0)


class Uploader(BaseModel):
    model_config = ConfigDict(strict=True, json_schema_mode_override="serialization")
    name: str | None = None
    uid: int | None = Field(default=None, validation_alias="mid", gt=0)


class VideoInfo(BaseModel):
    model_config = ConfigDict(strict=True, json_schema_mode_override="serialization")
    bvid: str = Field(pattern="^" + BVID + "$")
    title: str = Field(min_length=1)
    uploader: Uploader | None = Field(default=None, validation_alias="owner")
    description: str = Field(validation_alias="desc")
    duration_seconds: int = Field(validation_alias="duration", ge=0)
    cover_url: str = Field(validation_alias="pic", min_length=1)
    pages: list[Page] = Field(min_length=1)
    page_count: int = Field(validation_alias="videos", gt=0)


class Diagnostic(BaseModel):
    kind: str
    message: str


class ReadResult(BaseModel):
    # MCP 校验的是输出 JSON；输入端的 B 站字段别名仅用于解析。
    model_config = ConfigDict(json_schema_mode_override="serialization")
    ok: bool
    source: str | None
    read_at: datetime
    http_status: int | None = None
    api_code: int | None = None
    data: VideoInfo | None = None
    error: Diagnostic | None = None


class ReadFailure(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def check_http(response: httpx.Response) -> None:
    if response.is_success:
        return
    status = response.status_code
    kind = {401: "permission", 403: "http_forbidden", 407: "proxy",
            412: "http_precondition", 429: "rate_limited"}.get(status, "http_error")
    raise ReadFailure(kind, f"HTTP {status}；请求未获成功响应")


def parse_payload(payload: dict, identifier: str) -> VideoInfo:
    code = payload["code"]
    errors = {
        -404: ("not_found", "视频不存在或已移除"),
        62002: ("not_found", "稿件不可见或已移除"),
        62012: ("permission", "稿件仅对部分用户可见"),
        -101: ("login_required", "接口要求登录"),
        -102: ("permission", "账号访问受限"),
        -403: ("permission", "接口拒绝访问"),
        -352: ("risk_control", "请求被风控拦截"),
        -412: ("risk_control", "请求被限制"),
    }
    if code:
        raise ReadFailure(*errors.get(code, ("api_error", f"接口返回业务错误 {code}")))
    try:
        video = VideoInfo.model_validate(payload.get("data"))
    except ValidationError as exc:
        first = exc.errors(include_input=False, include_url=False)[0]
        field = ".".join(map(str, first["loc"])) or "data"
        raise ReadFailure("invalid_data", f"字段缺失或格式异常：{field}") from None
    if video.page_count != len(video.pages):
        raise ReadFailure("invalid_data", "videos 与 pages 数量不一致")
    if identifier.startswith("BV") and video.bvid != identifier:
        raise ReadFailure("invalid_data", "响应 BV 号与请求不一致")
    if identifier.startswith("av") and payload["data"].get("aid") != int(identifier[2:]):
        raise ReadFailure("invalid_data", "响应 aid 与请求不一致")
    return video


def network_error(exc: httpx.RequestError) -> Diagnostic:
    if isinstance(exc, httpx.TimeoutException):
        return Diagnostic(kind="timeout", message=f"网络请求超时（{type(exc).__name__}）")
    if isinstance(exc, httpx.ProxyError):
        return Diagnostic(kind="proxy", message="代理连接失败")
    cause = exc
    while cause is not None:
        if isinstance(cause, socket.gaierror):
            return Diagnostic(kind="dns", message=f"域名解析失败（系统代码 {cause.errno}）")
        cause = cause.__cause__ or cause.__context__
    return Diagnostic(kind="network", message=f"网络传输失败（{type(exc).__name__}）")


async def read_video(url: str, client: httpx.AsyncClient, *, context: dict | None = None) -> ReadResult:
    source = None
    status = code = None
    video = error = None
    try:
        value = url.strip()
        parts = urlsplit(value)
        if parts.netloc.lower() == "b23.tv":
            if parts.scheme not in {"https", "http"} or not re.fullmatch(r"/[A-Za-z0-9]+/?", parts.path):
                raise ValueError
            source = SHORT
            # 仅取首跳响应头。解析目标链接中的编号，无需访问目标页面。
            async with client.stream("GET", SHORT + parts.path, follow_redirects=False) as response:
                status = response.status_code
                if not response.has_redirect_location:
                    check_http(response)
                    raise ReadFailure("invalid_redirect", "短链接未返回视频跳转地址")
                value = urljoin(SHORT, response.headers["location"])
        identifier = parse_video_id(value)
        params = {"bvid": identifier} if identifier.startswith("BV") else {"aid": identifier[2:]}
        source, status = API, None
        response = await client.get(API, params=params, follow_redirects=False)
        status = response.status_code
        try:
            payload = response.json()
        except (ValueError, UnicodeError):
            payload = None
        if isinstance(payload, dict) and type(payload.get("code")) is int:
            code = payload["code"]
        check_http(response)
        if code is None:
            raise ReadFailure("invalid_response", "响应缺少整数业务码或不是 JSON 对象")
        video = parse_payload(payload, identifier)
        if context is not None:
            data = payload["data"]
            subtitle = data.get("subtitle")
            tracks = subtitle.get("list") if isinstance(subtitle, dict) else None
            context.update(url=value, cid=data.get("cid"), aid=data.get("aid"),
                           tracks=tracks if isinstance(tracks, list) else [])
    except ReadFailure as exc:
        error = Diagnostic(kind=exc.kind, message=str(exc))
    except ValueError:
        error = Diagnostic(kind="invalid_url", message="需要视频编号或支持的 B 站视频链接")
    except httpx.RequestError as exc:
        error = network_error(exc)
    if error:
        log.warning("video_info source=%s http=%s api=%s kind=%s", source, status, code, error.kind)
    return ReadResult(ok=error is None, source=source, read_at=datetime.now(timezone.utc),
                      http_status=status, api_code=code, data=video, error=error)


async def get_video_info(url: str) -> ReadResult:
    """匿名读取 B 站视频标题、UP 主、简介、时长、封面和全部分 P；检查 ok 或 error。"""
    async with httpx.AsyncClient(timeout=10, headers={"User-Agent": "BiliRead/0.2",
                                                     "Referer": "https://www.bilibili.com/"}) as client:
        return await read_video(url, client)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=get_video_info.__doc__)
    parser.add_argument("url")
    result = asyncio.run(get_video_info(parser.parse_args().url))
    print(result.model_dump_json(indent=2))
    raise SystemExit(0 if result.ok else 1)
