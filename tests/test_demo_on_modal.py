from collections.abc import Iterator
from pathlib import Path

import modal
import pytest
from tests.test_modal_backend import DEPLOYING
from tests.test_render_sign_in import (
    NONE_FOUND,
    SHOWN_BY_MODAL,
    TOKEN_OF_A_NEW_WORKSPACE,
    SignIn,
)
from tests.test_scene_render import ModalThatRenders

from berd import demo, sample
from berd.backends.modal_app import APP_NAME
from berd.cli import main
from berd.core import storage_setting
from berd.core.job import JobSpec, spec_key, video_key
from berd.core.local_storage import LocalFolderStorage
from berd.core.modal_storage import ModalVolumeStorage
from berd.core.snapshot import read_manifest
from berd.core.storage import Storage
from berd.core.storage_setting import STORAGE_VARIABLE

SAMPLE = sample.manifest()
THE_SAMPLE = (
    f"Snapshot {SAMPLE.snapshot_id} is the sample scene of berd, Fold: frames 1 to "
    "48 at 640 by 800, rendered with Cycles."
)
SIGNING_IN_FOR_THE_CLOUD = (
    "This machine has no Modal token, and --cloud renders the sample on Modal. "
    "Signing in to Modal in the browser: the render goes on once that is done."
)
SIGNING_IN_FOR_A_GPU = (
    "This machine has no Modal token, and a job with a GPU renders on Modal. "
    "Signing in to Modal in the browser: the render goes on once that is done."
)
HOW_TO_GIVE_ONE = (
    "At a terminal, `berd demo` signs in to Modal with the browser by itself. "
    "Where there is no terminal, set MODAL_TOKEN_ID and MODAL_TOKEN_SECRET. "
    "Without --cloud and without --gpu, the sample renders on this machine, with "
    "no token."
)
NOT_SIGNED_IN = (
    "berd demo: The sign-in to Modal did not end with a token, so nothing was "
    "saved and nothing renders. The same command signs in again."
)


def renders_on_modal(job_id: str, workers: str) -> str:
    return (
        f"Job {job_id} renders frames 1 to 48 at 640 by 800 on Modal, on up to 4 "
        f"workers {workers}. It is stopped before it costs more than $1.00."
    )


@pytest.fixture
def sign_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SignIn:
    config = tmp_path / "modals-config" / "modal.toml"
    config.parent.mkdir()
    monkeypatch.setattr(modal.config, "user_config_path", str(config))
    monkeypatch.setattr(modal.config, "_profile", modal.config._profile)
    signs_in = SignIn(config, monkeypatch)
    signs_in.ends()
    signs_in.at_a_terminal(True)
    return signs_in


@pytest.fixture
def on_modal() -> Iterator[ModalThatRenders]:
    on_modal = ModalThatRenders()
    yield on_modal
    on_modal.answers_after_all.set()


@pytest.fixture
def volume(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "in-place-of-the-volume")


