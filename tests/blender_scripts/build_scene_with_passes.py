"""Saves a small scene with every render pass of Blender switched on.

    blender --background --factory-startup --python build_scene_with_passes.py -- \
        <scene.blend> <engine> [feature ...]

The scene has what the passes are about: a material with subsurface, transmission
and emission and an AOV output, a volume, a stroke of grease pencil in front of
the meshes and a line of it that passes behind one, a surface that is blended,
three light groups, mist and an object that turns between frames 1 and 2. It
denoises and samples adaptively.

A feature is one of `shadow-catcher`, `transparent-film`, `motion-blur`,
`second-layer`, `composited`, `compositor-off`, `strip` and `sequencer-off`.
"""

import sys

import bpy

path, engine, *features = sys.argv[sys.argv.index("--") + 1 :]
scene = bpy.context.scene
layer = scene.view_layers[0]
render = scene.render
render.engine = engine
render.resolution_x = 96
render.resolution_y = 72
render.resolution_percentage = 100
render.image_settings.color_depth = "16"
scene.frame_start = 1
scene.frame_end = 2

bpy.data.objects.remove(bpy.data.objects["Cube"])
bpy.ops.mesh.primitive_plane_add(size=12, location=(0, 0, -1))
floor = bpy.context.object
bpy.ops.mesh.primitive_monkey_add(location=(0, 0, 0.2))
monkey = bpy.context.object
monkey.keyframe_insert("rotation_euler", frame=1)
monkey.rotation_euler.z = 0.6
monkey.keyframe_insert("rotation_euler", frame=2)
bpy.ops.mesh.primitive_cube_add(size=1.4, location=(1.2, -1.6, -0.2))
fog = bpy.context.object
bpy.ops.mesh.primitive_uv_sphere_add(radius=0.6, location=(-0.6, -2.2, 0))
bubble = bpy.context.object
bpy.ops.object.grease_pencil_add(type="STROKE", location=(0.5, -2.5, -0.5))
stroke = bpy.context.object
line = bpy.data.grease_pencils.new("line")
line.materials.append(stroke.data.materials["Red"])
drawn = line.layers.new("behind the monkey").frames.new(1).drawing
drawn.add_strokes([2])
for point, x in zip(drawn.strokes[0].points, (-2.5, 2.5), strict=True):
    point.position = (x, 0, 0)
    point.radius = 0.25
    point.opacity = 1
behind = bpy.data.objects.new("line", line)
behind.location = (-1.3, 1.2, -0.3)
behind.rotation_euler.z = 0.82
scene.collection.objects.link(behind)
bpy.ops.object.light_add(type="AREA", location=(-3, -2, 4))
fill = bpy.context.object
fill.data.energy = 300
key = bpy.data.objects["Light"]

skin = bpy.data.materials.new("skin")
nodes = skin.node_tree.nodes
shader = nodes["Principled BSDF"]
shader.inputs["Base Color"].default_value = (0.8, 0.3, 0.1, 1)
shader.inputs["Subsurface Weight"].default_value = 0.5
shader.inputs["Transmission Weight"].default_value = 0.3
shader.inputs["Emission Strength"].default_value = 0.2
shader.inputs["Emission Color"].default_value = (0.1, 0.3, 1, 1)
position = nodes.new("ShaderNodeNewGeometry").outputs["Position"]
to_the_aov = nodes.new("ShaderNodeOutputAOV")
to_the_aov.aov_name = "mask"
skin.node_tree.links.new(position, to_the_aov.inputs["Color"])
monkey.data.materials.append(skin)
monkey.pass_index = 3
skin.pass_index = 5

smoke = bpy.data.materials.new("smoke")
nodes = smoke.node_tree.nodes
nodes.remove(nodes["Principled BSDF"])
scatter = nodes.new("ShaderNodeVolumeScatter")
scatter.inputs["Density"].default_value = 0.8
smoke.node_tree.links.new(
    scatter.outputs["Volume"], nodes["Material Output"].inputs["Volume"]
)
fog.data.materials.append(smoke)

glass = bpy.data.materials.new("glass")
glass.surface_render_method = "BLENDED"
glass.node_tree.nodes["Principled BSDF"].inputs["Alpha"].default_value = 0.4
bubble.data.materials.append(glass)

key.lightgroup = "key"
fill.lightgroup = "fill"
monkey.lightgroup = "key"
scene.world.lightgroup = "sky"
layers = [layer]
if "second-layer" in features:
    layers.append(scene.view_layers.new("second"))
for with_passes in layers:
    for name in ("key", "fill", "sky"):
        with_passes.lightgroups.add(name=name)
    with_passes.aovs.add().name = "mask"
    for settings in (with_passes, with_passes.cycles, with_passes.eevee):
        for held in settings.bl_rna.properties:
            if held.type == "BOOLEAN" and "pass" in held.identifier:
                setattr(settings, held.identifier, True)
scene.world.mist_settings.start = 2
scene.world.mist_settings.depth = 10

cycles = scene.cycles
cycles.device = "CPU"
cycles.samples = 24
cycles.use_adaptive_sampling = True
cycles.adaptive_min_samples = 4
cycles.adaptive_threshold = 0.05
cycles.use_denoising = True
cycles.seed = 7
scene.eevee.taa_render_samples = 4

if "shadow-catcher" in features:
    floor.is_shadow_catcher = True
if "transparent-film" in features:
    render.film_transparent = True
    render.image_settings.color_mode = "RGBA"
if "motion-blur" in features:
    render.use_motion_blur = True
if "composited" in features or "compositor-off" in features:
    tree = bpy.data.node_groups.new("with the mist", "CompositorNodeTree")
    tree.interface.new_socket("Image", in_out="OUTPUT", socket_type="NodeSocketColor")
    rendered = tree.nodes.new("CompositorNodeRLayers")
    mixed = tree.nodes.new("ShaderNodeMix")
    mixed.data_type = "RGBA"
    mixed.inputs["B"].default_value = (0.9, 0.2, 0.9, 1)
    output = tree.nodes.new("NodeGroupOutput")
    tree.links.new(rendered.outputs["Mist"], mixed.inputs["Factor"])
    tree.links.new(rendered.outputs["Image"], mixed.inputs["A"])
    tree.links.new(mixed.outputs["Result"], output.inputs["Image"])
    scene.compositing_node_group = tree
    render.use_compositing = "composited" in features
if "strip" in features or "sequencer-off" in features:
    strip = scene.sequence_editor.strips.new_effect(
        name="over the frame", type="COLOR", channel=1, frame_start=1, length=2
    )
    strip.color = (0.1, 0.6, 0.2)
    render.use_sequencer = "strip" in features
bpy.ops.wm.save_as_mainfile(filepath=path)
