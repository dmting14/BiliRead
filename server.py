"""由 MCP 客户端通过 stdio 启动。"""

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from video import echo_video_url
from video_info import get_video_info
from media_temp import cleanup_media
from content import get_transcript_segment, get_video_content, get_video_frames, get_video_transcript
import logging


server = FastMCP("BiliRead")
logging.getLogger("httpx").setLevel(logging.WARNING)
server.tool(annotations=ToolAnnotations(readOnlyHint=True))(echo_video_url)
server.tool(annotations=ToolAnnotations(readOnlyHint=True))(get_video_info)
server.tool(annotations=ToolAnnotations(readOnlyHint=True))(get_video_content)
server.tool(annotations=ToolAnnotations(readOnlyHint=True))(get_video_transcript)
server.tool(annotations=ToolAnnotations(readOnlyHint=True))(get_transcript_segment)
server.tool(annotations=ToolAnnotations(readOnlyHint=True), structured_output=False)(get_video_frames)

if __name__ == "__main__":
    cleanup_media()
    server.run(transport="stdio")
