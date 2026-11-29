from . import python_socket

polled = []


def register() -> None:
    polled.append(python_socket.start())


def unregister() -> None:
    while polled:
        polled.pop().stop()
