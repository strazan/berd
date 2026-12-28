import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import modal
import pytest
from tests.test_cli import SNAPSHOT_ID
from tests.test_modal_backend import DEPLOYING
from tests.test_scene_render import ModalThatRenders, saved_without_blender
from tests.test_setup import program

from berd import blender_fetch, cli, operations, render_sign_in, setup
from berd.backends.modal_app import APP_NAME
from berd.cli import main
from berd.core import storage_setting
from berd.core.job import video_key
from berd.core.local_storage import LocalFolderStorage
from berd.core.modal_sign_in import token_found, token_found_after_a_sign_in
from berd.core.modal_storage import ModalVolumeStorage
from berd.core.storage import Storage
from berd.core.storage_setting import STORAGE_VARIABLE
from berd.operations import OperationError

MODAL_SIGN_IN = f"""#!{sys.executable}
import sys
import time
from pathlib import Path

config, exit_status, token, *waits_for = sys.argv[1:]
print("The web browser should have opened for you to authenticate.", flush=True)
while not all(Path(file).exists() for file in waits_for):
    time.sleep(0.01)
with Path(config).with_name("sign-ins").open("a") as sign_ins:
    print("signed in", file=sign_ins)
if token:
    Path(config).write_text(token)
sys.exit(int(exit_status))
"""
TOKEN_OF_A_NEW_WORKSPACE = """[studio]
token_id = "ak-of-the-stand-in"
token_secret = "as-of-the-stand-in"
active = true
"""
TOKENS_OF_TWO_WORKSPACES = (
    TOKEN_OF_A_NEW_WORKSPACE
    + """
[other]
token_id = "ak-of-another-workspace"
token_secret = "as-of-another-workspace"
"""
)
SIGNING_IN_FOR_A_GPU = (
    "This machine has no Modal token, and a job with a GPU renders on Modal. "
    "Signing in to Modal in the browser: the render goes on once that is done."
)
SHOWN_BY_MODAL = "The web browser should have opened for you to authenticate."
NOT_SIGNED_IN = (
    "berd render: The sign-in to Modal did not end with a token, so nothing was "
    "saved and nothing renders. The same command signs in again."
)
NONE_FOUND = (
    "No Modal token was found: MODAL_TOKEN_ID and MODAL_TOKEN_SECRET are not both "
    "set in the environment berd was started with, and Modal's config holds none."
)
HOW_TO_GIVE_ONE = (
    "At a terminal, `berd render` signs in to Modal with the browser by itself. "
    "Where there is no terminal, set MODAL_TOKEN_ID and MODAL_TOKEN_SECRET."
)


@dataclass
class SignIn:
    config: Path
    monkeypatch: pytest.MonkeyPatch

    def ends(
        self,
        exit_status: int = 0,
        token: str = TOKEN_OF_A_NEW_WORKSPACE,
        once_there_is: Path | None = None,
    ) -> None:
        stand_in = program(self.config.with_name("modal"), MODAL_SIGN_IN)
        waits_for = [once_there_is] if once_there_is else []
        command = [stand_in, self.config, str(exit_status), token, *waits_for]
        self.monkeypatch.setattr(setup, "SIGN_IN", command)

    def at_a_terminal(self, there: bool) -> None:
        self.monkeypatch.setattr(render_sign_in, "at_a_terminal", lambda: there)

    @property
    def started(self) -> int:
        record = self.config.with_name("sign-ins")
        return len(record.read_text().splitlines()) if record.exists() else 0


def stand_in_for_modals_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> SignIn:
    config = tmp_path / "modals-config" / "modal.toml"
    config.parent.mkdir()
    monkeypatch.setattr(modal.config, "user_config_path", str(config))
    monkeypatch.setattr(modal.config, "_profile", modal.config._profile)
    signs_in = SignIn(config, monkeypatch)
    signs_in.ends()
    signs_in.at_a_terminal(True)
    return signs_in


@pytest.fixture
def sign_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SignIn:
    return stand_in_for_modals_sign_in(tmp_path, monkeypatch)


@pytest.fixture
def on_modal() -> Iterator[ModalThatRenders]:
    on_modal = ModalThatRenders()
    yield on_modal
    on_modal.answers_after_all.set()


