import asyncio
import base64
import contextlib
import grp
import json
import os
import pwd
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Iterator
from ctypes.util import find_library
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CallToolResult, ImageContent

from blendercloud.ai_clients import claude_desktop_config
from blendercloud.cli import main
from blendercloud.core.live_blender import PORT_VARIABLE, LiveBlender

BCLOUD = Path(sys.executable).with_name("bcloud")
CONNECT_TIMEOUT_SECONDS = 120
SSHD_START_SECONDS = 10
INCLUDE = "Include ~/.ssh/blendercloud_config"
THEIR_SSH_CONFIG = """ServerAliveInterval 77

Host *
  User someone
  Port 2200
  ForwardAgent yes
"""
SSHD_CONFIG = """ListenAddress 127.0.0.1
Port {port}
HostKey {host_key}
PidFile none
AuthorizedKeysFile {authorized_keys}
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
StrictModes no
PermitUserRC no
DisableForwarding yes
SetEnv {port_variable}={blender_port}
"""
SSH_WITH_ANOTHER_HOME = """#!/bin/sh
export LD_PRELOAD={nss_wrapper}
export NSS_WRAPPER_PASSWD={passwd_file}
export NSS_WRAPPER_GROUP={group_file}
exec {ssh} "$@"
"""
STOCK_SERVER = """#!{python}
from mcp.server.fastmcp import FastMCP

server = FastMCP("blender")


@server.tool()
def execute_blender_code(code: str) -> str:
    return code


server.run(transport="stdio")
"""
FAKE_CLAUDE = """#!{python}
import json
import sys
from pathlib import Path

with Path(__file__).with_name("claude.log").open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[2] == "remove":
    sys.exit("No MCP server named that in user scope")
sys.exit({add_json_exit!r})
"""

DescribeImage = Callable[[bytes], dict[str, Any]]


@dataclass(frozen=True)
class Laptop:
    home: Path
    tools: Path

    @property
    def ssh(self) -> Path:
        return self.tools / "ssh"

    @property
    def ssh_config(self) -> Path:
        return self.home / ".ssh" / "config"

    @property
    def host_file(self) -> Path:
        return self.home / ".ssh" / "blendercloud_config"

    @property
    def cursor_config(self) -> Path:
        return self.home / ".cursor" / "mcp.json"

    @property
    def desktop_config(self) -> Path:
        return claude_desktop_config(self.home, sys.platform)

    @property
    def files(self) -> list[Path]:
        return [
            self.host_file,
            self.ssh_config,
            self.cursor_config,
            self.desktop_config,
        ]

    def install_claude(self, add_json_exit: int | str = 0) -> Path:
        claude = self.tools / "claude"
        claude.write_text(
            FAKE_CLAUDE.format(python=sys.executable, add_json_exit=add_json_exit)
        )
        claude.chmod(0o755)
        return claude.with_name("claude.log")


@dataclass(frozen=True)
class SshServer:
    port: int
    user: str
    identity: Path
    other_key: Path
    stock_server: Path

    @property
    def address(self) -> list[str]:
        return ["127.0.0.1", "--port", str(self.port), "--user", self.user]

    @property
    def arguments(self) -> list[str | Path]:
        return [*self.address, "--identity", self.identity]


def tool(name: str, package: str) -> str:
    path = shutil.which(name, path=f"{os.environ.get('PATH', '')}:/usr/sbin")
    if path is None:
        pytest.fail(f"No {name} on PATH. Install {package} to run the SSH tests.")
    return path


@pytest.fixture
def laptop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Laptop:
    laptop = Laptop(home=tmp_path / "home", tools=tmp_path / "tools")
    laptop.home.mkdir()
    laptop.tools.mkdir()
    laptop.ssh.symlink_to(tool("ssh", "openssh-client"))
    monkeypatch.setenv("HOME", str(laptop.home))
    monkeypatch.setenv("PATH", str(laptop.tools))
    return laptop


