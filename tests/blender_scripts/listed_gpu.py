import bpy

GPU_BACKENDS = ("OPTIX", "METAL")
GPU_ID = "GPU of the tests"


def backend_of_this_blender(preferences: bpy.types.AddonPreferences) -> str:
    configured = preferences.compute_device_type
    for backend in GPU_BACKENDS:
        try:
            preferences.compute_device_type = backend
        except TypeError:
            continue
        preferences.compute_device_type = configured
        return backend
    raise RuntimeError(f"This Blender has none of {GPU_BACKENDS}.")


def switch_gpus_off(preferences: bpy.types.AddonPreferences) -> str:
    backend = backend_of_this_blender(preferences)
    for device in preferences.get_devices_for_type(backend):
        device.use = False
    return backend


def listed_at_startup(preferences: bpy.types.AddonPreferences) -> str:
    return backend_of_this_blender(preferences)


def list_a_gpu(preferences: bpy.types.AddonPreferences) -> str:
    backend = backend_of_this_blender(preferences)
    gpu = ("A GPU", backend, GPU_ID, False, False, True, False, True)
    listing = type(preferences)
    devices_of_this_machine = listing.get_device_list

    def get_device_list(
        self: bpy.types.AddonPreferences, compute_device_type: str
    ) -> tuple[tuple[object, ...], ...]:
        devices = devices_of_this_machine(self, compute_device_type)
        if compute_device_type == backend:
            devices = (gpu, *devices)
            self.update_device_entries(devices)
        return devices

    listing.get_device_list = get_device_list
    for device in preferences.get_devices_for_type(backend):
        device.use = device.id == GPU_ID
    return backend
