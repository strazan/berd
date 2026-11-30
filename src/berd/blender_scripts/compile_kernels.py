"""Has the driver compile the OptiX kernels of this machine's card, from Blender's own scene.

Run inside a Blender started with its factory settings: it opens no file. What a
kernel feature needs is put into the start scene by `kernel_features.py`, and each
set of features asked for is rendered once, 64 by 64 with one sample. The driver
keeps what it compiled in its cache folders.
"""

import argparse
import json
import runpy
import sys
import time
from pathlib import Path

import bpy

SCRIPTS = Path(__file__).parent
kernel_features = runpy.run_path(str(SCRIPTS / "kernel_features.py"))
add_features = kernel_features["add_features"]
FEATURES = kernel_features["FEATURES"]
take_the_gpus_of = runpy.run_path(str(SCRIPTS / "render_frames.py"))["take_the_gpus_of"]
SET_MARKER = "berd-kernel-set "
SIZE = 64


def options() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", required=True)
    parser.add_argument("--sets", required=True, type=json.loads)
    arguments = sys.argv[sys.argv.index("--") + 1 :]
    return parser.parse_args(arguments)


def main() -> None:
    asked = options()
    unknown = sorted({name for chosen in asked.sets for name in chosen} - set(FEATURES))
    if unknown:
        sys.exit(f"No kernel feature is called {', '.join(unknown)}.")
    preferences = bpy.context.preferences.addons["cycles"].preferences
    take_the_gpus_of(preferences, asked.backend)
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "GPU"
    scene.cycles.samples = 1
    scene.cycles.use_adaptive_sampling = False
    scene.cycles.use_denoising = True
    scene.cycles.denoising_use_gpu = True
    scene.render.resolution_x = scene.render.resolution_y = SIZE
    scene.render.resolution_percentage = 100
    switches = add_features(scene, FEATURES)
    for chosen in asked.sets:
        for feature, switch in switches.items():
            switch(feature in chosen)
        began = time.perf_counter()
        bpy.ops.render.render()
        seconds = round(time.perf_counter() - began, 2)
        print(
            SET_MARKER + json.dumps({"features": chosen, "seconds": seconds}),
            flush=True,
        )


if __name__ == "__main__":
    main()
