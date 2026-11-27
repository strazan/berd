import json
import runpy
import sys
from collections.abc import Callable
from pathlib import Path

import bpy

MARKER = "kernel-features-of "
BACKENDS = ("METAL", "OPTIX", "CUDA")


def cube() -> bpy.types.Object:
    return bpy.data.objects["Cube"]


def linked_to_the_cube(node_type: str, output: str | int, target: str) -> None:
    tree = cube().active_material.node_tree
    node = tree.nodes.new(node_type)
    shader = tree.nodes["Principled BSDF"]
    tree.links.new(node.outputs[output], shader.inputs[target])


def plain(scene: bpy.types.Scene) -> None:
    pass


def motion_blur(scene: bpy.types.Scene) -> None:
    scene.render.use_motion_blur = True


def motion_blur_off_in_the_view_layer(scene: bpy.types.Scene) -> None:
    scene.render.use_motion_blur = True
    scene.view_layers[0].use_motion_blur = False


def ambient_occlusion_node(scene: bpy.types.Scene) -> None:
    linked_to_the_cube("ShaderNodeAmbientOcclusion", "Color", "Base Color")


def bevel_node(scene: bpy.types.Scene) -> None:
    linked_to_the_cube("ShaderNodeBevel", "Normal", "Normal")


def raycast_node(scene: bpy.types.Scene) -> None:
    linked_to_the_cube("ShaderNodeRaycast", 0, "Base Color")


def node_that_is_not_linked(scene: bpy.types.Scene) -> None:
    cube().active_material.node_tree.nodes.new("ShaderNodeAmbientOcclusion")


def node_in_a_group(scene: bpy.types.Scene) -> None:
    group = bpy.data.node_groups.new("Occlusion", "ShaderNodeTree")
    group.interface.new_socket("Color", in_out="OUTPUT", socket_type="NodeSocketColor")
    occlusion = group.nodes.new("ShaderNodeAmbientOcclusion")
    output = group.nodes.new("NodeGroupOutput")
    group.links.new(occlusion.outputs["Color"], output.inputs[0])
    tree = cube().active_material.node_tree
    node = tree.nodes.new("ShaderNodeGroup")
    node.node_tree = group
    tree.links.new(node.outputs[0], tree.nodes["Principled BSDF"].inputs["Base Color"])


def node_in_the_world(scene: bpy.types.Scene) -> None:
    tree = scene.world.node_tree
    occlusion = tree.nodes.new("ShaderNodeAmbientOcclusion")
    tree.links.new(occlusion.outputs["Color"], tree.nodes["Background"].inputs["Color"])


def node_in_a_light(scene: bpy.types.Scene) -> None:
    tree = bpy.data.objects["Light"].data.node_tree
    occlusion = tree.nodes.new("ShaderNodeAmbientOcclusion")
    [emission] = [node for node in tree.nodes if node.bl_idname == "ShaderNodeEmission"]
    tree.links.new(occlusion.outputs["Color"], emission.inputs["Color"])


def caster_without_a_light(scene: bpy.types.Scene) -> None:
    cube().cycles.is_caustics_caster = True
    receiver = bpy.data.objects.new("Receiver", cube().data.copy())
    scene.collection.objects.link(receiver)
    receiver.cycles.is_caustics_receiver = True


def caustics(scene: bpy.types.Scene) -> None:
    caster_without_a_light(scene)
    bpy.data.objects["Light"].data.cycles.is_caustics_light = True


def caustics_without_a_caster(scene: bpy.types.Scene) -> None:
    caustics(scene)
    cube().cycles.is_caustics_caster = False


def caustics_without_a_receiver(scene: bpy.types.Scene) -> None:
    caustics(scene)
    bpy.data.objects["Receiver"].cycles.is_caustics_receiver = False


def caustics_of_the_world(scene: bpy.types.Scene) -> None:
    caster_without_a_light(scene)
    scene.world.cycles.is_caustics_light = True


def hair(scene: bpy.types.Scene) -> bpy.types.Curves:
    curves = bpy.data.hair_curves.new("Hair")
    curves.add_curves([4])
    curves.points.foreach_set("position", [0, 0, 2, 0, 0, 2.5, 0, 0.2, 3, 0, 0.5, 3.5])
    scene.collection.objects.link(bpy.data.objects.new("Hair", curves))
    return curves


def hair_as_ribbons(scene: bpy.types.Scene) -> None:
    hair(scene)
    scene.cycles_curves.shape = "RIBBONS"


def hair_as_curves(scene: bpy.types.Scene) -> None:
    hair(scene)
    scene.cycles_curves.shape = "THICK"


def hair_as_linear_curves(scene: bpy.types.Scene) -> None:
    hair(scene)
    scene.cycles_curves.shape = "THICK_LINEAR"


def hair_of_the_poly_type_in_a_scene_of_ribbons(scene: bpy.types.Scene) -> None:
    hair(scene).set_types(type="POLY")
    scene.cycles_curves.shape = "RIBBONS"


def hair_of_particles(scene: bpy.types.Scene) -> None:
    cube().modifiers.new("Hair", "PARTICLE_SYSTEM")
    cube().particle_systems[0].settings.type = "HAIR"
    scene.cycles_curves.shape = "RIBBONS"


def hair_of_particles_as_curves(scene: bpy.types.Scene) -> None:
    hair_of_particles(scene)
    scene.cycles_curves.shape = "THICK"


def point_cloud(scene: bpy.types.Scene) -> None:
    points = bpy.data.pointclouds.new("Points")
    points.resize(3)
    scene.collection.objects.link(bpy.data.objects.new("Points", points))


FILES: list[Callable[[bpy.types.Scene], None]] = [
    plain,
    motion_blur,
    motion_blur_off_in_the_view_layer,
    ambient_occlusion_node,
    bevel_node,
    raycast_node,
    node_that_is_not_linked,
    node_in_a_group,
    node_in_the_world,
    node_in_a_light,
    caster_without_a_light,
    caustics,
    caustics_without_a_caster,
    caustics_without_a_receiver,
    caustics_of_the_world,
    hair_as_ribbons,
    hair_as_curves,
    hair_as_linear_curves,
    hair_of_the_poly_type_in_a_scene_of_ribbons,
    hair_of_particles,
    hair_of_particles_as_curves,
    point_cloud,
]


def new_file() -> bpy.types.Scene:
    bpy.ops.wm.read_homefile(use_factory_startup=True)
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.samples = 1
    scene.render.resolution_x = scene.render.resolution_y = 16
    return scene


def render(name: str) -> None:
    print(f"{MARKER}{name}", flush=True)
    bpy.ops.render.render()


def main() -> None:
    case = json.loads(Path(sys.argv[-1]).read_text())
    names = runpy.run_path(case["source"])
    features_of, add_features = names["features_of"], names["add_features"]
    found = {}
    for build in FILES:
        scene = new_file()
        build(scene)
        found[build.__name__] = {
            backend: features_of(scene, backend) for backend in BACKENDS
        }
        render(build.__name__)
    scene = new_file()
    switches = add_features(scene, case["features"])
    strands = {
        part.name: [len(strand.points) for strand in part.data.curves]
        for part in scene.objects
        if part.type == "CURVES"
    }
    points = [
        len(part.data.points) for part in scene.objects if part.type == "POINTCLOUD"
    ]
    for combination in case["combinations"]:
        for feature, switch in switches.items():
            switch(feature in combination)
        render(json.dumps(combination))
    report = {"files": found, "strands": strands, "points": points}
    Path(case["report"]).write_text(json.dumps(report))


if __name__ == "__main__":
    main()
