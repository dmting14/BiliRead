# BiliRead

BiliRead 是一个在 Windows 上运行的轻量 MCP 工具，供支持本地工具的聊天读取 B 站视频信息、字幕和指定片段的画面。内容的理解、总结和问答交给当前聊天。

偶尔查一条视频，临时写个脚本可能就够了。如果你经常要查字幕、核对教程里的操作，或者在不同对话里反复用到这些功能，BiliRead 可以让你复用同一套脚本和依赖，少花些时间在配置环境和调试上。

项目希望把常用的读取操作做得稳定一些，也尽量减少本机开销。

- **查字幕**时不抽帧。读过的字幕和转写结果会在本地短期缓存，方便继续追问。
- **核对画面**时可以指定时间。视频支持分段读取时，只下载索引和对应片段，每次最多返回 4 张图。
- **中文语音转写**是可选项。只需要字幕和画面时，安装时加上 `-SkipASR` 就能跳过语音模型。

能读到哪些内容取决于平台允许匿名访问的范围，有时只能取得标题和简介。工具无需 B 站密码、Cookie 或额外的 OpenAI API Key。

## 我的聊天能用吗？

当前聊天需要允许调用本地 MCP 工具。在本项目测试的 Windows 桌面环境中，Work 和 Codex 都能调用 BiliRead，普通 Chat 中没有发现这个工具。实际可用性取决于客户端版本和工作区权限。

## Windows 安装

### 1. 安装 Python，让电脑能运行 BiliRead

打开 **开始** 菜单，搜索并打开 **Windows PowerShell**。复制下面这行，按回车：

```powershell
py -3 -c "import sys, struct; print(sys.version.split()[0], struct.calcsize('P') * 8)"
```

如果看到类似 `3.14.4 64`，表示版本是 3.14.4、位数是 64。已有 64 位 Python 3.10 或更高版本可继续下一步。第一次安装建议选本项目实际使用过的 **Python 3.14 系列（64 位）**。

