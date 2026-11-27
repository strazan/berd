import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import modal
import pytest
from modal.exception import AuthError

from blendercloud import mcp_server, setup, workstation_blender
from blendercloud.cli import main
from blendercloud.core.modal_sign_in import (
    NO_TOKEN,
    TOKEN_REFUSED,
    no_token,
    not_signed_in,
)
from blendercloud.core.snapshot import SnapshotError
from blendercloud.core.storage_setting import STORAGE_VARIABLE
from blendercloud.operations import OperationError
from blendercloud.workstation import WORKSTATION_VARIABLE

WHAT_MODAL_SAYS_WITHOUT_A_TOKEN = (
    "Token missing. Could not authenticate client. If you have token credentials, "
    "see modal.com/docs/sdk/py/latest/config for setup help. If you are a new user, "
    "register an account at modal.com, then run `modal token new`."
)
HOW_TO_GIVE_ONE = (
    "`bcloud setup` in a terminal signs in to Modal with the browser. An agent sets "
    "MODAL_TOKEN_ID and MODAL_TOKEN_SECRET and runs `bcloud setup --store-token`, "
    "which stores the token in Modal's config; an AI client that is running then "
    "has to start its server again."
)
TOOLS_THAT_REACH_THE_WORKSTATION: list[Callable[[], Awaitable[Any]]] = [
    lambda: mcp_server.look("viewport"),
    lambda: mcp_server.look("render"),
    lambda: mcp_server.run_python("result = {}"),
    lambda: mcp_server.save_snapshot(),
]


