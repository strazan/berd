import itertools
from collections.abc import Callable, Sequence
from functools import partial

import bpy

MOTION_BLUR = "motion_blur"
RAY_TRACING = "ray_tracing"
CAUSTICS = "caustics"
THICK_HAIR = "thick_hair"
RIBBON_HAIR = "ribbon_hair"
POINT_CLOUDS = "point_clouds"
# What makes Cycles 5.2 compile kernels that a plain scene does not need, from its source.
# Measured on Metal: hair and point clouds compile nothing new there.
BY_BACKEND = {
    "METAL": (MOTION_BLUR, RAY_TRACING, CAUSTICS),
    "OPTIX": (
        MOTION_BLUR,
        RAY_TRACING,
        CAUSTICS,
        THICK_HAIR,
        RIBBON_HAIR,
        POINT_CLOUDS,
    ),
}
RAY_TRACING_NODES = {
    "ShaderNodeAmbientOcclusion",
    "ShaderNodeBevel",
    "ShaderNodeRaycast",
}
RIBBONS = "RIBBONS"
TRIANGLE = [(-1, 0, 0), (1, 0, 0), (0, 0, 1)]
STRAND = [(0, 0, 0), (0, 0, 1), (0, 0, 2), (0, 0, 3)]

Switch = Callable[[bool], None]


# Each of these may say yes for a file that renders without the feature. None may say no
# for one that renders with it: that look would compile kernels inside the open Blender.


def has_motion_blur(scene: bpy.types.Scene) -> bool:
    in_a_layer = any(layer.use_motion_blur for layer in scene.view_layers)
    return scene.render.use_motion_blur and in_a_layer


def has_ray_tracing(scene: bpy.types.Scene) -> bool:
    shaded = (*bpy.data.materials, *bpy.data.worlds, *bpy.data.lights)
    trees = [owner.node_tree for owner in shaded]
    trees += [group for group in bpy.data.node_groups if group.type == "SHADER"]
    return any(
        node.bl_idname in RAY_TRACING_NODES
        for tree in trees
        if tree
        for node in tree.nodes
    )


def has_caustics(scene: bpy.types.Scene) -> bool:
    lights = (*bpy.data.lights, *bpy.data.worlds)
    if not any(light.cycles.is_caustics_light for light in lights):
        return False
    parts = [part.cycles for part in bpy.data.objects]
    cast = any(part.is_caustics_caster for part in parts)
    return cast and any(part.is_caustics_receiver for part in parts)


def has_hair_of_particles() -> bool:
    return any(settings.type == "HAIR" for settings in bpy.data.particles)


def has_thick_hair(scene: bpy.types.Scene) -> bool:
    # Cycles renders hair curves of the poly type as thick ones whatever the scene says.
    as_ribbons = scene.cycles_curves.shape == RIBBONS
    return len(bpy.data.hair_curves) > 0 or (has_hair_of_particles() and not as_ribbons)


def has_ribbon_hair(scene: bpy.types.Scene) -> bool:
    in_the_file = len(bpy.data.hair_curves) > 0 or has_hair_of_particles()
    return in_the_file and scene.cycles_curves.shape == RIBBONS


def has_point_clouds(scene: bpy.types.Scene) -> bool:
    return len(bpy.data.pointclouds) > 0


IN_THE_FILE: dict[str, Callable[[bpy.types.Scene], bool]] = {
    MOTION_BLUR: has_motion_blur,
    RAY_TRACING: has_ray_tracing,
    CAUSTICS: has_caustics,
    THICK_HAIR: has_thick_hair,
    RIBBON_HAIR: has_ribbon_hair,
    POINT_CLOUDS: has_point_clouds,
}


def features_of(scene: bpy.types.Scene, backend: str) -> list[str]:
    features = BY_BACKEND.get(backend, ())
    return [feature for feature in features if IN_THE_FILE[feature](scene)]


def combinations_of(features: Sequence[str]) -> list[list[str]]:
    return [
        list(chosen)
        for size in range(len(features) + 1)
        for chosen in itertools.combinations(features, size)
    ]


def put_in(scene: bpy.types.Scene, name: str, data: bpy.types.ID) -> bpy.types.Object:
    part = bpy.data.objects.new(name, data)
    scene.collection.objects.link(part)
    return part


def triangle(scene: bpy.types.Scene, name: str) -> bpy.types.Object:
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(TRIANGLE, [], [(0, 1, 2)])
    return put_in(scene, name, mesh)


def rendered(part: bpy.types.Object) -> Switch:
    def switch(on: bool) -> None:
        part.hide_render = not on

    return switch


def add_motion_blur(scene: bpy.types.Scene) -> Switch:
    moving = triangle(scene, "Moving")
    moving.keyframe_insert("location", frame=scene.frame_current - 1)
    moving.location.z += 1
    moving.keyframe_insert("location", frame=scene.frame_current + 1)

    def switch(on: bool) -> None:
        scene.render.use_motion_blur = on

    return switch


def add_ray_tracing(scene: bpy.types.Scene) -> Switch:
    material = bpy.data.materials.new("Occluded")
    nodes, links = material.node_tree.nodes, material.node_tree.links
    nodes.clear()
    occlusion = nodes.new("ShaderNodeAmbientOcclusion")
    surface = nodes.new("ShaderNodeEmission")
    output = nodes.new("ShaderNodeOutputMaterial")
    links.new(occlusion.outputs["Color"], surface.inputs["Color"])
    links.new(surface.outputs["Emission"], output.inputs["Surface"])
    occluded = triangle(scene, "Occluded")
    occluded.data.materials.append(material)
    return rendered(occluded)


def add_caustics(scene: bpy.types.Scene) -> Switch:
    light = bpy.data.lights.new("Caustics", "POINT")
    light.cycles.is_caustics_light = True
    put_in(scene, "Caustics", light)
    triangle(scene, "Receiver").cycles.is_caustics_receiver = True
    caster = triangle(scene, "Caster")
    caster.cycles.is_caustics_caster = True
    return rendered(caster)


def add_hair(scene: bpy.types.Scene, curve_type: str) -> Switch:
    # In a scene of ribbons, poly curves render as thick hair and the others as ribbons.
    curves = bpy.data.hair_curves.new("Hair")
    curves.add_curves([len(STRAND)])
    curves.points.foreach_set("position", [axis for point in STRAND for axis in point])
    curves.set_types(type=curve_type)
    scene.cycles_curves.shape = RIBBONS
    return rendered(put_in(scene, "Hair", curves))


def add_point_clouds(scene: bpy.types.Scene) -> Switch:
    points = bpy.data.pointclouds.new("Points")
    points.resize(1)
    return rendered(put_in(scene, "Points", points))


ADD: dict[str, Callable[[bpy.types.Scene], Switch]] = {
    MOTION_BLUR: add_motion_blur,
    RAY_TRACING: add_ray_tracing,
    CAUSTICS: add_caustics,
    THICK_HAIR: partial(add_hair, curve_type="POLY"),
    RIBBON_HAIR: partial(add_hair, curve_type="CATMULL_ROM"),
    POINT_CLOUDS: add_point_clouds,
}


def add_features(scene: bpy.types.Scene, features: Sequence[str]) -> dict[str, Switch]:
    return {feature: ADD[feature](scene) for feature in features}
