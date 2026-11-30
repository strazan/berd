import json
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from berd.backends.job_process import open_job
from berd.backends.modal_app import (
    COMPILE_SCRIPT,
    KERNELS_ARE_COMPILED,
    KERNELS_NOT_ASKED_FOR,
    MARK_NOT_LOOKED_FOR,
    SET_IS_KEPT,
    SET_IS_THERE,
    SETS_NOT_LISTED,
    KernelsForLaterJobs,
    a_worker_left_its_mark,
    card_has_a_set,
    compile_kernels_beside,
    compiled_by_berd,
    compiled_kernels,
    kernel_set_missing_key,
    tell_the_job_of_the_missing_set,
)
from berd.core.job import JobSpec, spec_key
from berd.core.local_storage import LocalFolderStorage
from berd.worker.kernel_caches import Folders
from berd.worker.kernel_sets import (
    SET_MARKER,
    SETS,
    CompiledByBerd,
    KernelSet,
    NoKernelsError,
)

BLENDER = "5.2.5"
CARD = "A10"
DRIVER = "620.70.06"
JOB_ID = "3f9a1c0b77e2"
OF_THE_DRIVER = {
    "optix/optix7cache.db": b"optix" * 1000,
    "compute/.metadata": b"8 bytes.",
}


def folders_below(root: Path) -> Folders:
    return {"optix": root / "optix", "compute": root / "compute"}


class BlenderStandIn:
    """Stands where Blender is started: the driver fills its folders, Blender names its sets."""

    def __init__(self, folders: Folders, status: int = 0) -> None:
        self.folders = folders
        self.status = status
        self.commands: list[list[str]] = []

    def __call__(self, command: list[str], **settings: Any) -> object:
        self.commands.append(command)
        if self.status:
            return subprocess.CompletedProcess(
                command,
                self.status,
                "Blender 5.2.5\n",
                "no OPTIX device on this worker\n",
            )
        for name, content in OF_THE_DRIVER.items():
            folder, _, below = name.partition("/")
            (self.folders[folder] / below).parent.mkdir(parents=True, exist_ok=True)
            (self.folders[folder] / below).write_bytes(content)
        said = [
            SET_MARKER + json.dumps({"features": list(chosen), "seconds": 2.5})
            for chosen in SETS
        ]
        return subprocess.CompletedProcess(command, 0, "\n".join(said) + "\n", "")


class VolumeStandIn:
    def __init__(self) -> None:
        self.commits = 0

    def commit(self) -> None:
        self.commits += 1

    def reload(self) -> None:
        raise AssertionError("nothing reloads the place of the sets")


def test_kernels_are_compiled_from_blenders_own_scene_and_kept_for_the_card_and_its_driver(
    tmp_path: Path,
) -> None:
    folders, volume, told = folders_below(tmp_path / "driver"), VolumeStandIn(), []
    blender = BlenderStandIn(folders)

    compiled = compiled_kernels(
        CARD,
        BLENDER,
        volume,
        blender="/opt/blender/blender",
        root=tmp_path / "sets",
        folders=folders,
        driver=lambda: DRIVER,
        run=blender,
        tell=told.append,
    )

    (command,) = blender.commands
    assert command == [
        "/opt/blender/blender",
        "--background",
        "--factory-startup",
        "--python-exit-code",
        "1",
        "--python",
        str(COMPILE_SCRIPT),
        "--",
        "--backend",
        "OPTIX",
        "--sets",
        json.dumps(SETS),
    ]
    assert COMPILE_SCRIPT.is_file()
    assert compiled == {
        "card": CARD,
        "driver": DRIVER,
        "compiled": [{"features": list(chosen), "seconds": 2.5} for chosen in SETS],
    }
    assert volume.commits == 1
    worker = CompiledByBerd(
        tmp_path / "sets", "OPTIX", BLENDER, CARD, lambda line: None, lambda: DRIVER
    )
    of_a_worker = folders_below(tmp_path / "worker")
    assert worker.unpack_into(of_a_worker) is True
    assert (of_a_worker["optix"] / "optix7cache.db").read_bytes() == b"optix" * 1000
    assert told == [
        f"{SET_IS_KEPT} the A10 with the driver 620.70.06: 4 sets in 10 seconds, 0.0 MB"
    ]


def test_card_whose_kernels_are_kept_for_its_driver_compiles_none_again(
    tmp_path: Path,
) -> None:
    folders, volume, told = folders_below(tmp_path / "driver"), VolumeStandIn(), []
    kept = KernelSet("OPTIX", BLENDER, CARD, DRIVER).below(tmp_path / "sets")
    kept.parent.mkdir(parents=True)
    kept.write_bytes(b"kept before")
    blender = BlenderStandIn(folders)

    compiled = compiled_kernels(
        CARD,
        BLENDER,
        volume,
        root=tmp_path / "sets",
        folders=folders,
        driver=lambda: DRIVER,
        run=blender,
        tell=told.append,
    )

    assert compiled == {"card": CARD, "driver": DRIVER, "compiled": []}
    assert blender.commands == []
    assert volume.commits == 0
    assert kept.read_bytes() == b"kept before"
    assert told == [f"{SET_IS_THERE} the A10 with the driver 620.70.06"]


