import sys
from math import cos, sin, tau

import bpy
import numpy as np
from mathutils import Vector

FRAME_RATE = 24
FRAMES = 48
RESOLUTION = (640, 800)
SAMPLES = 8
PLEATS = 88
ACROSS = 4
KEYS_A_TURN = 24
FRAMES_A_KEY = FRAMES // KEYS_A_TURN
KEYS_BEFORE = 2
KEYS_AFTER = 3
PAPER = (0.95, 0.913, 0.82)
GLOW = (1, 0.808, 0.548)
SLATE = (0.127, 0.165, 0.172)
SKY = (0.118, 0.144, 0.181)
WINDOW_LIGHT = (1, 0.952, 0.872)
BOUNCE_LIGHT = (0.856, 0.939, 1)
GROUND_HEIGHT = -1.92
GROUND_REACH = 250


def turn(frame: float) -> float:
    return tau * (frame / FRAMES - 11 / 96)


def phase(frame: float) -> float:
    beat = turn(frame)
    return 4.88 + beat - 0.29 * sin(beat) + 0.12 * sin(2 * beat)


def folded_sheet(frame: float) -> np.ndarray:
    p = phase(frame)
    pleat, step = np.mgrid[:PLEATS, : ACROSS + 1]
    around = pleat * tau / PLEATS + p / PLEATS
    across = 2 * step / ACROSS - 1
    ahead = around - p
    lift = (0.48 + 0.075 * sin(p)) * np.sin(2 * around + 0.72)
    roll = 0.49 + around - 0.5 * p + 0.22 * np.sin(ahead) + 0.09 * np.sin(2 * ahead)
    width = 1.045 * (1 + 0.14 * np.cos(around + 0.85))
    depth = 0.058 * (1 + 0.48 * across * np.cos(roll))
    crease = depth * (-1.0) ** pleat + 0.12 * across**2 * np.cos(roll)
    out = across * width * np.cos(roll) - crease * np.sin(roll)
    up = across * width * np.sin(roll) + crease * np.cos(roll)
    points = ((1.96 + out) * np.cos(around), (1.62 + out) * np.sin(around), up + lift)
    return np.stack(points, axis=-1).reshape(-1, 3)


def material(name: str, color: tuple[float, float, float]) -> bpy.types.Material:
    made = bpy.data.materials.new(name)
    made.diffuse_color = (*color, 1)
    made.use_nodes = True
    made.node_tree.nodes.clear()
    return made


def matte(name: str, color: tuple[float, float, float]) -> bpy.types.Material:
    made = material(name, color)
    nodes, links = made.node_tree.nodes, made.node_tree.links
    surface = nodes.new("ShaderNodeBsdfDiffuse")
    surface.inputs["Color"].default_value = (*color, 1)
    links.new(surface.outputs[0], nodes.new("ShaderNodeOutputMaterial").inputs[0])
    return made


def paper() -> bpy.types.Material:
    made = material("Paper", PAPER)
    nodes, links = made.node_tree.nodes, made.node_tree.links
    front = nodes.new("ShaderNodeBsdfDiffuse")
    front.inputs["Color"].default_value = (*PAPER, 1)
    through = nodes.new("ShaderNodeBsdfTranslucent")
    through.inputs["Color"].default_value = (*GLOW, 1)
    mixed = nodes.new("ShaderNodeMixShader")
    mixed.inputs[0].default_value = 0.33
    links.new(front.outputs[0], mixed.inputs[1])
    links.new(through.outputs[0], mixed.inputs[2])
    links.new(mixed.outputs[0], nodes.new("ShaderNodeOutputMaterial").inputs[0])
    return made


def sheet() -> None:
    faces = []
    for pleat in range(PLEATS):
        for step in range(ACROSS):
            here = pleat * (ACROSS + 1) + step
            beside = (pleat + 1) % PLEATS * (ACROSS + 1) + step
            faces.append((here, here + 1, beside + 1, beside))
    mesh = bpy.data.meshes.new("Sheet")
    mesh.from_pydata(folded_sheet(0).tolist(), [], faces)
    mesh.update()
    for face in mesh.polygons:
        face.use_smooth = True
    for edge in mesh.edges:
        first, second = edge.vertices
        along_a_crease = abs(first - second) == 1
        edge.use_edge_sharp = along_a_crease or first % (ACROSS + 1) in (0, ACROSS)
    folded = bpy.data.objects.new("Sheet", mesh)
    bpy.context.collection.objects.link(folded)
    folded.shape_key_add(name="Flat")
    keys = mesh.shape_keys
    keys.use_relative = False
    keyed = range(-KEYS_BEFORE, KEYS_A_TURN + KEYS_AFTER + 1)
    for key in keyed:
        shape = folded.shape_key_add(name=f"Turn {key}", from_mix=False)
        shape.interpolation = "KEY_CATMULL_ROM"
        points = folded_sheet(key * FRAMES_A_KEY).astype("f")
        shape.data.foreach_set("co", points.ravel())
    for place, key in ((1, keyed[0]), (len(keyed), keyed[-1])):
        keys.eval_time = 10 * place
        keys.keyframe_insert("eval_time", frame=key * FRAMES_A_KEY)
    for layer in keys.animation_data.action.layers:
        for strip in layer.strips:
            for channels in strip.channelbags:
                for curve in channels.fcurves:
                    for point in curve.keyframe_points:
                        point.interpolation = "LINEAR"
    thickness = folded.modifiers.new("Thickness", "SOLIDIFY")
    thickness.thickness = 0.003
    thickness.offset = 0
    thickness.use_quality_normals = True
    mesh.materials.append(paper())