@pytest.fixture
def storages_chosen(
    on_modal: ModalThatRenders, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> list[Storage]:
    chosen: list[Storage] = []

    def a_folder_in_its_place(setting: str | None = None) -> Storage:
        chosen.append(storage_setting.chosen_storage(setting))
        return LocalFolderStorage(tmp_path / "in-place-of-the-volume")

    def backend_on_the_stand_in(storage: Storage, *settings: object) -> object:
        return on_modal.backend(storage, gpu=settings[-1])

    monkeypatch.setattr(cli, "chosen_storage", a_folder_in_its_place)
    monkeypatch.setattr(cli, "backend_for", backend_on_the_stand_in)
    monkeypatch.setattr(operations, "snapshot", saved_without_blender)
    monkeypatch.setattr(blender_fetch, "blender_to_fetch", lambda: None)
    return chosen


def test_render_with_a_gpu_on_a_machine_without_a_token_signs_in_and_renders_on_modal(
    sign_in: SignIn,
    on_modal: ModalThatRenders,
    storages_chosen: list[Storage],
    capfd: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    exit_status = main(["render", str(tmp_path / "launch.blend"), "--gpu"])

    out, error = capfd.readouterr()
    said = error.splitlines()
    [job_id] = on_modal.register
    assert exit_status == 0
    assert sign_in.started == 1
    assert storages_chosen == [ModalVolumeStorage("berd")]
    assert on_modal.deploys == [APP_NAME]
    assert said[:4] == [
        SIGNING_IN_FOR_A_GPU,
        SHOWN_BY_MODAL,
        "Signed in to Modal.",
        f"Saved snapshot {SNAPSHOT_ID} of None: frames 1 to 2 at 16 by 16, "
        "rendered with Cycles.",
    ]
    assert said[4:6] == [
        DEPLOYING.strip(),
        f"Job {job_id} renders frames 1 to 2 at 16 by 16 on Modal, on up to 4 "
        "workers with a GPU, RTX-PRO-6000. It is stopped before it costs more "
        "than $1.00.",
    ]
    assert said[-1].startswith(f"Job {job_id} is done: 2 frames in ")
    volume = tmp_path / "in-place-of-the-volume"
    assert out == f"{(volume / video_key(job_id)).as_uri()}\n"


def test_second_render_finds_the_token_of_the_first_and_signs_in_no_more(
    sign_in: SignIn,
    on_modal: ModalThatRenders,
    storages_chosen: list[Storage],
    capfd: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    assert main(["render", str(tmp_path / "launch.blend"), "--gpu"]) == 0
    capfd.readouterr()

    assert main(["render", str(tmp_path / "launch.blend"), "--gpu"]) == 0

    said = capfd.readouterr().err
    assert sign_in.started == 1
    assert said.startswith("Saved snapshot ")
    assert on_modal.deploys == [APP_NAME]
    assert len(on_modal.register) == 2


def test_render_into_a_modal_volume_signs_in_without_a_gpu_too(
    sign_in: SignIn,
    on_modal: ModalThatRenders,
    storages_chosen: list[Storage],
    capfd: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    scene = str(tmp_path / "launch.blend")

    exit_status = main(["render", scene, "--storage", "modal://films"])

    said = capfd.readouterr().err.splitlines()
    assert exit_status == 0
    assert sign_in.started == 1
    assert storages_chosen == [ModalVolumeStorage("films")]
    assert said[0] == (
        "This machine has no Modal token, and the storage is a Modal Volume. "
        "Signing in to Modal in the browser: the render goes on once that is done."
    )
    assert "without a GPU" in said[5]


@pytest.mark.parametrize(
    ("storage", "variable", "gpu"),
    [
        (None, None, None),
        ("a-folder", None, "RTX-PRO-6000"),
        (None, "a-folder", "RTX-PRO-6000"),
        ("a-folder", "modal://films", "RTX-PRO-6000"),
    ],
)
def test_render_that_stays_on_this_machine_starts_no_sign_in(
    sign_in: SignIn,
    monkeypatch: pytest.MonkeyPatch,
    storage: str | None,
    variable: str | None,
    gpu: str | None,
) -> None:
    if variable:
        monkeypatch.setenv(STORAGE_VARIABLE, variable)

    why = render_sign_in.why_to_sign_in(storage, gpu)

    assert (why, sign_in.started) == (None, 0)
    assert not token_found()


def test_machine_with_a_token_starts_no_sign_in(
    sign_in: SignIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MODAL_TOKEN_ID", "ak-of-this-machine")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "as-of-this-machine")

    assert render_sign_in.why_to_sign_in(None, "RTX-PRO-6000") is None
    assert render_sign_in.why_to_sign_in("modal://films", None) is None
    assert sign_in.started == 0


@pytest.mark.parametrize(
    ("arguments", "why", "also"),
    [
        (
            ["--gpu"],
            "a job with a GPU renders on Modal",
            " Without --gpu and without a token, the scene renders on this machine.",
        ),
        (["--storage", "modal://films"], "the storage is a Modal Volume", ""),
    ],
)
def test_without_a_terminal_nobody_is_asked_to_sign_in_and_the_line_names_both_ways(
    sign_in: SignIn,
    storages_chosen: list[Storage],
    capfd: pytest.CaptureFixture[str],
    tmp_path: Path,
    arguments: list[str],
    why: str,
    also: str,
) -> None:
    sign_in.at_a_terminal(False)

    exit_status = main(["render", str(tmp_path / "launch.blend"), *arguments])

    assert exit_status == 1
    assert capfd.readouterr() == (
        "",
        f"berd render: {NONE_FOUND} This command needs one, because {why}. "
        f"{HOW_TO_GIVE_ONE}{also}\n",
    )
    assert (sign_in.started, storages_chosen) == (0, [])


@pytest.mark.parametrize(
    ("exit_status", "token"), [(1, ""), (0, ""), (1, TOKEN_OF_A_NEW_WORKSPACE)]
)
def test_sign_in_that_does_not_end_with_a_token_saves_and_renders_nothing(
    sign_in: SignIn,
    on_modal: ModalThatRenders,
    storages_chosen: list[Storage],
    capfd: pytest.CaptureFixture[str],
    tmp_path: Path,
    exit_status: int,
    token: str,
) -> None:
    sign_in.ends(exit_status, token)

    ended = main(["render", str(tmp_path / "launch.blend"), "--gpu"])

    assert ended == 1
    assert capfd.readouterr() == (
        "",
        f"{SIGNING_IN_FOR_A_GPU}\n{SHOWN_BY_MODAL}\n{NOT_SIGNED_IN}\n",
    )
    assert sign_in.started == 1
    assert (storages_chosen, on_modal.register) == ([], {})


@pytest.mark.parametrize(
    ("variable", "value", "named"),
    [
        (
            "MODAL_TOKEN_ID",
            "ak-of-half-a-token",
            "MODAL_TOKEN_ID is set in the environment berd was started with and "
            "MODAL_TOKEN_SECRET is not",
        ),
        (
            "MODAL_TOKEN_SECRET",
            "",
            "MODAL_TOKEN_SECRET is set in the environment berd was started with "
            "and is empty",
        ),
    ],
)
def test_half_a_token_in_the_environment_starts_no_sign_in_and_is_named(
    sign_in: SignIn,
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
    value: str,
    named: str,
) -> None:
    monkeypatch.setenv(variable, value)

    with pytest.raises(OperationError) as refused:
        render_sign_in.why_to_sign_in(None, "RTX-PRO-6000")

    assert sign_in.started == 0
    assert str(refused.value).startswith(f"No Modal token was found: {named}")
    assert str(refused.value).endswith(
        " At a terminal, `berd render` signs in to Modal with the browser by "
        "itself, once no such variable is in the way."
    )
    assert "ak-of-half-a-token" not in str(refused.value)


@pytest.mark.parametrize(
    ("profile", "token_id"),
    [(None, "ak-of-the-stand-in"), ("other", "ak-of-another-workspace")],
)
def test_token_a_sign_in_wrote_to_modals_config_is_found_without_a_new_process(
    sign_in: SignIn,
    monkeypatch: pytest.MonkeyPatch,
    profile: str | None,
    token_id: str,
) -> None:
    if profile:
        monkeypatch.setenv("MODAL_PROFILE", profile)
    found_before = token_found()
    sign_in.config.write_text(TOKENS_OF_TWO_WORKSPACES)
    found_without_reading_again = token_found()

    assert token_found_after_a_sign_in()

    assert (found_before, found_without_reading_again) == (False, False)
    assert modal.config.config.get("token_id") == token_id
    assert storage_setting.modal_token_found()


def test_config_without_a_token_is_no_token_after_a_sign_in(sign_in: SignIn) -> None:
    sign_in.config.write_text('[studio]\nactive = true\nenvironment = "main"\n')

    assert not token_found_after_a_sign_in()


def test_sign_in_of_a_render_shows_on_stderr_so_that_stdout_holds_only_the_link(
    sign_in: SignIn, capfd: pytest.CaptureFixture[str]
) -> None:
    assert setup.sign_in(sys.stderr) is True

    assert capfd.readouterr() == ("", f"{SHOWN_BY_MODAL}\n")


def test_terminal_of_a_render_is_the_keyboard_and_stderr_whatever_stdout_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Stream:
        def __init__(self, terminal: bool) -> None:
            self.terminal = terminal

        def isatty(self) -> bool:
            return self.terminal

    def with_terminals(stdin: bool, stdout: bool, stderr: bool) -> bool:
        for name, terminal in (
            ("stdin", stdin),
            ("stdout", stdout),
            ("stderr", stderr),
        ):
            monkeypatch.setattr(sys, name, Stream(terminal))
        return render_sign_in.at_a_terminal()

    assert with_terminals(stdin=True, stdout=False, stderr=True) is True
    assert with_terminals(stdin=False, stdout=True, stderr=True) is False
    assert with_terminals(stdin=True, stdout=True, stderr=False) is False


def test_help_of_render_says_when_it_signs_in(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        main(["render", "--help"])

    said = " ".join(capsys.readouterr().out.split())
    assert (
        "On a machine with no Modal token, a render with --gpu or with a Modal "
        "Volume as its storage signs in to Modal with the browser first, when the "
        "command runs at a terminal; where there is none, it says which two "
        "variables take a token."
    ) in said
