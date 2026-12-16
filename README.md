# BiliRead

把 B 站链接发给支持本地工具的聊天，可以问“视频主要讲了什么”，也可以追问“第 59 秒，作者在终端里输入了什么？”

BiliRead 在 Windows 上读取视频信息、带时间的字幕和按需选取的画面，也可在本机转写中文语音。当前聊天负责识别画面、总结和回答问题。使用时无需提供 B 站密码、Cookie 或额外的 OpenAI API Key。

## 我的聊天能用吗？

在本项目测试的 Windows 桌面环境中，**Work 和 Codex** 聊天都成功调用过 BiliRead；**普通 Chat** 中没有发现这个工具。其他账号的可用性取决于客户端版本和工作区权限。仅安装桌面应用还不够：电脑需要能运行 BiliRead，当前聊天也需要允许调用本地工具。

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
2. 打开解压后的文件夹，直到看到 `install.ps1`。在资源管理器的**地址栏**输入 `powershell` 并回车，在打开的窗口运行：

   ```powershell
   .\install.ps1
   ```

3. 等待下载完成。脚本会安装依赖、下载约 44 MB 的中文语音模型并注册插件。看到 `Base installation complete` 后，退出并重新打开桌面应用。

想轻量安装，可以在第 2 步改用 `.\install.ps1 -SkipASR`。它保留字幕和抽帧，优先使用本机 FFmpeg，找不到时才安装解码包。只需要视频信息和字幕可用 `.\install.ps1 -SubtitlesOnly`。这两个选项只跳过安装，不卸载已有组件。已有完整安装想关闭自动转写，可在 MCP 服务的环境变量中设置 `BILIREAD_ASR=0` 并重启服务。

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

复制一个视频链接，和问题一起发到聊天里。例如：

> 请用 BiliRead 读这个视频，告诉我它主要讲了什么，并标出关键内容出现的时间。（在这里粘贴链接）

接着可以问“第二点在几分几秒？展开讲讲”，也可以发另一个链接，让它比较两个视频。遇到分成多集的视频，可以直接说“只总结第 2 集”。

BiliRead 会先找字幕。装有语音组件时，如果字幕不可读但有公开音频，它会尝试在本机转写中文讲话。转写可能听错专有名词。如果平台限制访问，有时只能读到标题和简介。

### 1.1.0 的三种取图方法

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

标题、作者、字幕和画面来自哔哩哔哩上的相应视频；启用本地语音识别时，转写文字由 Vosk 根据音频生成。总结由当前聊天生成。

工具源码采用 [MIT 许可证](LICENSE)。实际使用的开源软件、参考过的视频工具及其用途列在[开源来源说明](THIRD_PARTY.md)中。
