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
RIBBONS, THICK = "RIBBONS", "THICK"
TRIANGLE = [(-1, 0, 0), (1, 0, 0), (0, 0, 1)]
STRAND = [(0, 0, 0), (0, 0, 1), (0, 0, 2), (0, 0, 3)]

Switch = Callable[[bool], None]


# Each of these may say yes for a file that renders without the feature. None may say no
# for one that renders with it: that look would compile kernels inside the open Blender.


def has_motion_blur(scene: bpy.types.Scene) -> bool:
    layers = scene.view_layers
    return scene.render.use_motion_blur and any(
        layer.use_motion_blur for layer in layers
    )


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
    if not any(light.cycles.is_caustics_light for light in bpy.data.lights):
        return False
    settings = [part.cycles for part in bpy.data.objects]
    return any(part.is_caustics_caster for part in settings) and any(
        part.is_caustics_receiver for part in settings
    )


def has_hair(scene: bpy.types.Scene, as_ribbons: bool) -> bool:
    hair = bpy.data.hair_curves or any(
        particles.type == "HAIR" for particles in bpy.data.particles
    )
    return bool(hair) and (scene.cycles_curves.shape == RIBBONS) == as_ribbons


def has_point_clouds(scene: bpy.types.Scene) -> bool:
    return bool(bpy.data.pointclouds)


IN_THE_FILE: dict[str, Callable[[bpy.types.Scene], bool]] = {
    MOTION_BLUR: has_motion_blur,
    RAY_TRACING: has_ray_tracing,
    CAUSTICS: has_caustics,
    THICK_HAIR: partial(has_hair, as_ribbons=False),
    RIBBON_HAIR: partial(has_hair, as_ribbons=True),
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


def add_hair(scene: bpy.types.Scene, shape: str) -> Switch:
    curves = bpy.data.hair_curves.new("Hair")
    curves.add_curves([len(STRAND)])
    curves.points.foreach_set("position", [axis for point in STRAND for axis in point])
    hair = put_in(scene, "Hair", curves)

    def switch(on: bool) -> None:
        hair.hide_render = not on
        if on:
            scene.cycles_curves.shape = shape

    return switch


def add_point_clouds(scene: bpy.types.Scene) -> Switch:
    points = bpy.data.pointclouds.new("Points")
    points.resize(1)
    return rendered(put_in(scene, "Points", points))


ADD: dict[str, Callable[[bpy.types.Scene], Switch]] = {
    MOTION_BLUR: add_motion_blur,
    RAY_TRACING: add_ray_tracing,
    CAUSTICS: add_caustics,
    THICK_HAIR: partial(add_hair, shape=THICK),
    RIBBON_HAIR: partial(add_hair, shape=RIBBONS),
    POINT_CLOUDS: add_point_clouds,
}


def add_features(scene: bpy.types.Scene, features: Sequence[str]) -> dict[str, Switch]:
    return {feature: ADD[feature](scene) for feature in features}
