from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cache
from mimetypes import MimeTypes
from operator import attrgetter
from pathlib import Path
from typing import IO, Self
from urllib.parse import urlsplit

from berd.core.storage import (
    ObjectExistsError,
    ObjectNotFoundError,
    StoredObject,
    counted_by_nobody,
    is_valid_key,
    validate_key,
    validate_link_lifetime,
    validate_prefix,
)

# The Azure packages are an extra. Without them this module still imports, with its
# annotations left unevaluated, and making an AzureBlobStorage says what to install.
try:
    from azure.core.credentials import TokenCredential
    from azure.core.exceptions import (
        HttpResponseError,
        ResourceExistsError,
        ResourceNotFoundError,
    )
    from azure.identity import DefaultAzureCredential
    from azure.storage.blob import (
        BlobClient,
        BlobSasPermissions,
        BlobServiceClient,
        ContainerClient,
        ContentSettings,
        StorageStreamDownloader,
        generate_blob_sas,
    )
except ModuleNotFoundError as error:
    MISSING_MODULE: str | None = error.name
else:
    MISSING_MODULE = None

MAX_LINK_HOURS = 24
COPY_LIFETIME = timedelta(minutes=10)
CLOCK_DIFFERENCE = timedelta(minutes=15)
TOKEN_SCOPE = "https://storage.azure.com/.default"
BLOB_NOT_FOUND = "BlobNotFound"
FILE_TYPES = MimeTypes()


class AzurePackagesMissingError(ImportError):
    pass


def split_container_url(container_url: str) -> tuple[str, str]:
    parts = urlsplit(container_url)
    account_path, _, container = parts.path.rpartition("/")
    if (
        parts.scheme not in ("http", "https")
        or not parts.netloc
        or not container
        or parts.query
        or parts.fragment
    ):
        raise ValueError(f"Not the address of a blob container: {container_url!r}")
    return f"{parts.scheme}://{parts.netloc}{account_path}", container


@cache
def account(
    account_url: str, account_key: str | None
) -> tuple[BlobServiceClient, TokenCredential | None]:
    identity = None if account_key else DefaultAzureCredential()
    return BlobServiceClient(account_url, credential=account_key or identity), identity


@contextmanager
def reading(key: str) -> Iterator[None]:
    try:
        yield
    except ResourceNotFoundError as error:
        if error.error_code != BLOB_NOT_FOUND:
            raise
        raise ObjectNotFoundError(f"No object at {key!r}") from error


