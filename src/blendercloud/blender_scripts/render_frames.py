import json
import sys
from pathlib import Path

import bpy

FRAME_MARKER = "blendercloud-frame "
GPU_BACKENDS = ("METAL", "OPTIX", "CUDA")

Devices = list[bpy.types.PropertyGroup]


def gpus_of(preferences: bpy.types.AddonPreferences, backend: str) -> Devices:
    devices = preferences.get_devices_for_type(backend)
    return [device for device in devices if device.type == backend]


def enable_gpus(preferences: bpy.types.AddonPreferences) -> None:
    configured = gpus_of(preferences, preferences.get_compute_device_type())
    if any(gpu.use for gpu in configured):
        return
    for backend in GPU_BACKENDS:
        gpus = gpus_of(preferences, backend)
        if gpus:
            preferences.compute_device_type = backend
            for gpu in gpus:
                gpu.use = True
            return


def main() -> None:
    blender_version, scene_file, output_directory, *frames = sys.argv[
        sys.argv.index("--") + 1 :
    ]
    running_version = ".".join(map(str, bpy.app.version))
    if running_version != blender_version:
        sys.exit(
            f"The job needs Blender {blender_version}, "
            f"this worker runs Blender {running_version}"
        )
    bpy.ops.wm.open_mainfile(filepath=scene_file, use_scripts=False)
    scene = bpy.context.scene
    scene_device = scene.cycles.device if scene.render.engine == "CYCLES" else None
    if scene_device == "GPU":
        enable_gpus(bpy.context.preferences.addons["cycles"].preferences)
    scene.render.image_settings.media_type = "IMAGE"
    scene.render.image_settings.file_format = "PNG"
    scene.render.use_file_extension = False
    for frame in map(int, frames):
        path = str(Path(output_directory) / f"{frame}.png")
        scene.frame_set(frame)
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        rendered = {"frame": frame, "path": path, "scene_device": scene_device}
        print(FRAME_MARKER + json.dumps(rendered), flush=True)


if __name__ == "__main__":
    main()
