import json
import runpy
import sys
from pathlib import Path

import bpy


def describe(value: object) -> object:
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, bpy.types.ID):
        return value.name
    if isinstance(value, bpy.types.bpy_struct):
        return {
            prop.identifier: describe(getattr(value, prop.identifier))
            for prop in value.bl_rna.properties
            if prop.identifier != "rna_type"
        }
    if isinstance(value, set):
        return sorted(value)
    return [describe(item) for item in value]


def describe_settings() -> dict[str, object]:
    scene = bpy.context.scene
    return {
        "render": describe(scene.render),
        "cycles": describe(scene.cycles),
        "view_settings": describe(scene.view_settings),
        "display_settings": describe(scene.display_settings),
        "preferences": describe(bpy.context.preferences.addons["cycles"].preferences),
    }


def describe_image(path: Path) -> dict[str, object]:
    image = bpy.data.images.load(str(path))
    pixels = image.pixels[:]
    colors = pixels[0::4] + pixels[1::4] + pixels[2::4]
    return {"size": list(image.size), "brightness": sum(colors) / len(colors)}


def main() -> None:
    case = json.loads(Path(sys.argv[-1]).read_text())
    render_preview = runpy.run_path(case["source"])["render_preview"]
    scene = bpy.context.scene
    target = Path(case["target"])
    report: dict[str, object] = {}

    for path, value in case["settings"]:
        owner, name = path.rsplit(".", 1)
        setattr(scene.path_resolve(owner), name, value)
    if not case["camera"]:
        bpy.data.objects.remove(scene.camera)
    bpy.context.preferences.addons["cycles"].preferences.refresh_devices()

    def record_write(*_: object) -> None:
        report["during"] = describe_settings()
        report["files_at_write"] = sorted(p.name for p in target.parent.iterdir())
        if target.exists():
            report["target_at_write"] = target.read_bytes().hex()

    bpy.app.handlers.render_write.append(record_write)
    report["before"] = describe_settings()
    try:
        report["result"] = render_preview(target, **case["arguments"])
    except (RuntimeError, OSError) as error:
        report["error"] = str(error)
    report["after"] = describe_settings()
    if "result" in report:
        report["image"] = describe_image(target)
    Path(case["report"]).write_text(json.dumps(report))


if __name__ == "__main__":
    main()
