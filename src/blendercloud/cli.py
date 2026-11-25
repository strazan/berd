import argparse
from collections.abc import Sequence

from blendercloud import mcp_server


def main(arguments: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="bcloud",
        description="Render Blender scenes on cloud GPUs, driven from an AI client.",
    )
    commands = parser.add_subparsers(metavar="command", required=True)
    commands.add_parser(
        "mcp", help="serve the tools to an AI client as an MCP server on stdio"
    ).set_defaults(run=mcp_server.run)
    parser.parse_args(arguments).run()