@pytest.fixture
def storages_chosen(
    on_modal: ModalThatRenders,
    volume: LocalFolderStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> list[Storage]:
    chosen: list[Storage] = []

    def a_folder_in_its_place(setting: str | None = None) -> Storage:
        chosen.append(storage_setting.chosen_storage(setting))
        return volume

    def backend_on_the_stand_in(storage: Storage, gpu: str | None = None) -> object:
        return on_modal.backend(storage, gpu=gpu)

    monkeypatch.setattr(demo, "chosen_storage", a_folder_in_its_place)
    monkeypatch.setattr(demo, "backend_for", backend_on_the_stand_in)
    monkeypatch.setattr(demo, "blender_for_the_sample", pytest.fail)
    monkeypatch.delenv(STORAGE_VARIABLE, raising=False)
    return chosen


def test_demo_in_the_cloud_signs_in_and_renders_the_sample_on_modal_with_no_blender_here(
    sign_in: SignIn,
    on_modal: ModalThatRenders,
    storages_chosen: list[Storage],
    volume: LocalFolderStorage,
    capfd: pytest.CaptureFixture[str],
) -> None:
    exit_status = main(["demo", "--cloud"])

    out, error = capfd.readouterr()
    said = error.splitlines()
    [job_id] = on_modal.register
    assert exit_status == 0
    assert sign_in.started == 1
    assert storages_chosen == [ModalVolumeStorage("berd")]
    assert on_modal.deploys == [APP_NAME]
    assert said[:6] == [
        SIGNING_IN_FOR_THE_CLOUD,
        SHOWN_BY_MODAL,
        "Signed in to Modal.",
        THE_SAMPLE,
        DEPLOYING.strip(),
        renders_on_modal(job_id, "without a GPU"),
    ]
    assert said[-1].startswith(f"Job {job_id} is done: 48 frames in ")
    assert out == f"{(volume.root / video_key(job_id)).as_uri()}\n"
    assert read_manifest(volume, SAMPLE.snapshot_id) == SAMPLE
    job = JobSpec.from_json(volume.get(spec_key(job_id)))
    assert (job.snapshot_id, job.gpu) == (SAMPLE.snapshot_id, None)
    assert (job.frame_start, job.frame_end, job.resolution) == (1, 48, None)


@pytest.mark.parametrize(
    ("arguments", "signing_in", "card"),
    [
        (["--cloud", "--gpu"], SIGNING_IN_FOR_THE_CLOUD, "RTX-PRO-6000"),
        (["--gpu"], SIGNING_IN_FOR_A_GPU, "RTX-PRO-6000"),
        (["--gpu", "a10"], SIGNING_IN_FOR_A_GPU, "A10"),
        (["--gpu", "L40S,A10", "--cloud"], SIGNING_IN_FOR_THE_CLOUD, "L40S,A10"),
    ],
)
def test_demo_with_a_gpu_renders_the_sample_on_modal_on_the_cards_it_names(
    sign_in: SignIn,
    on_modal: ModalThatRenders,
    storages_chosen: list[Storage],
    volume: LocalFolderStorage,
    capfd: pytest.CaptureFixture[str],
    arguments: list[str],
    signing_in: str,
    card: str,
) -> None:
    exit_status = main(["demo", *arguments])

    said = capfd.readouterr().err.splitlines()
    [job_id] = on_modal.register
    assert exit_status == 0
    assert said[0] == signing_in
    assert said[5] == renders_on_modal(job_id, f"with a GPU, {card}")
    assert JobSpec.from_json(volume.get(spec_key(job_id))).gpu == card
    assert storages_chosen == [ModalVolumeStorage("berd")]


def test_second_demo_in_the_cloud_finds_the_token_and_the_app_of_the_first(
    sign_in: SignIn,
    on_modal: ModalThatRenders,
    storages_chosen: list[Storage],
    capfd: pytest.CaptureFixture[str],
) -> None:
    assert main(["demo", "--cloud"]) == 0
    capfd.readouterr()

    assert main(["demo", "--cloud"]) == 0

    said = capfd.readouterr().err.splitlines()
    assert sign_in.started == 1
    assert said[0] == THE_SAMPLE
    assert said[1].startswith("Job ")
    assert on_modal.deploys == [APP_NAME]
    assert len(on_modal.register) == 2


@pytest.mark.parametrize(
    ("setting", "volume_taken"),
    [("modal://films", "films"), ("/a/folder", "berd"), ("~/berd", "berd")],
)
def test_demo_in_the_cloud_takes_the_modal_volume_of_the_setting_and_else_the_default(
    sign_in: SignIn,
    storages_chosen: list[Storage],
    monkeypatch: pytest.MonkeyPatch,
    setting: str,
    volume_taken: str,
) -> None:
    monkeypatch.setenv(STORAGE_VARIABLE, setting)

    assert main(["demo", "--cloud"]) == 0

    assert storages_chosen == [ModalVolumeStorage(volume_taken)]


@pytest.mark.parametrize(
    ("arguments", "why"),
    [
        (["--cloud"], "--cloud renders the sample on Modal"),
        (["--cloud", "--gpu"], "--cloud renders the sample on Modal"),
        (["--gpu"], "a job with a GPU renders on Modal"),
    ],
)
def test_demo_in_the_cloud_without_a_terminal_starts_no_sign_in_and_names_every_way(
    sign_in: SignIn,
    on_modal: ModalThatRenders,
    storages_chosen: list[Storage],
    capfd: pytest.CaptureFixture[str],
    arguments: list[str],
    why: str,
) -> None:
    sign_in.at_a_terminal(False)

    exit_status = main(["demo", *arguments])

    assert exit_status == 1
    assert capfd.readouterr() == (
        "",
        f"berd demo: {NONE_FOUND} This command needs one, because {why}. "
        f"{HOW_TO_GIVE_ONE}\n",
    )
    assert (sign_in.started, storages_chosen, on_modal.register) == (0, [], {})


@pytest.mark.parametrize(
    ("exit_status", "token"), [(1, ""), (0, ""), (1, TOKEN_OF_A_NEW_WORKSPACE)]
)
def test_sign_in_of_the_demo_that_does_not_end_with_a_token_stores_and_renders_nothing(
    sign_in: SignIn,
    on_modal: ModalThatRenders,
    storages_chosen: list[Storage],
    volume: LocalFolderStorage,
    capfd: pytest.CaptureFixture[str],
    exit_status: int,
    token: str,
) -> None:
    sign_in.ends(exit_status, token)

    ended = main(["demo", "--cloud"])

    assert ended == 1
    assert capfd.readouterr() == (
        "",
        f"{SIGNING_IN_FOR_THE_CLOUD}\n{SHOWN_BY_MODAL}\n{NOT_SIGNED_IN}\n",
    )
    assert sign_in.started == 1
    assert (storages_chosen, on_modal.register, volume.list()) == ([], {}, [])


def test_card_that_modal_does_not_offer_is_refused_before_anything_starts(
    sign_in: SignIn,
    storages_chosen: list[Storage],
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["demo", "--gpu", "H100"])

    assert stopped.value.code == 2
    assert capsys.readouterr().err.endswith(
        "berd demo: error: argument --gpu: 'H100' is not a card a job on Modal is "
        "given. Name RTX-PRO-6000, L40S or A10: those are the cards a render was "
        "measured on that have ray-tracing hardware. A GPU that is asked for "
        "without a name is the RTX-PRO-6000, which can be written RTX PRO 6000 as "
        "well. A name with spaces goes in quotes on the command line, as --gpu "
        '"RTX PRO 6000".\n'
    )
    assert (sign_in.started, storages_chosen) == (0, [])
