import io
import subprocess
import tarfile
from pathlib import Path

import pytest

from berd.worker import kernel_sets
from berd.worker.kernel_caches import Folders
from berd.worker.kernel_sets import (
    MOTION_BLUR,
    NO_DRIVER,
    NO_SET,
    NOT_UNPACKED,
    RAY_TRACING,
    SET_MARKER,
    SETS,
    CompiledByBerd,
    KernelSet,
    NoKernelsError,
    compiled_sets,
    driver_version,
    folder_of_the_card,
    keep_the_set,
)

BACKEND = "OPTIX"
BLENDER = "5.2.5"
CARD = "A10"
DRIVER = "620.70.06"
OF_THE_DRIVER = {
    "optix/optix7cache.db": b"optix" * 1000,
    "compute/.metadata": b"8 bytes.",
}


def folders_below(root: Path) -> Folders:
    return {"optix": root / "optix", "compute": root / "compute"}


def filled(root: Path, files: dict[str, bytes] = OF_THE_DRIVER) -> Folders:
    for name, content in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(content)
    return folders_below(root)


def held_by(folders: Folders) -> dict[str, bytes]:
    return {
        f"{name}/{path.relative_to(folder).as_posix()}": path.read_bytes()
        for name, folder in folders.items()
        if folder.is_dir()
        for path in folder.rglob("*")
        if path.is_file()
    }


def worker_with(
    root: Path, told: list[str], driver: str = DRIVER, card: str = CARD
) -> CompiledByBerd:
    return CompiledByBerd(
        root,
        BACKEND,
        BLENDER,
        card,
        told.append,
        driver=lambda: driver,
        clock=lambda: 10.0,
    )


def test_set_lies_below_its_backend_its_blender_and_its_card_and_is_named_by_its_driver(
    tmp_path: Path,
) -> None:
    kernels = KernelSet(BACKEND, BLENDER, CARD, DRIVER)

    assert kernels.below(tmp_path) == tmp_path / "OPTIX/5.2.5/A10/620.70.06.tar"
    assert folder_of_the_card(tmp_path, BACKEND, BLENDER, CARD) == (
        tmp_path / "OPTIX/5.2.5/A10"
    )
    assert str(kernels) == "the A10 with the driver 620.70.06"


@pytest.mark.parametrize("name", ["../../jobs/a", "/etc", "..", "A10/../L40S", ""])
def test_no_name_of_a_card_or_a_driver_puts_a_set_outside_the_place_of_the_sets(
    tmp_path: Path, name: str
) -> None:
    for kernels in (
        KernelSet(BACKEND, BLENDER, name, DRIVER),
        KernelSet(BACKEND, BLENDER, CARD, name),
        KernelSet(name, name, name, name),
    ):
        archive = kernels.below(tmp_path)

        assert archive.resolve().is_relative_to(tmp_path.resolve())
        assert len(archive.relative_to(tmp_path).parts) == 4


def test_sets_berd_compiles_are_a_scene_with_and_without_motion_blur_and_ray_tracing() -> (
    None
):
    assert SETS == ((), (MOTION_BLUR,), (RAY_TRACING,), (MOTION_BLUR, RAY_TRACING))


def test_worker_starts_with_the_kernels_that_were_kept_for_its_card_and_driver(
    tmp_path: Path,
) -> None:
    kept = keep_the_set(
        KernelSet(BACKEND, BLENDER, CARD, DRIVER),
        tmp_path / "sets",
        filled(tmp_path / "compiled"),
    )
    told: list[str] = []
    worker = worker_with(tmp_path / "sets", told)
    of_the_worker = folders_below(tmp_path / "worker")

    assert worker.unpack_into(of_the_worker) is True

    assert held_by(of_the_worker) == OF_THE_DRIVER
    assert worker.missing is None
    megabytes = f"{kept.stat().st_size / 1_000_000:.1f} MB"
    assert told == [
        "the kernels berd compiled for the A10 with the driver 620.70.06 are "
        f"unpacked: {megabytes} in 0.00 seconds"
    ]


@pytest.mark.parametrize(
    ("driver", "card"), [("621.00.01", CARD), (DRIVER, "L40S"), ("621.00.01", "L40S")]
)
def test_worker_with_another_driver_or_another_card_takes_no_set_and_names_the_one_it_misses(
    tmp_path: Path, driver: str, card: str
) -> None:
    keep_the_set(
        KernelSet(BACKEND, BLENDER, CARD, DRIVER),
        tmp_path / "sets",
        filled(tmp_path / "compiled"),
    )
    told: list[str] = []
    worker = worker_with(tmp_path / "sets", told, driver, card)
    of_the_worker = folders_below(tmp_path / "worker")

    assert worker.unpack_into(of_the_worker) is False

    assert held_by(of_the_worker) == {}
    assert worker.missing == KernelSet(BACKEND, BLENDER, card, driver)
    assert told == [
        f"{NO_SET} the {card} with the driver {driver}, the driver compiles its kernels"
    ]


