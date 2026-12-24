"""Exercise the real stdio server. Never print complete signed URLs or image data."""
import argparse
import base64
import asyncio
import json
import os
from pathlib import Path
import sys
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("urls", nargs="+")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--frames", action="store_true")
    group.add_argument("--scene", action="store_true")
    group.add_argument("--timestamps", type=float, nargs="+")
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--force-asr", action="store_true")
    args = parser.parse_args()
    params = StdioServerParameters(command=sys.executable, args=[str(Path(__file__).resolve().parents[1] / "server.py")],
                                   env={k: v for k, v in os.environ.items() if k.startswith("BILIREAD_")})
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        for url in args.urls:
            started = time.monotonic()
            if args.frames or args.scene or args.timestamps:
                options = {"url": url, "count": args.count}
                if args.scene:
                    options["mode"] = "scene"
                if args.timestamps:
                    options["timestamps"] = args.timestamps
                response = await session.call_tool("get_video_frames", options)
                items = []
                for c in response.content:
                    if c.type == "text":
                        items.append(c.text)
                    else:
                        raw = base64.b64decode(c.data, validate=True)
                        assert c.mimeType == "image/jpeg" and raw.startswith(b"\xff\xd8") and raw.endswith(b"\xff\xd9")
                        items.append(len(raw))
                print(json.dumps({"items": items, "seconds": round(time.monotonic()-started, 2)},
                                 ensure_ascii=False), flush=True)
                continue
            response = await session.call_tool("get_video_content", {"url": url, "limit": 1,
                                                                     "force_asr": args.force_asr})
            data = response.structuredContent or {}
            meta = data.pop("metadata", {})
            while data.get("status") == "processing" and time.monotonic()-started < 1300:
                print(json.dumps({k: data[k] for k in (
                    "stage", "elapsed_seconds", "stage_elapsed_seconds", "seconds_since_update",
                    "downloaded_bytes", "audio_processed_seconds", "audio_total_seconds", "audio_percent"
                ) if k in data}), flush=True)
                response = await session.call_tool("get_transcript_segment", data["next_args"])
                data = response.structuredContent or {}
            print(json.dumps({"input": url, "pages": meta.get("page_count"), "mcp_error": response.isError,
                              "seconds": round(time.monotonic()-started, 2), **data}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
