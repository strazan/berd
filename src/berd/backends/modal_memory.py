"""How much memory the containers of a job on Modal ask for, from the size of its frames.

A frame of 1920 by 1080 or smaller asks for what every job asked for before
the requests followed the frame. The figures above that were measured on
30 November 2026 with Blender 5.2.5 and ffmpeg 6.1.1, on a CPU of 8 cores:

- **A worker.** The scene measured held 1.7 GiB without its frame. With the
  denoiser on the CPU, a frame of 1679 by 1259 took 1.5 GiB more, one of 2048
  by 1536 2.3 GiB, one of 3072 by 2304 3.5 GiB and one of 4096 by 3072
  4.2 GiB. Each pass a scene keeps took about 30 MiB for each million pixels
  on top: with its 15 passes kept, the scene held 11.8 GiB at 4096 by 3072.
  With 400 MiB for each million pixels above 1920 by 1080 the request there
  is 12.1 GiB, and at each of these sizes at least 6.2 GiB stay for the scene
  itself, where a frame of 1679 by 1259 leaves 6.5 GiB of the 8.
- **The job process.** ffmpeg holds the frames its threads work on, and takes
  one and a half threads for each core it sees. With 26 to 32 threads, which
  is what the 17 or 18 cores seen in containers on Modal give it, it held 520 to
  610 MiB for each million pixels of a frame, at every size from 1920 by 1080
  to 4096 by 3072. It is taken at 650, and the job process itself at 512 MiB.
"""

from math import ceil

Resolution = tuple[int, int]

PIXELS_OF_A_SMALL_FRAME = 1920 * 1080
MILLION_PIXELS = 1_000_000
CHUNK_MEMORY_MIB = 8192
CHUNK_MIB_A_MILLION_PIXELS_ABOVE_SMALL = 400
JOB_MEMORY_MIB = 2048
JOB_PROCESS_ITSELF_MIB = 512
VIDEO_MIB_A_MILLION_PIXELS = 650


def pixels_of(resolution: Resolution) -> int:
    width, height = resolution
    return width * height


def chunk_memory_mib(resolution: Resolution | None) -> int:
    """What a worker asks for to render frames of this size."""
    if resolution is None:
        return CHUNK_MEMORY_MIB
    above = max(0, pixels_of(resolution) - PIXELS_OF_A_SMALL_FRAME)
    more = ceil(above * CHUNK_MIB_A_MILLION_PIXELS_ABOVE_SMALL / MILLION_PIXELS)
    return CHUNK_MEMORY_MIB + more


def job_memory_mib(resolution: Resolution | None) -> int:
    """What the job process asks for to make the video of frames of this size."""
    if resolution is None:
        return JOB_MEMORY_MIB
    video = ceil(pixels_of(resolution) * VIDEO_MIB_A_MILLION_PIXELS / MILLION_PIXELS)
    return max(JOB_MEMORY_MIB, JOB_PROCESS_ITSELF_MIB + video)
