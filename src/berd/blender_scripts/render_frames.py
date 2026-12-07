import argparse
import json
import sys
from pathlib import Path

import bpy
from gpu import platform as gpu_platform

FRAME_MARKER = "berd-frame "
DEVICE_MARKER = "berd-device "
GPU_BACKENDS = ("METAL", "OPTIX", "CUDA")
GPU_COMPUTE = "GPU"
CPU = "CPU"
DRAWN_IN_SOFTWARE = "SOFTWARE"
PASS = "use_pass_"
PASSES_UNDER_ANOTHER_NAME = (
    "denoising_store_passes",
    "pass_debug_sample_count",
    "pass_render_time",
)
THE_IMAGE = "use_pass_combined"
SETTING_OF_A_PASS = "use_pass_cryptomatte_accurate"
CHANGE_THE_IMAGE = (
    "use_pass_z",
    "use_pass_vector",
    "use_pass_environment",
    "use_pass_shadow_catcher",
)
STAY_AS_SET = (THE_IMAGE, SETTING_OF_A_PASS, *CHANGE_THE_IMAGE)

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


def frame_is_the_rendered_image(scene: bpy.types.Scene) -> bool:
    composited = scene.render.use_compositing and scene.compositing_node_group
    editor = scene.sequence_editor
    sequenced = scene.render.use_sequencer and editor and editor.strips
    return not composited and not sequenced


def is_left_out(setting: str) -> bool:
    is_a_pass = setting.startswith(PASS) or setting in PASSES_UNDER_ANOTHER_NAME
    return is_a_pass and setting not in STAY_AS_SET


def render_no_pass_but_the_image(scene: bpy.types.Scene) -> None:
    for layer in scene.view_layers:
        for settings in (layer, layer.cycles, layer.eevee):
            for held in settings.bl_rna.properties:
                name = held.identifier
                if is_left_out(name) and getattr(settings, name):
                    setattr(settings, name, False)
        for group in list(layer.lightgroups):
            layer.lightgroups.remove(group)
        for aov in list(layer.aovs):
            layer.aovs.remove(aov)


def render_with(scene: bpy.types.Scene, samples: int) -> None:
    """Has the scene render each frame with this number of samples.

    For Cycles it is the number of the scene, and of each view layer that has
    one of its own. The noise threshold and the time limit stay as they are.
    For EEVEE it is the number of its render samples.
    """
    if scene.render.engine == "CYCLES":
        scene.cycles.samples = samples
        for layer in scene.view_layers:
            if layer.samples:
                layer.samples = samples
    elif scene.render.engine == "BLENDER_EEVEE":
        scene.eevee.taa_render_samples = samples
    else:
        sys.exit(
            f"The job asks for {samples} samples, and its scene renders with "
            f"{scene.render.engine}, whose samples a job does not set."
        )


def options() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gpu-backend")
    parser.add_argument("--resolution", nargs=2, type=int, metavar=("WIDTH", "HEIGHT"))
    parser.add_argument("--samples", type=int)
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
    if asked.resolution:
        scene.render.resolution_x, scene.render.resolution_y = asked.resolution
        scene.render.resolution_percentage = 100
    if asked.samples:
        render_with(scene, asked.samples)
    scene.render.image_settings.media_type = "IMAGE"
    scene.render.image_settings.file_format = "PNG"
    scene.render.use_file_extension = False
    if frame_is_the_rendered_image(scene):
        render_no_pass_but_the_image(scene)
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
