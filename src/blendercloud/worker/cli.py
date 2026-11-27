import argparse
import json
import os
import sys
from collections.abc import Sequence
from typing import Any

from blendercloud.blender_executable import BLENDER_VARIABLE, chosen_blender
from blendercloud.core.job import Chunk, JobError
from blendercloud.core.snapshot import SnapshotError
from blendercloud.core.storage import InvalidKeyError, ObjectNotFoundError, Storage
from blendercloud.core.storage_setting import STORAGE_VARIABLE, storage_named
from blendercloud.worker.render_chunk import RenderError, render_chunk
from blendercloud.worker.stitch import StitchError, stitch


def run_render_chunk(storage: Storage, options: argparse.Namespace) -> dict[str, Any]:
    frames = render_chunk(
        storage,
        options.job,
        Chunk(options.start, options.end),
        blender=chosen_blender(options.blender),
    )
    return {"job": options.job, "rendered": frames}


def run_stitch(storage: Storage, options: argparse.Namespace) -> dict[str, Any]:
    return {
        "job": options.job,
        "video": stitch(storage, options.job, ffmpeg=options.ffmpeg),
    }


def parse(arguments: Sequence[str] | None) -> argparse.Namespace:
    storage_folder = os.environ.get(STORAGE_VARIABLE)
    parser = argparse.ArgumentParser(
        prog="bcloud-worker", description="Render and stitch the frames of a job."
    )
    commands = parser.add_subparsers(metavar="command", required=True)
    render = commands.add_parser(
        "render-chunk", help="render a range of frames of a job into storage"
    )
    render.add_argument("--start", type=int, required=True, help="first frame")
    render.add_argument("--end", type=int, required=True, help="last frame")
    render.add_argument(
        "--blender",
        help=(
            f"Blender executable (default: ${BLENDER_VARIABLE}, then the one "
            "bcloud blender install installed, then blender)"
        ),
    )
    render.set_defaults(run=run_render_chunk)
    video = commands.add_parser(
        "stitch", help="check the frames of a job and encode them into its video"
    )
    video.add_argument(
        "--ffmpeg", default="ffmpeg", help="ffmpeg executable (default: ffmpeg)"
    )
    video.set_defaults(run=run_stitch)
    for command in (render, video):
        command.add_argument("--job", required=True, help="job id")
        command.add_argument(
            "--storage",
            default=storage_folder,
            required=storage_folder is None,
            help=(
                "storage: a folder, or modal://NAME for the Modal Volume NAME "
                f"(default: ${STORAGE_VARIABLE})"
            ),
        )
    return parser.parse_args(arguments)


def main(arguments: Sequence[str] | None = None) -> int:
    options = parse(arguments)
    try:
        result = options.run(storage_named(options.storage), options)
    except (
        JobError,
        RenderError,
        StitchError,
        SnapshotError,
        InvalidKeyError,
        ObjectNotFoundError,
        OSError,
    ) as error:
        print(f"bcloud-worker: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0
