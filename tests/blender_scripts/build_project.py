import sys
from pathlib import Path

import bpy

CHECKER_SIZE = 64
CHECKER_SQUARE = 8


def checker(path: Path, light: tuple[float, ...], dark: tuple[float, ...]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = bpy.data.images.new(path.stem, CHECKER_SIZE, CHECKER_SIZE)
    image.pixels = [
        channel
        for y in range(CHECKER_SIZE)
        for x in range(CHECKER_SIZE)
        for channel in (
            light if (x // CHECKER_SQUARE + y // CHECKER_SQUARE) % 2 else dark
        )
    ]
    image.filepath_raw = str(path)
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)


def textured(name: str, image: str, frames: int = 1) -> bpy.types.Material:
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    nodes = material.node_tree.nodes
    texture = nodes.new("ShaderNodeTexImage")
    texture.image = bpy.data.images.load(image)
    if frames > 1:
        texture.image.source = "SEQUENCE"
        texture.image_user.frame_duration = frames
        texture.image_user.use_auto_refresh = True
    material.node_tree.links.new(
        texture.outputs["Color"], nodes["Principled BSDF"].inputs["Base Color"]
    )
    return material


def build_library(path: Path) -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.mesh.primitive_uv_sphere_add(location=(0, 0, 2))
    prop = bpy.context.object
    prop.name = "Prop"
    bpy.ops.wm.save_as_mainfile(filepath=str(path))
    prop.data.materials.append(textured("Metal", "//textures/metal.png"))
    bpy.ops.wm.save_mainfile()


def build_scene(path: Path, width: int, height: int) -> None:
    bpy.ops.wm.read_factory_settings()
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.samples = 4
    scene.cycles.use_denoising = False
    scene.render.resolution_x = width
    scene.render.resolution_y = height
    scene.render.resolution_percentage = 100
    scene.frame_start = 1
    scene.frame_end = 4
    path.parent.mkdir(parents=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(path))
    cube = bpy.data.objects["Cube"]
    cube.data.materials.clear()
    cube.data.materials.append(textured("Wood", "//../textures/wood.png"))
    cube.location.x = -2
    cube.keyframe_insert("location", index=0, frame=1)
    cube.location.x = 2
    cube.keyframe_insert("location", index=0, frame=4)
    bpy.ops.mesh.primitive_plane_add(size=3, location=(0, 3, 2), rotation=(1.2, 0, 0))
    bpy.context.object.data.materials.append(
        textured("Screen", "//../plates/screen_0001.png", frames=scene.frame_end)
    )
    with bpy.data.libraries.load(
        "//../library/props.blend", link=True, relative=True
    ) as (_, linked):
        linked.objects = ["Prop"]
    scene.collection.objects.link(linked.objects[0])
    bpy.ops.wm.save_mainfile()


def main() -> None:
    project, width, height = sys.argv[sys.argv.index("--") + 1 :]
    root = Path(project)
    checker(root / "textures" / "wood.png", (0.8, 0.5, 0.2, 1), (0.3, 0.15, 0.05, 1))
    checker(
        root / "library" / "textures" / "metal.png", (0.1, 0.3, 0.9, 1), (1, 1, 1, 1)
    )
    for frame, shade in enumerate((0.1, 0.4, 0.7, 1.0), start=1):
        checker(
            root / "plates" / f"screen_{frame:04d}.png", (shade, 1, 0, 1), (0, 0, 0, 1)
        )
    build_library(root / "library" / "props.blend")
    build_scene(root / "shots" / "launch.blend", int(width), int(height))
    for backup in root.rglob("*.blend1"):
        backup.unlink()


if __name__ == "__main__":
    main()