def test_worker_whose_driver_cannot_be_read_takes_no_set_and_misses_none(
    tmp_path: Path,
) -> None:
    def no_driver() -> str:
        raise OSError("nvidia-smi is not there")

    told: list[str] = []
    worker = CompiledByBerd(
        tmp_path, BACKEND, BLENDER, CARD, told.append, driver=no_driver
    )

    assert worker.unpack_into(folders_below(tmp_path / "worker")) is False

    assert worker.missing is None
    assert told == [f"{NO_DRIVER} OSError('nvidia-smi is not there')"]


def test_set_that_is_no_archive_is_not_unpacked_and_the_worker_says_so(
    tmp_path: Path,
) -> None:
    archive = KernelSet(BACKEND, BLENDER, CARD, DRIVER).below(tmp_path / "sets")
    archive.parent.mkdir(parents=True)
    archive.write_bytes(b"not a tar file")
    told: list[str] = []
    of_the_worker = folders_below(tmp_path / "worker")

    assert worker_with(tmp_path / "sets", told).unpack_into(of_the_worker) is False

    assert held_by(of_the_worker) == {}
    assert len(told) == 1
    assert told[0].startswith(f"{NOT_UNPACKED} ReadError(")


def test_set_puts_nothing_outside_the_folders_of_the_driver(tmp_path: Path) -> None:
    archive = KernelSet(BACKEND, BLENDER, CARD, DRIVER).below(tmp_path / "sets")
    archive.parent.mkdir(parents=True)
    with tarfile.open(archive, "w") as packed:
        for name in ("optix/../../outside", "elsewhere/file", "optix/inside"):
            member = tarfile.TarInfo(name)
            member.size = 4
            packed.addfile(member, fileobj=io.BytesIO(b"data"))
    of_the_worker = folders_below(tmp_path / "worker")

    assert worker_with(tmp_path / "sets", []).unpack_into(of_the_worker) is True

    assert held_by(of_the_worker) == {"optix/inside": b"data"}
    assert not (tmp_path / "outside").exists()
    assert not (tmp_path / "elsewhere").exists()


def test_set_is_kept_whole_and_a_newer_one_takes_the_place_of_the_old(
    tmp_path: Path,
) -> None:
    kernels = KernelSet(BACKEND, BLENDER, CARD, DRIVER)
    first = keep_the_set(kernels, tmp_path / "sets", filled(tmp_path / "first"))
    newer = {"optix/optix7cache.db": b"with more kernels" * 2000}

    second = keep_the_set(
        kernels, tmp_path / "sets", filled(tmp_path / "second", newer)
    )

    assert first == second == kernels.below(tmp_path / "sets")
    assert [left.name for left in second.parent.iterdir()] == ["620.70.06.tar"]
    of_the_worker = folders_below(tmp_path / "worker")
    assert worker_with(tmp_path / "sets", []).unpack_into(of_the_worker) is True
    assert held_by(of_the_worker) == newer


def test_set_that_cannot_be_packed_leaves_the_old_one_and_nothing_beside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kernels = KernelSet(BACKEND, BLENDER, CARD, DRIVER)
    keep_the_set(kernels, tmp_path / "sets", filled(tmp_path / "first"))

    def cannot_pack(folders: Folders, archive: Path) -> None:
        archive.write_bytes(b"half of a")
        raise OSError("No space left on device")

    monkeypatch.setattr(kernel_sets, "pack", cannot_pack)
    with pytest.raises(OSError, match="No space left"):
        keep_the_set(kernels, tmp_path / "sets", filled(tmp_path / "second"))

    archive = kernels.below(tmp_path / "sets")
    assert [left.name for left in archive.parent.iterdir()] == ["620.70.06.tar"]
    of_the_worker = folders_below(tmp_path / "worker")
    assert worker_with(tmp_path / "sets", []).unpack_into(of_the_worker) is True
    assert held_by(of_the_worker) == OF_THE_DRIVER


def test_driver_is_the_version_nvidia_smi_names_for_the_card() -> None:
    asked: list[tuple[str, ...]] = []

    def nvidia_smi(command: tuple[str, ...], **settings: object) -> object:
        asked.append(command)
        assert settings["check"] is True
        return subprocess.CompletedProcess(command, 0, "620.70.06\n", "")

    assert driver_version(nvidia_smi) == "620.70.06"
    assert asked == [
        ("nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader")
    ]


def test_machine_whose_nvidia_smi_names_no_driver_has_none() -> None:
    def nvidia_smi(command: tuple[str, ...], **settings: object) -> object:
        return subprocess.CompletedProcess(command, 0, "\n", "")

    with pytest.raises(NoKernelsError, match="named no driver version"):
        driver_version(nvidia_smi)


def test_what_blender_said_of_each_set_is_read_from_its_output() -> None:
    output = [
        "Blender 5.2.5 LTS",
        f'{SET_MARKER}{{"features": [], "seconds": 1.23}}',
        "Fra:1 Mem:12.3M | Rendering",
        f'{SET_MARKER}{{"features": ["ray_tracing"], "seconds": 75.35}}',
    ]

    assert compiled_sets(output) == [
        {"features": [], "seconds": 1.23},
        {"features": ["ray_tracing"], "seconds": 75.35},
    ]
