import argparse
import contextlib
import json
import re
import stat
import sys
import threading
import time
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

LOOPBACK_ADDRESS = "127.0.0.1"
LOOPBACK_HOST = re.compile(r"(localhost|127\.0\.0\.1|\[::1\])(:\d+)?", re.IGNORECASE)
DEFAULT_PORT = 8765
POLL_SECONDS = 0.1
KEEPALIVE_SECONDS = 5.0
KEEPALIVE = b": keepalive\n\n"
PAGE_FILE = Path(__file__).with_suffix(".html")
CONTENT_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


@dataclass(frozen=True)
class Preview:
    path: Path
    modified_ns: int
    size: int

    @property
    def content_type(self) -> str:
        return CONTENT_TYPES[self.path.suffix.lower()]

    @property
    def event(self) -> bytes:
        payload = {
            "name": self.path.name,
            "modified": self.modified_ns / 1e9,
            "version": f"{self.modified_ns}-{self.size}",
        }
        return f"data: {json.dumps(payload)}\n\n".encode()


def newest_preview(source: Path) -> Preview | None:
    try:
        candidates = list(source.iterdir())
    except OSError:
        candidates = [source]
    previews = []
    for path in candidates:
        if path.suffix.lower() not in CONTENT_TYPES:
            continue
        try:
            status = path.stat()
        except OSError:
            continue
        if stat.S_ISREG(status.st_mode):
            previews.append(Preview(path, status.st_mtime_ns, status.st_size))
    return max(
        previews,
        key=lambda preview: (preview.modified_ns, preview.path.name),
        default=None,
    )


def poll(source: Path, stopped: threading.Event) -> Iterator[Preview | None]:
    while not stopped.is_set():
        yield newest_preview(source)
        stopped.wait(POLL_SECONDS)


def announcements(polls: Iterable[Preview | None]) -> Iterator[Preview | None]:
    seen = announced = None
    for current in polls:
        settled = current is not None and current == seen
        if settled and current != announced:
            announced = current
            yield current
        else:
            yield None
        seen = current


class PreviewPageServer(ThreadingHTTPServer):
    def __init__(self, source: Path, port: int = DEFAULT_PORT) -> None:
        super().__init__((LOOPBACK_ADDRESS, port), PreviewPageHandler)
        self.source = source
        self.stopped = threading.Event()

    @property
    def url(self) -> str:
        return f"http://{LOOPBACK_ADDRESS}:{self.server_port}/"

    def shutdown(self) -> None:
        self.stopped.set()
        super().shutdown()


class PreviewPageHandler(BaseHTTPRequestHandler):
    server: PreviewPageServer

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        route = urlsplit(self.path).path
        if not LOOPBACK_HOST.fullmatch(self.headers.get("Host", "")):
            self.send_error(HTTPStatus.FORBIDDEN)
        elif route == "/":
            self.send_body(PAGE_FILE.read_bytes(), "text/html; charset=utf-8")
        elif route == "/events":
            self.send_events()
        elif route == "/image":
            self.send_image()
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def send_body(self, body: bytes, content_type: str) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_image(self) -> None:
        preview = newest_preview(self.server.source)
        if preview is None:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        try:
            body = preview.path.read_bytes()
        except OSError:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self.send_body(body, preview.content_type)

    def send_events(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        written_at = time.monotonic()
        with contextlib.suppress(ConnectionError):
            for preview in announcements(poll(self.server.source, self.server.stopped)):
                if preview or time.monotonic() - written_at >= KEEPALIVE_SECONDS:
                    self.wfile.write(preview.event if preview else KEEPALIVE)
                    written_at = time.monotonic()


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m blendercloud.preview_page",
        description="Serve a local page that always shows the newest preview image.",
    )
    parser.add_argument(
        "source",
        type=Path,
        help="folder of preview images, or one image file that is replaced in place",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"port on {LOOPBACK_ADDRESS}, 0 for any free port (default: %(default)s)",
    )
    arguments = parser.parse_args(argv)
    try:
        server = PreviewPageServer(arguments.source, arguments.port)
    except OSError as error:
        sys.exit(f"Cannot listen on {LOOPBACK_ADDRESS}:{arguments.port}: {error}")
    with server, contextlib.suppress(KeyboardInterrupt):
        print(server.url, flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