def aim(thing: bpy.types.Object, place: Vector, target: Vector) -> None:
    thing.location = place
    thing.rotation_euler = (target - place).to_track_quat("-Z", "Y").to_euler()


def area_light(
    name: str, energy: float, color: tuple[float, float, float]
) -> bpy.types.Object:
    light = bpy.data.lights.new(name, "AREA")
    light.energy = energy
    light.color = color
    lit = bpy.data.objects.new(name, light)
    bpy.context.collection.objects.link(lit)
    return lit


def room(scene: bpy.types.Scene) -> None:
    scene.world = bpy.data.worlds.new("Sky")
    scene.world.use_nodes = True
    scene.world.node_tree.nodes["Background"].inputs[0].default_value = (*SKY, 1)
    window = area_light("Window", 2670, WINDOW_LIGHT)
    window.data.shape = "RECTANGLE"
    window.data.size = 2.45
    window.data.size_y = 4.25
    aim(window, Vector((-6, 2.85, 4.6)), Vector((1.2, -0.15, 0.8)))
    floor = bpy.data.meshes.new("Ground")
    corners = [(-GROUND_REACH, -GROUND_REACH), (GROUND_REACH, -GROUND_REACH)]
    corners += [(GROUND_REACH, GROUND_REACH), (-GROUND_REACH, GROUND_REACH)]
    floor.from_pydata([(x, y, GROUND_HEIGHT) for x, y in corners], [], [(0, 1, 2, 3)])
    floor.update()
    floor.materials.append(matte("Slate", SLATE))
    ground = bpy.data.objects.new("Ground", floor)
    bpy.context.collection.objects.link(ground)
    only_the_ground = bpy.data.collections.new("Ground only")
    only_the_ground.objects.link(ground)
    bounce = area_light("Bounce", 118, BOUNCE_LIGHT)
    bounce.data.size = 5
    bounce.light_linking.receiver_collection = only_the_ground
    aim(bounce, Vector((3.2, -3.5, 1.9)), Vector((2.8, -1.7, GROUND_HEIGHT)))


def camera(scene: bpy.types.Scene) -> None:
    lens = bpy.data.cameras.new("Camera")
    lens.lens = 70.15
    lens.shift_x = -0.047
    lens.shift_y = -0.048
    seen_from = bpy.data.objects.new("Camera", lens)
    bpy.context.collection.objects.link(seen_from)
    scene.camera = seen_from
    for key in range(-1, KEYS_A_TURN + 2):
        frame = key * FRAMES_A_KEY
        beat = turn(frame)
        around = -0.445 - 0.155 * cos(beat + 0.94)
        above = 0.466 - 0.142 * sin(beat - 0.01)
        away = 18.30 + 0.51 * cos(beat + 0.22)
        level = away * cos(above)
        place = Vector((sin(around) * level, -cos(around) * level, away * sin(above)))
        target = Vector((0.47 + 0.09 * sin(beat), 0, -0.04 - 0.06 * cos(beat)))
        aim(seen_from, place, target)
        seen_from.keyframe_insert("location", frame=frame)
        seen_from.keyframe_insert("rotation_euler", frame=frame)


def rendered_quickly(scene: bpy.types.Scene) -> None:
    scene.render.engine = "CYCLES"
    cycles = scene.cycles
    cycles.device = "CPU"
    cycles.samples = SAMPLES
    cycles.use_adaptive_sampling = False
    cycles.seed = 0
    cycles.use_animated_seed = False
    cycles.max_bounces = 3
    cycles.diffuse_bounces = 2
    cycles.transmission_bounces = 2
    cycles.use_denoising = True
    cycles.denoiser = "OPENIMAGEDENOISE"
    cycles.denoising_use_gpu = False
    cycles.denoising_input_passes = "RGB_ALBEDO_NORMAL"
    cycles.denoising_prefilter = "FAST"
    cycles.denoising_quality = "FAST"
    render = scene.render
    render.resolution_x, render.resolution_y = RESOLUTION
    render.resolution_percentage = 100
    render.use_persistent_data = True
    render.image_settings.file_format = "PNG"
    render.image_settings.color_mode = "RGB"
    render.image_settings.color_depth = "8"
    render.fps = FRAME_RATE
    render.fps_base = 1
    scene.frame_start = 1
    scene.frame_end = FRAMES
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - Medium High Contrast"
    scene.view_settings.exposure = 0.45


def build(scene_file: str) -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.name = "Fold"
    rendered_quickly(scene)
    sheet()
    room(scene)
    camera(scene)
    scene.frame_set(1)
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=scene_file, compress=True)


if __name__ == "__main__":
    build(sys.argv[-1])
