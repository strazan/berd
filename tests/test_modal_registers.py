import modal
import pytest

from berd.backends import modal_app
from berd.backends.modal_expiry import EXPIRY_STARTED
from berd.backends.modal_registers import (
    APP_TAG,
    UnnamedAppError,
    named_by,
    registers_for,
    registers_of,
)


def must_not_be_asked() -> tuple[str, str]:
    raise AssertionError("The app was asked for its registers")


def test_app_that_renders_for_users_has_the_two_registers_of_the_workspace() -> None:
    assert registers_of("berd") == (
        "berd-jobs",
        "berd-storages",
    )


def test_app_under_another_name_has_registers_of_its_own() -> None:
    assert registers_of("berd-test-0a1b2c3d4e5f") == (
        "berd-test-0a1b2c3d4e5f-jobs",
        "berd-test-0a1b2c3d4e5f-storages",
    )
    assert registers_of("render-farm") == ("render-farm-jobs", "render-farm-storages")


def test_app_is_named_by_the_stamp_its_deploy_gave_it() -> None:
    assert named_by({APP_TAG: "render-farm", "berd-version": "0.1.0"}) == (
        "render-farm"
    )
    assert APP_TAG == "berd-app"


@pytest.mark.parametrize("stamp", [{}, {"berd-version": "0.1.0"}, {APP_TAG: ""}])
def test_app_without_a_stamp_that_names_it_says_so_and_what_to_do(
    stamp: dict[str, str],
) -> None:
    with pytest.raises(UnnamedAppError) as unnamed:
        named_by(stamp)

    assert str(unnamed.value) == (
        "This app on Modal has no stamp that names it, so it cannot tell which "
        "registers are its own, and it left every register alone. Deploy the app "
        "again: berd deploy"
    )


def test_registers_that_are_given_are_used_and_the_app_is_not_asked() -> None:
    assert registers_for("jobs-given", "storages-given", must_not_be_asked) == (
        "jobs-given",
        "storages-given",
    )


@pytest.mark.parametrize(
    ("register", "storages", "used"),
    [
        (None, None, ("own-jobs", "own-storages")),
        ("jobs-given", None, ("jobs-given", "own-storages")),
        (None, "storages-given", ("own-jobs", "storages-given")),
    ],
)
def test_register_that_is_not_given_is_the_one_of_the_app(
    register: str | None, storages: str | None, used: tuple[str, str]
) -> None:
    assert registers_for(register, storages, lambda: ("own-jobs", "own-storages")) == (
        used
    )


class OnModal:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, stamp: dict[str, str]) -> None:
        self.opened: list[str] = []
        self.expiries: list[str] = []
        self.registers: dict[str, dict] = {}
        self.sweep = modal_app.sweep.local
        self.expire = modal_app.expire.local
        monkeypatch.setattr(modal_app.app, "get_tags", lambda: stamp)
        monkeypatch.setattr(modal_app, "register_named", self.open)
        monkeypatch.setattr(modal_app, "storages_named", self.open)
        monkeypatch.setattr(modal_app, "expire", self)

    def open(self, name: str) -> dict:
        self.opened.append(name)
        return self.registers.setdefault(name, {})

    def spawn(self, storages: str) -> None:
        self.expiries.append(storages)


@pytest.mark.parametrize(
    ("name", "jobs", "storages"),
    [
        ("berd", "berd-jobs", "berd-storages"),
        (
            "berd-test-0a1b",
            "berd-test-0a1b-jobs",
            "berd-test-0a1b-storages",
        ),
    ],
    ids=["the app of the users", "an app of a test"],
)
def test_sweep_that_modal_runs_on_schedule_opens_the_registers_of_its_own_app_only(
    monkeypatch: pytest.MonkeyPatch, name: str, jobs: str, storages: str
) -> None:
    on_modal = OnModal(monkeypatch, {APP_TAG: name})

    swept = on_modal.sweep()

    assert swept == {"left": [], "forgotten": [], "stopped": [], "ended": []}
    assert on_modal.opened == [jobs, storages]
    assert on_modal.expiries == [storages]
    assert list(on_modal.registers[storages]) == [EXPIRY_STARTED]


def test_expiry_started_without_a_register_opens_the_storages_of_its_own_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    on_modal = OnModal(monkeypatch, {APP_TAG: "berd-test-0a1b"})

    assert on_modal.expire() == {}
    assert on_modal.opened == ["berd-test-0a1b-storages"]


def test_sweep_given_its_registers_asks_modal_nothing_about_its_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    on_modal = OnModal(monkeypatch, {})
    monkeypatch.setattr(modal_app.app, "get_tags", must_not_be_asked)

    on_modal.sweep("jobs-of-a-test", "storages-of-a-test")

    assert on_modal.opened == ["jobs-of-a-test", "storages-of-a-test"]
    assert on_modal.expiries == ["storages-of-a-test"]


def test_app_that_cannot_tell_its_name_opens_no_register_on_schedule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    on_modal = OnModal(monkeypatch, {"berd-version": "0.1.0"})

    with pytest.raises(UnnamedAppError):
        on_modal.sweep()
    with pytest.raises(UnnamedAppError):
        on_modal.expire()

    assert on_modal.opened == []
    assert on_modal.expiries == []


def test_sweep_that_modal_runs_on_schedule_is_given_the_counts_of_its_own_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    on_modal = OnModal(monkeypatch, {APP_TAG: "berd-test-0a1b"})
    given: list[dict] = []
    opened: list[str] = []
    monkeypatch.setattr(
        modal_app,
        "sweep_jobs",
        lambda register, **settings: given.append(settings) or {"ended": []},
    )
    monkeypatch.setattr(
        modal.Dict, "from_name", lambda name: opened.append(name) or {"a": "count"}
    )

    on_modal.sweep()

    [settings] = given
    assert opened == []
    assert settings["counts"]() == {"a": "count"}
    assert opened == ["berd-test-0a1b-counts"]
