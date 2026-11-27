from collections.abc import Iterator
from dataclasses import dataclass, field

import pytest

from blendercloud.backends.modal_links import serve_links
from blendercloud.core.modal_storage import ModalStorageError, signature
from blendercloud.core.storage import ObjectNotFoundError

VOLUME = "renders"
VIDEO = "jobs/a/video/render.mp4"
DATA = b"0123456789"
SIGNING_KEY = bytes(range(32))
EXPIRES = 2_000_000_000
EXPIRES_IN_ARABIC_DIGITS = "".join(chr(0x660 + int(digit)) for digit in str(EXPIRES))
NOT_VALID = b"This link is not valid.\n"


@dataclass
class SignsWithItsKey:
    """What the endpoint needs of a storage in a Modal Volume, held in memory."""

    volume: str = VOLUME
    objects: dict[str, bytes] = field(default_factory=lambda: {VIDEO: DATA})
    signing_key: bytes | None = SIGNING_KEY
    piece_size: int = 4
    pieces_read: list[bytes] = field(default_factory=list)

    def opens(self, key: str, expires: int, given: str) -> bool:
        if self.signing_key is None:
            return False
        return given == signature(self.signing_key, self.volume, key, expires)

    def size(self, key: str) -> int:
        if key not in self.objects:
            raise ObjectNotFoundError(f"No object at {key!r}")
        return len(self.objects[key])

    def pieces(self, key: str) -> Iterator[bytes]:
        data = self.objects[key]
        for start in range(0, len(data), self.piece_size):
            self.pieces_read.append(data[start : start + self.piece_size])
            yield self.pieces_read[-1]


@dataclass
class Answer:
    status: str
    headers: dict[str, str]
    body: bytes


def query_of(key: str = VIDEO, expires: int = EXPIRES, volume: str = VOLUME) -> str:
    signed = signature(SIGNING_KEY, volume, key, expires)
    return f"expires={expires}&signature={signed}"


def ask(
    storage: SignsWithItsKey,
    path: str = f"/{VOLUME}/{VIDEO}",
    query: str | None = None,
    *,
    method: str = "GET",
    range_header: str | None = None,
    now: float = EXPIRES - 60,
) -> Answer:
    started = []
    environ = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "QUERY_STRING": query_of() if query is None else query,
    }
    if range_header is not None:
        environ["HTTP_RANGE"] = range_header
    by_volume = {storage.volume: storage}
    application = serve_links(lambda volume: by_volume[volume], lambda: now)

    body = b"".join(application(environ, lambda *answer: started.append(answer)))

    ((status, headers),) = started
    assert len(dict(headers)) == len(headers)
    return Answer(status, dict(headers), body)


def test_link_serves_the_object_and_tells_its_size_and_kind() -> None:
    answer = ask(SignsWithItsKey())

    assert answer.status == "200 OK"
    assert answer.body == DATA
    assert answer.headers == {
        "Content-Type": "video/mp4",
        "Content-Length": "10",
        "Accept-Ranges": "bytes",
        "Cache-Control": "private",
        "X-Content-Type-Options": "nosniff",
    }


@pytest.mark.parametrize(
    ("key", "content_type"),
    [
        ("jobs/a/video/render.mp4", "video/mp4"),
        ("jobs/a/frames/frame_0001.png", "image/png"),
        ("jobs/a/job.json", "application/json"),
        ("snapshots/a/scene.blend", "application/octet-stream"),
        ("snapshots/a/files.tar.zst", "application/octet-stream"),
        ("snapshots/a/files.tar.gz", "application/octet-stream"),
        ("jobs/a/claim", "application/octet-stream"),
    ],
)
def test_link_tells_what_kind_of_file_it_serves(key: str, content_type: str) -> None:
    storage = SignsWithItsKey(objects={key: DATA})

    answer = ask(storage, f"/{VOLUME}/{key}", query_of(key))

    assert answer.status == "200 OK"
    assert answer.headers["Content-Type"] == content_type


