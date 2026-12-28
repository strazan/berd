import json
import sys
from pathlib import Path

import bpy


def frames_strip(scene: bpy.types.Scene, files: list[Path]) -> bpy.types.Strip:
    scene.sequence_editor_create()
    strip = scene.sequence_editor.strips.new_image(
        "frames", str(files[0]), channel=1, frame_start=1, fit_method="ORIGINAL"
    )
    for file in files[1:]:
        strip.elements.append(file.name)
    strip.colorspace_settings.name = "sRGB"
    strip.transform.filter = "NEAREST"
    return strip


def shown_as_stored(scene: bpy.types.Scene) -> None:
    scene.display_settings.display_device = "sRGB"
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    scene.view_settings.exposure = 0
    scene.view_settings.gamma = 1
    scene.sequencer_colorspace_settings.name = "sRGB"


def as_h264(scene: bpy.types.Scene, video: str) -> None:
    render = scene.render
    render.use_sequencer = True
    render.use_compositing = False
    render.image_settings.media_type = "VIDEO"
    render.image_settings.file_format = "FFMPEG"
    render.image_settings.color_mode = "RGB"
    render.ffmpeg.format = "MPEG4"
    render.ffmpeg.codec = "H264"
    render.ffmpeg.constant_rate_factor = "PERC_LOSSLESS"
    render.ffmpeg.ffmpeg_preset = "GOOD"
    render.ffmpeg.audio_codec = "NONE"
    render.use_file_extension = False
    render.filepath = video


def main() -> None:
    arguments = sys.argv[sys.argv.index("--") + 1 :]
    directory, pattern, first, last, rate, base, video = arguments
    files = [
        Path(directory) / (pattern % frame)
        for frame in range(int(first), int(last) + 1)
    ]
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    strip = frames_strip(scene, files)
    width, height = strip.elements[0].orig_width, strip.elements[0].orig_height
    render = scene.render
    render.resolution_x = width + width % 2
    render.resolution_y = height + height % 2
    render.resolution_percentage = 100
    strip.transform.offset_y = height % 2
    render.fps = int(rate)
    render.fps_base = float(base)
    scene.frame_start = 1
    scene.frame_end = len(files)
    shown_as_stored(scene)
    as_h264(scene, video)
    bpy.ops.render.render(animation=True)
    written = bpy.data.movieclips.load(video)
    encoded = {"frames": written.frame_duration, "size": list(written.size)}
    Path(video).with_name("encoded").write_text(json.dumps(encoded))


if __name__ == "__main__":
    main()
