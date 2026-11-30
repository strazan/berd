import sys

import bpy

scene_file, ran = sys.argv[sys.argv.index("--") + 1 :]


def notes(way: str) -> str:
    return f"open({ran!r}, 'a').write({way + chr(10)!r})"


scene = bpy.context.scene
scene.render.engine = "CYCLES"
scene.cycles.samples = 1
scene.render.resolution_x = 32
scene.render.resolution_y = 18
scene.render.resolution_percentage = 100
scene.frame_start = 1
scene.frame_end = 1

on_load = bpy.data.texts.new("on_load.py")
on_load.write(notes("a text that registers") + "\n")
on_load.use_module = True

driver = bpy.data.objects["Cube"].driver_add("location", 0).driver
driver.type = "SCRIPTED"
driver.expression = f"__import__('builtins').{notes('a driver')} and 0.0"

scene.render.use_freestyle = True
freestyle = bpy.context.view_layer.freestyle_settings
freestyle.mode = "SCRIPT"
style = bpy.data.texts.new("style.py")
style.write(notes("a style module of Freestyle") + "\n")
bpy.ops.scene.freestyle_module_add()
freestyle.modules[0].script = style

bpy.ops.wm.save_as_mainfile(filepath=scene_file)
