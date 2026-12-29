from collections.abc import Sequence
from datetime import date

READ_FROM = "https://modal.com/pricing"
READ_ON = date(2026, 12, 29)
CPU_CORE_SECOND = 0.0000131
MEMORY_GIB_SECOND = 0.00000222
GPU_SECOND = {
    "T4": 0.000150,
    "L4": 0.000206,
    "A10": 0.000275,
    "L40S": 0.000553,
    "A100-40GB": 0.000608,
    "A100-80GB": 0.000747,
    "RTX-PRO-6000": 0.000942,
    "H100": 0.001192,
    "H200": 0.001386,
    "B200": 0.002081,
    "B300": 0.002497,
}
REGION_PRICES_READ_FROM = "https://modal.com/docs/guide/region-selection"
BROAD_REGIONS = ("us", "eu", "ap")
BROAD_REGION_TIMES = 1.15
NARROW_REGION_TIMES = 1.75
NOT_PREEMPTIBLE_TIMES = 3.0
SANDBOX_RATES_READ_WITH = "modal billing rates"
SANDBOX_CPU_CORE_HOUR = 0.1419
SANDBOX_MEMORY_GIB_HOUR = 0.024
GPU_SANDBOX_CPU_CORE_HOUR = 0.0473
GPU_SANDBOX_MEMORY_GIB_HOUR = 0.008
CORE_LIMIT_READ_FROM = "https://modal.com/docs/guide/resources"
CORES_ABOVE_THE_REQUEST = 16
MIB_IN_A_GIB = 1024
SECONDS_IN_AN_HOUR = 3600


class NoPriceError(Exception):
    pass


def gpu_second(gpu: str | None) -> float:
    if not gpu:
        return 0.0
    if gpu not in GPU_SECOND:
        raise NoPriceError(
            f"There is no price for the GPU {gpu!r}, so what a job on it costs "
            f"cannot be limited. Priced are {', '.join(GPU_SECOND)}."
        )
    return GPU_SECOND[gpu]


def sandbox_hour(cpu_cores: float, memory_mib: int, gpu: str | None = None) -> float:
    """What Modal bills for an hour of a sandbox that uses no more than it asks for."""
    core_hour, gib_hour = (
        (GPU_SANDBOX_CPU_CORE_HOUR, GPU_SANDBOX_MEMORY_GIB_HOUR)
        if gpu
        else (SANDBOX_CPU_CORE_HOUR, SANDBOX_MEMORY_GIB_HOUR)
    )
    return (
        cpu_cores * core_hour
        + memory_mib / MIB_IN_A_GIB * gib_hour
        + gpu_second(gpu) * SECONDS_IN_AN_HOUR
    )


def sandbox_hour_every_core_busy(
    cpu_cores: float, memory_mib: int, gpu: str | None = None
) -> float:
    """The same hour with every core busy that Modal lets a sandbox take."""
    return sandbox_hour(cpu_cores + CORES_ABOVE_THE_REQUEST, memory_mib, gpu)


def times_for_regions(regions: Sequence[str]) -> float:
    """What Modal multiplies the price of a container by that is asked for in these regions."""
    if not regions:
        return 1.0
    return min(
        BROAD_REGION_TIMES if region in BROAD_REGIONS else NARROW_REGION_TIMES
        for region in regions
    )


def container_second(
    cpu_cores: float,
    memory_mib: int,
    gpu: str | None = None,
    region_times: float = 1.0,
) -> float:
    return region_times * (
        cpu_cores * CPU_CORE_SECOND
        + memory_mib / MIB_IN_A_GIB * MEMORY_GIB_SECOND
        + gpu_second(gpu)
    )