@pytest.fixture(scope="session")
def nss_wrapper() -> str:
    if sys.platform != "linux":
        pytest.skip("Giving ssh another home directory needs libnss_wrapper on Linux.")
    library = find_library("nss_wrapper")
    if library is None:
        pytest.fail("No libnss_wrapper. Install libnss-wrapper to run the SSH tests.")
    return library


@pytest.fixture
def designer(laptop: Laptop, nss_wrapper: str, tmp_path: Path) -> dict[str, str]:
    account = pwd.getpwuid(os.getuid())
    group = grp.getgrgid(account.pw_gid)
    passwd_file = tmp_path / "passwd"
    passwd_file.write_text(
        f"{account.pw_name}:x:{account.pw_uid}:{account.pw_gid}::{laptop.home}:/bin/sh\n"
    )
    group_file = tmp_path / "group"
    group_file.write_text(f"{group.gr_name}:x:{group.gr_gid}:\n")
    ssh = laptop.ssh.resolve()
    laptop.ssh.unlink()
    laptop.ssh.write_text(
        SSH_WITH_ANOTHER_HOME.format(
            nss_wrapper=nss_wrapper,
            passwd_file=shlex.quote(str(passwd_file)),
            group_file=shlex.quote(str(group_file)),
            ssh=shlex.quote(str(ssh)),
        )
    )
    laptop.ssh.chmod(0o755)
    laptop.ssh_config.parent.mkdir()
    laptop.ssh_config.write_text("Host probe\n  HostName in-the-other-home\n")
    settings = subprocess.run(
        [laptop.ssh, "-G", "probe"], check=True, capture_output=True, text=True
    )
    shutil.rmtree(laptop.ssh_config.parent)
    if "hostname in-the-other-home\n" not in settings.stdout:
        pytest.fail("libnss_wrapper did not give ssh another home directory.")
    return {"HOME": str(laptop.home), "PATH": str(laptop.tools)}


