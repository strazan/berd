import pytest

from blendercloud.core.job import Device
from blendercloud.worker.cycles_log import path_tracing_device

CONTINUED = "                            | "
LINUX_CPU = (
    f"{CONTINUED}Path tracing on: Intel Xeon Processor (CPU) (8 threads) [CPU]\n"
)
MAC_CPU = f"{CONTINUED}Path tracing on: Apple M5 Max (CPU) (18 threads) [CPU]\n"
MAC_GPU = (
    f"{CONTINUED}Path tracing on: Apple M5 Max (GPU - 32 cores) (Metal) (display) "
    "[METAL_Apple M5 Max (GPU - 32 cores)]\n"
)
OPTIX_GPU = (
    f"{CONTINUED}Path tracing on: NVIDIA RTX PRO 6000 (OptiX) "
    "[CUDA_NVIDIA RTX PRO 6000_0000:01:00_OptiX]\n"
)
CUDA_DISPLAY_GPU = (
    f"{CONTINUED}Path tracing on: NVIDIA RTX A4000 (Display) (CUDA) (display) "
    "[CUDA_NVIDIA RTX A4000 (Display)_0000:01:00]\n"
)
SECOND_GPU = (
    f"{CONTINUED}                 NVIDIA RTX A4000 (OptiX) "
    "[CUDA_NVIDIA RTX A4000_0000:02:00_OptiX]\n"
)
CPU_BESIDE_A_GPU = (
    f"{CONTINUED}                 AMD Ryzen 9 7950X (CPU) (32 threads) [CPU]\n"
)


@pytest.mark.parametrize(
    ("line", "device"),
    [
        (LINUX_CPU, Device("CPU", "Intel Xeon Processor")),
        (MAC_CPU, Device("CPU", "Apple M5 Max")),
        (MAC_GPU, Device("METAL", "Apple M5 Max (GPU - 32 cores)")),
        (OPTIX_GPU, Device("OPTIX", "NVIDIA RTX PRO 6000")),
        (CUDA_DISPLAY_GPU, Device("CUDA", "NVIDIA RTX A4000 (Display)")),
        (SECOND_GPU, Device("OPTIX", "NVIDIA RTX A4000")),
        (CPU_BESIDE_A_GPU, Device("CPU", "AMD Ryzen 9 7950X")),
    ],
)
def test_line_of_the_report_that_names_a_path_tracing_device_gives_the_device(
    line: str, device: Device
) -> None:
    assert path_tracing_device(line) == device


@pytest.mark.parametrize(
    "line",
    [
        "00:00.487  cycles           | Full path tracing report:\n",
        f"{CONTINUED}                     Hardware Ray-Tracing: Off\n",
        f"{CONTINUED}Denoising on: NVIDIA RTX PRO 6000 (OptiX) "
        "[CUDA_NVIDIA RTX PRO 6000_0000:01:00_OptiX]\n",
        f"{CONTINUED}              NVIDIA RTX A4000 (OptiX) "
        "[CUDA_NVIDIA RTX A4000_0000:02:00_OptiX]\n",
        '00:00.438  cycles           | Added device "Apple M5 Max (GPU - 32 cores)" '
        'with id "METAL_Apple M5 Max (GPU - 32 cores)".\n',
        "00:00.480  cycles           | Using AVX2 CPU kernels.\n",
        f"{CONTINUED}\n",
        "",
    ],
)
def test_any_other_line_gives_no_device(line: str) -> None:
    assert path_tracing_device(line) is None
