"""Generate a CPU ZIP file index and assemble an update from verified members."""

from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
import gzip
import hashlib
from http.client import HTTPException
import io
from itertools import islice
import json
import os
from pathlib import Path
import re
import stat
import struct
from tempfile import NamedTemporaryFile
from threading import Event, Lock
import time
from types import MappingProxyType
from typing import BinaryIO, Callable, Iterable, Mapping, NamedTuple
from urllib.error import HTTPError, URLError
from urllib.parse import SplitResult, urljoin, urlsplit
from urllib.request import HTTPErrorProcessor, build_opener
import zipfile
import zlib

from packages.aura_core.release_manifest import release_version_key
from packages.aura_core.update_mirror import MirrorClient, MirrorError, MirrorRelease
from updater.aura_updater import (
    MANAGED_PATHS,
    MAX_ARCHIVE_ENTRIES,
    MAX_DOWNLOAD_BYTES,
    MAX_EXTRACTED_BYTES,
    AssetVerificationError,
    LatestRelease,
    ReleaseAsset,
    UpdateError,
    _filesystem_path,
    _plain_path,
    _request,
    _resolve_path,
    _safe_zip_parts,
    _validate_zip_member,
    select_asset,
    validate_staged_release,
)


_PROFILE = "cpu"
_SCHEMA_VERSION = 1
_MANAGED_ROOTS = {name.casefold(): name for name in MANAGED_PATHS}
_MANAGED_DIRECTORIES = {"runtime", "models", "plans"}
_MAX_INDEX_BYTES = 16 * 1024 * 1024
_MAX_JSON_BYTES = 64 * 1024 * 1024
_MAX_CENTRAL_DIRECTORY_BYTES = 64 * 1024 * 1024
_MAX_PATH_UNITS = 240
_MAX_PATH_DEPTH = 32
_CHUNK_BYTES = 256 * 1024
_LOCAL_CANCEL_BYTES = 4 * 1024 * 1024
_MAX_BATCH_BYTES = 16 * 1024 * 1024
_MAX_HEADER_GAP = 4096
_RANGE_WORKERS = 4
_REQUEST_TIMEOUT = 20.0
_REDIRECT_CODES = {301, 302, 303, 307, 308}
_MAX_REDIRECTS = 4
_ZIP_HEADER = struct.Struct("<4s5H3I2H")
_EMPTY_DIGEST = hashlib.sha256(b"").hexdigest()


@dataclass(frozen=True)
class _File:
    path: str
    sha256: str
    size: int
    header_offset: int
    offset: int
    compressed_size: int
    method: int

    @property
    def end(self) -> int:
        return self.offset + self.compressed_size


class _Node(NamedTuple):
    parts: tuple[str, ...]
    directory: bool


def _parts(path: str) -> tuple[str, ...]:
    if (
        len(path) > _MAX_PATH_UNITS
        or re.search(r"[\ud800-\udfff]", path)
        or len(path.encode("utf-16-le")) > 2 * _MAX_PATH_UNITS
    ):
        raise UpdateError(f"Invalid incremental update path: {path[:_MAX_PATH_UNITS]!r}")
    parts = _safe_zip_parts(path)
    if len(parts) > _MAX_PATH_DEPTH or "/".join(parts) != path:
        raise UpdateError(f"Invalid incremental update path: {path!r}")
    return parts


class _Tree:
    """Validate explicit entries and their implied parent directories."""

    def __init__(self) -> None:
        self.nodes: dict[tuple[str, ...], _Node] = {}
        self.explicit: set[tuple[str, ...]] = set()

    def add(self, parts: tuple[str, ...], *, directory: bool) -> None:
        key = tuple(part.casefold() for part in parts)
        if key in self.explicit:
            raise UpdateError(f"Duplicate incremental update path: {'/'.join(parts)}")
        self.explicit.add(key)
        for depth in range(1, len(parts) + 1):
            node = _Node(parts[:depth], directory or depth < len(parts))
            existing = self.nodes.setdefault(key[:depth], node)
            if existing != node:
                raise UpdateError(f"Conflicting incremental update path: {'/'.join(parts)}")
            if len(self.nodes) > MAX_ARCHIVE_ENTRIES:
                raise UpdateError("Incremental update contains too many filesystem entries")

    def require_managed_roots(self) -> None:
        for key, name in _MANAGED_ROOTS.items():
            if self.nodes.get((key,)) != _Node((name,), name in _MANAGED_DIRECTORIES):
                raise UpdateError(f"Incremental update is missing managed path {name}")