@pytest.fixture(scope="session")
def ssh_server(
    nss_wrapper: str,
    live_blender: LiveBlender,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[SshServer]:
    sshd = tool("sshd", "openssh-server")
    keygen = tool("ssh-keygen", "openssh-client")
    folder = tmp_path_factory.mktemp("ssh-server")
    host_key = folder / "host_key"
    identity = folder / "my keys" / "100% mine"
    identity.parent.mkdir()
    other_key = folder / "other_key"
    for key in (host_key, identity, other_key):
        subprocess.run(
            [keygen, "-q", "-t", "ed25519", "-N", "", "-f", key],
            check=True,
            capture_output=True,
        )
    authorized_keys = folder / "authorized_keys"
    shutil.copy(identity.with_name(f"{identity.name}.pub"), authorized_keys)
    stock_server = folder / "stock server" / "blender-mcp"
    stock_server.parent.mkdir()
    stock_server.write_text(STOCK_SERVER.format(python=sys.executable))
    stock_server.chmod(0o755)
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
    config = folder / "sshd_config"
    config.write_text(
        SSHD_CONFIG.format(
            port=port,
            host_key=host_key,
            authorized_keys=authorized_keys,
            port_variable=PORT_VARIABLE,
            blender_port=live_blender.port,
        )
    )
    log_file = folder / "sshd.log"
    with log_file.open("w") as log:
        process = subprocess.Popen(
            [sshd, "-D", "-e", "-f", config],
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    try:
        deadline = time.monotonic() + SSHD_START_SECONDS
        while True:
            with contextlib.suppress(OSError):
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            if process.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"sshd did not start:\n{log_file.read_text()}")
            time.sleep(0.05)
        yield SshServer(
            port=port,
            user=pwd.getpwuid(os.getuid()).pw_name,
            identity=identity,
            other_key=other_key,
            stock_server=stock_server,
        )
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        process.wait()


@pytest.fixture(scope="session")
def ssh_agent(
    ssh_server: SshServer, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Path]:
    agent_socket = tmp_path_factory.mktemp("ssh-agent") / "socket"
    agent = subprocess.Popen(
        [tool("ssh-agent", "openssh-client"), "-D", "-a", agent_socket],
        stdout=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + SSHD_START_SECONDS
        while not agent_socket.exists():
            if agent.poll() is not None or time.monotonic() > deadline:
                pytest.fail("ssh-agent did not start.")
            time.sleep(0.05)
        subprocess.run(
            [tool("ssh-add", "openssh-client"), "-q", ssh_server.identity],
            env={"SSH_AUTH_SOCK": str(agent_socket)},
            check=True,
            capture_output=True,
        )
        yield agent_socket
    finally:
        agent.terminate()
        agent.wait()


def connect(*arguments: str | Path) -> int:
    return main(["connect", "ws-alice", "--no-check", *map(str, arguments)])


def bcloud_connect(
    designer: dict[str, str], *arguments: str | Path
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [BCLOUD, "connect", *arguments],
        env=designer,
        capture_output=True,
        text=True,
        timeout=CONNECT_TIMEOUT_SECONDS,
    )


def ssh_settings(laptop: Laptop, designer: dict[str, str], host: str) -> dict[str, str]:
    completed = subprocess.run(
        [laptop.ssh, "-G", host],
        env=designer,
        check=True,
        capture_output=True,
        text=True,
    )
    return dict(line.split(" ", 1) for line in completed.stdout.splitlines())


def servers_in(config: Path) -> dict[str, Any]:
    return json.loads(config.read_text())["mcpServers"]


def in_session[T](
    server: dict[str, Any],
    designer: dict[str, str],
    action: Callable[[ClientSession], Awaitable[T]],
) -> T:
    async def run() -> T:
        parameters = StdioServerParameters(
            command=server["command"], args=server["args"], env=designer
        )
        async with (
            stdio_client(parameters) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            return await action(session)

    return asyncio.run(run())


def test_connect_writes_a_host_that_ssh_resolves_to_the_given_machine(
    laptop: Laptop, designer: dict[str, str], tmp_path: Path
) -> None:
    key = tmp_path / "key"
    key.touch()

    assert connect("--user", "alice", "--port", "2222", "--identity", key) == 0

    settings = ssh_settings(laptop, designer, "blender-ws")
    assert settings["hostname"] == "ws-alice"
    assert settings["user"] == "alice"
    assert settings["port"] == "2222"
    assert settings["identityfile"] == str(key)
    assert settings["identitiesonly"] == "yes"
    assert settings["batchmode"] == "yes"
    assert settings["stricthostkeychecking"] == "accept-new"
    assert settings["connecttimeout"] == "15"
    assert settings["serveraliveinterval"] == "30"
    assert settings["forwardagent"] == "no"
    assert not {"localforward", "remoteforward", "dynamicforward"} & settings.keys()


def test_ssh_logs_in_with_a_key_whose_path_has_a_space_and_a_percent_sign(
    laptop: Laptop, designer: dict[str, str], ssh_server: SshServer
) -> None:
    assert " " in str(ssh_server.identity)
    assert "%" in str(ssh_server.identity)

    assert main(["connect", *map(str, ssh_server.arguments), "--no-check"]) == 0

    completed = subprocess.run(
        [laptop.ssh, "-T", "blender-ws", "echo", "logged in"],
        env=designer,
        capture_output=True,
        text=True,
    )
    assert completed.stdout == "logged in\n", completed.stderr


def test_ssh_settings_the_designer_has_stay_and_do_not_change_the_host(
    laptop: Laptop, designer: dict[str, str]
) -> None:
    laptop.ssh_config.parent.mkdir()
    laptop.ssh_config.write_text(THEIR_SSH_CONFIG)

    assert connect() == 0

    assert laptop.ssh_config.read_text() == f"{INCLUDE}\n\n{THEIR_SSH_CONFIG}"
    ours = ssh_settings(laptop, designer, "blender-ws")
    assert ours["hostname"] == "ws-alice"
    assert ours["user"] == "blender"
    assert ours["port"] == "22"
    assert ours["forwardagent"] == "no"
    assert ours["serveraliveinterval"] == "30"
    theirs = ssh_settings(laptop, designer, "elsewhere")
    assert theirs["hostname"] == "elsewhere"
    assert theirs["user"] == "someone"
    assert theirs["port"] == "2200"
    assert theirs["forwardagent"] == "yes"
    assert theirs["serveraliveinterval"] == "77"


def test_an_include_inside_a_section_of_another_host_does_not_count(
    laptop: Laptop, designer: dict[str, str]
) -> None:
    theirs = f"Host other\n  User me\n  {INCLUDE}\n"
    laptop.ssh_config.parent.mkdir()
    laptop.ssh_config.write_text(theirs)

    assert connect() == 0

    assert laptop.ssh_config.read_text() == f"{INCLUDE}\n\n{theirs}"
    assert ssh_settings(laptop, designer, "blender-ws")["hostname"] == "ws-alice"


def test_connect_points_cursor_and_claude_desktop_at_the_servers_on_the_host(
    laptop: Laptop,
) -> None:
    assert connect("--bcloud", "/home/bert/bin/bcloud") == 0

    ssh = str(laptop.ssh)
    servers = servers_in(laptop.cursor_config)
    assert servers == {
        "blender": {
            "command": ssh,
            "args": ["-T", "blender-ws", "/opt/blendercloud/bin/blender-mcp"],
        },
        "blendercloud": {
            "command": ssh,
            "args": ["-T", "blender-ws", "/home/bert/bin/bcloud", "mcp"],
        },
    }
    assert servers_in(laptop.desktop_config) == servers


def test_connect_lists_the_files_it_wrote(
    laptop: Laptop, capsys: pytest.CaptureFixture[str]
) -> None:
    assert connect() == 0

    assert capsys.readouterr().out.splitlines() == [
        *(f"Wrote {path}" for path in laptop.files),
        "Skipped Claude Code: no claude on PATH",
    ]
    assert all(path.is_file() for path in laptop.files)


def test_a_second_run_changes_no_file(
    laptop: Laptop, capsys: pytest.CaptureFixture[str]
) -> None:
    connect()
    before = {path: (path.read_bytes(), path.stat().st_ino) for path in laptop.files}
    capsys.readouterr()

    assert connect() == 0

    after = {path: (path.read_bytes(), path.stat().st_ino) for path in laptop.files}
    assert after == before
    assert capsys.readouterr().out.splitlines()[:-1] == [
        f"Unchanged {path}" for path in laptop.files
    ]
    assert sorted(laptop.ssh_config.parent.iterdir()) == sorted(
        [laptop.host_file, laptop.ssh_config]
    )


def test_a_client_configuration_that_differs_only_in_layout_is_left_alone(
    laptop: Laptop, capsys: pytest.CaptureFixture[str]
) -> None:
    connect()
    settings = json.loads(laptop.cursor_config.read_text())
    settings["mcpServers"] = dict(reversed(settings["mcpServers"].items()))
    relaid = json.dumps(settings, indent="\t")
    laptop.cursor_config.write_text(relaid)
    capsys.readouterr()

    assert connect() == 0

    assert laptop.cursor_config.read_text() == relaid
    assert f"Unchanged {laptop.cursor_config}" in capsys.readouterr().out.splitlines()


def test_a_run_for_another_host_replaces_the_first(
    laptop: Laptop, capsys: pytest.CaptureFixture[str]
) -> None:
    connect()
    capsys.readouterr()

    assert main(["connect", "ws-bert", "--no-check"]) == 0

    assert "  HostName ws-bert\n" in laptop.host_file.read_text()
    assert "ws-alice" not in laptop.host_file.read_text()
    assert laptop.ssh_config.read_text() == f"{INCLUDE}\n"
    assert capsys.readouterr().out.splitlines()[:-1] == [
        f"Wrote {laptop.host_file}",
        f"Unchanged {laptop.ssh_config}",
        f"Unchanged {laptop.cursor_config}",
        f"Unchanged {laptop.desktop_config}",
    ]


def test_other_servers_and_settings_of_a_client_are_kept(laptop: Laptop) -> None:
    github = {"url": "https://example.com/mcp", "headers": {"Authorization": "x"}}
    laptop.cursor_config.parent.mkdir()
    laptop.cursor_config.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "github": github,
                    "blendercloud": {"command": "/old/bcloud", "args": ["mcp"]},
                },
                "theme": "dark",
            }
        )
    )
    laptop.desktop_config.parent.mkdir(parents=True)
    laptop.desktop_config.write_text('{"preferences": {"sidebar": true}}')

    assert connect() == 0

    cursor = json.loads(laptop.cursor_config.read_text())
    assert cursor["theme"] == "dark"
    assert cursor["mcpServers"]["github"] == github
    assert cursor["mcpServers"]["blendercloud"]["args"][:2] == ["-T", "blender-ws"]
    assert sorted(cursor["mcpServers"]) == ["blender", "blendercloud", "github"]
    desktop = json.loads(laptop.desktop_config.read_text())
    assert desktop["preferences"] == {"sidebar": True}
    assert desktop["mcpServers"] == {
        name: cursor["mcpServers"][name] for name in ("blender", "blendercloud")
    }


