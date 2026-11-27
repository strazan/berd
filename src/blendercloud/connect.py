import argparse
import asyncio
import os
import re
import shlex
import shutil
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from blendercloud.ai_clients import (
    ClientError,
    Server,
    claude_desktop_config,
    register_with_claude_code,
    replace_text,
    text_of,
    tools_of,
    with_servers,
)

COMMAND = "bcloud connect"
HOST_ALIAS = "blender-ws"
HOST_FILE = "blendercloud_config"
INCLUDE = f"Include ~/.ssh/{HOST_FILE}"
HOST_FILE_HEADER = (
    "# Written by bcloud connect. Run it again to change this host: "
    "edits to this file are overwritten."
)
DEFAULT_USER = "blender"
DEFAULT_PORT = 22
DEFAULT_BCLOUD = "/opt/blendercloud/bin/bcloud"
DEFAULT_BLENDER_MCP = "/opt/blendercloud/bin/blender-mcp"
AGENT_VARIABLE = "SSH_AUTH_SOCK"
REFUSED_LOGIN = "Permission denied"
WITHOUT_AGENT = (
    "The check starts the servers the way an AI client may start them, without "
    "the SSH agent of this terminal. Log in with a key that has no passphrase: "
    "--identity FILE."
)


class ConnectError(Exception):
    pass


@dataclass(frozen=True)
class BlenderHost:
    address: str
    user: str
    port: int
    identity: Path | None
    bcloud: str
    blender_mcp: str


def host_file(host: BlenderHost) -> str:
    options = [("HostName", host.address), ("User", host.user), ("Port", host.port)]
    if host.identity is not None:
        identity = host.identity.as_posix().replace("%", "%%")
        options += [("IdentityFile", f'"{identity}"'), ("IdentitiesOnly", "yes")]
    options += [
        ("BatchMode", "yes"),
        ("StrictHostKeyChecking", "accept-new"),
        ("ConnectTimeout", 15),
        ("ServerAliveInterval", 30),
        ("ForwardAgent", "no"),
    ]
    lines = [f"  {name} {value}" for name, value in options]
    return "\n".join([HOST_FILE_HEADER, f"Host {HOST_ALIAS}", *lines]) + "\n"


def including_host_file(config: str) -> str:
    for line in config.splitlines():
        if line.strip() == INCLUDE:
            return config
        if re.match(r"\s*(host|match)\b", line, re.IGNORECASE):
            break
    return f"{INCLUDE}\n\n{config}" if config else f"{INCLUDE}\n"


def servers_on(host: BlenderHost, ssh: str) -> dict[str, Server]:
    def over_ssh(*command: str) -> Server:
        return {"command": ssh, "args": ["-T", HOST_ALIAS, *command]}

    return {
        "blender": over_ssh(shlex.quote(host.blender_mcp)),
        "blendercloud": over_ssh(shlex.quote(host.bcloud), "mcp"),
    }


def write_configuration(
    host: BlenderHost, servers: Mapping[str, Server], home: Path
) -> dict[Path, bool]:
    host_path = home / ".ssh" / HOST_FILE
    ssh_config = home / ".ssh" / "config"
    clients = [home / ".cursor" / "mcp.json", claude_desktop_config(home, sys.platform)]
    current = {path: text_of(path) for path in (host_path, ssh_config, *clients)}
    wanted = {
        host_path: host_file(host),
        ssh_config: including_host_file(current[ssh_config]),
        **{
            path: with_servers(path, current[path], servers, COMMAND)
            for path in clients
        },
    }
    changed = {path: text != current[path] for path, text in wanted.items()}
    for path, text in wanted.items():
        if changed[path]:
            replace_text(path, text)
    return changed


async def tools_of_each(
    servers: Mapping[str, Server],
) -> dict[str, list[str] | BaseException]:
    answers = await asyncio.gather(
        *map(tools_of, servers.values()), return_exceptions=True
    )
    return dict(zip(servers, answers, strict=True))


def say(line: str) -> None:
    print(line, flush=True)


