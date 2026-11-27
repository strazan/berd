import runpy
from pathlib import Path

import bpy
from bpy.app.handlers import persistent

SCRIPTS = Path(__file__).resolve().parents[2]
LISTED_GPU = SCRIPTS / "listed_gpu.py"
HIDE_THE_GPUS = SCRIPTS / "no_gpu_of_this_machine" / "startup" / "hide_the_gpus.py"


# Blender loads this file at its start when BLENDER_SYSTEM_SCRIPTS names the folder
# above it. A Blender that this Blender starts inherits the variable, so the second
# Blender of a warm-up lists the same GPU. Cycles registers after this file, so the
# GPU is listed once the startup file is loaded.
@persistent
def list_a_gpu(*_: object) -> None:
    preferences = bpy.context.preferences.addons["cycles"].preferences
    if not getattr(type(preferences), "lists_a_gpu", False):
        runpy.run_path(str(LISTED_GPU))["list_a_gpu"](preferences)
        type(preferences).lists_a_gpu = True


def register() -> None:
    runpy.run_path(str(HIDE_THE_GPUS))["register"]()
    bpy.app.handlers.load_post.append(list_a_gpu)


def unregister() -> None:
    bpy.app.handlers.load_post.remove(list_a_gpu)
