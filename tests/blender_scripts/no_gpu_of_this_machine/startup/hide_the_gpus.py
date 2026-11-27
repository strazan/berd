import _cycles

Device = tuple[object, ...]
devices_of_this_machine = _cycles.available_devices


def only_the_cpu(backend: str) -> tuple[Device, ...]:
    return tuple(
        device for device in devices_of_this_machine(backend) if device[1] == "CPU"
    )


def register() -> None:
    _cycles.available_devices = only_the_cpu