@pytest.mark.parametrize(
    ("broken", "reason"),
    [
        ('{"mcpServers": {', "is not valid JSON"),
        ("[]", "does not hold a JSON object"),
        ('{"mcpServers": []}', "does not hold a JSON object"),
        ("{}\xff", "is not text in UTF-8"),
    ],
)
def test_a_client_configuration_it_cannot_read_stops_connect_before_it_writes(
    laptop: Laptop, capsys: pytest.CaptureFixture[str], broken: str, reason: str
) -> None:
    laptop.desktop_config.parent.mkdir(parents=True)
    laptop.desktop_config.write_text(broken, encoding="latin-1")

    assert connect() == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"bcloud connect: {laptop.desktop_config} {reason}" in captured.err
    assert laptop.desktop_config.read_text(encoding="latin-1") == broken
    assert not laptop.ssh_config.parent.exists()
    assert not laptop.cursor_config.exists()


def test_new_files_are_private_and_an_existing_file_keeps_its_mode(
    laptop: Laptop,
) -> None:
    laptop.cursor_config.parent.mkdir()
    laptop.cursor_config.write_text("{}")
    laptop.cursor_config.chmod(0o644)

    assert connect() == 0

    def mode(path: Path) -> int:
        return stat.S_IMODE(path.stat().st_mode)

    assert mode(laptop.cursor_config) == 0o644
    assert mode(laptop.ssh_config.parent) == 0o700
    assert mode(laptop.ssh_config) == 0o600
    assert mode(laptop.host_file) == 0o600
    assert mode(laptop.desktop_config) == 0o600


