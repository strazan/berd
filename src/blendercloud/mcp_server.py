import asyncio

from mcp.server.fastmcp import FastMCP, Image
from mcp.types import ToolAnnotations

from blendercloud.core.look import Mode
from blendercloud.core.look import look as look_at_blender

LOOK_DESCRIPTION = (
    "Image of the scene that is open in Blender. Changes nothing in the scene.\n"
    'mode "viewport": the 3D viewport as it is drawn now. Fast. '
    "For layout and geometry. Needs a Blender with a window.\n"
    'mode "render": a preview render through the scene camera with Cycles, '
    "at half resolution and few samples. Takes seconds. For lighting and materials."
)

server = FastMCP("blendercloud")


@server.tool(
    description=LOOK_DESCRIPTION,
    annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
)
async def look(mode: Mode) -> Image:
    seen = await asyncio.to_thread(look_at_blender, mode)
    return Image(data=seen.image, format="jpeg")


def run() -> None:
    server.run(transport="stdio")