如果提示找不到 `py`，或版本、位数不符，打开 [Python 官方 Windows 下载页](https://www.python.org/downloads/windows/)，在 **Stable Releases** 下找到 **Python 3.14.x → Windows installer (64-bit)**。运行安装程序，保留 Python Launcher（`py`）选项并完成安装。重新打开 PowerShell，再运行上面的检查命令。

### 2. 安装 Codex 命令行工具，让安装程序能注册插件

在 PowerShell 中逐行运行：

```powershell
codex --version
codex plugin --help
```

第一行应显示 Codex 版本号，第二行应列出 `add`、`marketplace` 等插件命令。如果两项都正常，可跳到第 3 步。

如果找不到 `codex`，打开 [OpenAI 官方 Codex CLI 安装页](https://developers.openai.com/codex/cli/)，找到 **Install Codex**，选择 **Windows**，把页面给出的 Windows 安装命令复制到 PowerShell 运行。如果能显示版本号却没有 `plugin` 命令，按同一页的 **Update Codex** 更新。完成后重新打开 PowerShell，再检查一次。

### 3. 下载并安装 BiliRead

1. 在仓库主页点绿色的 **Code → Download ZIP**。下载完成后，右键 ZIP，选择 **全部提取**，放到一个打算长期保留的文件夹。插件会记住这个位置。
2. 打开解压后的文件夹，直到看到 `install.ps1`。在资源管理器的**地址栏**输入 `powershell` 并回车。按需要选择下表中的一条命令运行。

   | 需要的功能 | 安装命令 | 额外下载 |
   |---|---|---|
   | 视频信息和字幕 | `.\install.ps1 -SubtitlesOnly` | 仅基础依赖 |
   | 再加上抽帧 | `.\install.ps1 -SkipASR` | 本机没有可用的 FFmpeg 时安装解码包 |
   | 再加上本地中文语音转写 | `.\install.ps1` | 解码和语音组件、约 44 MB 的中文语音模型 |

3. 看到 `Base installation complete` 后，退出并重新打开桌面应用。

跳过安装会保留已有组件。如果已安装语音组件，想关闭自动转写，可在 MCP 服务的环境变量中设置 `BILIREAD_ASR=0` 并重启服务。

从旧版升级时，请在原安装位置更新整套源码，再重启本地服务并打开新对话。已有抽帧功能的用户无需安装新的依赖。

### 4. 确认当前聊天能调用插件

回到 **Work 或 Codex** 聊天，粘贴一个 B 站视频链接，并说“请实际调用 BiliRead，告诉我这个视频的标题和时长”。看到 BiliRead 工具调用记录，且标题和时长与视频相符，就可以在同一个聊天里继续提问。如果聊天提示找不到工具，先确认聊天模式，再到客户端的本地工具设置中查看是否已启用 `biliread`。

<details>
<summary>我的客户端支持手动添加本地 MCP 服务，可以跳过 Codex 命令行工具吗？</summary>

可以。完成第 1 步后，按第 3 步下载并解压。把安装命令换成 `.\install.ps1 -SkipPlugin`。安装完成后，在同一个 PowerShell 窗口逐行运行：

```powershell
(Resolve-Path .\.venv\Scripts\python.exe).Path
(Resolve-Path .\server.py).Path
```

打开客户端的 MCP 服务设置，添加本地服务，名称填 `biliread`，连接方式选 **STDIO**。把第一行输出的完整路径填入“命令”，第二行输出的完整路径填入“参数”。保存、重新打开桌面应用，再按第 4 步验证。

</details>

## 用法

把视频链接和问题一起发到聊天里。

> 请用 BiliRead 查一下这期教程的字幕，找出作者开始讲安装步骤的时间。

接着可以问“帮我看一下第 59 秒的画面，作者在终端里输入了什么？”遇到分集视频，也可以指定“只看第 2 集”。

BiliRead 会先找字幕。装有语音组件时，如果字幕不可读但有公开音频，它会尝试在本机转写中文讲话。转写可能听错专有名词。如果平台限制访问，有时只能读到标题和简介。

### 三种取图方法

| 可以直接对聊天说 | 对应的 `get_video_frames` 参数 |
|---|---|
| 看看第 50 秒、第 59 秒和 2 分 53 秒，核对屏幕上的命令。 | `timestamps=[50, 59, 173]` |
| 按场景变化挑最多 4 张不同画面，告诉我演示了哪些步骤。 | `mode="scene", count=4` |
| 均匀取 3 张图，快速看一下画面。 | `count=3`，默认均匀采样 |

时间从所选分 P 开头算，按输入顺序返回 1–4 个不同时间点。可以用小数秒，最多三位小数，需小于该分 P 时长。传入 `timestamps` 后由列表决定张数。图片标的是请求时间，实际帧受视频帧率影响。支持分段读取时只下载索引和对应的视频片段，多个时间点可共用片段。

只问字幕不会触发画面分析。场景模式需要读取低码率视频流，在本机用 FFmpeg 比较最多 600 张 48×27 灰度小图。超过 5 分钟的视频仅解码关键帧做预览。结果会尽量避开闪屏和重复画面，静态视频可能只返回一张。短暂出现的文字或细小界面变化可能漏掉，已知时间时建议直接指定。只有最终选中的 JPEG 和时间标记会交给聊天。

每个分 P 最长处理 60 分钟，单次媒体下载上限 64 MiB。场景预览限时 15 秒，超时可改用指定时间或均匀取图。

### 本地验证

在安装目录用 `.\.venv\Scripts\python.exe -m unittest discover -s tests -v` 运行离线测试。装有 FFmpeg 时也会验证合成视频的实际抽帧。要用自己的公开视频测试，可将下面的 BV 号替换为视频编号。

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/probe.py BV1bT17zhEk3 --scene --count 4
.\.venv\Scripts\python.exe -X utf8 scripts/probe.py BV1bT17zhEk3 --timestamps 50 59 173
```

## 来源与许可

标题、作者、字幕和画面来自哔哩哔哩上的相应视频。启用本地语音识别时，转写文字由 Vosk 根据音频生成。总结由当前聊天生成。

工具源码采用 [MIT 许可证](LICENSE)。实际使用的开源软件、参考过的视频工具及其用途列在[开源来源说明](THIRD_PARTY.md)中。
