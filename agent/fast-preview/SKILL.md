---
name: fast-preview
description: Check your own work in Blender with a preview render that takes seconds instead of a full render. Use whenever you work in Blender through MCP and need to see the scene.
---

# Fast previews in Blender

When working in Blender through MCP:

- To check layout, geometry, lighting or materials, call `render_preview()` and open the image it writes.
- Never run a full-resolution or full-sample render to check your own work.
- Final frames are rendered only when the user asks for them.

`render_preview()` renders the open scene through its camera with Cycles at half resolution and 32 samples, denoised, capped at 10 seconds, on the GPU when the machine has one. It writes a JPEG, puts back every setting it changed, and returns the image path, the seconds it took and the device it rendered on.

Define it once per Blender session by running this code through the Blender MCP server's tool that runs Python:

```python
import os
import tempfile
import time
from pathlib import Path

import bpy

GPU_BACKENDS = ("OPTIX", "CUDA", "METAL")
DEFAULT_PATH = Path(tempfile.gettempdir()) / "blendercloud-previews" / "latest.jpg"
JPEG_QUALITY = 85

SavedSettings = list[tuple[bpy.types.bpy_struct, bpy.types.Property, object]]


def read(settings: bpy.types.bpy_struct, prop: bpy.types.Property) -> object:
    value = getattr(settings, prop.identifier)
    return tuple(value) if getattr(prop, "is_array", False) else value


def snapshot(settings: bpy.types.bpy_struct) -> SavedSettings:
    saved = []
    for prop in settings.bl_rna.properties:
        if prop.identifier == "rna_type":
            continue
        if prop.type == "POINTER":
            nested = getattr(settings, prop.identifier)
            if nested is not None and not isinstance(nested, bpy.types.ID):
                saved += snapshot(nested)
        elif prop.type != "COLLECTION" and not prop.is_readonly:
            value = read(settings, prop)
            if not (prop.type == "ENUM" and value == ""):
                saved.append((settings, prop, value))
    return saved


def restore(saved: SavedSettings) -> None:
    for settings, prop, value in saved:
        if read(settings, prop) != value:
            setattr(settings, prop.identifier, value)


def pick_device(preferences: bpy.types.AddonPreferences) -> str:
    if preferences.has_active_device():
        return preferences.compute_device_type
    if preferences.compute_device_type == "NONE":
        for backend in GPU_BACKENDS:
            devices = preferences.get_devices_for_type(backend)
            if any(device.use and device.type == backend for device in devices):
                return backend
    return "CPU"


def render_preview(
    path: str | os.PathLike[str] | None = None,
    *,
    samples: int = 32,
    percent: int = 50,
    time_limit: float = 10.0,
) -> dict[str, str | float]:
    scene = bpy.context.scene
    render, image, cycles = scene.render, scene.render.image_settings, scene.cycles
    preferences = bpy.context.preferences.addons["cycles"].preferences
    device = pick_device(preferences)
    saved = snapshot(render) + snapshot(cycles) + snapshot(preferences)
    target = Path(path or DEFAULT_PATH)
    partial = target.with_name(f".{target.name}.{os.getpid()}.part")
    started = time.perf_counter()
    try:
        if device not in {"CPU", preferences.compute_device_type}:
            preferences.compute_device_type = device
        render.engine = "CYCLES"
        cycles.device = "CPU" if device == "CPU" else "GPU"
        cycles.samples = samples
        cycles.time_limit = time_limit
        cycles.use_adaptive_sampling = False
        cycles.use_denoising = True
        render.resolution_percentage = percent
        if hasattr(image, "media_type"):
            image.media_type = "IMAGE"
        image.file_format = "JPEG"
        image.quality = JPEG_QUALITY
        render.use_file_extension = False
        render.filepath = str(partial)
        bpy.ops.render.render(write_still=True)
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
        restore(saved)
    return {
        "path": str(target),
        "seconds": round(time.perf_counter() - started, 2),
        "device": device,
    }


bpy.app.driver_namespace["render_preview"] = render_preview
```

Each check is then this call through the same tool:

```python
import bpy

result = bpy.app.driver_namespace["render_preview"]()
print(result)
```

Open the image at `result["path"]`. A `KeyError` means Blender has restarted or opened another file since the definition ran: run the definition again.

For a quicker or a closer look, pass `samples`, `percent` or `time_limit`, as in `render_preview(samples=8, percent=25)`.
