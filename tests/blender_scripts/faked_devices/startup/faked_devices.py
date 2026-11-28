import json
import os
from pathlib import Path

import _cycles
import bpy
from gpu import platform

MACHINE = json.loads(os.environ["BLENDERCLOUD_TEST_MACHINE"])
EVERY_BACKEND = (True, True, True, True, True, True)
CPU = ("CPU of the tests", "CPU", "CPU", False, False, True, False, True)
asked_for = []


def available_devices(backend: str) -> tuple[tuple[object, ...], ...]:
    asked_for.append(backend)
    gpus = [
        (name, kind, device_id, False, False, True, False, True)
        for name, kind, device_id in MACHINE["gpus"]
        if kind == backend
    ]
    return (*gpus, CPU)


def cycles_preferences() -> bpy.types.AddonPreferences:
    return bpy.context.preferences.addons["cycles"].preferences


@bpy.app.handlers.persistent
def start_from_the_preferences_of_the_test(*_: object) -> None:
    preferences, held = cycles_preferences(), MACHINE["preferences"]
    if not preferences.devices:
        preferences.compute_device_type = held["compute_device_type"]
        for name, kind, device_id, use in held["devices"]:
            entry = preferences.devices.add()
            entry.name, entry.type, entry.id, entry.use = name, kind, device_id, use


@bpy.app.handlers.persistent
def tell_what_cycles_is_given(scene: bpy.types.Scene, *_: object) -> None:
    preferences = cycles_preferences()
    given = {
        "scene_device": scene.cycles.device,
        "denoises_on_the_gpu": scene.cycles.denoising_use_gpu,
        "compute_device_type": preferences.compute_device_type,
        "devices": [
            [device.name, device.type, device.use] for device in preferences.devices
        ],
        "asked_for": asked_for,
    }
    with Path(MACHINE["seen"]).open("a") as seen:
        seen.write(json.dumps(given) + "\n")


def draw_as_the_test_says(kind: str, backend: str, renderer: str) -> None:
    platform.device_type_get = lambda: kind
    platform.backend_type_get = lambda: backend
    platform.renderer_get = lambda: renderer


def register() -> None:
    if "draws_with" in MACHINE:
        draw_as_the_test_says(*MACHINE["draws_with"])
    _cycles.available_devices = available_devices
    _cycles.get_device_types = lambda: EVERY_BACKEND
    bpy.app.handlers.load_post.append(start_from_the_preferences_of_the_test)
    bpy.app.handlers.render_pre.append(tell_what_cycles_is_given)
