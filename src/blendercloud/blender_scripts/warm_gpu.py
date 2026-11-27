import hashlib
import json
import os
import platform
import runpy
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import bpy

SCRIPTS = Path(__file__).parent
PREVIEW_SCRIPT = SCRIPTS / "preview.py"
kernel_features = runpy.run_path(str(SCRIPTS / "kernel_features.py"))
features_of = kernel_features["features_of"]
combinations_of = kernel_features["combinations_of"]
add_features = kernel_features["add_features"]
# Cycles keeps the kernels it compiles under the same folder, so both are lost together.
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
STATE_FOLDER = CACHE / "blendercloud" / "gpu-warm-up"
RETRY_SECONDS = 15 * 60
LIMIT_SECONDS = 60 * 60
PREVIEW_SIZE = 64
WARMING, READY, FAILED = "warming", "ready", "failed"
KERNELS_AS_FILES = {"METAL": {"metalrt": "OFF"}}
NVIDIA_DRIVER = Path("/proc/driver/nvidia/version")


def driver_version() -> str:
    try:
        return NVIDIA_DRIVER.read_text()
    except OSError:
        return ""


def values_of(preferences: bpy.types.AddonPreferences) -> dict[str, object]:
    values = {}
    for prop in preferences.bl_rna.properties:
        # Only what the Cycles add-on declares: Blender's own bl_idname reads as noise.
        if not prop.is_runtime or prop.is_readonly or prop.type == "POINTER":
            continue
        value = getattr(preferences, prop.identifier)
        if not (prop.type == "ENUM" and value == ""):
            values[prop.identifier] = value
    return values


def gpu_settings(
    preferences: bpy.types.AddonPreferences, backend: str
) -> dict[str, object]:
    return {
        "backend": backend,
        "blender": [bpy.app.version_string, bpy.app.build_hash.decode()],
        "system": [
            platform.system(),
            platform.release(),
            platform.version(),
            platform.machine(),
            driver_version(),
        ],
        "preferences": values_of(preferences),
        "devices": [
            [device.id, device.type, device.use]
            for device in preferences.get_devices_for_type(backend)
        ],
    }


def kernel_set(settings: dict[str, object], features: list[str]) -> dict[str, object]:
    return {**settings, "features": features} if features else settings


def as_text(state: dict[str, object]) -> str:
    return json.dumps(state, indent=2, sort_keys=True, default=repr)


def state_file_of(kernels: dict[str, object]) -> Path:
    name = hashlib.sha256(as_text(kernels).encode()).hexdigest()[:16]
    return STATE_FOLDER / f"{name}.json"


def write_state(state_file: Path, state: dict[str, object]) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    partial = state_file.with_name(f".{state_file.name}.{os.getpid()}.part")
    partial.write_text(as_text(state))
    partial.replace(state_file)


def is_warm(state_file: Path) -> bool:
    try:
        return json.loads(state_file.read_text())["state"] == READY
    except (OSError, ValueError, KeyError, TypeError):
        return False


def tried_lately(state_file: Path) -> bool:
    try:
        age = abs(time.time() - state_file.stat().st_mtime)
    except OSError:
        return False
    return age < RETRY_SECONDS


def start_second_blender(state_file: Path, kernels: dict[str, object]) -> None:
    try:
        write_state(state_file, {**kernels, "state": WARMING})
        second_blender = subprocess.Popen(
            [
                bpy.app.binary_path,
                "--background",
                "--factory-startup",
                "--python",
                __file__,
                "--",
                str(state_file),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        # A preview must not fail because the warm-up could not start.
        return
    threading.Thread(target=second_blender.wait, daemon=True).start()


def kernels_for_a_look(
    scene: bpy.types.Scene, preferences: bpy.types.AddonPreferences, backend: str
) -> dict[str, object]:
    settings = gpu_settings(preferences, backend)
    settings["preferences"] |= KERNELS_AS_FILES.get(backend, {})
    return kernel_set(settings, features_of(scene, backend))


def warm_device(
    scene: bpy.types.Scene, preferences: bpy.types.AddonPreferences, backend: str
) -> str:
    kernels = kernels_for_a_look(scene, preferences, backend)
    state_file = state_file_of(kernels)
    if is_warm(state_file):
        for name, value in KERNELS_AS_FILES.get(backend, {}).items():
            setattr(preferences, name, value)
        return backend
    if not tried_lately(state_file):
        start_second_blender(state_file, kernels)
    return "CPU"


def select_gpu(
    preferences: bpy.types.AddonPreferences, settings: dict[str, object]
) -> None:
    for name, value in settings["preferences"].items():
        if getattr(preferences, name) != value:
            setattr(preferences, name, value)
    preferences.compute_device_type = settings["backend"]
    used = {(name, kind): use for name, kind, use in settings["devices"]}
    for device in preferences.get_devices_for_type(settings["backend"]):
        device.use = used.get((device.id, device.type), device.use)


def render_on_gpu(backend: str) -> None:
    render_preview = runpy.run_path(str(PREVIEW_SCRIPT))["render_preview"]
    with tempfile.TemporaryDirectory() as folder:
        preview = render_preview(Path(folder) / "preview.jpg", samples=1)
    if preview["device"] != backend:
        raise RuntimeError(
            f"The second Blender rendered on {preview['device']}, not on {backend}."
        )


def warm_up(state_file: Path) -> None:
    limit = threading.Timer(LIMIT_SECONDS, os._exit, args=[1])
    limit.daemon = True
    limit.start()
    asked = json.loads(state_file.read_text())
    asked.pop("state", None)
    features = asked.get("features", [])
    settings = {name: value for name, value in asked.items() if name != "features"}
    scene = bpy.context.scene
    kernels = asked
    started = time.perf_counter()
    try:
        select_gpu(bpy.context.preferences.addons["cycles"].preferences, settings)
        scene.render.resolution_x = scene.render.resolution_y = PREVIEW_SIZE
        switches = add_features(scene, features)
        # Smallest first, and what was asked for last: a look takes the GPU for a
        # scene only once every combination of its features has rendered on it.
        for combination in combinations_of(features):
            kernels = kernel_set(settings, combination)
            if is_warm(state_file_of(kernels)):
                continue
            write_state(state_file_of(kernels), {**kernels, "state": WARMING})
            started = time.perf_counter()
            for feature, switch in switches.items():
                switch(feature in combination)
            render_on_gpu(settings["backend"])
            seconds = round(time.perf_counter() - started, 2)
            ready = {**kernels, "state": READY, "seconds": seconds}
            write_state(state_file_of(kernels), ready)
    except Exception as error:
        seconds = round(time.perf_counter() - started, 2)
        outcome = {"state": FAILED, "error": f"{type(error).__name__}: {error}"}
        for failed in (kernels, asked):
            write_state(
                state_file_of(failed), {**failed, **outcome, "seconds": seconds}
            )


if __name__ == "__main__":
    warm_up(Path(sys.argv[sys.argv.index("--") + 1]))
