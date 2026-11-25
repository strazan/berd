import os
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import bpy
import gpu

DEFAULT_PATH = Path(tempfile.gettempdir()) / "blendercloud-previews" / "latest.jpg"
JPEG_QUALITY = 85
MAX_SIZE = 1024
IMAGE_NAME = ".blendercloud-viewport"
ENGINES_DRAWN_OFFSCREEN = {"BLENDER_EEVEE", "BLENDER_EEVEE_NEXT", "BLENDER_WORKBENCH"}

Viewport = tuple[bpy.types.Window, bpy.types.SpaceView3D, bpy.types.Region]


def viewports() -> Iterator[Viewport]:
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                for region in area.regions:
                    if region.type == "WINDOW" and min(region.width, region.height) > 1:
                        yield window, area.spaces.active, region


def draw(viewport: Viewport, width: int, height: int) -> gpu.types.Buffer:
    window, space, region = viewport
    offscreen = gpu.types.GPUOffScreen(width, height)
    try:
        offscreen.draw_view3d(
            window.scene,
            window.view_layer,
            space,
            region,
            region.data.view_matrix,
            region.data.window_matrix,
            do_color_management=True,
        )
        with offscreen.bind():
            framebuffer = gpu.state.active_framebuffer_get()
            return framebuffer.read_color(0, 0, width, height, 4, 0, "FLOAT")
    finally:
        offscreen.free()


def save(pixels: gpu.types.Buffer, width: int, height: int, target: Path) -> None:
    partial = target.with_name(f".{target.name}.{os.getpid()}.part")
    image = bpy.data.images.new(IMAGE_NAME, width, height)
    try:
        pixels.dimensions = width * height * 4
        image.pixels.foreach_set(pixels)
        image.file_format = "JPEG"
        image.filepath_raw = str(partial)
        image.save(quality=JPEG_QUALITY)
        partial.replace(target)
    finally:
        bpy.data.images.remove(image)
        partial.unlink(missing_ok=True)


def capture_viewport(
    path: str | os.PathLike[str] | None = None,
    *,
    max_size: int = MAX_SIZE,
) -> dict[str, str | float]:
    if bpy.app.background:
        raise RuntimeError("This Blender runs without a window and has no viewport.")
    viewport = max(viewports(), key=lambda v: v[2].width * v[2].height, default=None)
    if viewport is None:
        raise RuntimeError("No 3D viewport is open in this Blender.")
    window, space, region = viewport
    scale = min(1.0, max_size / max(region.width, region.height))
    width = max(1, round(region.width * scale))
    height = max(1, round(region.height * scale))
    shading = space.shading
    shown = shading.type
    rendered_elsewhere = window.scene.render.engine not in ENGINES_DRAWN_OFFSCREEN
    drawn = "SOLID" if shown == "RENDERED" and rendered_elsewhere else shown
    started = time.perf_counter()
    try:
        if drawn != shown:
            shading.type = drawn
        pixels = draw(viewport, width, height)
    finally:
        if drawn != shown:
            shading.type = shown
    target = Path(path or DEFAULT_PATH)
    save(pixels, width, height, target)
    return {
        "path": str(target),
        "seconds": round(time.perf_counter() - started, 2),
        "shading": drawn,
    }