def check(servers: Mapping[str, Server]) -> bool:
    silent: dict[str, list[str]] = {}
    for name, answer in asyncio.run(tools_of_each(servers)).items():
        if isinstance(answer, list):
            tools = "1 tool" if len(answer) == 1 else f"{len(answer)} tools"
            say(f"{name} answers over SSH with {tools}")
        else:
            silent.setdefault(str(answer), []).append(name)
    for reason, names in silent.items():
        verb = "does" if len(names) == 1 else "do"
        print(
            f"bcloud connect: {' and '.join(names)} {verb} not answer over SSH.\n"
            f"{reason}",
            file=sys.stderr,
        )
        if REFUSED_LOGIN in reason and AGENT_VARIABLE in os.environ:
            print(WITHOUT_AGENT, file=sys.stderr)
    return not silent


def run(options: argparse.Namespace) -> int:
    host = BlenderHost(
        address=options.address,
        user=options.user,
        port=options.port,
        identity=options.identity,
        bcloud=options.bcloud,
        blender_mcp=options.blender_mcp,
    )
    try:
        ssh = shutil.which("ssh")
        if ssh is None:
            raise ConnectError("No ssh on PATH. Install the OpenSSH client.")
        servers = servers_on(host, ssh)
        for path, changed in write_configuration(host, servers, Path.home()).items():
            say(f"{'Wrote' if changed else 'Unchanged'} {path}")
        if register_with_claude_code(servers):
            say(f"Registered {' and '.join(servers)} with Claude Code")
        else:
            say("Skipped Claude Code: no claude on PATH")
    except (ConnectError, ClientError, OSError) as error:
        print(f"bcloud connect: {error}", file=sys.stderr)
        return 1
    return 0 if not options.check or check(servers) else 1


def address(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_:][A-Za-z0-9._:-]*", value):
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a host name or an IP address"
        )
    return value


def user_name(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._@-]*", value):
        raise argparse.ArgumentTypeError(f"{value!r} is not a user name")
    return value


def port_number(value: str) -> int:
    if not value.isdecimal() or not 0 < int(value) < 65536:
        raise argparse.ArgumentTypeError(f"{value!r} is not a port number")
    return int(value)


def has_control_characters(value: str) -> bool:
    return any(ord(character) < 32 for character in value)


def key_file(value: str) -> Path:
    path = Path(value).expanduser().absolute()
    name = path.as_posix()
    if '"' in name or "\\" in name or has_control_characters(name):
        raise argparse.ArgumentTypeError(f"{value!r} cannot be named in SSH settings")
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"there is no key file at {path}")
    return path


def path_on_host(value: str) -> str:
    if not value.startswith("/") or has_control_characters(value):
        raise argparse.ArgumentTypeError(
            f"{value!r} is not an absolute path on the Blender host"
        )
    return value


def add_command(commands: Any) -> None:
    command = commands.add_parser(
        "connect",
        help="point the AI clients on this machine at a Blender on another machine",
        description=(
            "Write the SSH and MCP configuration with which Cursor, Claude Desktop "
            "and Claude Code start the MCP servers next to a Blender on another "
            "machine, over SSH. Then check that both servers answer."
        ),
    )
    command.add_argument(
        "address", type=address, help="host name or IP address of the Blender host"
    )
    command.add_argument(
        "--user",
        type=user_name,
        default=DEFAULT_USER,
        help=f"user to log in as (default: {DEFAULT_USER})",
    )
    command.add_argument(
        "--port",
        type=port_number,
        default=DEFAULT_PORT,
        help=f"SSH port of the host (default: {DEFAULT_PORT})",
    )
    command.add_argument(
        "--identity",
        type=key_file,
        metavar="FILE",
        help="private key to log in with (default: the keys SSH finds on its own)",
    )
    command.add_argument(
        "--bcloud",
        type=path_on_host,
        default=DEFAULT_BCLOUD,
        metavar="PATH",
        help=f"bcloud on the host (default: {DEFAULT_BCLOUD})",
    )
    command.add_argument(
        "--blender-mcp",
        type=path_on_host,
        default=DEFAULT_BLENDER_MCP,
        metavar="PATH",
        help=f"Blender MCP server on the host (default: {DEFAULT_BLENDER_MCP})",
    )
    command.add_argument(
        "--no-check",
        dest="check",
        action="store_false",
        help="write the configuration without connecting to the host",
    )
    command.set_defaults(run=run)
