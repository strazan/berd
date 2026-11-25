import http.client
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from blendercloud import preview_page

TIMEOUT_SECONDS = 5
SHOWS_WITHIN_SECONDS = 1


class Response(NamedTuple):
    status: int
    content_type: str
    body: bytes


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    path = tmp_path / "previews"
    path.mkdir()
    return path


@pytest.fixture
def server(folder: Path) -> Iterator[preview_page.PreviewPageServer]:
    with preview_page.PreviewPageServer(folder, port=0) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        yield server
        server.shutdown()
        thread.join()


def write_image(path: Path, content: bytes, modified: float) -> None:
    path.write_bytes(content)
    os.utime(path, (modified, modified))


def fetch(
    server: preview_page.PreviewPageServer, route: str, host: str | None = None
) -> Response:
    connection = http.client.HTTPConnection(
        *server.server_address, timeout=TIMEOUT_SECONDS
    )
    try:
        connection.request("GET", route, headers={} if host is None else {"Host": host})
        response = connection.getresponse()
        return Response(
            response.status, response.headers.get_content_type(), response.read()
        )
    finally:
        connection.close()


@contextmanager
def event_stream(
    server: preview_page.PreviewPageServer,
) -> Iterator[http.client.HTTPResponse]:
    connection = http.client.HTTPConnection(
        *server.server_address, timeout=TIMEOUT_SECONDS
    )
    try:
        connection.request("GET", "/events")
        response = connection.getresponse()
        assert response.status == 200
        assert response.headers.get_content_type() == "text/event-stream"
        yield response
    finally:
        connection.close()


def next_event(events: http.client.HTTPResponse) -> dict[str, Any]:
    while line := events.readline():
        if line.startswith(b"data: "):
            return json.loads(line.removeprefix(b"data: "))
    pytest.fail("The event stream ended without an event")


def test_newest_preview_in_a_folder_is_the_most_recently_modified_image(
    folder: Path,
) -> None:
    write_image(folder / "older.png", b"older", modified=1000)
    write_image(folder / "newer.JPG", b"newer", modified=2000)
    write_image(folder / "notes.txt", b"not an image", modified=3000)
    (folder / "folder.png").mkdir()

    preview = preview_page.newest_preview(folder)

    assert preview is not None
    assert preview.path == folder / "newer.JPG"
    assert preview.content_type == "image/jpeg"


def test_newest_preview_of_a_file_is_that_file_once_it_exists(folder: Path) -> None:
    write_image(folder / "other.png", b"other", modified=2000)
    path = folder / "latest.png"

    assert preview_page.newest_preview(path) is None

    write_image(path, b"latest", modified=1000)
    preview = preview_page.newest_preview(path)

    assert preview is not None
    assert preview.path == path


def test_newest_preview_is_none_while_the_source_is_missing(tmp_path: Path) -> None:
    assert preview_page.newest_preview(tmp_path / "missing") is None


def test_a_preview_is_announced_once_after_it_stops_changing(folder: Path) -> None:
    path = folder / "latest.png"
    growing = preview_page.Preview(path, modified_ns=1, size=10)
    written = preview_page.Preview(path, modified_ns=2, size=20)
    replaced = preview_page.Preview(path, modified_ns=3, size=20)
    polls = [None, growing, written, written, written, replaced, replaced]

    announced = list(preview_page.announcements(polls))

    assert announced == [None, None, None, written, None, None, replaced]


def test_server_listens_on_loopback_only(
    server: preview_page.PreviewPageServer,
) -> None:
    assert server.server_address[0] == "127.0.0.1"
    assert server.url == f"http://127.0.0.1:{server.server_port}/"


def test_page_subscribes_to_the_event_stream_and_loads_the_image(
    server: preview_page.PreviewPageServer,
) -> None:
    response = fetch(server, "/")

    assert response.status == 200
    assert response.content_type == "text/html"
    page = response.body.decode()
    assert 'new EventSource("events")' in page
    assert '"image?v="' in page


def test_image_is_the_newest_preview(
    server: preview_page.PreviewPageServer, folder: Path
) -> None:
    write_image(folder / "older.png", b"older", modified=1000)
    write_image(folder / "newer.webp", b"newer", modified=2000)

    response = fetch(server, "/image?v=2000")

    assert response == Response(200, "image/webp", b"newer")


def test_image_is_not_found_before_the_first_preview(
    server: preview_page.PreviewPageServer,
) -> None:
    assert fetch(server, "/image").status == 404


def test_unknown_routes_are_not_found(server: preview_page.PreviewPageServer) -> None:
    assert fetch(server, "/previews/latest.png").status == 404


def test_event_stream_announces_each_new_preview_within_a_second(
    server: preview_page.PreviewPageServer, folder: Path
) -> None:
    with event_stream(server) as events:
        for name in ("first.png", "second.jpg"):
            (folder / name).write_bytes(name.encode())
            written_at = time.monotonic()

            event = next_event(events)

            assert time.monotonic() - written_at < SHOWS_WITHIN_SECONDS
            assert event["name"] == name
            assert fetch(server, f"/image?v={event['version']}").body == name.encode()


def test_event_stream_announces_a_preview_that_is_replaced_in_place(
    server: preview_page.PreviewPageServer, folder: Path
) -> None:
    path = folder / "latest.png"
    staged = folder / "latest.png.tmp"
    versions = []
    with event_stream(server) as events:
        for content in (b"before", b"after"):
            staged.write_bytes(content)
            staged.replace(path)

            event = next_event(events)

            assert event["name"] == "latest.png"
            assert event["modified"] == pytest.approx(path.stat().st_mtime)
            assert fetch(server, "/image").body == content
            versions.append(event["version"])
    assert versions[0] != versions[1]


def test_event_stream_starts_with_the_preview_that_already_exists(
    server: preview_page.PreviewPageServer, folder: Path
) -> None:
    write_image(folder / "existing.png", b"existing", modified=1000)

    with event_stream(server) as events:
        assert next_event(events)["name"] == "existing.png"


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "127.0.0.1:8765", "localhost:9000", "LOCALHOST", "[::1]:8765"]
)
def test_requests_addressed_to_this_machine_are_served(
    server: preview_page.PreviewPageServer, host: str
) -> None:
    assert fetch(server, "/", host=host).status == 200


@pytest.mark.parametrize(
    "host", ["", "preview.example", "127.0.0.1.example:8765", "localhost.example"]
)
def test_requests_addressed_to_another_host_name_are_refused(
    server: preview_page.PreviewPageServer, host: str
) -> None:
    for route in ("/", "/events", "/image"):
        assert fetch(server, route, host=host).status == 403


def test_main_exits_with_a_message_when_the_port_is_taken(
    server: preview_page.PreviewPageServer, folder: Path
) -> None:
    port = str(server.server_port)

    with pytest.raises(SystemExit) as exit_info:
        preview_page.main([str(folder), "--port", port])

    assert f"127.0.0.1:{port}" in str(exit_info.value.code)


def test_module_serves_the_page_at_the_url_it_prints(folder: Path) -> None:
    with subprocess.Popen(
        [sys.executable, "-m", "blendercloud.preview_page", folder, "--port", "0"],
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        try:
            assert process.stdout is not None
            url = process.stdout.readline().strip()
            with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as response:
                assert response.status == 200
                assert response.headers.get_content_type() == "text/html"
        finally:
            process.terminate()
