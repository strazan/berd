import hashlib
import json
import os
import platform
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import bpy

GPU_BACKENDS = ("OPTIX", "CUDA", "METAL")
DEFAULT_PATH = Path(tempfile.gettempdir()) / "blendercloud-previews" / "latest.jpg"
JPEG_QUALITY = 85
# Cycles keeps the kernels it compiles under the same folder, so both are lost together.
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
WARM_UP_FOLDER = CACHE / "blendercloud" / "gpu-warm-up"
WARM_UP_RETRY_SECONDS = 15 * 60
WARM_UP_LIMIT_SECONDS = 60 * 60
WARM_UP_SIZE = 64
WARMING, READY, FAILED = "warming", "ready", "failed"
NVIDIA_DRIVER = Path("/proc/driver/nvidia/version")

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


def driver_version() -> str:
    try:
        return NVIDIA_DRIVER.read_text()
    except OSError:
        return ""


def gpu_settings(
    preferences: bpy.types.AddonPreferences, saved: SavedSettings, backend: str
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
        "preferences": {
            prop.identifier: value
            for owner, prop, value in saved
            if owner == preferences
        },
        "devices": [
            [device.id, device.type, device.use]
            for device in preferences.get_devices_for_type(backend)
        ],
    }


def as_text(state: dict[str, object]) -> str:
    return json.dumps(state, indent=2, sort_keys=True, default=repr)


def state_file_of(settings: dict[str, object]) -> Path:
    name = hashlib.sha256(as_text(settings).encode()).hexdigest()[:16]
    return WARM_UP_FOLDER / f"{name}.json"


def write_state(state_file: Path, state: dict[str, object]) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    partial = state_file.with_name(f".{state_file.name}.{os.getpid()}.part")
    partial.write_text(as_text(state))
    partial.replace(state_file)


def start_warm_up(
    script: str | os.PathLike[str], state_file: Path, settings: dict[str, object]
) -> None:
    try:
        write_state(state_file, {**settings, "state": WARMING})
        second_blender = subprocess.Popen(
            [
                bpy.app.binary_path,
                "--background",
                "--factory-startup",
                "--python",
                os.fspath(script),
                "--",
                str(state_file),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        # A preview must not fail because its warm-up could not start.
        return
    threading.Thread(target=second_blender.wait, daemon=True).start()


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
    return age < WARM_UP_RETRY_SECONDS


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


def warm_up(state_file: str | os.PathLike[str]) -> None:
    limit = threading.Timer(WARM_UP_LIMIT_SECONDS, os._exit, args=[1])
    limit.daemon = True
    limit.start()
    state_file = Path(state_file)
    settings = json.loads(state_file.read_text())
    settings.pop("state")
    backend = settings["backend"]
    started = time.perf_counter()
    try:
        select_gpu(bpy.context.preferences.addons["cycles"].preferences, settings)
        render = bpy.context.scene.render
        render.resolution_x = render.resolution_y = WARM_UP_SIZE
        with tempfile.TemporaryDirectory() as folder:
            preview = render_preview(Path(folder) / "preview.jpg", samples=1)
        if preview["device"] != backend:
            raise RuntimeError(
                f"The second Blender rendered on {preview['device']}, not on {backend}."
            )
        outcome = {"state": READY}
    except Exception as error:
        outcome = {"state": FAILED, "error": f"{type(error).__name__}: {error}"}
    seconds = round(time.perf_counter() - started, 2)
    write_state(state_file, {**settings, **outcome, "seconds": seconds})


def render_preview(
    path: str | os.PathLike[str] | None = None,
    *,
    samples: int = 32,
    percent: int = 50,
    time_limit: float = 10.0,
    warm_up_script: str | os.PathLike[str] | None = None,
) -> dict[str, str | float]:
    scene = bpy.context.scene
    render, image, cycles = scene.render, scene.render.image_settings, scene.cycles
    preferences = bpy.context.preferences.addons["cycles"].preferences
    device = pick_device(preferences)
    saved_preferences = snapshot(preferences)
    if warm_up_script and device != "CPU":
        settings = gpu_settings(preferences, saved_preferences, device)
        state_file = state_file_of(settings)
        if not is_warm(state_file):
            if not tried_lately(state_file):
                start_warm_up(warm_up_script, state_file, settings)
            device = "CPU"
    saved = snapshot(render) + snapshot(cycles) + saved_preferences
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