@pytest.mark.parametrize(
    ("path", "query"),
    [
        (f"/{VOLUME}/{VIDEO}", query_of()[:-1] + "0"),
        (f"/{VOLUME}/{VIDEO}", query_of().replace(str(EXPIRES), str(EXPIRES + 1))),
        (f"/{VOLUME}/jobs/a/job.json", query_of()),
        (f"/{VOLUME}/jobs/a/video/", query_of()),
        (f"/{VOLUME}/jobs/a/video", query_of()),
        (f"/{VOLUME}/", query_of()),
        (f"/{VOLUME}", query_of()),
        ("/", query_of()),
        (f"/{VOLUME}/../{VOLUME}/{VIDEO}", query_of()),
        (f"/{VOLUME}//{VIDEO}", query_of()),
        (f"/{VOLUME}/{VIDEO}", ""),
        (f"/{VOLUME}/{VIDEO}", f"expires={EXPIRES}"),
        (f"/{VOLUME}/{VIDEO}", query_of().partition("&")[2]),
        (f"/{VOLUME}/{VIDEO}", f"{query_of()}&expires={EXPIRES}"),
        (f"/{VOLUME}/{VIDEO}", f"{query_of()}&signature=0"),
        (f"/{VOLUME}/{VIDEO}", query_of().replace(str(EXPIRES), f"+{EXPIRES}")),
        (f"/{VOLUME}/{VIDEO}", query_of().replace(str(EXPIRES), f"{EXPIRES}.0")),
        (f"/{VOLUME}/{VIDEO}", query_of().replace(str(EXPIRES), "soon")),
        (f"/{VOLUME}/{VIDEO}", query_of().replace(str(EXPIRES), "²")),
        (
            f"/{VOLUME}/{VIDEO}",
            query_of().replace(str(EXPIRES), EXPIRES_IN_ARABIC_DIGITS),
        ),
        (f"/{VOLUME}/{VIDEO}", query_of().replace("signature=", "signature=é")),
    ],
    ids=[
        "changed-signature",
        "later-expiry",
        "another-key",
        "a-folder-with-a-slash",
        "a-folder",
        "the-volume-with-a-slash",
        "the-volume",
        "nothing",
        "a-way-around",
        "an-empty-segment",
        "no-query",
        "no-signature",
        "no-expiry",
        "two-expiries",
        "two-signatures",
        "expiry-with-a-sign",
        "expiry-with-a-fraction",
        "expiry-in-words",
        "expiry-that-is-no-number",
        "expiry-in-the-digits-of-another-script",
        "signature-with-other-letters",
    ],
)
def test_link_that_was_changed_opens_nothing(path: str, query: str) -> None:
    storage = SignsWithItsKey(objects={VIDEO: DATA, "jobs/a/job.json": b"{}"})

    answer = ask(storage, path, query)

    assert answer.status == "403 Forbidden"
    assert answer.body == NOT_VALID
    assert answer.headers == {
        "Content-Type": "text/plain; charset=utf-8",
        "Content-Length": str(len(NOT_VALID)),
        "Cache-Control": "no-store",
    }
    assert storage.pieces_read == []


def test_link_of_one_volume_does_not_open_the_same_key_of_another() -> None:
    other = SignsWithItsKey(volume="other")

    answer = ask(other, f"/other/{VIDEO}", query_of(volume=VOLUME))

    assert answer.status == "403 Forbidden"
    assert ask(other, f"/other/{VIDEO}", query_of(volume="other")).body == DATA


def test_volume_without_a_signing_key_opens_nothing() -> None:
    answer = ask(SignsWithItsKey(signing_key=None))

    assert answer.status == "403 Forbidden"
    assert answer.body == NOT_VALID


def test_name_that_is_no_volume_opens_nothing() -> None:
    def refuses(volume: str) -> SignsWithItsKey:
        raise ModalStorageError(f"{volume!r} is not the name of a Modal Volume")

    started = []
    environ = {
        "REQUEST_METHOD": "GET",
        "PATH_INFO": f"/not a name/{VIDEO}",
        "QUERY_STRING": query_of(),
    }

    body = serve_links(refuses)(environ, lambda *answer: started.append(answer))

    assert started[0][0] == "403 Forbidden"
    assert b"".join(body) == NOT_VALID


def test_link_serves_the_object_until_its_expiry_and_not_from_then_on() -> None:
    storage = SignsWithItsKey()

    in_time = ask(storage, now=EXPIRES - 0.001)
    too_late = ask(storage, now=EXPIRES)
    much_too_late = ask(storage, now=EXPIRES + 86400)

    assert in_time.status == "200 OK"
    assert in_time.body == DATA
    assert too_late.status == much_too_late.status == "410 Gone"
    assert too_late.body == much_too_late.body == b"This link has expired.\n"
    assert too_late.headers["Cache-Control"] == "no-store"


def test_expired_link_with_a_changed_signature_is_not_told_that_it_expired() -> None:
    answer = ask(SignsWithItsKey(), query=query_of()[:-1] + "0", now=EXPIRES + 1)

    assert answer.status == "403 Forbidden"


