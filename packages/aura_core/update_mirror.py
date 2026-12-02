from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import http.client
from http import HTTPStatus
import json
import re
import ssl
import time
from urllib import error, parse, request
import uuid

from packages.aura_core.release_manifest import release_version_key


MIRROR_URL_ENV = "AURA_UPDATE_VPS_URL"
MIRROR_CA_FILE_ENV = "AURA_UPDATE_VPS_CA_FILE"
MAX_MIRROR_ASSET_BYTES = 2 * 1024 * 1024 * 1024
MAX_MIRROR_INDEX_BYTES = 16 * 1024 * 1024
MAX_REPLY_BYTES = 4096
NETWORK_ERRORS = (error.URLError, ConnectionError, TimeoutError, http.client.HTTPException, ssl.SSLError)
_QUEUE_JOIN_ATTEMPTS = 10
_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")


LAYOUT_HEADER = "X-Aura-Desktop-Layout"


class MirrorError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class MirrorRelease:
    tag: str
    size: int
    sha256: str
    index_sha256: str | None = None
    index_size: int | None = None

    @property
    def filename(self) -> str:
        return f"AuraResonance-{self.tag}-win-x64-cpu.zip"

    @property
    def etag(self) -> str:
        return f'"{self.sha256}"'


def _parse_index_metadata(digest: object, size: object) -> tuple[str, int]:
    if not isinstance(digest, str) or _SHA256_RE.fullmatch(digest) is None:
        raise MirrorError("VPS 文件索引的 SHA-256 无效")
    if type(size) is not int or not 0 < size <= MAX_MIRROR_INDEX_BYTES:
        raise MirrorError("VPS 文件索引的大小无效")
    return digest.lower(), size


def parse_mirror_release(payload: object, channel: str, *, include_index: bool = True) -> MirrorRelease:
    if not isinstance(payload, dict):
        raise MirrorError("VPS 版本索引格式无效")
    tag, size, digest = payload.get("tag"), payload.get("size"), payload.get("sha256")
    if not isinstance(tag, str) or len(tag) > 48 or tag != tag.strip():
        raise MirrorError("VPS 版本索引的标签无效")
    version = release_version_key(tag)
    if version is None or version.stable != (channel == "stable"):
        raise MirrorError("VPS 版本与所选通道不符")
    if type(size) is not int or not 0 < size <= MAX_MIRROR_ASSET_BYTES:
        raise MirrorError("VPS 版本索引的文件大小无效")
    if not isinstance(digest, str) or _SHA256_RE.fullmatch(digest) is None:
        raise MirrorError("VPS 版本索引的 SHA-256 无效")
    if not include_index or ("index_sha256" not in payload and "index_size" not in payload):
        return MirrorRelease(tag, size, digest.lower())
    index_digest, index_size = _parse_index_metadata(payload.get("index_sha256"), payload.get("index_size"))
    return MirrorRelease(tag, size, digest.lower(), index_digest, index_size)


def _matches_header(headers, name: str, expected: str) -> bool:
    get_all = getattr(headers, "get_all", None)
    if get_all is not None:
        return get_all(name) == [expected]
    return headers.get(name) == expected


def _check_asset_headers(headers, size: int, etag: str) -> None:
    if not _matches_header(headers, "ETag", etag):
        raise MirrorError("VPS 返回的文件标识与索引不符")
    if (not _matches_header(headers, "Content-Length", str(size))
            or headers.get("Transfer-Encoding") is not None):
        raise MirrorError("VPS 返回的文件长度无效")
    encoding = headers.get("Content-Encoding")
    if encoding is not None and (
        encoding.strip().lower() != "identity" or not _matches_header(headers, "Content-Encoding", encoding)
    ):
        raise MirrorError("VPS 返回了意外的内容编码")


def _wait(seconds: float, check_cancelled) -> None:
    if check_cancelled is None:
        time.sleep(seconds)
        return
    while seconds > 0:
        check_cancelled()
        interval = min(seconds, 0.25)
        time.sleep(interval)
        seconds -= interval