def test_a_configuration_that_is_a_link_stays_a_link(laptop: Laptop) -> None:
    dotfiles = laptop.home / "dotfiles"
    dotfiles.mkdir()
    (dotfiles / "ssh_config").write_text(THEIR_SSH_CONFIG)
    laptop.ssh_config.parent.mkdir()
    laptop.ssh_config.symlink_to(dotfiles / "ssh_config")

    assert connect() == 0

    assert laptop.ssh_config.is_symlink()
    assert (dotfiles / "ssh_config").read_text() == f"{INCLUDE}\n\n{THEIR_SSH_CONFIG}"


def test_claude_code_gets_the_same_servers_through_its_own_command(
    laptop: Laptop, capsys: pytest.CaptureFixture[str]
) -> None:
    log = laptop.install_claude()

    assert connect() == 0

    servers = servers_in(laptop.cursor_config)
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert [call[:-1] if call[1] == "add-json" else call for call in calls] == [
        ["mcp", "remove", "--scope", "user", "blender"],
        ["mcp", "add-json", "--scope", "user", "blender"],
        ["mcp", "remove", "--scope", "user", "blendercloud"],
        ["mcp", "add-json", "--scope", "user", "blendercloud"],
    ]
    assert json.loads(calls[1][-1]) == servers["blender"]
    assert json.loads(calls[3][-1]) == servers["blendercloud"]
    assert capsys.readouterr().out.splitlines()[-1] == (
        "Registered blender and blendercloud with Claude Code"
    )


