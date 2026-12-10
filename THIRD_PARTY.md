# 开源来源说明

BiliRead 的源码使用 [MIT 许可证](LICENSE)。以下依赖通过安装脚本获取，各自保留上游的许可证。仓库中不附带第三方软件包、FFmpeg 可执行文件或语音模型。

## 工具实际使用的软件

| 软件 | 用在什么地方 | 上游与许可 |
|---|---|---|
| MCP Python SDK | 让聊天客户端调用本机工具，接收文字和图片 | [项目及 MIT 许可证](https://github.com/modelcontextprotocol/python-sdk) |
| HTTPX | 请求视频信息、字幕和媒体文件 | [BSD-3-Clause](https://github.com/encode/httpx/blob/master/LICENSE.md) |
| Pydantic | 检查视频信息的字段和类型 | [MIT](https://github.com/pydantic/pydantic/blob/main/LICENSE) |
| Vosk 和中文模型 small-cn-0.22（可选） | 在本机把中文语音转成文字 | [识别引擎](https://github.com/alphacep/vosk-api)和[该模型](https://alphacephei.com/vosk/models)均标为 Apache-2.0 |
| FFmpeg、imageio-ffmpeg（可选） | 解码音频、提取画面；后者提供可供 Python 调用的 FFmpeg | [imageio-ffmpeg 使用 BSD-2-Clause](https://github.com/imageio/imageio-ffmpeg)；[FFmpeg 的许可取决于具体构建](https://ffmpeg.org/legal.html) |

## 参考过的项目

以下项目为接口和功能设计提供了参考。它们不在 BiliRead 的运行依赖中。

- B 站视频信息、字幕和播放地址的读取方式：[Bilibili-Agent-mcp](https://github.com/Gsxcheng/Bilibili-Agent-mcp)、[dsh-bilibili](https://github.com/CZX2244/dsh-bilibili)、[yt-dlp 的哔哩哔哩提取器](https://github.com/yt-dlp/yt-dlp/blob/master/yt_dlp/extractor/bilibili.py)。也查阅了 Python 项目 [bilibili-api](https://github.com/Nemo2011/bilibili-api)。
- 在聊天中读取长字幕、按需使用本地语音识别的设计参考：[bilibili-mcp](https://github.com/XZXZZX-Ai/bilibili-mcp)、[bilibili-video-summarizer](https://github.com/starliliko/bilibili-video-summarizer)。
