import re

from blendercloud.core.job import Device

FIRST_DEVICE = "Path tracing on: "
REPORTED_DEVICE = re.compile(
    rf"\| (?:{FIRST_DEVICE}| {{{len(FIRST_DEVICE)}}})"
    r"(?P<name>\S.*) \((?P<type>CPU|CUDA|OptiX|HIP|HIPRT|oneAPI|Metal)\)"
)


def path_tracing_device(line: str) -> Device | None:
    reported = REPORTED_DEVICE.search(line)
    return Device(reported["type"].upper(), reported["name"]) if reported else None
