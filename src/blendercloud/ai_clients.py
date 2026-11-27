import asyncio
import json
import os
import shutil
import stat
import subprocess
import tempfile
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

CLAUDE_DESKTOP_CONFIG = "claude_desktop_config.json"
CLAUDE_CODE_CONFIG = ".claude.json"
CLAUDE_CODE_FOLDER_VARIABLE = "CLAUDE_CONFIG_DIR"
CURSOR_PROGRAMS = ("cursor", "cursor-agent")
MAC_APP_FOLDERS = (Path("/Applications"), Path("~/Applications"))
BACKUP = "before-bcloud"
CLAUDE_CODE_SECONDS = 60
CHECK_SECONDS = 60

Server = dict[str, Any]


class ClientError(Exception):
    pass


def settings_in(path: Path, config: str, command: str) -> dict[str, Any]:
    try:
        settings = json.loads(config) if config.strip() else {}
    except ValueError as error:
        raise ClientError(
            f"{path} is not valid JSON ({error}). "
            f"Repair or remove it, then run {command} again."
        ) from error
    listed = settings.get("mcpServers", {}) if isinstance(settings, dict) else None
    if not isinstance(listed, dict):
        raise ClientError(
            f"{path} does not hold a JSON object with an object under mcpServers. "
            f"Repair or remove it, then run {command} again."
        )
    return {**settings, "mcpServers": listed}


def servers_in(path: Path, config: str, command: str) -> dict[str, Any]:
    return settings_in(path, config, command)["mcpServers"]


def with_servers(
    path: Path, config: str, servers: Mapping[str, Server], command: str
) -> str:
    settings = settings_in(path, config, command)
    merged = {**settings, "mcpServers": {**settings["mcpServers"], **servers}}
    if merged == settings:
        return config
    return json.dumps(merged, indent=2, ensure_ascii=False) + "\n"


def app_settings(home: Path, platform: str) -> Path:
    if platform == "darwin":
        return home / "Library" / "Application Support"
    if platform == "win32":
        return Path(os.environ["APPDATA"])
    return home / ".config"


def claude_desktop_config(home: Path, platform: str) -> Path:
    return app_settings(home, platform) / "Claude" / CLAUDE_DESKTOP_CONFIG


def app_folders(platform: str) -> list[Path]:
    if platform != "darwin":
        return []
    return [folder.expanduser() for folder in MAC_APP_FOLDERS]


def has_app(name: str, platform: str) -> bool:
    return any((folder / f"{name}.app").exists() for folder in app_folders(platform))


def has_cursor(home: Path, platform: str) -> bool:
    return (
        any(shutil.which(program) for program in CURSOR_PROGRAMS)
        or (app_settings(home, platform) / "Cursor").is_dir()
        or has_app("Cursor", platform)
    )


def has_claude_desktop(home: Path, platform: str) -> bool:
    config = claude_desktop_config(home, platform)
    written_by_bcloud = (config.name, f".{config.name}")
    try:
        its_own = [
            entry
            for entry in config.parent.iterdir()
            if not entry.name.startswith(written_by_bcloud)
        ]
    except OSError:
        its_own = []
    return bool(its_own) or has_app("Claude", platform)


def claude_code_config(home: Path) -> Path:
    return (
        Path(os.environ.get(CLAUDE_CODE_FOLDER_VARIABLE) or home) / CLAUDE_CODE_CONFIG
    )


def claude_code_servers(config: Path) -> dict[str, Any]:
    try:
        listed = json.loads(config.read_bytes()).get("mcpServers")
    except (OSError, ValueError, AttributeError):
        return {}
    return listed if isinstance(listed, dict) else {}


def backed_up(path: Path) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    backup = path.with_name(f"{path.name}.{BACKUP}-{stamp}")
    private = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(private, "wb") as file:
        file.write(path.read_bytes())
    shutil.copystat(path, backup)
    return backup


def text_of(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except UnicodeDecodeError as error:
        raise ClientError(f"{path} is not text in UTF-8.") from error


def replace_text(path: Path, text: str) -> None:
    path = path.resolve()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    partial = path.with_name(f".{path.name}.{uuid.uuid4().hex}.part")
    try:
        partial.touch(mode=0o600, exist_ok=False)
        with partial.open("w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        partial.chmod(mode)
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)


def register_with_claude_code(servers: Mapping[str, Server]) -> bool:
    claude = shutil.which("claude")
    if claude is None:
        return False

    def claude_mcp(*arguments: str) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                [claude, "mcp", *arguments],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=CLAUDE_CODE_SECONDS,
            )
        except subprocess.TimeoutExpired as error:
            raise ClientError(
                f"{claude} did not finish within {CLAUDE_CODE_SECONDS} seconds."
            ) from error

    for name, server in servers.items():
        claude_mcp("remove", "--scope", "user", name)
        added = claude_mcp("add-json", "--scope", "user", name, json.dumps(server))
        if added.returncode != 0:
            reason = (added.stderr or added.stdout).strip()
            raise ClientError(f"{claude} could not add {name}: {reason}")
    return True


async def tools_of(server: Server) -> list[str]:
    parameters = StdioServerParameters(
        command=server["command"], args=server["args"], env=server.get("env")
    )
    with tempfile.TemporaryFile("w+", errors="replace") as errors:
        try:
            async with (
                asyncio.timeout(CHECK_SECONDS),
                stdio_client(parameters, errlog=errors) as (read, write),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                listing = await session.list_tools()
        except Exception as error:
            errors.seek(0)
            said = errors.read().strip()
            if isinstance(error, TimeoutError):
                reason = f"No answer within {CHECK_SECONDS} seconds."
            else:
                reason = "The connection closed before the server answered."
            raise ClientError("\n".join(filter(None, [said, reason]))) from error
    return [tool.name for tool in listing.tools]
