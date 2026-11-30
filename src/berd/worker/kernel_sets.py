"""The kernels `berd` compiles itself: one set for a card and a driver.

A render worker opens a scene a user gave, so nothing it writes may reach
another job. A set is therefore made by a function of the app that opens
Blender's own start scene and no file of a user, and kept in a place a render
worker mounts to read and cannot write.

Measured on Modal on 30 November 2026, on A10 cards with the driver 620.70.06:

- **A set made from Blender's own scene serves a user's scene.** A scene with
  motion blur and a ray-tracing shader rendered its first frame in 8.6 seconds
  with the set, and in 149 seconds on a card that had none.
- **Only a ray-tracing shader costs time:** 75 seconds for each set that has
  one, about 1 second for a set that has none.
- **A set made on one machine serves another of the same card,** also in
  another region.
"""

import json
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from berd.worker.kernel_caches import Folders, megabytes, pack, unpack

# Where a container has the place of the sets: a worker to read, the function
# that compiles to write.
SETS_FOLDER = "/var/lib/berd/kernel-sets"
SET_MARKER = "berd-kernel-set "
DRIVER_QUERY = ("nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader")
QUERY_SECONDS = 30
MOTION_BLUR = "motion_blur"
RAY_TRACING = "ray_tracing"
# What is compiled for a card: a scene with or without motion blur, with or
# without a ray-tracing shader. Hair, point clouds and caustics are left to the
# worker that meets them, which compiles as it did before.
SETS: tuple[tuple[str, ...], ...] = (
    (),
    (MOTION_BLUR,),
    (RAY_TRACING,),
    (MOTION_BLUR, RAY_TRACING),
)
NO_DRIVER = "the driver of the card was not read, so the driver compiles its kernels:"
NO_SET = "berd has compiled no kernels for"
NOT_UNPACKED = "the kernels berd compiled were not unpacked, the driver compiles them:"


class NoKernelsError(Exception):
    pass


def driver_version(
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str:
    """The version of the NVIDIA driver, as the card of this machine reports it."""
    asked = run(
        DRIVER_QUERY,
        capture_output=True,
        text=True,
        timeout=QUERY_SECONDS,
        check=True,
    )
    versions = asked.stdout.split()
    if not versions:
        raise NoKernelsError("nvidia-smi named no driver version")
    return versions[0]


def name_of(part: str) -> str:
    """A part of the path of a set: no folder of its own, nothing above it."""
    kept = "".join(
        letter if letter.isalnum() or letter in "._-" else "_" for letter in part
    )
    return kept.strip(".") or "_"


@dataclass(frozen=True)
class KernelSet:
    """The kernels of one backend, one Blender, one card and one driver."""

    backend: str
    blender_version: str
    card: str
    driver: str

    def below(self, root: Path) -> Path:
        parts = (self.backend, self.blender_version, self.card)
        folder = root.joinpath(*(name_of(part) for part in parts))
        return folder / f"{name_of(self.driver)}.tar"

    def __str__(self) -> str:
        return f"the {self.card} with the driver {self.driver}"


def folder_of_the_card(
    root: Path, backend: str, blender_version: str, card: str
) -> Path:
    return KernelSet(backend, blender_version, card, "any").below(root).parent


@dataclass
class CompiledByBerd:
    """What a render worker takes from the place of the sets, and never writes."""

    root: Path
    backend: str
    blender_version: str
    card: str
    tell: Callable[[str], object]
    driver: Callable[[], str] = driver_version
    clock: Callable[[], float] = time.monotonic
    # The set this machine looked for and did not find.
    missing: KernelSet | None = None

    def unpack_into(self, folders: Folders) -> bool:
        """Unpacks the set of this machine's card and driver. False when there is none."""
        try:
            driver = self.driver()
        except Exception as error:
            self.tell(f"{NO_DRIVER} {error!r}")
            return False
        kernels = KernelSet(self.backend, self.blender_version, self.card, driver)
        archive = kernels.below(self.root)
        if not archive.is_file():
            self.missing = kernels
            self.tell(f"{NO_SET} {kernels}, the driver compiles its kernels")
            return False
        began = self.clock()
        try:
            unpack(archive, folders)
        except Exception as error:
            self.tell(f"{NOT_UNPACKED} {error!r}")
            return False
        self.tell(
            f"the kernels berd compiled for {kernels} are unpacked: "
            f"{megabytes(archive)} in {self.clock() - began:.2f} seconds"
        )
        return True


def compiled_sets(output: Sequence[str]) -> list[dict[str, object]]:
    """What the script in Blender said of each set it rendered."""
    return [
        json.loads(line[len(SET_MARKER) :])
        for line in output
        if line.startswith(SET_MARKER)
    ]


def keep_the_set(kernels: KernelSet, root: Path, folders: Folders) -> Path:
    """Packs the driver's caches as the set, whole or not at all.

    It is written beside its place and moved there, so a worker that reads
    meanwhile finds the set that was there before or the new one.
    """
    archive = kernels.below(root)
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=archive.parent, prefix=f".{archive.name}.", suffix=".part", delete=False
    ) as partial:
        beside = Path(partial.name)
    try:
        pack(folders, beside)
        beside.replace(archive)
    finally:
        beside.unlink(missing_ok=True)
    return archive