@dataclass(frozen=True)
class AzureBlobStorage:
    container_url: str
    account_key: str | None = field(default=None, repr=False)

    def __new__(cls, *settings: object, **named_settings: object) -> Self:
        if MISSING_MODULE is not None:
            raise AzurePackagesMissingError(
                "Azure Blob storage needs the Azure packages, and the module "
                f"{MISSING_MODULE!r} is not installed. Install berd with its "
                "azure extra, as berd[azure]. "
                "From a checkout: uv tool install '.[azure]'"
            )
        return super().__new__(cls)

    def __post_init__(self) -> None:
        split_container_url(self.container_url)

    def put(self, key: str, data: bytes) -> None:
        self._upload(key, data, overwrite=True)

    def put_all(self, objects: Mapping[str, bytes]) -> None:
        for key in objects:
            validate_key(key)
        for key, data in objects.items():
            self.put(key, data)

    def create(self, key: str, data: bytes) -> None:
        try:
            self._upload(key, data, overwrite=False)
        except ResourceExistsError as error:
            raise ObjectExistsError(f"There is already an object at {key!r}") from error

    def put_file(self, key: str, source: Path) -> None:
        with source.open("rb") as file:
            self._upload(key, file, overwrite=True)

    def get(self, key: str) -> bytes:
        return self._download(key).readall()

    def get_file(
        self,
        key: str,
        destination: Path,
        arrived: Callable[[int], object] = counted_by_nobody,
    ) -> None:
        download = self._download(key)
        with destination.open("wb") as file:
            for piece in download.chunks():
                file.write(piece)
                arrived(len(piece))

    def rename(self, source: str, destination: str) -> None:
        source_blob, destination_blob = self._blob(source), self._blob(destination)
        if source == destination:
            self._existing(source)
            return
        url, authorization = self._readable_by_the_service(source)
        try:
            destination_blob.upload_blob_from_url(
                url, overwrite=True, source_authorization=authorization
            )
        except HttpResponseError:
            self._existing(source)
            raise
        try:
            source_blob.delete_blob()
        except ResourceNotFoundError as error:
            if error.error_code != BLOB_NOT_FOUND:
                raise

    def delete(self, key: str) -> None:
        with reading(key):
            self._blob(key).delete_blob()

    def link(self, key: str, expires_in: timedelta) -> str:
        validate_link_lifetime(expires_in)
        if expires_in > timedelta(hours=MAX_LINK_HOURS):
            raise ValueError(
                f"A link has a lifetime of at most {MAX_LINK_HOURS} hours, "
                f"not {expires_in}"
            )
        blob = self._existing(key)
        return f"{blob.url}?{self._permission_to_read(key, expires_in)}"

    def list(self, prefix: str = "") -> Sequence[StoredObject]:
        validate_prefix(prefix)
        objects = [
            StoredObject(key=blob.name, size=blob.size, modified=blob.last_modified)
            for blob in self._container.list_blobs(name_starts_with=prefix or None)
            if is_valid_key(blob.name)
        ]
        return sorted(objects, key=attrgetter("key"))

    @property
    def _service(self) -> BlobServiceClient:
        account_url, _ = split_container_url(self.container_url)
        return account(account_url, self.account_key)[0]

    @property
    def _identity(self) -> TokenCredential | None:
        account_url, _ = split_container_url(self.container_url)
        return account(account_url, self.account_key)[1]

    @property
    def _container(self) -> ContainerClient:
        _, container = split_container_url(self.container_url)
        return self._service.get_container_client(container)

    def _blob(self, key: str) -> BlobClient:
        validate_key(key)
        return self._container.get_blob_client(key)

    def _existing(self, key: str) -> BlobClient:
        blob = self._blob(key)
        with reading(key):
            blob.get_blob_properties()
        return blob

    def _upload(self, key: str, data: bytes | IO[bytes], overwrite: bool) -> None:
        content_type, encoding = FILE_TYPES.guess_type(key)
        self._blob(key).upload_blob(
            data,
            overwrite=overwrite,
            content_settings=ContentSettings(
                content_type=None if encoding else content_type
            ),
        )

    def _download(self, key: str) -> StorageStreamDownloader[bytes]:
        with reading(key):
            return self._blob(key).download_blob()

    def _readable_by_the_service(self, key: str) -> tuple[str, str | None]:
        url = self._blob(key).url
        if self._identity is None:
            return f"{url}?{self._permission_to_read(key, COPY_LIFETIME)}", None
        return url, f"Bearer {self._identity.get_token(TOKEN_SCOPE).token}"

    def _permission_to_read(self, key: str, lifetime: timedelta) -> str:
        now = datetime.now(UTC)
        expiry = (now + lifetime).replace(microsecond=0) + timedelta(seconds=1)
        _, container = split_container_url(self.container_url)
        if self.account_key:
            signed_with = {"account_key": self.account_key}
        else:
            signed_with = {
                "user_delegation_key": self._service.get_user_delegation_key(
                    now - CLOCK_DIFFERENCE, expiry
                )
            }
        return generate_blob_sas(
            self._service.account_name,
            container,
            key,
            permission=BlobSasPermissions(read=True),
            expiry=expiry,
            protocol="https" if self._service.scheme == "https" else None,
            **signed_with,
        )
