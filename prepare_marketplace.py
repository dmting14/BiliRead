"""为当前电脑生成带有正确绝对路径的本地插件目录。"""

import json
from pathlib import Path
import sys


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    marketplace = root / ".local-marketplace"
    plugin = marketplace / "plugins" / "biliread"
    write_json(plugin / ".codex-plugin" / "plugin.json", {
        "name": "biliread", "version": "1.2.0",
        "description": "读取 B 站字幕、可选中文转写与按时间或场景采样的画面", "mcpServers": "./.mcp.json",
    })
    write_json(plugin / ".mcp.json", {"mcpServers": {"biliread": {
        "command": sys.executable, "args": [str(root / "server.py")],
    }}})
    write_json(marketplace / ".agents" / "plugins" / "marketplace.json", {
        "name": "biliread-local", "interface": {"displayName": "BiliRead Local"},
        "plugins": [{
            "name": "biliread", "source": {"source": "local", "path": "./plugins/biliread"},
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
            "category": "Productivity",
        }],
    })
    print(marketplace)