def test_connect_fails_when_claude_code_refuses_a_server(
    laptop: Laptop, capsys: pytest.CaptureFixture[str]
) -> None:
    laptop.install_claude(add_json_exit="Invalid configuration")

    assert connect() == 1

    assert capsys.readouterr().err == (
        f"bcloud connect: {laptop.tools / 'claude'} could not add blender: "
        "Invalid configuration\n"
    )


@pytest.mark.parametrize(
    ("arguments", "complaint"),
    [
        (["ws alice"], "'ws alice' is not a host name or an IP address"),
        (["ws-alice\nHost *"], "is not a host name or an IP address"),
        (["ws-alice", "--user", "a b"], "'a b' is not a user name"),
        (["ws-alice", "--port", "0"], "'0' is not a port number"),
        (["ws-alice", "--port", "ssh"], "'ssh' is not a port number"),
        (["ws-alice", "--identity", "/no/key"], "there is no key file at /no/key"),
        (["ws-alice", "--identity", '/a"b'], "cannot be named in SSH settings"),
        (["ws-alice", "--identity", "/a\\b"], "cannot be named in SSH settings"),
        (["ws-alice", "--bcloud", "bin/bcloud"], "is not an absolute path"),
        (["ws-alice", "--bcloud", "~/bin/bcloud"], "is not an absolute path"),
        (["ws-alice", "--blender-mcp", "/bin/a\nb"], "is not an absolute path"),
        (["-oProxyCommand=id"], "the following arguments are required: address"),
        ([], "the following arguments are required: address"),
    ],
)
def test_connect_rejects_what_it_cannot_write_safely(
    laptop: Laptop,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    complaint: str,
) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(["connect", "--no-check", *arguments])

    assert exit_.value.code == 2
    assert complaint in capsys.readouterr().err
    assert list(laptop.home.iterdir()) == []


@pytest.mark.parametrize(
    ("platform", "path"),
    [
        (
            "darwin",
            "home/Library/Application Support/Claude/claude_desktop_config.json",
        ),
        ("linux", "home/.config/Claude/claude_desktop_config.json"),
        ("win32", "AppData/Roaming/Claude/claude_desktop_config.json"),
    ],
)
def test_claude_desktop_configuration_is_where_the_app_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, path: str
) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData" / "Roaming"))

    assert claude_desktop_config(tmp_path / "home", platform) == tmp_path / path


def test_look_runs_over_ssh_with_the_configuration_connect_wrote(
    laptop: Laptop,
    designer: dict[str, str],
    ssh_server: SshServer,
    describe_image: DescribeImage,
    preview_size: list[int],
) -> None:
    completed = bcloud_connect(
        designer,
        *ssh_server.arguments,
        "--bcloud",
        BCLOUD,
        "--blender-mcp",
        ssh_server.stock_server,
    )
    assert completed.returncode == 0, completed.stderr

    async def look(session: ClientSession) -> tuple[list[str], CallToolResult]:
        listing = await session.list_tools()
        return (
            [tool.name for tool in listing.tools],
            await session.call_tool("look", {"mode": "render"}),
        )

    server = servers_in(laptop.desktop_config)["blendercloud"]
    assert server == servers_in(laptop.cursor_config)["blendercloud"]
    tools, result = in_session(server, designer, look)

    answered = f"blendercloud answers over SSH with {len(tools)} tools\n"
    assert "look" in tools
    assert answered in completed.stdout
    assert result.isError is False, result.content
    [content] = result.content
    assert isinstance(content, ImageContent)
    description = describe_image(base64.b64decode(content.data, validate=True))
    assert description["format"] == "JPEG"
    assert description["size"] == preview_size
    assert description["brightness"] > 0.1


