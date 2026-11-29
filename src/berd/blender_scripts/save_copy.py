import bpy


def save_copy(path: str) -> dict[str, object]:
    bpy.ops.wm.save_as_mainfile(
        filepath=path, copy=True, compress=True, relative_remap=True
    )
    scene = bpy.context.scene
    render = scene.render
    return {
        "blender": bpy.app.binary_path,
        "blender_version": ".".join(map(str, bpy.app.version)),
        "source": bpy.data.filepath,
        "scene": scene.name,
        "engine": render.engine,
        "frame_start": scene.frame_start,
        "frame_end": scene.frame_end,
        "frame_step": scene.frame_step,
        "fps": render.fps,
        "fps_base": render.fps_base,
        "resolution": [
            render.resolution_x * render.resolution_percentage // 100,
            render.resolution_y * render.resolution_percentage // 100,
        ],
    }
