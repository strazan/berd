import posixpath
import re
from collections.abc import Iterator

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


def sequences(scene: bpy.types.Scene) -> dict[str, set[str]]:
    frames = range(scene.frame_start, scene.frame_end + 1)
    found: dict[str, set[str]] = {}
    for image, user in users_of_images():
        named = image.source == "SEQUENCE" and image.filepath
        if not named or not hasattr(user, "frame_duration"):
            continue
        held = bpy.path.abspath(image.filepath, library=image.library)
        files = found.setdefault(held, set())
        for number in {frame_of_a_sequence(user, frame) for frame in frames}:
            path = file_of_a_sequence(image.filepath, number)
            files.add(bpy.path.abspath(path, library=image.library))
    return found


def files_of_sequences(scene: bpy.types.Scene) -> set[str]:
    return set().union(*sequences(scene).values())
