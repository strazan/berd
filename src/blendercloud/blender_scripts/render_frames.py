import argparse
import json
import sys
from pathlib import Path

import bpy
from gpu import platform as gpu_platform

FRAME_MARKER = "blendercloud-frame "
DEVICE_MARKER = "blendercloud-device "
GPU_BACKENDS = ("METAL", "OPTIX", "CUDA")
GPU_COMPUTE = "GPU"
CPU = "CPU"
DRAWN_IN_SOFTWARE = "SOFTWARE"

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


def listed_by(preferences: bpy.types.AddonPreferences, backend: str) -> str:
    names = [f'"{gpu.name}"' for gpu in gpus_of(preferences, backend)]
    return f"{backend} lists {', '.join(names) or 'no GPU'}"


def take_the_gpus_of(preferences: bpy.types.AddonPreferences, backend: str) -> None:
    gpus = gpus_of(preferences, backend)
    if not gpus:
        others = [other for other in GPU_BACKENDS if other != backend]
        sys.exit(
            f"The job renders on a GPU with {backend}, and Blender finds no "
            f"{backend} device on this worker, so it renders nothing here. "
            f"{'; '.join(listed_by(preferences, other) for other in others)}."
        )
    preferences.compute_device_type = backend
    for gpu in gpus:
        gpu.use = True


def drawing_device() -> dict[str, str] | None:
    try:
        in_software = gpu_platform.device_type_get() == DRAWN_IN_SOFTWARE
        backend = gpu_platform.backend_type_get()
        return {
            "type": CPU if in_software else backend,
            "name": gpu_platform.renderer_get(),
        }
    except SystemError:
        return None


def options() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gpu-backend")
    parser.add_argument("blender_version")
    parser.add_argument("scene_file")
    parser.add_argument("output_directory")
    parser.add_argument("frames", nargs="*", type=int)
    return parser.parse_args(sys.argv[sys.argv.index("--") + 1 :])


def main() -> None:
    asked = options()
    running_version = ".".join(map(str, bpy.app.version))
    if running_version != asked.blender_version:
        sys.exit(
            f"The job needs Blender {asked.blender_version}, "
            f"this worker runs Blender {running_version}"
        )
    bpy.ops.wm.open_mainfile(filepath=asked.scene_file, use_scripts=False)
    scene = bpy.context.scene
    scene_device = scene.cycles.device if scene.render.engine == "CYCLES" else None
    preferences = bpy.context.preferences.addons["cycles"].preferences
    if scene_device and asked.gpu_backend:
        take_the_gpus_of(preferences, asked.gpu_backend)
        scene.cycles.device = GPU_COMPUTE
        scene.cycles.denoising_use_gpu = True
    elif scene_device == GPU_COMPUTE:
        enable_gpus(preferences)
    scene.render.image_settings.media_type = "IMAGE"
    scene.render.image_settings.file_format = "PNG"
    scene.render.use_file_extension = False
    for frame in asked.frames:
        path = str(Path(asked.output_directory) / f"{frame}.png")
        scene.frame_set(frame)
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        drew = None if scene_device else drawing_device()
        if drew:
            print(DEVICE_MARKER + json.dumps(drew), flush=True)
        rendered = {"frame": frame, "path": path, "scene_device": scene_device}
        print(FRAME_MARKER + json.dumps(rendered), flush=True)


if __name__ == "__main__":
    main()
