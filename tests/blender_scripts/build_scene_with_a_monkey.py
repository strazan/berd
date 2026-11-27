import sys
from pathlib import Path

import bpy

folder = Path(sys.argv[sys.argv.index("--") + 1])
scene = bpy.context.scene
scene.render.engine = "CYCLES"
scene.render.resolution_x = 320
scene.render.resolution_y = 180
scene.render.resolution_percentage = 100
scene.frame_start = 3
scene.frame_end = 8
bpy.ops.mesh.primitive_monkey_add()

beside = bpy.data.images.new("beside", 4, 4)
beside.filepath_raw = str(folder / "wood.png")
beside.file_format = "PNG"
beside.save()
beside.use_fake_user = True

packed = bpy.data.images.new("packed", 4, 4)
packed.filepath_raw = str(folder / "packed.png")
packed.file_format = "PNG"
packed.save()
packed.pack()
packed.use_fake_user = True
(folder / "packed.png").unlink()

bpy.ops.wm.save_as_mainfile(filepath=str(folder / "monkey.blend"), relative_remap=True)
