import argparse
import json
import sys
from collections.abc import Sequence
from functools import partial
from typing import Any

import modal
from modal.exception import AuthError, NotFoundError

from blendercloud.backends import modal_app
from blendercloud.backends.backend_choice import backend_for
from blendercloud.backends.modal_app import APP_NAME, reason_of
from blendercloud.backends.modal_backend import ANSWER_SECONDS, DEPLOY_SECONDS
from blendercloud.backends.modal_jobs import (
    STOP_JOBS,
    NotEnded,
    jobs_not_ended,
    not_ended_on,
    stops_them,
)
from blendercloud.backends.modal_sweep import register_named
from blendercloud.core.storage import Storage
from blendercloud.core.time_limit import TookTooLongError, within


class JobsNotEndedError(Exception):
    pass


class GaveUpError(Exception):
    pass


def deploy_again(stop_jobs: bool) -> str:
    command = f"bcloud deploy {STOP_JOBS}" if stop_jobs else "bcloud deploy"
    return f"Run `{command}` again."


def stopped_so_far(job_ids: Sequence[str]) -> str:
    if not job_ids:
        return ""
    return f" These jobs were stopped and stay cancelled: {', '.join(job_ids)}."


def app_is_there(name: str = APP_NAME) -> bool:
    try:
        modal.App.lookup(name)
    except NotFoundError:
        return False
    return True


def jobs_on_the_app() -> NotEnded:
    if not app_is_there():
        return NotEnded()
    return jobs_not_ended(register_named())


def stop_job(storage: Storage, job_id: str) -> None:
    backend_for(storage).cancel(job_id)


def stop_the_app(job_ids: Sequence[str]) -> None:
    modal.App.lookup(APP_NAME).stop()
    register = register_named()
    for job_id in job_ids:
        register.pop(job_id, None)


def deploy_by_hand(stop_jobs: bool) -> dict[str, Any]:
    not_ended = within(ANSWER_SECONDS, lambda: jobs_on_the_app())
    if not_ended and not stop_jobs:
        deploy_so = f"deploy with `bcloud deploy {STOP_JOBS}`"
        raise JobsNotEndedError(
            f"{not_ended_on(APP_NAME, not_ended)} A deploy stops every job on "
            "the app. Wait until they have ended, or stop them and "
            f"{stops_them(not_ended, deploy_so)}"
        )
    stopped: list[str] = []
    for job_id, storage in not_ended.readable.items():
        try:
            within(ANSWER_SECONDS, partial(stop_job, storage, job_id))
        except TookTooLongError as error:
            raise GaveUpError(
                f"Modal did not answer within {ANSWER_SECONDS:g} seconds when job "
                f"{job_id} was to be stopped, so it may still render. Nothing was "
                f"deployed.{stopped_so_far(stopped)} {deploy_again(stop_jobs)}"
            ) from error
        stopped.append(job_id)
    if not_ended.unreadable:
        cannot_be_read = list(not_ended.unreadable)
        try:
            within(ANSWER_SECONDS, partial(stop_the_app, cannot_be_read))
        except TookTooLongError as error:
            raise GaveUpError(
                f"Modal did not answer within {ANSWER_SECONDS:g} seconds when the "
                f"app {APP_NAME} was to be stopped to end {', '.join(cannot_be_read)}"
                ", so they may still render. Nothing was deployed."
                f"{stopped_so_far(stopped)} {deploy_again(stop_jobs)}"
            ) from error
        stopped += cannot_be_read
    try:
        deployed = within(DEPLOY_SECONDS, modal_app.deploy)
    except TookTooLongError as error:
        raise GaveUpError(
            f"Modal did not answer within {DEPLOY_SECONDS:g} seconds when the app "
            f"{APP_NAME} was deployed. Until a deploy has ended, the app on Modal "
            f"may be the one from before.{stopped_so_far(stopped)} "
            f"{deploy_again(stop_jobs)}"
        ) from error
    if stop_jobs:
        deployed["stopped_jobs"] = not_ended.job_ids()
    return deployed


def run(options: argparse.Namespace) -> int:
    try:
        deployed = deploy_by_hand(options.stop_jobs)
    except AuthError as error:
        print(
            "bcloud deploy: Modal took no token from this machine. Set "
            "MODAL_TOKEN_ID and MODAL_TOKEN_SECRET to a token of the workspace the "
            f"app is to run in. Modal said: {error}",
            file=sys.stderr,
        )
        return 1
    except TookTooLongError as error:
        print(
            "bcloud deploy: Modal did not answer in time about the jobs on the app "
            f"{APP_NAME}: {error}. Nothing was deployed. Try again.",
            file=sys.stderr,
        )
        return 1
    except (JobsNotEndedError, GaveUpError, modal.exception.Error, OSError) as error:
        print(f"bcloud deploy: {reason_of(error)}", file=sys.stderr)
        return 1
    print(json.dumps(deployed, indent=2))
    return 0


def add_command(commands: Any) -> None:
    command = commands.add_parser(
        "deploy",
        help="put the app that renders jobs into the Modal workspace of the token",
        description=(
            f"Deploy the Modal app {APP_NAME}: the job process, and for each pinned "
            "Blender version a worker with that Blender. Modal builds the images the "
            "first time, which takes about a minute. Deploying again replaces the "
            "app and ends every container of the old one, so the command refuses "
            "while a job on the app has not ended. Nothing runs until a job is "
            "submitted, except a sweep of a few seconds every five minutes that "
            "ends jobs whose process is gone, which costs about a cent a day, and "
            "once a day the removal of old jobs."
        ),
    )
    command.add_argument(
        STOP_JOBS,
        action="store_true",
        help=(
            "cancel the jobs that have not ended, then deploy; prints their ids. "
            "For a job whose storage cannot be read it stops the app"
        ),
    )
    command.set_defaults(run=run)
