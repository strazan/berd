import argparse
from collections.abc import Sequence

from blendercloud import connect, mcp_server


def serve_mcp(options: argparse.Namespace) -> int:
    mcp_server.run()
    return 0


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bcloud",
        description="Render Blender scenes on cloud GPUs, driven from an AI client.",
    )
    commands = parser.add_subparsers(metavar="command", required=True)
    commands.add_parser(
        "mcp", help="serve the tools to an AI client as an MCP server on stdio"
    ).set_defaults(run=serve_mcp)
    connect.add_command(commands)
    options = parser.parse_args(arguments)
    return options.run(options)
