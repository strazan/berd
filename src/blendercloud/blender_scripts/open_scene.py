from pathlib import Path

import bpy


def files_not_there() -> list[str]:
    missing = set()
    for user, paths in bpy.data.file_path_map().items():
        if getattr(user, "packed_file", None) is not None:
            continue
        for path in paths:
            found = bpy.path.abspath(path, library=user.library)
            if not Path(found).exists():
                missing.add(found)
    return sorted(missing)


def open_scene(path: str) -> dict[str, object]:
    bpy.ops.wm.open_mainfile(filepath=path)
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
        "missing_files": files_not_there(),
    }
