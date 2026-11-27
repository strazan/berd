import time
from collections.abc import Callable, Iterable, Iterator
from http import HTTPStatus
from mimetypes import MimeTypes
from typing import Any, Protocol
from urllib.parse import parse_qs

from blendercloud.core.storage import ObjectNotFoundError, is_valid_key
from blendercloud.core.storage_setting import MODAL_VOLUME, storage_named

EXPIRES = "expires"
SIGNATURE = "signature"
READS = ("GET", "HEAD")
BYTES = "bytes="
FILE_TYPES = MimeTypes()
ANY_FILE = "application/octet-stream"
TEXT = "text/plain; charset=utf-8"

StartResponse = Callable[[str, list[tuple[str, str]]], object]
WsgiApplication = Callable[[dict[str, Any], StartResponse], Iterable[bytes]]
Clock = Callable[[], float]


class Linked(Protocol):
    def opens(self, key: str, expires: int, given: str) -> bool: ...

    def size(self, key: str) -> int: ...

    def pieces(self, key: str) -> Iterator[bytes]: ...


class Refused(Exception):
    def __init__(
        self, status: HTTPStatus, reason: str, headers: Iterable[tuple[str, str]] = ()
    ) -> None:
        super().__init__(reason)
        self.status = status
        self.headers = list(headers)


def linked_storage(volume: str) -> Linked:
    return storage_named(f"{MODAL_VOLUME}{volume}")


def one_value(query: dict[str, list[str]], name: str) -> str:
    values = query.get(name, [])
    if len(values) != 1:
        raise Refused(HTTPStatus.FORBIDDEN, "This link is not valid.")
    return values[0]


def asked_range(header: str | None, size: int) -> tuple[int, int] | None:
    """The first and last byte a Range header asks for, or None for the whole object.

    A header this does not understand, or one with several ranges, asks for the
    whole object, as RFC 9110 allows.
    """
    if header is None or not header.startswith(BYTES):
        return None
    first, dash, last = header.removeprefix(BYTES).strip().partition("-")
    if not dash or not (first + last).isdecimal():
        return None
    if first and last and int(last) < int(first):
        return None
    if not first:
        start, end = size - int(last), size - 1
    else:
        start, end = int(first), int(last) if last else size - 1
    start, end = max(start, 0), min(end, size - 1)
    if start > end:
        raise Refused(
            HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE,
            f"The object has {size} bytes.",
            [("Content-Range", f"bytes */{size}")],
        )
    return start, end


def between(pieces: Iterator[bytes], start: int, end: int) -> Iterator[bytes]:
    position = 0
    for piece in pieces:
        wanted = piece[max(start - position, 0) : end + 1 - position]
        position += len(piece)
        if wanted:
            yield wanted
        if position > end:
            return


def kind_of(key: str) -> str:
    content_type, encoding = FILE_TYPES.guess_type(key)
    return ANY_FILE if encoding or content_type is None else content_type


def answer(
    environ: dict[str, Any], storage_of: Callable[[str], Linked], now: Clock
) -> tuple[HTTPStatus, list[tuple[str, str]], Iterable[bytes]]:
    if environ["REQUEST_METHOD"] not in READS:
        raise Refused(
            HTTPStatus.METHOD_NOT_ALLOWED,
            "A link reads one object.",
            [("Allow", ", ".join(READS))],
        )
    volume, _, key = environ.get("PATH_INFO", "").removeprefix("/").partition("/")
    query = parse_qs(environ.get("QUERY_STRING", ""), keep_blank_values=True)
    expires, signature = one_value(query, EXPIRES), one_value(query, SIGNATURE)
    if not is_valid_key(key) or not expires.isascii() or not expires.isdecimal():
        raise Refused(HTTPStatus.FORBIDDEN, "This link is not valid.")
    try:
        storage = storage_of(volume)
    except OSError as error:
        raise Refused(HTTPStatus.FORBIDDEN, "This link is not valid.") from error
    if not storage.opens(key, int(expires), signature):
        raise Refused(HTTPStatus.FORBIDDEN, "This link is not valid.")
    if now() >= int(expires):
        raise Refused(HTTPStatus.GONE, "This link has expired.")
    try:
        size = storage.size(key)
    except ObjectNotFoundError as error:
        raise Refused(HTTPStatus.NOT_FOUND, "The object is gone.") from error
    headers = [
        ("Content-Type", kind_of(key)),
        ("Accept-Ranges", "bytes"),
        ("Cache-Control", "private"),
        ("X-Content-Type-Options", "nosniff"),
    ]
    asked = asked_range(environ.get("HTTP_RANGE"), size)
    start, end = asked or (0, size - 1)
    status = HTTPStatus.OK
    if asked:
        status = HTTPStatus.PARTIAL_CONTENT
        headers.append(("Content-Range", f"bytes {start}-{end}/{size}"))
    headers.append(("Content-Length", str(end + 1 - start)))
    if environ["REQUEST_METHOD"] == "HEAD":
        return status, headers, []
    return status, headers, between(storage.pieces(key), start, end)


def serve_links(
    storage_of: Callable[[str], Linked] = linked_storage, now: Clock = time.time
) -> WsgiApplication:
    """A WSGI application that serves one object for each link a storage signed."""

    def serve(
        environ: dict[str, Any], start_response: StartResponse
    ) -> Iterable[bytes]:
        try:
            status, headers, body = answer(environ, storage_of, now)
        except Refused as refused:
            status = refused.status
            body = [f"{refused}\n".encode()]
            headers = [
                ("Content-Type", TEXT),
                ("Content-Length", str(len(body[0]))),
                ("Cache-Control", "no-store"),
                *refused.headers,
            ]
            if environ["REQUEST_METHOD"] == "HEAD":
                body = []
        start_response(f"{status.value} {status.phrase}", headers)
        return body

    return serve
