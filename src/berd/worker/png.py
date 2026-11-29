import struct
import zlib

SIGNATURE = b"\x89PNG\r\n\x1a\n"
HEADER = struct.Struct(">I4s")
DIMENSIONS = struct.Struct(">II")
CHECKSUM_LENGTH = 4


class PngError(ValueError):
    pass


def png_size(data: bytes) -> tuple[int, int]:
    if not data.startswith(SIGNATURE):
        raise PngError("is not a PNG image")
    size = None
    has_pixels = False
    position = len(SIGNATURE)
    while True:
        body_start = position + HEADER.size
        if body_start > len(data):
            raise PngError("is a PNG image cut short")
        length, kind = HEADER.unpack_from(data, position)
        body_end = body_start + length
        position = body_end + CHECKSUM_LENGTH
        if position > len(data):
            raise PngError("is a PNG image cut short")
        checksum = int.from_bytes(data[body_end:position], "big")
        if zlib.crc32(data[body_start - len(kind) : body_end]) != checksum:
            raise PngError("is a PNG image with damaged data")
        if size is None:
            if kind != b"IHDR" or length < DIMENSIONS.size:
                raise PngError("is a PNG image without a header")
            size = DIMENSIONS.unpack_from(data, body_start)
        elif kind == b"IDAT":
            has_pixels = True
        elif kind == b"IEND":
            if not has_pixels:
                raise PngError("is a PNG image without pixels")
            return size
