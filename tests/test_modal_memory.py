import pytest

from berd.backends.modal_memory import chunk_memory_mib, job_memory_mib

MIB_OF_THE_SCENE_MEASURED = 1715
MIB_FOR_THE_SCENE_ITSELF = 6300
MIB_OF_THE_JOB_PROCESS_ITSELF = 512
BLENDER_WITH_THE_DENOISER_ON_THE_CPU = {
    (1024, 768): 2151,
    (1679, 1259): 3232,
    (2048, 1536): 4029,
    (3072, 2304): 5270,
    (4096, 3072): 6019,
}
BLENDER_WITH_EVERY_PASS_KEPT = {(1024, 768): 2491, (4096, 3072): 12038}
FFMPEG_WITH_32_THREADS = {
    (1920, 1080): 1230,
    (2048, 1536): 1915,
    (3072, 2304): 3884,
    (4096, 3072): 6505,
}


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (1080, 1920), (16, 16)])
def test_frame_of_1920_by_1080_or_smaller_asks_for_what_every_job_asked_for(
    size: tuple[int, int],
) -> None:
    assert (chunk_memory_mib(size), job_memory_mib(size)) == (8192, 2048)


def test_job_whose_frame_size_is_not_known_asks_for_what_a_small_frame_asks_for() -> (
    None
):
    assert (chunk_memory_mib(None), job_memory_mib(None)) == (8192, 2048)


@pytest.mark.parametrize(
    ("size", "mib"),
    [
        ((1921, 1080), 8193),
        ((2560, 1440), 8838),
        ((3840, 2160), 10681),
        ((4096, 3072), 12396),
    ],
)
def test_worker_asks_for_400_mib_more_for_each_million_pixels_above_1920_by_1080(
    size: tuple[int, int], mib: int
) -> None:
    assert chunk_memory_mib(size) == mib


@pytest.mark.parametrize(
    ("size", "mib"),
    [
        ((2048, 1536), 2557),
        ((2560, 1440), 2909),
        ((3840, 2160), 5904),
        ((4096, 3072), 8691),
    ],
)
def test_job_process_asks_for_650_mib_for_each_million_pixels_and_512_for_itself(
    size: tuple[int, int], mib: int
) -> None:
    assert job_memory_mib(size) == mib


def test_job_process_asks_for_more_than_before_above_2_36_million_pixels() -> None:
    assert job_memory_mib((2363, 1000)) == 2048
    assert job_memory_mib((2364, 1000)) == 2049


@pytest.mark.parametrize("size", BLENDER_WITH_THE_DENOISER_ON_THE_CPU)
def test_worker_asks_for_what_blender_was_measured_to_hold_and_room_for_the_scene(
    size: tuple[int, int],
) -> None:
    measured = BLENDER_WITH_THE_DENOISER_ON_THE_CPU[size]
    for_the_frame = measured - MIB_OF_THE_SCENE_MEASURED

    assert chunk_memory_mib(size) - for_the_frame >= MIB_FOR_THE_SCENE_ITSELF


@pytest.mark.parametrize("size", BLENDER_WITH_EVERY_PASS_KEPT)
def test_worker_asks_for_what_blender_held_with_every_pass_of_the_scene_kept(
    size: tuple[int, int],
) -> None:
    assert chunk_memory_mib(size) >= BLENDER_WITH_EVERY_PASS_KEPT[size]


@pytest.mark.parametrize("size", FFMPEG_WITH_32_THREADS)
def test_job_process_asks_for_what_ffmpeg_was_measured_to_hold_and_itself(
    size: tuple[int, int],
) -> None:
    needed = FFMPEG_WITH_32_THREADS[size] + MIB_OF_THE_JOB_PROCESS_ITSELF

    assert job_memory_mib(size) >= needed


def test_larger_frame_never_asks_for_less() -> None:
    sizes = [(side * 4, side * 3) for side in range(100, 2100, 100)]
    of_workers = [chunk_memory_mib(size) for size in sizes]
    of_job_processes = [job_memory_mib(size) for size in sizes]

    assert of_workers == sorted(of_workers)
    assert of_job_processes == sorted(of_job_processes)
    assert of_workers[-1] > of_workers[0]
    assert of_job_processes[-1] > of_job_processes[0]
