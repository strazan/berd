import posixpath
import re
from collections.abc import Iterator
from pathlib import Path

import bpy

LAST_NUMBER = re.compile(r"(.*?)([0-9]+)([^0-9]*)", re.DOTALL)


def frame_of_a_sequence(user: object, frame: int) -> int:
    length = user.frame_duration
    if length == 0:
        return 0
    at = frame - user.frame_start + 1
    if user.use_cyclic:
        at = at % length or length
    return min(max(at, 0), length) + user.frame_offset


def file_of_a_sequence(path: str, number: int) -> str:
    cut = max(path.rfind("/"), path.rfind("\\")) + 1
    stem, extension = posixpath.splitext(path[cut:])
    found = LAST_NUMBER.fullmatch(stem)
    head, digits, tail = found.groups() if found else (stem, "", "")
    numbered = f"{max(number, 0):0{len(digits)}d}" if digits or number > 0 else ""
    return f"{path[:cut]}{head}{numbered}{tail}{extension}"


def node_trees() -> Iterator[bpy.types.NodeTree]:
    yield from bpy.data.node_groups
    for blocks in (
        bpy.data.materials,
        bpy.data.worlds,
        bpy.data.lights,
        bpy.data.textures,
        bpy.data.linestyles,
    ):
        for block in blocks:
            if getattr(block, "node_tree", None):
                yield block.node_tree


def users_of_images() -> Iterator[tuple[bpy.types.Image, object]]:
    for tree in node_trees():
        for node in tree.nodes:
            if getattr(node, "image", None):
                yield node.image, getattr(node, "image_user", node)
    for texture in bpy.data.textures:
        if getattr(texture, "image", None):
            yield texture.image, texture.image_user


def files_of_sequences(scene: bpy.types.Scene) -> set[str]:
    frames = range(scene.frame_start, scene.frame_end + 1)
    files = set()
    for image, user in users_of_images():
        on_disk = (
            image.source == "SEQUENCE" and image.filepath and not image.packed_file
        )
        if not on_disk or not hasattr(user, "frame_duration"):
            continue
        for number in {frame_of_a_sequence(user, frame) for frame in frames}:
            path = file_of_a_sequence(image.filepath, number)
            files.add(bpy.path.abspath(path, library=image.library))
    return files


def files_not_there() -> list[str]:
    used = files_of_sequences(bpy.context.scene)
    for user, paths in bpy.data.file_path_map().items():
        for path in paths:
            used.add(bpy.path.abspath(path, library=user.library))
    return sorted(found for found in used if not Path(found).exists())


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
