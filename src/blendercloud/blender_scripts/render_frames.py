import json
import sys
from pathlib import Path

import bpy

FRAME_MARKER = "blendercloud-frame "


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
    scene.render.image_settings.media_type = "IMAGE"
    scene.render.image_settings.file_format = "PNG"
    scene.render.use_file_extension = False
    for frame in map(int, frames):
        path = str(Path(output_directory) / f"{frame}.png")
        scene.frame_set(frame)
        scene.render.filepath = path
        bpy.ops.render.render(write_still=True)
        print(FRAME_MARKER + json.dumps({"frame": frame, "path": path}), flush=True)


if __name__ == "__main__":
    main()