def test_the_blender_mcp_server_runs_over_ssh_from_a_path_with_a_space(
    laptop: Laptop, designer: dict[str, str], ssh_server: SshServer
) -> None:
    completed = bcloud_connect(
        designer,
        *ssh_server.arguments,
        "--bcloud",
        BCLOUD,
        "--blender-mcp",
        ssh_server.stock_server,
    )
    assert completed.returncode == 0, completed.stderr
    assert "blender answers over SSH with 1 tool\n" in completed.stdout

    async def run_code(session: ClientSession) -> CallToolResult:
        return await session.call_tool("execute_blender_code", {"code": "x = 1"})

    server = servers_in(laptop.cursor_config)["blender"]
    result = in_session(server, designer, run_code)

    assert result.isError is False, result.content
    assert result.content[0].text == "x = 1"


def test_connect_says_why_a_host_does_not_answer(
    laptop: Laptop, designer: dict[str, str], unused_port: int
) -> None:
    completed = bcloud_connect(designer, "127.0.0.1", "--port", str(unused_port))

    assert completed.returncode == 1
    assert completed.stderr == (
        "bcloud connect: blender and blendercloud do not answer over SSH.\n"
        f"ssh: connect to host 127.0.0.1 port {unused_port}: Connection refused\n"
        "The connection closed before the server answered.\n"
    )
    assert completed.stdout.splitlines()[:4] == [
        f"Wrote {path}" for path in laptop.files
    ]


def test_connect_says_which_server_is_missing_on_the_host(
    designer: dict[str, str], ssh_server: SshServer
) -> None:
    completed = bcloud_connect(
        designer,
        *ssh_server.arguments,
        "--bcloud",
        "/nowhere/bcloud",
        "--blender-mcp",
        ssh_server.stock_server,
    )

    assert completed.returncode == 1
    assert "blender answers over SSH with 1 tool\n" in completed.stdout
    assert (
        "bcloud connect: blendercloud does not answer over SSH.\n" in completed.stderr
    )
    assert "/nowhere/bcloud" in completed.stderr
    assert "blender does not answer" not in completed.stderr


def test_connect_does_not_reach_the_host_without_the_authorised_key(
    designer: dict[str, str], ssh_server: SshServer
) -> None:
    completed = bcloud_connect(
        designer, *ssh_server.address, "--identity", ssh_server.other_key
    )

    assert completed.returncode == 1
    assert "Permission denied (publickey)" in completed.stderr
    assert "SSH agent" not in completed.stderr


def test_the_check_logs_in_without_the_ssh_agent_as_a_client_may(
    laptop: Laptop, designer: dict[str, str], ssh_server: SshServer, ssh_agent: Path
) -> None:
    with_agent = {**designer, "SSH_AUTH_SOCK": str(ssh_agent)}

    completed = bcloud_connect(with_agent, *ssh_server.address)

    in_a_terminal = subprocess.run(
        [laptop.ssh, "-T", "blender-ws", "echo", "logged in"],
        env=with_agent,
        capture_output=True,
        text=True,
    )
    assert in_a_terminal.stdout == "logged in\n", in_a_terminal.stderr
    assert completed.returncode == 1
    assert "Permission denied (publickey)" in completed.stderr
    assert completed.stderr.endswith(
        "without the SSH agent of this terminal. "
        "Log in with a key that has no passphrase: --identity FILE.\n"
    )