def test_card_with_a_newer_driver_gets_a_set_of_its_own_beside_the_old_one(
    tmp_path: Path,
) -> None:
    folders = folders_below(tmp_path / "driver")
    older = KernelSet("OPTIX", BLENDER, CARD, DRIVER).below(tmp_path / "sets")
    older.parent.mkdir(parents=True)
    older.write_bytes(b"of the older driver")

    compiled_kernels(
        CARD,
        BLENDER,
        root=tmp_path / "sets",
        folders=folders,
        driver=lambda: "621.00.01",
        run=BlenderStandIn(folders),
        tell=lambda line: None,
    )

    assert sorted(kept.name for kept in older.parent.iterdir()) == [
        "620.70.06.tar",
        "621.00.01.tar",
    ]
    assert older.read_bytes() == b"of the older driver"


def test_blender_that_compiles_nothing_keeps_no_set_and_says_what_blender_said(
    tmp_path: Path,
) -> None:
    folders, volume = folders_below(tmp_path / "driver"), VolumeStandIn()

    with pytest.raises(NoKernelsError) as told:
        compiled_kernels(
            CARD,
            BLENDER,
            volume,
            root=tmp_path / "sets",
            folders=folders,
            driver=lambda: DRIVER,
            run=BlenderStandIn(folders, status=1),
            tell=lambda line: None,
        )

    assert str(told.value) == (
        "Blender compiled no kernels for the A10 with the driver 620.70.06, it "
        "exited with status 1:\nBlender 5.2.5\nno OPTIX device on this worker"
    )
    assert not (tmp_path / "sets").exists()
    assert volume.commits == 0


class Listed:
    def __init__(self, path: str) -> None:
        self.path = path


@pytest.mark.parametrize(
    ("there", "has_one"),
    [
        (["OPTIX/5.2.5/A10/620.70.06.tar"], True),
        (["OPTIX/5.2.5/A10/619.00.00.tar", "OPTIX/5.2.5/A10/620.70.06.tar"], True),
        (["OPTIX/5.2.5/A10/.620.70.06.tar.x1.part"], False),
        ([], False),
    ],
)
def test_card_has_a_set_when_one_is_listed_for_it_with_whatever_driver(
    there: list[str], has_one: bool
) -> None:
    asked: list[str] = []

    def listed(folder: str) -> list[Listed]:
        asked.append(folder)
        return [Listed(path) for path in there]

    assert card_has_a_set(CARD, BLENDER, listed) is has_one
    assert asked == ["/OPTIX/5.2.5/A10"]


def test_card_whose_folder_is_not_there_has_no_set_and_another_failure_is_not_hidden() -> (
    None
):
    def not_there(folder: str) -> list[Listed]:
        raise FileNotFoundError(folder)

    def modal_is_down(folder: str) -> list[Listed]:
        raise ConnectionError("Modal did not answer")

    assert card_has_a_set(CARD, BLENDER, not_there) is False
    with pytest.raises(ConnectionError):
        card_has_a_set(CARD, BLENDER, modal_is_down)


def lines_of(written: str) -> list[str]:
    return [line.split(f"berd job {JOB_ID}: ", 1)[1] for line in written.splitlines()]


