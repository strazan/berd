import pytest

from blendercloud.cli import main


def test_bcloud_without_a_command_exits_with_its_usage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_:
        main([])

    assert exit_.value.code == 2
    assert "usage: bcloud" in capsys.readouterr().err


def test_help_names_the_mcp_command(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(["--help"])

    assert exit_.value.code == 0
    assert "MCP server on stdio" in " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize(
    "option", [["--transport", "http"], ["--host", "0.0.0.0"], ["--port", "8000"]]
)
def test_mcp_command_has_no_option_to_serve_over_the_network(
    capsys: pytest.CaptureFixture[str], option: list[str]
) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(["mcp", *option])

    assert exit_.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err
