import argparse
import json
import sys
from typing import Any

import modal
from modal.exception import AuthError

from blendercloud.backends import modal_app
from blendercloud.backends.modal_app import APP_NAME, reason_of
from blendercloud.backends.modal_backend import DEPLOY_SECONDS
from blendercloud.core.time_limit import TookTooLongError, within


def run(options: argparse.Namespace) -> int:
    try:
        deployed = within(DEPLOY_SECONDS, modal_app.deploy)
    except TookTooLongError:
        print(
            f"bcloud deploy: Modal did not answer within {DEPLOY_SECONDS:g} seconds "
            f"when the app {APP_NAME} was deployed. Until a deploy has ended, the "
            "app on Modal may be the one from before. Run `bcloud deploy` again.",
            file=sys.stderr,
        )
        return 1
    except AuthError as error:
        print(
            "bcloud deploy: Modal took no token from this machine. Set "
            "MODAL_TOKEN_ID and MODAL_TOKEN_SECRET to a token of the workspace the "
            f"app is to run in. Modal said: {error}",
            file=sys.stderr,
        )
        return 1
    except modal.exception.Error as error:
        print(f"bcloud deploy: {reason_of(error)}", file=sys.stderr)
        return 1
    print(json.dumps(deployed, indent=2))
    return 0


def add_command(commands: Any) -> None:
    commands.add_parser(
        "deploy",
        help="put the app that renders jobs into the Modal workspace of the token",
        description=(
            f"Deploy the Modal app {APP_NAME}: the job process, and for each pinned "
            "Blender version a worker with that Blender. Modal builds the images the "
            "first time, which takes about a minute. Deploying again replaces the "
            "app. Nothing runs until a job is submitted, except a sweep of a few "
            "seconds every five minutes that ends jobs whose process is gone, which "
            "costs about a cent a day, and once a day the removal of old jobs."
        ),
    ).set_defaults(run=run)
