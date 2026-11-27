import sys
from pathlib import Path

import bpy

folder = Path(sys.argv[sys.argv.index("--") + 1])
project = folder / "project"


def image_file(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = bpy.data.images.new(path.stem, 4, 4)
    image.filepath_raw = str(path)
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)


def textured(name: str, image: str) -> bpy.types.Material:
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    nodes = material.node_tree.nodes
    texture = nodes.new("ShaderNodeTexImage")
    texture.image = bpy.data.images.load(image)
    material.node_tree.links.new(
        texture.outputs["Color"], nodes["Principled BSDF"].inputs["Base Color"]
    )
    return material


image_file(project / "textures" / "wood.png")
image_file(project / "library" / "textures" / "metal.png")
image_file(folder / "outside.png")

library = project / "library" / "props.blend"
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.mesh.primitive_uv_sphere_add(location=(0, 0, 2))
prop = bpy.context.object
prop.name = "Prop"
bpy.ops.wm.save_as_mainfile(filepath=str(library))
prop.data.materials.append(textured("Metal", "//textures/metal.png"))
bpy.ops.wm.save_mainfile()

scene_file = project / "launch.blend"
bpy.ops.wm.read_factory_settings()
scene = bpy.context.scene
scene.render.engine = "CYCLES"
scene.cycles.samples = 4
scene.render.resolution_x = 320
scene.render.resolution_y = 180
scene.render.resolution_percentage = 100
scene.frame_start = 3
scene.frame_end = 8
bpy.ops.wm.save_as_mainfile(filepath=str(scene_file))
cube = bpy.data.objects["Cube"]
cube.data.materials.clear()
cube.data.materials.append(textured("Wood", "//textures/wood.png"))
with bpy.data.libraries.load("//library/props.blend", link=True, relative=True) as (
    _,
    linked,
):
    linked.objects = ["Prop"]
scene.collection.objects.link(bpy.data.objects["Prop"])
outside = bpy.data.images.load("//../outside.png")
outside.use_fake_user = True
gone = bpy.data.images.new("gone", 4, 4)
gone.source = "FILE"
gone.filepath = "//textures/gone.png"
gone.use_fake_user = True
bpy.ops.wm.save_mainfile()
