import bpy
import numpy


def describe_image(path: str) -> dict[str, object]:
    image = bpy.data.images.load(path)
    try:
        width, height = image.size
        pixels = numpy.empty(width * height * 4, dtype=numpy.float32)
        image.pixels.foreach_get(pixels)
        colors = pixels.reshape(height, width, 4)[:, :, :3]
        middle = colors[
            height * 2 // 5 : height * 3 // 5, width * 2 // 5 : width * 3 // 5
        ]
        return {
            "format": image.file_format,
            "size": [width, height],
            "brightness": float(colors.mean()),
            "middle": float(middle.mean()),
        }
    finally:
        bpy.data.images.remove(image)
