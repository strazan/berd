import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

Ports = Callable[..., Any]
Holds = Callable[[Path, int], subprocess.Popen[str]]

FIRST_PORT_THE_KERNEL_HANDS_OUT = Path("/proc/sys/net/ipv4/ip_local_port_range")
HOLDS_A_PORT = """
import fcntl
import os
import sys

locks = os.open(sys.argv[1], os.O_CREAT | os.O_RDWR)
fcntl.lockf(locks, fcntl.LOCK_EX, 1, int(sys.argv[2]))
print("held", flush=True)
sys.stdin.read()
"""


@pytest.fixture
def three_ports(port_of_this_test: Callable[[], int]) -> list[int]:
    return [port_of_this_test() for _ in range(3)]


@pytest.fixture
def another_process_holds() -> Iterator[Holds]:
    holding: list[subprocess.Popen[str]] = []

    def hold(taken_by_tests: Path, port: int) -> subprocess.Popen[str]:
        holding.append(
            subprocess.Popen(
                [sys.executable, "-c", HOLDS_A_PORT, str(taken_by_tests), str(port)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
        )
        assert holding[-1].stdout is not None
        assert holding[-1].stdout.readline() == "held\n"
        return holding[-1]

    yield hold
    for process in holding:
        process.communicate()


def test_ports_of_a_test_differ_and_nothing_listens_on_them(
    three_ports: list[int],
) -> None:
    assert len(set(three_ports)) == 3
    for port in three_ports:
        socket.create_server(("127.0.0.1", port)).close()


@pytest.mark.skipif(
    not FIRST_PORT_THE_KERNEL_HANDS_OUT.exists(), reason="The file is one of Linux."
)
def test_ports_of_a_test_are_below_the_ports_the_kernel_hands_out_by_itself(
    three_ports: list[int],
) -> None:
    first, _ = FIRST_PORT_THE_KERNEL_HANDS_OUT.read_text().split()

    assert max(three_ports) < int(first)


def test_process_takes_each_port_once_until_it_is_given_back(
    ports_of_a_process: Ports, three_ports: list[int], tmp_path: Path
) -> None:
    ports = ports_of_a_process(three_ports, tmp_path / "taken")

    taken = [ports.take() for _ in three_ports]
    with pytest.raises(pytest.fail.Exception, match="No free port for a test"):
        ports.take()
    ports.give_back(taken[0])

    assert sorted(taken) == sorted(three_ports)
    assert ports.take() == taken[0]


def test_process_passes_over_a_port_another_process_holds(
    ports_of_a_process: Ports,
    three_ports: list[int],
    another_process_holds: Holds,
    tmp_path: Path,
) -> None:
    held, *free = three_ports
    another_process_holds(tmp_path / "taken", held)
    ports = ports_of_a_process(three_ports, tmp_path / "taken")

    taken = [ports.take() for _ in free]

    assert sorted(taken) == sorted(free)
    with pytest.raises(pytest.fail.Exception, match="No free port for a test"):
        ports.take()


def test_process_takes_a_port_once_the_process_that_held_it_has_ended(
    ports_of_a_process: Ports,
    three_ports: list[int],
    another_process_holds: Holds,
    tmp_path: Path,
) -> None:
    held = three_ports[0]
    holding = another_process_holds(tmp_path / "taken", held)
    ports = ports_of_a_process([held], tmp_path / "taken")
    with pytest.raises(pytest.fail.Exception, match="No free port for a test"):
        ports.take()

    holding.communicate()

    assert ports.take() == held


def test_process_passes_over_a_port_something_listens_on(
    ports_of_a_process: Ports, three_ports: list[int], tmp_path: Path
) -> None:
    listened_on, *free = three_ports
    ports = ports_of_a_process(three_ports, tmp_path / "taken")

    with socket.create_server(("127.0.0.1", listened_on)):
        taken = [ports.take() for _ in free]
        with pytest.raises(pytest.fail.Exception, match="No free port for a test"):
            ports.take()

    assert sorted(taken) == sorted(free)
    assert ports.take() == listened_on
