import bpy

BACKEND = "OPTIX"


def main() -> None:
    preferences = bpy.context.preferences.addons["cycles"].preferences
    cards = [
        device
        for device in preferences.get_devices_for_type(BACKEND)
        if device.type == BACKEND
    ]
    if not cards:
        return
    preferences.compute_device_type = BACKEND
    for card in cards:
        card.use = True


if __name__ == "__main__":
    main()
