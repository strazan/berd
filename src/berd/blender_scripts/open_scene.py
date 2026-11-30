from collections.abc import Callable
from pathlib import Path

import bpy

FilesOfSequences = Callable[[bpy.types.Scene], set[str]]


def files_not_there(files_of_sequences: FilesOfSequences) -> list[str]:
    used = files_of_sequences(bpy.context.scene)
    for user, paths in bpy.data.file_path_map().items():
        for path in paths:
            used.add(bpy.path.abspath(path, library=user.library))
    return sorted(found for found in used if not Path(found).exists())


def open_scene(path: str, files_of_sequences: FilesOfSequences) -> dict[str, object]:
    bpy.ops.wm.open_mainfile(filepath=path, use_scripts=False)
    scene = bpy.context.scene
    render = scene.render
    return {
        "file": bpy.data.filepath,
        "engine": render.engine,
        "frame_start": scene.frame_start,
        "frame_end": scene.frame_end,
        "resolution": [
            render.resolution_x * render.resolution_percentage // 100,
            render.resolution_y * render.resolution_percentage // 100,
        ],
        "missing_files": files_not_there(files_of_sequences),
    }
