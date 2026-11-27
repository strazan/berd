import logging

import pytest
from modal._utils import grpc_utils
from modal.exception import ResourceExhaustedError

from blendercloud.backends.modal_rate_limit import (
    LOG_OF_MODALS_CLIENT,
    trying_again_when_made_too_fast,
)

TOO_FAST = "App create rate limit exceeded. Please wait and retry."
WARNING_OF_MODALS_CLIENT = (
    f"Warning: Received Status.RESOURCE_EXHAUSTED\n{TOO_FAST}\n"
    "for /modal.client.ModalClient/AppGetOrCreate (6cc6d7d8). Retrying..."
)
ANOTHER_WARNING = "Warning: Received Status.UNAVAILABLE. Retrying..."


def modals_client_warns() -> None:
    grpc_utils.logger.warning(WARNING_OF_MODALS_CLIENT)
    grpc_utils.logger.warning(ANOTHER_WARNING)


def test_modals_client_warns_of_its_own_tries_on_the_log_that_is_kept_quiet() -> None:
    assert grpc_utils.logger.name == LOG_OF_MODALS_CLIENT


def test_warning_of_modals_client_about_the_rate_limit_is_told_in_one_line_instead(
    caplog: pytest.LogCaptureFixture,
) -> None:
    refusals = [TOO_FAST]
    told: list[str] = []

    def make() -> str:
        modals_client_warns()
        if refusals:
            raise ResourceExhaustedError(refusals.pop())
        return "made"

    made = trying_again_when_made_too_fast(make, lambda seconds: None, told.append)

    assert made == "made"
    assert caplog.messages == [ANOTHER_WARNING, ANOTHER_WARNING]
    assert told == [
        "Modal limits how fast a workspace makes apps. Waiting until it takes this "
        "one.",
        f"Modal limits how fast a workspace makes apps: {TOO_FAST} Trying again in "
        "10 seconds.",
        "Modal limits how fast a workspace makes apps. Waiting until it takes this "
        "one.",
    ]


def test_warning_of_modals_client_is_shown_again_after_the_tries(
    caplog: pytest.LogCaptureFixture,
) -> None:
    trying_again_when_made_too_fast(lambda: "made")

    modals_client_warns()

    assert caplog.messages == [WARNING_OF_MODALS_CLIENT, ANOTHER_WARNING]


def test_warning_of_modals_client_is_shown_again_after_tries_that_gave_up(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def refuse() -> None:
        raise ResourceExhaustedError(TOO_FAST)

    with pytest.raises(ResourceExhaustedError):
        trying_again_when_made_too_fast(refuse, lambda seconds: None, lambda line: None)
    modals_client_warns()

    assert caplog.messages == [WARNING_OF_MODALS_CLIENT, ANOTHER_WARNING]
    assert caplog.records[0].levelno == logging.WARNING