def _names(tag: str) -> tuple[str, str]:
    # Local packages also use CI build labels. Only the consumer needs a release version.
    if not isinstance(tag, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", tag):
        raise UpdateError("Invalid label for a CPU file index")
    stem = f"AuraResonance-{tag}-win-x64-{_PROFILE}"
    return f"{stem}.zip", f"{stem}.files.json.gz"


def _data_offset(source: BinaryIO, info: zipfile.ZipInfo) -> int:
    source.seek(info.header_offset)
    data = source.read(_ZIP_HEADER.size)
    if len(data) != _ZIP_HEADER.size:
        raise UpdateError(f"Truncated ZIP local header: {info.filename!r}")
    signature, _, flags, method, _, _, _, _, _, name_size, extra_size = _ZIP_HEADER.unpack(data)
    if signature != b"PK\x03\x04" or method != info.compress_type or flags != info.flag_bits:
        raise UpdateError(f"Invalid ZIP local header: {info.filename!r}")
    return info.header_offset + _ZIP_HEADER.size + name_size + extra_size


def _check_file_bounds(files: list[_File], archive_size: int) -> None:
    if not files or len(files) > MAX_ARCHIVE_ENTRIES:
        raise UpdateError("Invalid number of files in the CPU file index")
    if not 0 < archive_size <= MAX_DOWNLOAD_BYTES:
        raise UpdateError("CPU release ZIP exceeds the supported size")
    previous_end = 0
    total_size = 0
    for entry in sorted(files, key=lambda entry: entry.header_offset):
        if (
            not previous_end <= entry.header_offset <= entry.offset - _ZIP_HEADER.size
            or not entry.offset <= entry.end <= archive_size
        ):
            raise UpdateError(f"Invalid compressed ZIP range for {entry.path}")
        if entry.method == zipfile.ZIP_STORED:
            valid_size = entry.compressed_size == entry.size
        else:
            valid_size = entry.method == zipfile.ZIP_DEFLATED and entry.compressed_size >= 2
        if not valid_size or entry.size < 0 or (entry.size == 0 and entry.sha256 != _EMPTY_DIGEST):
            raise UpdateError(f"Unsupported compressed ZIP entry: {entry.path}")
        total_size += entry.size
        if total_size > MAX_EXTRACTED_BYTES:
            raise UpdateError("CPU release expands beyond the supported size")
        previous_end = entry.end


def generate_file_index(archive_path: Path, tag: str, output: Path) -> None:
    archive_name, _ = _names(tag)
    wrapper = Path(archive_name).stem
    if archive_path.resolve() == output.resolve():
        raise UpdateError("The ZIP and its file index need distinct paths")

    tree = _Tree()
    directories: list[str] = []
    members: list[tuple[zipfile.ZipInfo, str]] = []
    total_size = 0
    with archive_path.open("rb") as source:
        archive_size = os.fstat(source.fileno()).st_size
        if not 0 < archive_size <= MAX_DOWNLOAD_BYTES:
            raise UpdateError("CPU release ZIP exceeds the supported size")
        # ZipFile loads the central directory before exposing infolist().
        end_record = zipfile._EndRecData(source)
        if (
            end_record is None
            or not 0 < end_record[zipfile._ECD_ENTRIES_TOTAL] <= MAX_ARCHIVE_ENTRIES
            or not 0 < end_record[zipfile._ECD_SIZE] <= _MAX_CENTRAL_DIRECTORY_BYTES
        ):
            raise UpdateError("CPU release ZIP has an invalid or oversized central directory")
        source.seek(0)
        archive_digest = hashlib.file_digest(source, "sha256").hexdigest()
        with zipfile.ZipFile(source) as archive:
            infos = archive.infolist()
            if not infos or len(infos) > MAX_ARCHIVE_ENTRIES:
                raise UpdateError("CPU release ZIP contains an invalid number of entries")
            for info in infos:
                validated_parts = _validate_zip_member(info)
                original = info.orig_filename.replace("\\", "/")
                directory = original.endswith("/")
                parts = _parts(original.removesuffix("/") if directory else original)
                file_type = stat.S_IFMT(info.external_attr >> 16)
                if (
                    parts != validated_parts
                    or parts[0] != wrapper
                    or bool(info.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT)
                    or (directory and (file_type == stat.S_IFREG or info.file_size != 0))
                    or (not directory and (file_type == stat.S_IFDIR or len(parts) == 1))
                ):
                    raise UpdateError(f"Invalid CPU release ZIP entry: {info.filename!r}")
                tree.add(parts[1:], directory=directory)
                total_size += info.file_size
                if total_size > MAX_EXTRACTED_BYTES:
                    raise UpdateError("CPU release ZIP expands beyond the supported size")
                if len(parts) == 1 or parts[1].casefold() not in _MANAGED_ROOTS:
                    continue
                relative = "/".join(parts[1:])
                if directory:
                    directories.append(relative)
                else:
                    members.append((info, relative))
            tree.require_managed_roots()

            files: list[_File] = []
            for info, relative in members:
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise UpdateError(f"Unsupported ZIP compression for {relative}")
                offset = _data_offset(source, info)
                with archive.open(info) as member:
                    digest = hashlib.file_digest(member, "sha256").hexdigest()
                files.append(_File(
                    path=relative,
                    sha256=digest,
                    size=info.file_size,
                    header_offset=info.header_offset,
                    offset=offset,
                    compressed_size=info.compress_size,
                    method=info.compress_type,
                ))
    _check_file_bounds(files, archive_size)
    data = json.dumps({
        "schema_version": _SCHEMA_VERSION,
        "tag": tag,
        "profile": _PROFILE,
        "archive": {"sha256": archive_digest, "size": archive_size},
        "directories": sorted(directories),
        "files": [asdict(entry) for entry in sorted(files, key=lambda entry: entry.header_offset)],
    }, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(data) > _MAX_JSON_BYTES:
        raise UpdateError("CPU file index expands beyond the supported size")
    compressed = gzip.compress(data, mtime=0)
    if len(compressed) > _MAX_INDEX_BYTES:
        raise UpdateError("CPU file index exceeds the supported size")

    temporary = None
    try:
        with NamedTemporaryFile(dir=output.parent, prefix=".cpu-index-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(compressed)
        os.replace(temporary, output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _http_address(url: str) -> SplitResult:
    try:
        address = urlsplit(url)
        port = address.port
    except ValueError as exc:
        raise UpdateError("Invalid CPU release asset URL") from exc
    if (
        address.scheme not in {"https", "http"}
        or not address.hostname
        or port == 0
        or address.username is not None
        or address.password is not None
        or address.fragment
        or re.search(r"[\\\x00-\x20\x7f]", url)
    ):
        raise UpdateError("Invalid CPU release asset URL")
    return address


def _index_asset(asset: ReleaseAsset, tag: str, index_name: str) -> ReleaseAsset:
    address = _http_address(asset.url)
    if address.query or address.path.rsplit("/", 2)[-2:] != [tag, asset.name]:
        raise UpdateError("CPU release URL must identify the selected version")
    parent = address.path.rsplit("/", 1)[0]
    return ReleaseAsset(index_name, address._replace(path=f"{parent}/{index_name}").geturl())


class _ReturnRedirectResponse(HTTPErrorProcessor):
    def http_response(self, request, response):
        # urllib's default redirect handler drains the body before following Location.
        if response.status in _REDIRECT_CODES:
            return response
        return super().http_response(request, response)

    https_response = http_response


class _SourceFailure(AssetVerificationError):
    """Failure of remote data or its transport."""


class _AssetClient:
    def __init__(self) -> None:
        self._open = build_opener(_ReturnRedirectResponse()).open

    def _open_with_retry(self, request):
        for attempt in range(3):
            try:
                return self._open(request, timeout=_REQUEST_TIMEOUT)
            except (URLError, TimeoutError, ConnectionError) as exc:
                if isinstance(exc, HTTPError):
                    exc.close()
                    if exc.code < 500:
                        raise
                if attempt == 2:
                    raise
                time.sleep(0.5 * (attempt + 1))

    def get(self, url: str, *, byte_range: str | None = None):
        for _ in range(_MAX_REDIRECTS + 1):
            request = _request(url, accept="application/octet-stream")
            request.add_header("Accept-Encoding", "identity")
            if byte_range is not None:
                request.add_header("Range", byte_range)
            response = self._open_with_retry(request)
            if response.status not in _REDIRECT_CODES:
                return response
            with response:
                location = response.headers.get("Location")
            if not location:
                raise _SourceFailure("CPU release redirect is missing its destination")
            target = urljoin(url, location)
            try:
                target_is_https = _http_address(target).scheme == "https"
            except UpdateError:
                raise _SourceFailure("CPU release redirect destination is invalid") from None
            if not target_is_https and urlsplit(url).scheme == "https":
                raise _SourceFailure("CPU release redirect attempted to leave HTTPS")
            url = target
        raise _SourceFailure("returned too many CPU release redirects")


_RESPONSE_ERRORS = (MirrorError, OSError, HTTPException, ValueError)


def _remote_failure(action: str, error: Exception) -> _SourceFailure:
    status = error.code if isinstance(error, HTTPError) else None
    if isinstance(error, MirrorError):
        status = error.status
    detail = f"HTTP {status:d}" if isinstance(status, int) else type(error).__name__
    return _SourceFailure(f"{action} ({detail})")


@contextmanager
def _remote_response(open_response, action: str):
    stack = ExitStack()
    try:
        response = stack.enter_context(open_response())
    except _RESPONSE_ERRORS as exc:
        raise _remote_failure(action, exc) from None
    try:
        yield response
    except BaseException:
        # Preserve a body failure if the response also fails to close.
        try:
            stack.close()
        except _RESPONSE_ERRORS:
            pass
        raise
    else:
        try:
            stack.close()
        except _RESPONSE_ERRORS as exc:
            raise _remote_failure(action, exc) from None


def _read_response(response, size: int, action: str) -> bytes:
    try:
        return response.read(size)
    except _RESPONSE_ERRORS as exc:
        raise _remote_failure(action, exc) from None


def _valid_digest(digest: str | None) -> bool:
    return isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) is not None


class _DeltaSources:
    def __init__(
        self, release: LatestRelease, archive_name: str, index_name: str,
        mirror_provider: Callable[[], tuple[MirrorClient, MirrorRelease]] | None,
        prefer_mirror: bool,
    ) -> None:
        self.tag = release.tag
        self.archive_checksum = release.checksums.get(archive_name.casefold())
        self.index_checksum = release.checksums.get(index_name.casefold())
        self.provider = mirror_provider
        self._lock = Lock()
        self._github_failure = "release metadata was unavailable" if prefer_mirror else None
        self._mirror: tuple[MirrorClient, MirrorRelease] | None = None
        self._mirror_failure: str | None = None

    def github_active(self) -> bool:
        with self._lock:
            return self._github_failure is None

    def mirror_error(self, reason: str) -> AssetVerificationError:
        return AssetVerificationError(f"GitHub {self._github_failure}. VPS {reason}.")

    def mirror(
        self, github_failure: _SourceFailure | None, check_cancelled: Callable[[], None] | None,
    ) -> tuple[MirrorClient, MirrorRelease]:
        with self._lock:
            if check_cancelled is not None:
                check_cancelled()
            if self._github_failure is None:
                assert github_failure is not None
                self._github_failure = str(github_failure)
            if self._mirror is not None:
                return self._mirror
            if self.provider is None:
                if github_failure is not None:
                    raise AssetVerificationError(f"GitHub {self._github_failure}.") from None
                raise self.mirror_error("incremental update source is unavailable")
            if self._mirror_failure is not None:
                raise self.mirror_error(self._mirror_failure) from None
            try:
                client, release = self.provider()
                if (
                    release.tag != self.tag or type(release.size) is not int
                    or not 0 < release.size <= MAX_DOWNLOAD_BYTES
                    or not _valid_digest(release.sha256)
                    or (_valid_digest(self.archive_checksum) and release.sha256 != self.archive_checksum)
                ):
                    raise _SourceFailure("release identity does not match the selected CPU ZIP")
                if not _valid_digest(release.index_sha256) or (
                    _valid_digest(self.index_checksum) and release.index_sha256 != self.index_checksum
                ):
                    raise _SourceFailure("CPU file index checksum does not match the selected release")
            except _SourceFailure as exc:
                self._mirror_failure = str(exc)
                raise self.mirror_error(self._mirror_failure) from None
            except (MirrorError, UpdateError, URLError, TimeoutError, ConnectionError, HTTPException) as exc:
                self._mirror_failure = str(_remote_failure("release metadata failed", exc))
                raise self.mirror_error(self._mirror_failure) from None
            self._mirror = client, release
            return self._mirror


def _identity_encoding(response) -> bool:
    encoding = response.headers.get("Content-Encoding")
    return encoding is None or encoding.strip().lower() == "identity"


def _read_index(open_response, checksum: str, expected_size: int | None) -> bytes:
    with _remote_response(open_response, "CPU file index request failed") as response:
        if response.status != 200 or not _identity_encoding(response):
            raise _SourceFailure("returned an invalid HTTP response for the CPU file index")
        compressed = _read_response(response, _MAX_INDEX_BYTES + 1, "CPU file index read failed")
    if (
        len(compressed) > _MAX_INDEX_BYTES
        or (expected_size is not None and len(compressed) != expected_size)
        or hashlib.sha256(compressed).hexdigest() != checksum
    ):
        raise _SourceFailure("CPU file index SHA-256 or size verification failed")
    # The checksum pins the compressed bytes to the selected release.
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
            data = stream.read(_MAX_JSON_BYTES + 1)
    except (gzip.BadGzipFile, EOFError, zlib.error):
        raise AssetVerificationError("Invalid gzip compression in the CPU file index") from None
    if len(data) > _MAX_JSON_BYTES:
        raise AssetVerificationError("CPU file index expands beyond the supported size")
    return data


def _json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate CPU file index field")
    return result


def _decode_index(data: bytes, tag: str, archive_checksum: str) -> tuple[int, _Tree, list[_File]]:
    try:
        index = json.loads(data.decode("utf-8"), object_pairs_hook=_json_object)
    except (ValueError, RecursionError):
        raise AssetVerificationError("Invalid CPU file index JSON") from None
    if (
        not isinstance(index, dict)
        or type(index.get("schema_version")) is not int
        or index["schema_version"] != _SCHEMA_VERSION
        or index.get("tag") != tag
        or index.get("profile") != _PROFILE
    ):
        raise AssetVerificationError("CPU file index does not match the selected release")
    archive = index.get("archive")
    if (
        not isinstance(archive, dict)
        or archive.get("sha256") != archive_checksum
        or type(archive.get("size")) is not int
    ):
        raise AssetVerificationError("CPU file index does not match the release ZIP")
    directories, entries = index.get("directories"), index.get("files")
    if (
        not isinstance(directories, list)
        or not isinstance(entries, list)
        or len(directories) + len(entries) > MAX_ARCHIVE_ENTRIES
    ):
        raise AssetVerificationError("Invalid paths in the CPU file index")

    tree = _Tree()
    for directory in directories:
        if not isinstance(directory, str):
            raise AssetVerificationError("Invalid directory in the CPU file index")
        tree.add(_parts(directory), directory=True)
    files: list[_File] = []
    for fields in entries:
        if not isinstance(fields, dict):
            raise AssetVerificationError("Invalid file in the CPU file index")
        try:
            entry = _File(**fields)
        except TypeError:
            raise AssetVerificationError("Invalid fields in the CPU file index") from None
        if (
            not isinstance(entry.path, str)
            or not isinstance(entry.sha256, str)
            or not re.fullmatch(r"[a-f0-9]{64}", entry.sha256)
            or any(type(value) is not int for value in (
                entry.size, entry.header_offset, entry.offset, entry.compressed_size, entry.method,
            ))
        ):
            raise AssetVerificationError("Invalid file metadata in the CPU file index")
        tree.add(_parts(entry.path), directory=False)
        files.append(entry)

    tree.require_managed_roots()
    if any(node.parts[0] not in MANAGED_PATHS for node in tree.nodes.values()):
        raise AssetVerificationError("CPU file index contains an unmanaged path")
    _check_file_bounds(files, archive["size"])
    return archive["size"], tree, sorted(files, key=lambda entry: entry.header_offset)


def _verified_index(
    open_response, tag: str, index_checksum: str, archive_checksum: str,
    *, expected_size: int | None = None,
) -> tuple[int, _Tree, list[_File]]:
    data = _read_index(open_response, index_checksum, expected_size)
    try:
        return _decode_index(data, tag, archive_checksum)
    except AssetVerificationError:
        raise
    except UpdateError:
        # Path and ZIP validation helpers can include untrusted paths in their errors.
        raise AssetVerificationError("Invalid paths or ZIP metadata in the CPU file index") from None


def _load_index(
    sources: _DeltaSources, release: LatestRelease, archive_name: str, index_name: str,
    github: _AssetClient | None, check_cancelled: Callable[[], None] | None,
) -> tuple[ReleaseAsset | None, int, _Tree, list[_File]]:
    if check_cancelled is not None:
        check_cancelled()
    github_failure = None
    if github is not None:
        try:
            try:
                asset = select_asset(release, archive_name, exact=True)
                index_asset = _index_asset(asset, release.tag, index_name)
            except UpdateError:
                raise _SourceFailure("CPU release asset metadata is invalid") from None
            archive_checksum, index_checksum = sources.archive_checksum, sources.index_checksum
            if not _valid_digest(archive_checksum) or not _valid_digest(index_checksum):
                raise _SourceFailure("CPU release checksums are missing or invalid")
            archive_size, tree, files = _verified_index(
                lambda: github.get(index_asset.url), release.tag, index_checksum, archive_checksum,
            )
            return asset, archive_size, tree, files
        except _SourceFailure as exc:
            github_failure = exc

    mirror, mirror_release = sources.mirror(github_failure, check_cancelled)
    try:
        archive_size, tree, files = _verified_index(
            lambda: mirror.file_index(mirror_release, timeout=_REQUEST_TIMEOUT),
            release.tag, mirror_release.index_sha256, mirror_release.sha256,
            expected_size=mirror_release.index_size,
        )
        if archive_size != mirror_release.size:
            raise _SourceFailure("CPU file index ZIP size does not match the selected release")
    except _SourceFailure as exc:
        raise sources.mirror_error(str(exc)) from None
    return None, archive_size, tree, files


def _is_link(metadata: os.stat_result) -> bool:
    return stat.S_ISLNK(metadata.st_mode) or bool(
        getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _check_directory(path: Path, *, allow_missing: bool) -> None:
    for item in reversed((path, *path.parents)):
        try:
            metadata = item.lstat()
        except FileNotFoundError:
            if allow_missing:
                return
            raise
        if _is_link(metadata) or not stat.S_ISDIR(metadata.st_mode):
            raise UpdateError(f"Unsafe incremental update directory: {item}")


def _staging_paths(root: Path, stage: Path) -> tuple[Path, Path]:
    root, stage = (Path(os.path.abspath(_plain_path(path))) for path in (root, stage))
    _check_directory(_filesystem_path(root, recursive=True), allow_missing=False)
    _check_directory(_filesystem_path(stage, recursive=True), allow_missing=True)
    root, stage = _resolve_path(root), _resolve_path(stage)
    if root.is_relative_to(stage) or (
        stage.is_relative_to(root)
        and (stage == root / ".update-work" or not stage.is_relative_to(root / ".update-work"))
    ):
        raise UpdateError("Incremental update staging overlaps the live installation")
    root = _filesystem_path(root, recursive=True)
    stage = _filesystem_path(stage, recursive=True)
    stage.mkdir(parents=True, exist_ok=True)
    if any(stage.iterdir()):
        raise UpdateError("Incremental update staging must be empty")
    return root, stage


def _reuse_file(
    root: Path, stage: Path, entry: _File, *, check_cancelled: Callable[[], None] | None = None,
) -> bool:
    if check_cancelled is not None:
        check_cancelled()
    parts = entry.path.split("/")
    source = root
    try:
        for part in parts[:-1]:
            source /= part
            metadata = source.lstat()
            if _is_link(metadata) or not stat.S_ISDIR(metadata.st_mode):
                return False
        source /= parts[-1]
        metadata = source.lstat()
        if _is_link(metadata) or not stat.S_ISREG(metadata.st_mode) or metadata.st_size != entry.size:
            return False
        stream = source.open("rb")
    except (FileNotFoundError, PermissionError):
        return False

    target = stage.joinpath(*parts)
    digest = hashlib.sha256()
    size = 0
    next_cancel_check = _LOCAL_CANCEL_BYTES
    with stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(opened, metadata) or not stat.S_ISREG(opened.st_mode) or _is_link(opened):
            return False
        with target.open("xb") as output:
            # Copy and hash the same read so a concurrent edit cannot replace verified bytes.
            while chunk := stream.read(min(_CHUNK_BYTES, entry.size - size + 1)):
                size += len(chunk)
                if size > entry.size:
                    break
                digest.update(chunk)
                output.write(chunk)
                if check_cancelled is not None and size >= next_cancel_check:
                    check_cancelled()
                    next_cancel_check = size + _LOCAL_CANCEL_BYTES
    if size == entry.size and digest.hexdigest() == entry.sha256:
        return True
    target.unlink()
    return False


def _batches(files: Iterable[_File]) -> Iterable[list[_File]]:
    batch: list[_File] = []
    for entry in files:
        if batch and (
            entry.header_offset != batch[-1].end
            or entry.offset - entry.header_offset > _MAX_HEADER_GAP
            or entry.end - batch[0].offset > _MAX_BATCH_BYTES
        ):
            yield batch
            batch = []
        batch.append(entry)
    if batch:
        yield batch


def _range_chunks(response, size: int, check_stopped: Callable[[], None]) -> Iterable[bytes]:
    while size:
        check_stopped()
        chunk = _read_response(response, min(size, _CHUNK_BYTES), "CPU ZIP range read failed")
        if not 0 < len(chunk) <= size:
            raise _SourceFailure("CPU ZIP range size does not match the request")
        size -= len(chunk)
        yield chunk


def _inflate(decoder, chunk: bytes) -> Iterable[bytes]:
    while True:
        output = decoder.decompress(chunk, _CHUNK_BYTES)
        if decoder.unused_data:
            raise _SourceFailure("returned unexpected data after the end of a ZIP member")
        yield output
        chunk = decoder.unconsumed_tail
        if decoder.eof or (not chunk and len(output) < _CHUNK_BYTES):
            return


def _write_member(
    output: BinaryIO, entry: _File, chunks: Iterable[bytes], advance: Callable[[int], None],
) -> None:
    decoder = zlib.decompressobj(-zlib.MAX_WBITS) if entry.method == zipfile.ZIP_DEFLATED else None
    digest = hashlib.sha256()
    size = 0
    for chunk in chunks:
        try:
            for decoded in _inflate(decoder, chunk) if decoder is not None else (chunk,):
                size += len(decoded)
                if size > entry.size:
                    raise _SourceFailure("ZIP member expands beyond its indexed size")
                digest.update(decoded)
                output.write(decoded)
        except zlib.error:
            raise _SourceFailure("returned invalid ZIP deflate data") from None
        advance(len(chunk))
    if (decoder is not None and not decoder.eof) or size != entry.size or digest.hexdigest() != entry.sha256:
        raise _SourceFailure("ZIP member SHA-256 or size verification failed")


def _fetch_batch(
    sources: _DeltaSources, github: _AssetClient | None, asset: ReleaseAsset | None,
    stage: Path, archive_size: int, batch: list[_File], stop: Event, advance: Callable[[int], None],
) -> None:
    start, end = batch[0].offset, batch[-1].end
    total = sum(entry.compressed_size for entry in batch)
    credited = 0

    def check_stopped() -> None:
        if stop.is_set():
            raise UpdateError("Incremental update interrupted")

    def fetch(open_response) -> None:
        nonlocal credited
        transferred = 0
        created: list[Path] = []

        def count(size: int) -> None:
            nonlocal credited, transferred
            transferred += size
            # Keep progress monotonic across retries and reserve the final byte for verification.
            reportable = min(transferred, total - 1)
            if reportable > credited:
                advance(reportable - credited)
                credited = reportable

        try:
            with _remote_response(open_response, "CPU ZIP range request failed") as response:
                if response.status != 206:
                    raise _SourceFailure("did not honor the CPU ZIP range request")
                length = response.headers.get("Content-Length")
                if (
                    response.headers.get("Content-Range") != f"bytes {start}-{end - 1}/{archive_size}"
                    or (length is not None and length != str(end - start))
                    or not _identity_encoding(response)
                ):
                    raise _SourceFailure("returned an unexpected CPU ZIP range")
                position = start
                for entry in batch:
                    for _ in _range_chunks(response, entry.offset - position, check_stopped):
                        pass
                    path = stage.joinpath(*entry.path.split("/"))
                    with path.open("xb") as output:
                        created.append(path)
                        chunks = _range_chunks(response, entry.compressed_size, check_stopped)
                        _write_member(output, entry, chunks, count)
                    position = entry.end
                check_stopped()
                if _read_response(response, 1, "CPU ZIP range read failed"):
                    raise _SourceFailure("CPU ZIP range exceeds the requested size")
        except _SourceFailure:
            for path in created:
                path.unlink()
            raise
        advance(total - credited)

    check_stopped()
    github_failure = None
    if github is not None and asset is not None and sources.github_active():
        try:
            fetch(lambda: github.get(asset.url, byte_range=f"bytes={start}-{end - 1}"))
            return
        except _SourceFailure as exc:
            github_failure = exc
    mirror, release = sources.mirror(github_failure, check_stopped)
    try:
        if archive_size != release.size:
            raise _SourceFailure("CPU ZIP size does not match the verified file index")
        fetch(lambda: mirror.byte_range(
            release, start=start, end=end - 1, on_wait=lambda _ahead: check_stopped(),
            timeout=_REQUEST_TIMEOUT, check_cancelled=check_stopped,
        ))
    except _SourceFailure as exc:
        raise sources.mirror_error(str(exc)) from None


def _fetch_changed(
    sources: _DeltaSources, github: _AssetClient | None, asset: ReleaseAsset | None,
    stage: Path, archive_size: int, files: list[_File],
    progress: Callable[[int, int], None], check_cancelled: Callable[[], None] | None,
) -> None:
    total = sum(entry.compressed_size for entry in files)
    progress(0, total)
    if not total:
        return
    stop = Event()
    lock = Lock()
    done = 0

    def advance(size: int) -> None:
        nonlocal done
        with lock:
            done += size

    batches = iter(_batches(files))
    with ThreadPoolExecutor(max_workers=_RANGE_WORKERS) as executor:
        def submit(count: int):
            return {
                executor.submit(_fetch_batch, sources, github, asset, stage, archive_size, batch, stop, advance)
                for batch in islice(batches, count)
            }

        pending = submit(_RANGE_WORKERS)
        next_progress = time.monotonic() + 0.25
        try:
            while pending:
                complete, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                if check_cancelled is not None:
                    check_cancelled()
                for job in complete:
                    job.result()
                pending.update(submit(len(complete)))
                now = time.monotonic()
                if not pending or now >= next_progress:
                    with lock:
                        reported = done
                    progress(reported, total)
                    next_progress = now + 0.25
        finally:
            stop.set()
            for job in pending:
                job.cancel()


def stage_delta(
    root: Path, stage: Path, release: LatestRelease, progress: Callable[[int, int], None],
    *, check_cancelled: Callable[[], None] | None = None,
    mirror_provider: Callable[[], tuple[MirrorClient, MirrorRelease]] | None = None,
    prefer_mirror: bool = False,
) -> Mapping[str, Mapping[str, str]]:
    """Populate private staging and return immutable hashes from the verified file index.

    The caller owns cleanup and installation. The mirror provider pins the selected
    release and is called only after GitHub fails or when GitHub metadata already failed.
    """
    archive_name, index_name = _names(release.tag)
    if release_version_key(release.tag) is None:
        raise UpdateError("Invalid release version for incremental update")
    sources = _DeltaSources(release, archive_name, index_name, mirror_provider, prefer_mirror)
    github = None if prefer_mirror else _AssetClient()
    asset, archive_size, tree, files = _load_index(
        sources, release, archive_name, index_name, github, check_cancelled,
    )

    root, stage = _staging_paths(root, stage)
    for node in tree.nodes.values():
        if node.directory:
            if check_cancelled is not None:
                check_cancelled()
            stage.joinpath(*node.parts).mkdir()

    changed = []
    expected_hashes: dict[str, dict[str, str]] = {name: {} for name in MANAGED_PATHS}
    for entry in files:
        name, _, relative = entry.path.partition("/")
        expected_hashes[name][relative or "."] = entry.sha256
        if _reuse_file(root, stage, entry, check_cancelled=check_cancelled):
            continue
        if entry.compressed_size:
            changed.append(entry)
        else:
            stage.joinpath(*entry.path.split("/")).touch(exist_ok=False)
    _fetch_changed(sources, github, asset, stage, archive_size, changed, progress, check_cancelled)
    if check_cancelled is not None:
        check_cancelled()
    validate_staged_release(stage, tag=release.tag, profile=_PROFILE)
    return MappingProxyType({name: MappingProxyType(hashes) for name, hashes in expected_hashes.items()})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    generate_file_index(args.archive, args.tag, args.output)


if __name__ == "__main__":
    main()
