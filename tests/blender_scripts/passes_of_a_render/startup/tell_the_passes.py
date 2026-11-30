import json
import os
from pathlib import Path

import bpy

SEEN = Path(os.environ["BERD_TEST_PASSES_SEEN"])


def switched_on(layer: bpy.types.ViewLayer) -> list[str]:
    return sorted(
        held.identifier
        for settings in (layer, layer.cycles, layer.eevee)
        for held in settings.bl_rna.properties
        if held.type == "BOOLEAN"
        and "pass" in held.identifier
        and getattr(settings, held.identifier)
    )


@bpy.app.handlers.persistent
def tell_what_is_rendered(scene: bpy.types.Scene, *_: object) -> None:
    rendered = [
        {
            "on": switched_on(layer),
            "light_groups": [group.name for group in layer.lightgroups],
            "aovs": [aov.name for aov in layer.aovs],
        }
        for layer in scene.view_layers
    ]
    with SEEN.open("a") as seen:
        seen.write(json.dumps(rendered) + "\n")


def register() -> None:
    bpy.app.handlers.render_pre.append(tell_what_is_rendered)
