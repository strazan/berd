import json
import os
import runpy
import sys
from pathlib import Path

import bpy

NAMES = [
    "screen_0001.png",
    "plate.0001.exr",
    "v2_plate.png",
    "plate.png",
    "plate",
    "0001.png",
    "a1b2.c3.png",
    "shot_010_0100.jpg",
    "take 7 (2).png",
    "wide_9.tar.png",
    "plate_01.jp2",
    "shot_02\\plate.png",
]
SETTINGS = [
    (4, 1, 0, False),
    (4, 3, 0, False),
    (4, 1, 10, False),
    (4, 3, -2, True),
    (4, 1, 0, True),
    (0, 1, 0, False),
    (1, 5, 7, True),
    (3, -2, 100, False),
    (2, 1, -5, False),
]
FRAMES = range(-6, 12)


def sequence(name: str) -> bpy.types.Image:
    image = bpy.data.images.new(name, 4, 4)
    image.source = "SEQUENCE"
    image.filepath = f"//plates/{name}"
    return image


def set_frames(user: object, duration: int, start: int, offset: int = 0) -> None:
    user.frame_duration = duration
    user.frame_start = start
    user.frame_offset = offset


def image_node(tree: bpy.types.NodeTree, kind: str, name: str) -> bpy.types.Node:
    node = tree.nodes.new(kind)
    node.image = sequence(name)
    return node


def differences(script: dict[str, object]) -> dict[str, object]:
    scene = bpy.context.scene
    material = bpy.data.materials.new("Screen")
    material.use_nodes = True
    bpy.data.objects["Cube"].data.materials.append(material)
    node = material.node_tree.nodes.new("ShaderNodeTexImage")
    user = node.image_user
    user.use_auto_refresh = True
    differ = []
    checked = 0
    for name in NAMES:
        node.image = sequence(name)
        for duration, start, offset, cyclic in SETTINGS:
            set_frames(user, duration, start, offset)
            user.use_cyclic = cyclic
            for frame in FRAMES:
                scene.frame_set(frame)
                evaluated = material.evaluated_get(
                    bpy.context.evaluated_depsgraph_get()
                )
                of_blender = evaluated.node_tree.nodes[node.name].image_user
                number = script["frame_of_a_sequence"](user, frame)
                path = script["file_of_a_sequence"](node.image.filepath, number)
                theirs = node.image.filepath_from_user(image_user=of_blender)
                ours = bpy.path.abspath(path).replace("\\", "/")
                checked += 1
                if (number, os.path.normpath(ours)) != (
                    of_blender.frame_current,
                    os.path.normpath(theirs),
                ):
                    differ.append(
                        [name, frame, of_blender.frame_current, theirs, number, ours]
                    )
        bpy.data.images.remove(node.image)
    bpy.data.objects["Cube"].data.materials.clear()
    bpy.data.materials.remove(material)
    return {"checked": checked, "differ": differ}


def build_users() -> None:
    scene = bpy.context.scene
    scene.frame_start = 2
    scene.frame_end = 4
    material = bpy.data.materials.new("Wall")
    material.use_nodes = True
    wall = image_node(material.node_tree, "ShaderNodeTexImage", "wall_0001.png")
    set_frames(wall.image_user, 3, 1)
    world = bpy.data.worlds.new("Sky")
    world.use_nodes = True
    sky = image_node(world.node_tree, "ShaderNodeTexEnvironment", "sky.0010.exr")
    set_frames(sky.image_user, 2, 1, 10)
    sky.image_user.use_cyclic = True
    group = bpy.data.node_groups.new("Grain", "ShaderNodeTree")
    grain = image_node(group, "ShaderNodeTexImage", "grain_01.png")
    set_frames(grain.image_user, 10, 3)
    compositor = bpy.data.node_groups.new("Comp", "CompositorNodeTree")
    scene.compositing_node_group = compositor
    plate = image_node(compositor, "CompositorNodeImage", "plate_0100.png")
    set_frames(plate, 4, 1, 99)
    texture = bpy.data.textures.new("Bump", "IMAGE")
    texture.image = sequence("bump1.png")
    set_frames(texture.image_user, 100, 1)
    still = image_node(material.node_tree, "ShaderNodeTexImage", "still_0001.png")
    still.image.source = "FILE"
    sequence("loose_0001.png").use_fake_user = True
    nameless = image_node(material.node_tree, "ShaderNodeTexImage", "nameless_1.png")
    nameless.image.filepath = ""
    image_node(group, "ShaderNodeTexEnvironment", "wall_0001.png").image = wall.image
    lamp = bpy.data.lights.new("Lamp", "POINT")
    lamp.use_nodes = True
    gobo = image_node(lamp.node_tree, "ShaderNodeTexImage", "gobo_7.png")
    set_frames(gobo.image_user, 9, 1)
    line = bpy.data.linestyles.new("Line")
    line.use_nodes = True
    stroke = image_node(line.node_tree, "ShaderNodeTexImage", "stroke.01.png")
    set_frames(stroke.image_user, 9, 1)
    noise = bpy.data.textures.new("Noise", "IMAGE")
    noise.use_nodes = True
    cloud = image_node(noise.node_tree, "TextureNodeImage", "cloud_a1.png")
    set_frames(cloud.image_user, 9, 1)
    geometry = bpy.data.node_groups.new("Scatter", "GeometryNodeTree")
    image_node(geometry, "GeometryNodeInputImage", "picked_01.png")
    for block in (material, world, group, texture, lamp, line, noise, geometry):
        block.use_fake_user = True


def build_library(path: Path) -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    path.parent.mkdir()
    bpy.ops.wm.save_as_mainfile(filepath=str(path))
    material = bpy.data.materials.new("Linked")
    material.use_nodes = True
    linked = image_node(material.node_tree, "ShaderNodeTexImage", "linked_01.png")
    set_frames(linked.image_user, 9, 1)
    material.use_fake_user = True
    bpy.ops.wm.save_mainfile()


def main() -> None:
    source, open_scene, folder, report_file = sys.argv[sys.argv.index("--") + 1 :]
    script = runpy.run_path(source)
    files_not_there = runpy.run_path(open_scene)["files_not_there"]
    build_library(Path(folder) / "library" / "assets.blend")
    bpy.ops.wm.read_factory_settings()
    bpy.ops.wm.save_as_mainfile(filepath=str(Path(folder) / "scene.blend"))
    report = differences(script)
    build_users()
    with bpy.data.libraries.load("//library/assets.blend", link=True) as (_, linked):
        linked.materials = ["Linked"]
    bpy.data.objects["Cube"].data.materials.append(linked.materials[0])
    plates = Path(folder) / "plates"
    plates.mkdir()
    for name in ("wall_0002.png", "plate_0102.png", "loose_0001.png"):
        (plates / name).write_bytes(b"there")

    def below_the_folder(paths: object) -> list[str]:
        return sorted(os.path.relpath(path, folder) for path in paths)

    report["of_sequences"] = below_the_folder(
        script["files_of_sequences"](bpy.context.scene)
    )
    report["sequences"] = {
        os.path.relpath(held, folder): below_the_folder(files)
        for held, files in script["sequences"](bpy.context.scene).items()
    }
    report["not_there"] = below_the_folder(
        files_not_there(script["files_of_sequences"])
    )
    Path(report_file).write_text(json.dumps(report))


if __name__ == "__main__":
    main()