class _RejectRedirects(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class MirrorClient:
    def __init__(self, base_url: str, *, opener=None, ca_file=None, poll_interval: float = 3.0):
        try:
            address = parse.urlsplit(base_url)
            port = address.port
        except ValueError:
            raise MirrorError("VPS 更新地址无效") from None
        if (address.scheme != "https" or not address.hostname or port == 0
                or address.username is not None or address.password is not None
                or address.path not in {"", "/"} or address.query or address.fragment):
            raise MirrorError("VPS 更新地址必须是 HTTPS 站点地址")
        self.base_url = base_url.rstrip("/")
        if opener is None:
            # The VPS fallback connects directly. GitHub uses the normal system proxy.
            handlers = [request.ProxyHandler({}), _RejectRedirects()]
            if ca_file is not None:
                try:
                    context = ssl.create_default_context(cafile=str(ca_file))
                except (OSError, ValueError):
                    raise MirrorError("VPS 专用证书无法读取") from None
                handlers.append(request.HTTPSHandler(context=context))
            opener = request.build_opener(*handlers).open
        self.open = opener
        self.poll_interval = poll_interval

    def _request(
        self, path, *, method="GET", payload=None, headers=None, timeout=8.0, attempts=3,
        check_cancelled=None,
    ):
        headers = {"User-Agent": "AuraResonanceUpdater/1", LAYOUT_HEADER: "wpf", **(headers or {})}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode("utf-8")
        req = request.Request(self.base_url + path, data=body, headers=headers, method=method)
        for attempt in range(attempts):
            if check_cancelled is not None:
                check_cancelled()
            try:
                return self.open(req, timeout=timeout)
            except error.HTTPError as exc:
                status = exc.code
                exc.close()
                if status < 500 or attempt == attempts - 1:
                    raise MirrorError(f"VPS 返回 HTTP {status}", status=status) from None
            except NETWORK_ERRORS as exc:
                if attempt == attempts - 1:
                    raise MirrorError(f"VPS 网络请求失败（{type(exc).__name__}）") from None
            _wait(0.5 * (attempt + 1), check_cancelled)

    def _json(self, path, *, method="GET", payload=None, check_cancelled=None):
        response = self._request(path, method=method, payload=payload, check_cancelled=check_cancelled)
        try:
            with response:
                contents = response.read(MAX_REPLY_BYTES + 1)
        except NETWORK_ERRORS as exc:
            raise MirrorError(f"VPS 响应读取失败（{type(exc).__name__}）") from None
        if len(contents) > MAX_REPLY_BYTES:
            raise MirrorError("VPS 响应过大")
        try:
            return json.loads(contents)
        except (ValueError, UnicodeError):
            raise MirrorError("VPS 响应格式无效") from None

    def latest(self, channel: str, *, include_index: bool = True) -> MirrorRelease:
        return parse_mirror_release(self._json(f"/channels/{channel}"), channel, include_index=include_index)

    @contextmanager
    def file_index(self, release: MirrorRelease, *, timeout=20):
        """Open the compressed index for the caller to verify and consume."""
        if release.index_sha256 is None and release.index_size is None:
            raise MirrorError("VPS 版本未发布文件索引")
        digest, size = _parse_index_metadata(release.index_sha256, release.index_size)
        path = f"/indexes/{parse.quote(release.tag, safe='')}"
        with self._request(path, headers={"Accept-Encoding": "identity"}, timeout=timeout) as response:
            if getattr(response, "status", None) != HTTPStatus.OK:
                raise MirrorError("VPS 返回了意外的文件索引状态")
            _check_asset_headers(response.headers, size, f'"{digest}"')
            yield response

    def _join_and_wait(self, tag, queue_path, on_wait, check_cancelled):
        previous = None
        for attempt in range(_QUEUE_JOIN_ATTEMPTS):
            try:
                self._json(queue_path, method="PUT", payload={"tag": tag}, check_cancelled=check_cancelled)
                break
            except MirrorError as exc:
                if exc.status != HTTPStatus.TOO_MANY_REQUESTS or attempt == _QUEUE_JOIN_ATTEMPTS - 1:
                    raise
                if previous is None:
                    on_wait(None)
                    previous = "full"
                _wait(self.poll_interval, check_cancelled)
        while True:
            reply = self._json(queue_path, check_cancelled=check_cancelled)
            if not isinstance(reply, dict):
                raise MirrorError("VPS 排队状态格式无效")
            state, ahead = reply.get("state"), reply.get("ahead")
            if state == "ready" and type(ahead) is int and ahead == 0:
                return
            if state != "waiting" or type(ahead) is not int or ahead < 1:
                raise MirrorError("VPS 排队位置无效")
            if ahead != previous:
                on_wait(ahead)
                previous = ahead
            _wait(self.poll_interval, check_cancelled)

    @contextmanager
    def _queued_download(self, release: MirrorRelease, *, headers, on_wait, timeout, check_cancelled=None):
        for attempt in range(2):
            if check_cancelled is not None:
                check_cancelled()
            token = uuid.uuid4().hex
            queue_path = f"/queue/{token}"
            try:
                try:
                    self._join_and_wait(release.tag, queue_path, on_wait, check_cancelled)
                    response = self._request(
                        f"/download/{token}", headers=headers, timeout=timeout, check_cancelled=check_cancelled,
                    )
                except MirrorError as exc:
                    if attempt == 0 and exc.status in (HTTPStatus.NOT_FOUND, HTTPStatus.CONFLICT):
                        continue
                    raise
                with response:
                    if check_cancelled is not None:
                        check_cancelled()
                    yield response
                return
            finally:
                try:
                    with self._request(queue_path, method="DELETE", timeout=2, attempts=1):
                        pass
                except MirrorError:
                    # The server expires tickets when a client cannot cancel explicitly.
                    pass

    @contextmanager
    def byte_range(
        self, release: MirrorRelease, *, start: int, end: int, on_wait, timeout=30, check_cancelled=None,
    ):
        """Open a queued ZIP response for the given inclusive byte range."""
        if (type(start) is not int or type(end) is not int or type(release.size) is not int
                or not 0 <= start <= end < release.size <= MAX_MIRROR_ASSET_BYTES):
            raise MirrorError("VPS 请求的字节范围无效")
        headers = {
            "Accept-Encoding": "identity",
            "Range": f"bytes={start}-{end}",
            "If-Range": release.etag,
        }
        with self._queued_download(
            release, headers=headers, on_wait=on_wait, timeout=timeout, check_cancelled=check_cancelled,
        ) as response:
            if getattr(response, "status", None) != HTTPStatus.PARTIAL_CONTENT:
                raise MirrorError("VPS 未返回所请求的字节范围")
            expected = f"bytes {start}-{end}/{release.size}"
            if not _matches_header(response.headers, "Content-Range", expected):
                raise MirrorError("VPS 返回的字节范围与请求不符")
            _check_asset_headers(response.headers, end - start + 1, release.etag)
            yield response

    @contextmanager
    def stream(self, release: MirrorRelease, *, offset: int, on_wait, timeout, check_cancelled=None):
        headers = {"Range": f"bytes={offset}-", "If-Range": release.etag} if offset else None
        with self._queued_download(
            release, headers=headers, on_wait=on_wait, timeout=timeout, check_cancelled=check_cancelled,
        ) as response:
            start = 0
            status = getattr(response, "status", HTTPStatus.OK)
            etag = response.headers.get("ETag")
            if status == HTTPStatus.PARTIAL_CONTENT and offset:
                expected = f"bytes {offset}-{release.size - 1}/{release.size}"
                if response.headers.get("Content-Range") != expected or etag != release.etag:
                    raise MirrorError("VPS 返回的续传范围或文件标识不符")
                start = offset
            elif status != HTTPStatus.OK:
                raise MirrorError(f"VPS 返回了意外的下载状态 HTTP {status}")
            elif etag is not None and etag != release.etag:
                raise MirrorError("VPS 返回的文件标识与索引不符")
            if response.headers.get("Content-Length") != str(release.size - start):
                raise MirrorError("VPS 安装包大小与索引不符")
            yield response, start