class Asked:
    """Stands where the function that compiles is asked for."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, job_id: str, card: str, blender_version: str) -> None:
        self.calls.append((job_id, card, blender_version))


def kernels_of_a_job(
    asked: Asked, there: bool | Exception = False, job_id: str = JOB_ID
) -> KernelsForLaterJobs:
    def has_a_set(card: str, blender_version: str) -> bool:
        if isinstance(there, Exception):
            raise there
        return there

    return KernelsForLaterJobs(job_id, has_a_set, asked)


def test_job_with_a_gpu_has_the_kernels_of_its_card_compiled_when_berd_holds_none(
    capsys: pytest.CaptureFixture[str],
) -> None:
    none, some = Asked(), Asked()

    kernels_of_a_job(none, there=False).at_the_start(CARD, BLENDER)
    kernels_of_a_job(some, there=True).at_the_start("L40S", BLENDER)

    assert none.calls == [(JOB_ID, CARD, BLENDER)]
    assert some.calls == []
    assert capsys.readouterr().out == ""


def test_job_goes_on_and_compiles_nothing_when_the_sets_cannot_be_listed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    asked = Asked()
    kernels = kernels_of_a_job(asked, ConnectionError("Modal did not answer"))

    kernels.at_the_start(CARD, BLENDER)

    assert asked.calls == []
    assert lines_of(capsys.readouterr().out) == [
        f"{SETS_NOT_LISTED} ConnectionError('Modal did not answer')"
    ]


def job_in(tmp_path: Path, gpu: str | None = CARD) -> tuple[LocalFolderStorage, str]:
    storage = LocalFolderStorage(tmp_path)
    return storage, open_job(storage, spec_with(gpu))


def test_mark_of_a_worker_has_the_kernels_of_the_jobs_card_compiled_at_its_end(
    tmp_path: Path,
) -> None:
    storage, job_id = job_in(tmp_path)
    without, with_a_mark = Asked(), Asked()
    told: list[str] = []

    before = kernels_of_a_job(without, there=True, job_id=job_id)
    before.at_the_start(CARD, BLENDER)
    before.at_the_end(storage)
    tell_the_job_of_the_missing_set(storage, job_id, told.append)
    after = kernels_of_a_job(with_a_mark, there=True, job_id=job_id)
    after.at_the_start(CARD, BLENDER)
    after.at_the_end(storage)

    assert storage.get(kernel_set_missing_key(job_id)) == b""
    assert kernel_set_missing_key(job_id) == f"jobs/{job_id}/kernel-set-missing"
    assert without.calls == []
    assert with_a_mark.calls == [(job_id, CARD, BLENDER)]
    assert told == []


def test_job_asks_for_the_function_once_though_its_card_had_no_set_and_a_worker_left_its_mark(
    tmp_path: Path,
) -> None:
    storage, job_id = job_in(tmp_path)
    tell_the_job_of_the_missing_set(storage, job_id, lambda line: None)
    asked = Asked()
    kernels = kernels_of_a_job(asked, there=False, job_id=job_id)

    kernels.at_the_start(CARD, BLENDER)
    kernels.at_the_end(storage)
    kernels.at_the_end(storage)
    kernels.at_the_start(CARD, BLENDER)

    assert asked.calls == [(job_id, CARD, BLENDER)]


def test_mark_in_a_job_that_asked_with_two_cards_has_the_kernels_of_both_compiled_once(
    tmp_path: Path,
) -> None:
    storage, job_id = job_in(tmp_path)
    tell_the_job_of_the_missing_set(storage, job_id, lambda line: None)
    asked = Asked()
    kernels = kernels_of_a_job(asked, there=True, job_id=job_id)

    kernels.at_the_start(CARD, BLENDER)
    kernels.at_the_start("L40S", BLENDER)
    kernels.at_the_start("L40S", BLENDER)
    kernels.at_the_end(storage)
    kernels.at_the_end(storage)

    assert asked.calls == [(job_id, CARD, BLENDER), (job_id, "L40S", BLENDER)]


def test_card_a_job_went_on_to_gets_its_kernels_compiled_when_berd_holds_none_for_it(
    tmp_path: Path,
) -> None:
    storage, job_id = job_in(tmp_path)
    asked = Asked()
    holds = {CARD}
    kernels = KernelsForLaterJobs(
        job_id, lambda card, blender_version: card in holds, asked
    )

    kernels.at_the_start(CARD, BLENDER)
    kernels.at_the_start("L40S", BLENDER)
    kernels.at_the_end(storage)

    assert asked.calls == [(job_id, "L40S", BLENDER)]


class MarkIsNotRead(LocalFolderStorage):
    def get(self, key: str) -> bytes:
        raise AssertionError(f"{key} is read")

    def get_file(self, key: str, path: Path) -> None:
        raise AssertionError(f"{key} is read")


def test_what_a_worker_wrote_into_its_mark_and_into_its_job_names_no_card_and_is_not_read(
    tmp_path: Path,
) -> None:
    storage, job_id = job_in(tmp_path)
    storage.put(kernel_set_missing_key(job_id), b"compile for the B200" * 1000)
    of_the_worker = replace(spec_with("B200"), blender_version="9.9.9")
    storage.put(spec_key(job_id), of_the_worker.to_json().encode())
    asked = Asked()
    kernels = kernels_of_a_job(asked, there=True, job_id=job_id)

    kernels.at_the_start(CARD, BLENDER)
    kernels.at_the_end(MarkIsNotRead(tmp_path))

    assert asked.calls == [(job_id, CARD, BLENDER)]


def test_mark_in_a_job_that_asked_for_no_kernels_compiles_nothing(
    tmp_path: Path,
) -> None:
    storage, job_id = job_in(tmp_path, gpu="B200")
    tell_the_job_of_the_missing_set(storage, job_id, lambda line: None)
    asked = Asked()

    kernels_of_a_job(asked, there=False, job_id=job_id).at_the_end(storage)

    assert asked.calls == []


@pytest.mark.parametrize(
    "written",
    [
        "kernel-set-missing/below",
        "kernel-set-missing-of-another-name",
        "frames/kernel-set-missing",
    ],
)
def test_file_beside_or_below_the_place_of_the_mark_is_no_mark(
    tmp_path: Path, written: str
) -> None:
    storage, job_id = job_in(tmp_path)
    storage.put(f"jobs/{job_id}/{written}", b"")

    assert a_worker_left_its_mark(storage, job_id) is False


def test_mark_that_cannot_be_looked_for_compiles_nothing_and_the_job_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    class CannotList(LocalFolderStorage):
        def list(self, prefix: str = "") -> list[object]:
            raise OSError("The connection was lost")

    asked = Asked()
    kernels = kernels_of_a_job(asked, there=True)

    kernels.at_the_start(CARD, BLENDER)
    kernels.at_the_end(CannotList(tmp_path))

    assert asked.calls == []
    assert lines_of(capsys.readouterr().out) == [
        f"{MARK_NOT_LOOKED_FOR} OSError('The connection was lost')"
    ]


class CompilesStandIn:
    def __init__(self, fails: bool = False) -> None:
        self.fails = fails
        self.asked_for: list[dict[str, Any]] = []
        self.calls: list[tuple[Any, ...]] = []
        self.object_id = "fc-compile"

    def with_options(self, **options: Any) -> "CompilesStandIn":
        self.asked_for.append(options)
        return self

    def spawn(self, *arguments: Any) -> "CompilesStandIn":
        if self.fails:
            raise ConnectionError("Modal did not answer")
        self.calls.append(arguments)
        return self


@pytest.fixture
def no_volume_at_modal(monkeypatch: pytest.MonkeyPatch) -> None:
    import modal

    monkeypatch.setattr(modal.Volume, "hydrate", lambda volume: volume)


def test_function_that_compiles_is_asked_for_on_the_card_and_not_waited_for(
    no_volume_at_modal: None, capsys: pytest.CaptureFixture[str]
) -> None:
    compiles = CompilesStandIn()

    compile_kernels_beside(JOB_ID, "L40S", BLENDER, {BLENDER: compiles})

    assert compiles.asked_for == [{"gpu": "L40S"}]
    ((card, blender_version, volume),) = compiles.calls
    assert (card, blender_version, volume.name) == ("L40S", BLENDER, "berd-kernel-sets")
    assert lines_of(capsys.readouterr().out) == [
        f"{KERNELS_ARE_COMPILED} L40S beside this job, for the jobs after it: fc-compile"
    ]


def test_job_goes_on_when_the_function_that_compiles_cannot_be_asked_for(
    no_volume_at_modal: None, capsys: pytest.CaptureFixture[str]
) -> None:
    compile_kernels_beside(
        JOB_ID, CARD, BLENDER, {BLENDER: CompilesStandIn(fails=True)}
    )
    compile_kernels_beside(JOB_ID, CARD, "9.9.9", {BLENDER: CompilesStandIn()})

    assert lines_of(capsys.readouterr().out) == [
        f"{KERNELS_NOT_ASKED_FOR} A10: ConnectionError('Modal did not answer')",
        f"{KERNELS_NOT_ASKED_FOR} A10: KeyError('9.9.9')",
    ]


def spec_with(gpu: str | None) -> JobSpec:
    return JobSpec(
        snapshot_id="launch-20261127",
        blender_version=BLENDER,
        frame_start=1,
        frame_end=4,
        frame_rate=24,
        gpu=gpu,
    )


def test_worker_that_cannot_leave_its_mark_says_so_and_goes_on(tmp_path: Path) -> None:
    class CannotWrite(LocalFolderStorage):
        def put(self, key: str, data: bytes) -> None:
            raise OSError("The connection was lost")

    told: list[str] = []

    tell_the_job_of_the_missing_set(CannotWrite(tmp_path), JOB_ID, told.append)

    assert told == [
        "the job was not told that its card has no kernels yet: "
        "OSError('The connection was lost')"
    ]


def test_worker_takes_kernels_of_berd_only_where_their_place_is_mounted_and_its_card_named(
    tmp_path: Path,
) -> None:
    mounted = tmp_path / "sets"
    mounted.mkdir()
    told: list[str] = []

    taken = compiled_by_berd(mounted, "OPTIX", BLENDER, CARD, told.append)

    assert (taken.root, taken.backend, taken.blender_version, taken.card) == (
        mounted,
        "OPTIX",
        BLENDER,
        CARD,
    )
    assert (
        compiled_by_berd(tmp_path / "not-mounted", "OPTIX", BLENDER, CARD, print)
        is None
    )
    assert compiled_by_berd(mounted, "OPTIX", BLENDER, None, print) is None
    assert compiled_by_berd(mounted, "OPTIX", None, CARD, print) is None
