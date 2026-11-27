import asyncio
import json
import os
import shutil
import stat
import subprocess
import tempfile
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

CLAUDE_DESKTOP_CONFIG = "claude_desktop_config.json"
CLAUDE_CODE_SECONDS = 60
CHECK_SECONDS = 60

Server = dict[str, Any]


class ClientError(Exception):
    pass


def with_servers(
    path: Path, config: str, servers: Mapping[str, Server], command: str
) -> str:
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
    merged = {**settings, "mcpServers": {**listed, **servers}}
    if merged == settings:
        return config
    return json.dumps(merged, indent=2, ensure_ascii=False) + "\n"


def claude_desktop_config(home: Path, platform: str) -> Path:
    if platform == "darwin":
        folder = home / "Library" / "Application Support"
    elif platform == "win32":
        folder = Path(os.environ["APPDATA"])
    else:
        folder = home / ".config"
    return folder / "Claude" / CLAUDE_DESKTOP_CONFIG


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
    parameters = StdioServerParameters(command=server["command"], args=server["args"])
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