@pytest.fixture
def workstation_named(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    looked_up: list[str] = []

    def refuse(app: str, name: str) -> None:
        looked_up.append(name)
        raise AuthError(WHAT_MODAL_SAYS_WITHOUT_A_TOKEN)

    monkeypatch.setenv(WORKSTATION_VARIABLE, "studio")
    monkeypatch.setattr(workstation_blender, "running", refuse)
    return looked_up


def test_without_a_token_one_line_says_what_to_provide_and_how() -> None:
    line = not_signed_in(AuthError(WHAT_MODAL_SAYS_WITHOUT_A_TOKEN))

    assert line == NO_TOKEN
    assert line == (
        "No Modal token was found: MODAL_TOKEN_ID and MODAL_TOKEN_SECRET are not "
        "both set in the environment bcloud was started with, and Modal's config "
        f"holds none. {HOW_TO_GIVE_ONE}"
    )
    assert "\n" not in line
    assert "modal token new" not in line


@pytest.mark.parametrize(
    ("there", "value", "missing"),
    [
        ("MODAL_TOKEN_ID", "ak-of-this-machine", "MODAL_TOKEN_SECRET"),
        ("MODAL_TOKEN_SECRET", "as-of-this-machine", "MODAL_TOKEN_ID"),
    ],
)
def test_with_one_of_the_two_variables_the_line_names_the_one_that_is_missing(
    there: str, value: str, missing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(there, value)

    line = not_signed_in(AuthError(WHAT_MODAL_SAYS_WITHOUT_A_TOKEN))

    assert line == (
        f"No Modal token was found: {there} is set in the environment bcloud was "
        f"started with and {missing} is not, and Modal's config holds none. Set "
        f"{missing} as well and run `bcloud setup --store-token`, or unset {there} "
        "and run `bcloud setup` in a terminal to sign in to Modal with the browser. "
        "An AI client that is running then has to start its server again."
    )
    assert value not in line


def test_variable_that_is_set_and_empty_counts_as_not_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MODAL_TOKEN_ID", "ak-of-this-machine")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "")

    line = not_signed_in(AuthError(WHAT_MODAL_SAYS_WITHOUT_A_TOKEN))

    assert line.startswith(
        "No Modal token was found: MODAL_TOKEN_ID is set in the environment bcloud "
        "was started with and MODAL_TOKEN_SECRET is not, "
    )


def test_setup_names_the_variable_that_is_missing_with_the_same_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MODAL_TOKEN_ID", "ak-of-this-machine")
    monkeypatch.setattr(setup, "token_state", lambda: setup.Token(where=None))
    monkeypatch.setattr(setup, "at_a_terminal", lambda: False)

    for store in (False, True):
        part = setup.modal_part(store)

        assert (part.name, part.state) == ("Modal", "missing")
        assert part.detail == (
            "No Modal token was found: MODAL_TOKEN_ID is set in the environment "
            "bcloud was started with and MODAL_TOKEN_SECRET is not, and Modal's "
            "config holds none. Set MODAL_TOKEN_SECRET as well and run "
            f"{setup.STORE_STEP}, or unset MODAL_TOKEN_ID and run `{setup.COMMAND}` "
            "in a terminal to sign in to Modal with the browser."
        )
        assert no_token().startswith(f"{part.detail} ")


def test_snapshot_of_a_workstation_names_the_variable_that_is_missing(
    workstation_named: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(STORAGE_VARIABLE, str(tmp_path))
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "as-of-this-machine")

    with pytest.raises(SnapshotError) as refused:
        asyncio.run(mcp_server.save_snapshot())

    assert str(refused.value) == no_token()
    assert "MODAL_TOKEN_SECRET is set" in str(refused.value)
    assert workstation_named == []


def test_token_that_modal_refuses_is_told_with_what_modal_said_in_one_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MODAL_TOKEN_ID", "ak-of-this-machine")
    monkeypatch.setenv("MODAL_TOKEN_SECRET", "as-of-this-machine")

    line = not_signed_in(AuthError("Token not found\nin this workspace"))

    assert line == (
        f"Modal refuses the Modal token bcloud found. {HOW_TO_GIVE_ONE} "
        "Modal said: Token not found in this workspace"
    )
    assert line.startswith(TOKEN_REFUSED)


def test_container_on_modal_is_told_what_modal_said_and_not_to_set_up_a_machine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(modal, "is_local", lambda: False)

    line = not_signed_in(AuthError("Received :status = '401'"))

    assert line == (
        "Modal did not accept the request. Modal said: Received :status = '401'"
    )


def test_setup_names_the_same_two_ways_to_give_a_token() -> None:
    of_setup = (
        f"{setup.IN_A_TERMINAL}. An agent sets MODAL_TOKEN_ID and "
        f"MODAL_TOKEN_SECRET and runs {setup.STORE_STEP}"
    )

    assert of_setup in NO_TOKEN
    assert of_setup in TOKEN_REFUSED


@pytest.mark.parametrize("tool", TOOLS_THAT_REACH_THE_WORKSTATION)
def test_tool_that_uses_a_named_workstation_says_the_line_without_a_token(
    tool: Callable[[], Awaitable[Any]],
    workstation_named: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(STORAGE_VARIABLE, "modal://scenes")

    with pytest.raises(OperationError) as refused:
        asyncio.run(tool())

    assert str(refused.value) == NO_TOKEN
    assert workstation_named == ["studio"]


def test_save_snapshot_of_a_named_workstation_does_not_blame_the_storage_for_the_token(
    workstation_named: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(STORAGE_VARIABLE, str(tmp_path))

    with pytest.raises(SnapshotError) as refused:
        asyncio.run(mcp_server.save_snapshot())

    assert str(refused.value) == NO_TOKEN
    assert workstation_named == []


@pytest.mark.parametrize(
    "command",
    [
        ["look"],
        ["look", "--mode", "viewport"],
        ["python", "-c", "result = {}"],
        ["snapshot", "--storage", "modal://scenes"],
        ["snapshot", "--storage", "a-folder"],
    ],
)
def test_command_that_uses_a_named_workstation_says_the_line_without_a_token(
    command: list[str],
    workstation_named: list[str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)

    status = main(command)

    captured = capsys.readouterr()
    assert status == 1
    assert captured.out == ""
    assert captured.err == f"bcloud {command[0]}: {NO_TOKEN}\n"
    assert list(tmp_path.iterdir()) == []