def test_link_to_an_object_that_is_gone_says_so() -> None:
    storage = SignsWithItsKey(objects={})

    answer = ask(storage)

    assert answer.status == "404 Not Found"
    assert answer.body == b"The object is gone.\n"


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
def test_link_only_reads(method: str) -> None:
    storage = SignsWithItsKey()

    answer = ask(storage, method=method)

    assert answer.status == "405 Method Not Allowed"
    assert answer.headers["Allow"] == "GET, HEAD"
    assert answer.body == b"A link reads one object.\n"
    assert storage.objects == {VIDEO: DATA}
    assert storage.pieces_read == []


def test_head_tells_the_size_and_kind_and_reads_nothing() -> None:
    storage = SignsWithItsKey()

    answer = ask(storage, method="HEAD")

    assert answer.status == "200 OK"
    assert answer.body == b""
    assert answer.headers["Content-Length"] == "10"
    assert answer.headers["Content-Type"] == "video/mp4"
    assert storage.pieces_read == []


def test_head_of_a_link_that_was_changed_has_no_body() -> None:
    answer = ask(SignsWithItsKey(), query=query_of()[:-1] + "0", method="HEAD")

    assert answer.status == "403 Forbidden"
    assert answer.body == b""


def test_empty_object_is_served_as_no_bytes() -> None:
    storage = SignsWithItsKey(objects={VIDEO: b""})

    answer = ask(storage)

    assert answer.status == "200 OK"
    assert answer.headers["Content-Length"] == "0"
    assert answer.body == b""


@pytest.mark.parametrize(
    ("asked", "content_range", "served"),
    [
        ("bytes=0-3", "bytes 0-3/10", b"0123"),
        ("bytes=0-0", "bytes 0-0/10", b"0"),
        ("bytes=3-6", "bytes 3-6/10", b"3456"),
        ("bytes=4-7", "bytes 4-7/10", b"4567"),
        ("bytes=4-", "bytes 4-9/10", b"456789"),
        ("bytes=9-", "bytes 9-9/10", b"9"),
        ("bytes=-3", "bytes 7-9/10", b"789"),
        ("bytes=-10", "bytes 0-9/10", DATA),
        ("bytes=-25", "bytes 0-9/10", DATA),
        ("bytes=2-100", "bytes 2-9/10", b"23456789"),
        ("bytes=0-", "bytes 0-9/10", DATA),
        ("bytes= 2-3", "bytes 2-3/10", b"23"),
    ],
)
def test_range_of_the_object_is_served_as_that_part(
    asked: str, content_range: str, served: bytes
) -> None:
    answer = ask(SignsWithItsKey(), range_header=asked)

    assert answer.status == "206 Partial Content"
    assert answer.headers["Content-Range"] == content_range
    assert answer.headers["Content-Length"] == str(len(served))
    assert answer.headers["Content-Type"] == "video/mp4"
    assert answer.body == served


def test_range_is_read_no_further_than_its_last_byte() -> None:
    storage = SignsWithItsKey()

    ask(storage, range_header="bytes=1-3")

    assert storage.pieces_read == [b"0123"]


def test_head_with_a_range_tells_the_part_and_reads_nothing() -> None:
    storage = SignsWithItsKey()

    answer = ask(storage, method="HEAD", range_header="bytes=4-")

    assert answer.status == "206 Partial Content"
    assert answer.headers["Content-Range"] == "bytes 4-9/10"
    assert answer.headers["Content-Length"] == "6"
    assert answer.body == b""
    assert storage.pieces_read == []


@pytest.mark.parametrize("asked", ["bytes=10-", "bytes=10-12", "bytes=99-", "bytes=-0"])
def test_range_past_the_end_is_refused_with_the_size_of_the_object(asked: str) -> None:
    storage = SignsWithItsKey()

    answer = ask(storage, range_header=asked)

    assert answer.status == "416 Range Not Satisfiable"
    assert answer.headers["Content-Range"] == "bytes */10"
    assert answer.body == b"The object has 10 bytes.\n"
    assert storage.pieces_read == []


@pytest.mark.parametrize(
    "asked",
    [
        "bytes=0-1,4-5",
        "bytes=0-1, 4-5",
        "items=0-1",
        "0-1",
        "bytes=5-2",
        "bytes=a-b",
        "bytes=-",
        "bytes=3",
        "",
    ],
)
def test_range_that_is_not_one_range_of_bytes_gets_the_whole_object(asked: str) -> None:
    answer = ask(SignsWithItsKey(), range_header=asked)

    assert answer.status == "200 OK"
    assert "Content-Range" not in answer.headers
    assert answer.body == DATA


def test_range_of_a_link_that_was_changed_opens_nothing() -> None:
    answer = ask(
        SignsWithItsKey(), query=query_of()[:-1] + "0", range_header="bytes=0-3"
    )

    assert answer.status == "403 Forbidden"
    assert answer.body == NOT_VALID
