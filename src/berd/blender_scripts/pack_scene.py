import json
import os
import runpy
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path, PurePath

import bpy
from blender_asset_tracer import blendfile, file_usage
from blender_asset_tracer.cli.pack import perform_path_rewriting

FILES_DIRECTORY = "files"
EVERY_FILE_OF_A_SEQUENCE = {"SKIP_PACKED", "SKIP_WEAK_REFERENCES", "EXPAND_SEQUENCES"}
SEQUENCE_FILES = Path(__file__).with_name("sequence_files.py")
GLOBALS_OF_A_FILE = b"GLOB"
SCENE_THAT_RENDERS = b"curscene"
SCENE_OF_THE_FILE = b"SC"
ENGINE_OF_A_SCENE = (b"r", b"engine")


def engine_the_file_names(scene_file: Path, scene: bpy.types.Scene) -> str:
    with blendfile.BlendFile(scene_file) as stored:
        (of_the_file,) = stored.find_blocks_from_code(GLOBALS_OF_A_FILE)
        renders = of_the_file.get_pointer(SCENE_THAT_RENDERS)
        if renders is None or renders.code != SCENE_OF_THE_FILE:
            return scene.render.engine
        return renders.get(ENGINE_OF_A_SCENE, as_str=True)


def point_caches(scene: bpy.types.Scene) -> Iterator[tuple[str, bpy.types.PointCache]]:
    for item in scene.objects:
        for modifier in item.modifiers:
            name = f"{item.name}: {modifier.name}"
            if not modifier.show_render:
                continue
            if modifier.type in {"CLOTH", "SOFT_BODY"}:
                yield name, modifier.point_cache
            elif modifier.type == "PARTICLE_SYSTEM":
                system = modifier.particle_system
                if system.settings.type == "EMITTER" or system.use_hair_dynamics:
                    yield name, system.point_cache
            elif modifier.type == "DYNAMIC_PAINT" and modifier.canvas_settings:
                for surface in modifier.canvas_settings.canvas_surfaces:
                    if surface.is_cache_user:
                        yield f"{name}: {surface.name}", surface.point_cache
    world = scene.rigidbody_world
    if world and world.enabled and world.collection and world.collection.objects:
        yield "Rigid body world", world.point_cache


def fluid_domains(scene: bpy.types.Scene) -> Iterator[tuple[str, bpy.types.Modifier]]:
    for item in scene.objects:
        for modifier in item.modifiers:
            if (
                modifier.type == "FLUID"
                and modifier.fluid_type == "DOMAIN"
                and modifier.show_render
            ):
                yield f"{item.name}: {modifier.name}", modifier


def unbaked_simulations(scene: bpy.types.Scene) -> list[str]:
    problems = []
    for name, cache in point_caches(scene):
        if not cache.is_baked:
            problems.append(f"{name} is not baked")
        elif cache.use_disk_cache and not cache.use_external:
            problems.append(f"{name} is baked to a disk cache next to the scene file")
    for name, modifier in fluid_domains(scene):
        domain = modifier.domain_settings
        if domain.cache_type == "REPLAY" or not domain.has_cache_baked_data:
            problems.append(f"{name} is not baked")
    return problems


def packed_file(origin: Path, source: Path, path: PurePath) -> dict[str, str]:
    return {"path": path.as_posix(), "source": str(source), "origin": str(origin)}


def files_used(folder: Path) -> tuple[list[dict[str, str]], list[str]]:
    repository = file_usage.dependencies_of_current_blendfile(
        folder, file_usage.Options(relocated_root=PurePath(FILES_DIRECTORY))
    )
    failures = perform_path_rewriting(repository)
    if failures:
        sys.exit(
            "Paths could not be rewritten in: "
            + "; ".join(f"{path} ({error})" for path, error in failures.items())
        )
    scene = repository.file_infoes[repository.packed_source_file]
    if scene.rewritten_file_path:
        shutil.move(scene.rewritten_file_path, scene.source_path)
    known = {
        path: file
        for path, file in repository.file_infoes.items()
        if not path.is_relative_to(folder)
    }
    folders = {path.parent: file.relpath_in_pack.parent for path, file in known.items()}
    sequences = {}

    def add_file_of_a_sequence(owner: bpy.types.ID, path: str, meta: object) -> None:
        file = file_usage.path_absolute(path, library=owner.library)
        if meta.is_expanded and file not in known and file.parent in folders:
            sequences[file] = folders[file.parent] / file.name

    bpy.data.file_path_foreach(add_file_of_a_sequence, flags=EVERY_FILE_OF_A_SEQUENCE)
    packed = [
        packed_file(path, file.path_to_pack, file.relpath_in_pack)
        for path, file in known.items()
        if path.exists()
    ]
    packed += [packed_file(path, path, target) for path, target in sequences.items()]
    return packed, sorted(str(path) for path in known if not path.exists())


def sequences_with_holes(scene: bpy.types.Scene) -> list[dict[str, object]]:
    sequences = runpy.run_path(str(SEQUENCE_FILES))["sequences"]
    holes = []
    for held, files in sorted(sequences(scene).items()):
        missing = [file for file in files - {held} if not Path(file).exists()]
        if missing:
            holes.append(
                {
                    "sequence": os.path.normpath(held),
                    "missing": sorted(map(os.path.normpath, missing)),
                }
            )
    return holes


def main() -> None:
    scene_file, report_file = sys.argv[sys.argv.index("--") + 1 :]
    bpy.ops.wm.open_mainfile(filepath=scene_file, use_scripts=False)
    scripts = bpy.app.autoexec_fail_message if bpy.app.autoexec_fail else None
    engine = engine_the_file_names(Path(scene_file), bpy.context.scene)
    simulations = unbaked_simulations(bpy.context.scene)
    sequences = sequences_with_holes(bpy.context.scene)
    packed, missing = files_used(Path(scene_file).parent)
    report = {
        "engine": engine,
        "scripts": scripts,
        "simulations": simulations,
        "missing": missing,
        "sequences": sequences,
        "files": packed,
    }
    Path(report_file).write_text(json.dumps(report))


if __name__ == "__main__":
    main()
