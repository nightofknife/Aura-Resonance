"""Release discovery and per-operation routing shared by all updater frontends."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import sys
import time
from typing import Any, Callable, Literal
from urllib import error, parse, request

from .release_manifest import (
    EXPERIMENTAL_INDEX_URL,
    LATEST_CHECKSUMS_URL,
    MAX_CHECKSUM_BYTES,
    RELEASES_URL,
    experimental_channel_tags,
    parse_cpu_manifest,
    release_version_key,
)
from .update_mirror import MIRROR_CA_FILE_ENV, MIRROR_URL_ENV, NETWORK_ERRORS, MirrorClient, MirrorError, MirrorRelease


UpdateChannel = Literal["stable", "experimental"]
UpdatePurpose = Literal["full", "incremental"]
MIRROR_ENDPOINT_RESOURCE = "aura-update-endpoint.dat"
MIRROR_CA_RESOURCE = "aura-update-ca.pem"
MAX_INDEX_BYTES = 4096
_LOG = logging.getLogger("AuraUpdater")


class UpdateError(RuntimeError):
    pass


class AssetVerificationError(UpdateError):
    pass


class GitHubUnavailable(UpdateError):
    def __init__(self, message: str, *, expected_tag: str | None = None):
        super().__init__(message)
        self.expected_tag = expected_tag


class NoChannelRelease(UpdateError):
    pass


class BothSourcesUnavailable(UpdateError):
    def __init__(self, operation: str):
        super().__init__(f"GitHub 无法{operation}，VPS 备用源也未能提供可校验的版本")


@dataclass(frozen=True)
class ReleaseAsset:
    name: str
    url: str
    size: int | None = None


@dataclass(frozen=True)
class LatestRelease:
    tag: str
    assets: tuple[ReleaseAsset, ...]
    checksums: dict[str, str]

    @property
    def cpu_sha256(self) -> str:
        return self.checksums[_cpu_filename(self.tag).casefold()]

    @property
    def cpu_size(self) -> int | None:
        """Return the CPU ZIP size from release metadata, when present."""
        name = _cpu_filename(self.tag).casefold()
        return next((asset.size for asset in self.assets if asset.name.casefold() == name), None)

    @property
    def sidecar_sha256(self) -> str | None:
        return self.checksums.get(_sidecar_filename(self.tag).casefold())


def _cpu_filename(tag: str) -> str:
    return f"AuraResonance-{tag}-win-x64-cpu.zip"


def _sidecar_filename(tag: str) -> str:
    return f"AuraResonance-{tag}-win-x64-cpu.files.json.gz"


def _github_asset(tag: str, name: str, size: int | None = None) -> ReleaseAsset:
    return ReleaseAsset(name, f"{RELEASES_URL}/download/{parse.quote(tag, safe='')}/{parse.quote(name, safe='')}", size)


def _matches_channel(tag: object, channel: UpdateChannel) -> bool:
    if not isinstance(tag, str) or len(tag) > 48 or tag != tag.strip():
        return False
    key = release_version_key(tag)
    return key is not None and (
        (channel == "stable" and key.stable)
        or (channel == "experimental" and not key.stable and key.serial > 0)
    )


def require_channel_tag(tag: str, channel: UpdateChannel) -> None:
    if not _matches_channel(tag, channel):
        raise UpdateError("目标版本不属于所选更新通道")


def is_newer_release(current_tag: str, target_tag: str, channel: UpdateChannel) -> bool:
    current = release_version_key(current_tag)
    target = release_version_key(target_tag)
    if current is None or target is None:
        raise UpdateError("版本标签无效")
    return target > current or (
        channel == "experimental" and current.stable and not target.stable and current[:3] == target[:3]
    )


def _request(url: str, *, accept: str) -> request.Request:
    return request.Request(url, headers={"Accept": accept, "User-Agent": "AuraResonanceUpdater/1"})


def _open_url(req: request.Request, *, opener: Callable[..., Any] | None, timeout_sec: float):
    open_url = opener or request.urlopen
    for attempt in range(3):
        try:
            return open_url(req, timeout=max(float(timeout_sec), 0.1))
        except NETWORK_ERRORS as exc:
            if attempt == 2 or (isinstance(exc, error.HTTPError) and exc.code < 500):
                raise
            if isinstance(exc, error.HTTPError):
                exc.close()
            _LOG.warning("phase=network_retry attempt=%s reason=%s", attempt + 1, type(exc).__name__)
            time.sleep(0.5 * (attempt + 1))


def _read_github_reply(
    req: request.Request, *, opener: Callable[..., Any] | None, timeout_sec: float, limit: int,
) -> bytes:
    with _open_url(req, opener=opener, timeout_sec=timeout_sec) as response:
        if getattr(response, "status", None) not in (None, 200):
            raise ValueError("Unexpected metadata response status")
        data = response.read(limit + 1)
        headers = getattr(response, "headers", None)
        length = headers.get("Content-Length") if headers is not None else None
    if len(data) > limit or (length is not None and str(len(data)) != length):
        raise ValueError("Invalid metadata length")
    return data


def _fetch_experimental_tag(*, opener: Callable[..., Any] | None, timeout_sec: float) -> str:
    req = _request(EXPERIMENTAL_INDEX_URL, accept="application/json")
    try:
        index = json.loads(_read_github_reply(req, opener=opener, timeout_sec=timeout_sec, limit=MAX_INDEX_BYTES))
    except error.HTTPError as exc:
        exc.close()
        if exc.code == 404:
            raise NoChannelRelease("暂时没有可用的测试版") from None
        raise GitHubUnavailable("GitHub 测试版索引无法读取") from None
    except (OSError, ValueError, RecursionError, *NETWORK_ERRORS):
        raise GitHubUnavailable("GitHub 测试版索引无法读取或校验") from None
    try:
        return experimental_channel_tags(index)[1]
    except ValueError as exc:
        raise GitHubUnavailable("GitHub 测试版索引缺少有效版本") from exc


def fetch_latest_release(
    *,
    channel: UpdateChannel = "stable",
    opener: Callable[..., Any] | None = None,
    timeout_sec: float = 15.0,
    pinned_tag: str | None = None,
) -> LatestRelease:
    """Read GitHub's checksum manifest and derive canonical release asset URLs."""
    expected_tag = pinned_tag
    checksums_url = LATEST_CHECKSUMS_URL
    if expected_tag is None and channel == "experimental":
        expected_tag = _fetch_experimental_tag(opener=opener, timeout_sec=timeout_sec)
    if expected_tag is not None:
        require_channel_tag(expected_tag, channel)
        checksums_url = _github_asset(expected_tag, "SHA256SUMS.txt").url

    req = _request(checksums_url, accept="text/plain")
    try:
        data = _read_github_reply(req, opener=opener, timeout_sec=timeout_sec, limit=MAX_CHECKSUM_BYTES)
        tag, checksums = parse_cpu_manifest(data)
    except (OSError, ValueError, *NETWORK_ERRORS) as exc:
        if isinstance(exc, error.HTTPError):
            exc.close()
        raise GitHubUnavailable("GitHub 版本清单无法读取或校验", expected_tag=expected_tag) from None
    if not _matches_channel(tag, channel) or (expected_tag is not None and tag != expected_tag):
        raise GitHubUnavailable("GitHub 版本清单与所选更新通道或版本不符", expected_tag=expected_tag)

    asset = _github_asset(tag, _cpu_filename(tag))
    return LatestRelease(tag, (asset,), checksums)


def _configured_mirror_url() -> str:
    override = os.environ.get(MIRROR_URL_ENV, "").strip()
    bundle = getattr(sys, "_MEIPASS", None)
    if override or bundle is None:
        return override
    try:
        with (Path(bundle) / MIRROR_ENDPOINT_RESOURCE).open("rb") as resource:
            encoded = resource.read(4097)
        if len(encoded) > 4096:
            raise ValueError("Invalid endpoint resource size")
        return base64.b64decode(encoded, validate=True).decode("utf-8").strip()
    except FileNotFoundError:
        return ""
    except (OSError, ValueError):
        raise MirrorError("更新器内置的 VPS 地址无法读取") from None


def _configured_mirror_ca() -> Path | None:
    override = os.environ.get(MIRROR_CA_FILE_ENV, "").strip()
    if override:
        return Path(override)
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle is None:
        return None
    ca_file = Path(bundle) / MIRROR_CA_RESOURCE
    return ca_file if ca_file.is_file() else None


def same_release(first: LatestRelease, second: LatestRelease, *, purpose: UpdatePurpose = "incremental") -> bool:
    if first.tag != second.tag or first.cpu_sha256 != second.cpu_sha256:
        return False
    if purpose == "full":
        return first.cpu_size is None or second.cpu_size in (None, first.cpu_size)
    return first.sidecar_sha256 == second.sidecar_sha256


def _as_latest_release(release: MirrorRelease) -> LatestRelease:
    cpu = _github_asset(release.tag, _cpu_filename(release.tag), release.size)
    checksums = {cpu.name.casefold(): release.sha256}
    if release.index_sha256 is not None:
        checksums[_sidecar_filename(release.tag).casefold()] = release.index_sha256
    return LatestRelease(release.tag, (cpu,), checksums)


class UpdateRoute:
    """Try GitHub first and keep a selected fallback for this operation only."""

    def __init__(
        self, channel: UpdateChannel, *, opener: Callable[..., Any] | None = None, timeout_sec: float = 15.0,
    ):
        if channel not in ("stable", "experimental"):
            raise UpdateError("更新通道无效")
        self.channel = channel
        self._opener = opener
        self._timeout_sec = timeout_sec
        self._mirror: MirrorClient | None = None
        self._mirrored_release: MirrorRelease | None = None
        self._mirrored_with_index = False

    @property
    def using_mirror(self) -> bool:
        return self._mirrored_release is not None

    def _mirror_metadata(
        self, *, expected_tag: str | None, expected: LatestRelease | None = None,
        cpu_size: int | None = None, refresh: bool, operation: str, match_index: bool = True,
    ) -> tuple[MirrorClient, MirrorRelease]:
        try:
            if self._mirror is None:
                url = _configured_mirror_url()
                if not url:
                    raise MirrorError("VPS 备用源未配置")
                self._mirror = MirrorClient(url, opener=self._opener, ca_file=_configured_mirror_ca())
            mirrored = self._mirrored_release
            read_metadata = refresh or mirrored is None or (match_index and not self._mirrored_with_index)
            if read_metadata:
                mirrored = self._mirror.latest(self.channel, include_index=match_index)
            if not _matches_channel(mirrored.tag, self.channel) or (
                expected_tag is not None and mirrored.tag != expected_tag
            ):
                raise MirrorError("VPS 备用源与目标版本不符")
            if expected is not None and (
                mirrored.sha256 != expected.cpu_sha256
                or (
                    match_index
                    and expected.sidecar_sha256 is not None
                    and mirrored.index_sha256 != expected.sidecar_sha256
                )
            ):
                raise MirrorError("VPS 备用源的校验值与目标版本不符")
            if (
                (cpu_size is not None and mirrored.size != cpu_size)
                or (expected is not None and expected.cpu_size not in (None, mirrored.size))
            ):
                raise MirrorError("VPS 备用源的整包大小与目标版本不符")
            self._mirrored_release = mirrored
            if read_metadata:
                self._mirrored_with_index = match_index
            return self._mirror, mirrored
        except (MirrorError, OSError, *NETWORK_ERRORS):
            raise BothSourcesUnavailable(operation) from None

    def _discover(
        self, *, pinned_tag: str | None = None, expected: LatestRelease | None = None,
        purpose: UpdatePurpose = "incremental",
    ) -> LatestRelease:
        expected_tag = expected.tag if expected is not None else pinned_tag
        cached = self._mirrored_release
        pinned_size = None
        if (
            expected is not None and cached is not None
            and cached.tag == expected.tag and cached.sha256 == expected.cpu_sha256
        ):
            pinned_size = cached.size
        if not self.using_mirror:
            try:
                return fetch_latest_release(
                    channel=self.channel, opener=self._opener, timeout_sec=self._timeout_sec, pinned_tag=pinned_tag,
                )
            except GitHubUnavailable as exc:
                expected_tag = expected_tag or exc.expected_tag
                _LOG.info("phase=github_metadata_unavailable")
        _, mirrored = self._mirror_metadata(
            expected_tag=expected_tag, expected=expected, cpu_size=pinned_size,
            refresh=True, operation="获取版本清单", match_index=purpose != "full",
        )
        return _as_latest_release(mirrored)

    def latest(
        self, *, expected: LatestRelease | None = None, purpose: UpdatePurpose = "incremental",
    ) -> LatestRelease:
        """Read the channel head using this operation's route."""
        release = self._discover(expected=expected, purpose=purpose)
        if expected is not None and not same_release(expected, release, purpose=purpose):
            raise UpdateError("所选通道的目标版本或发布清单已变化，请重新检查更新")
        return release

    def pinned(self, tag: str, *, purpose: UpdatePurpose = "incremental") -> LatestRelease:
        """Read an exact target, accepting the fallback only if its channel head matches."""
        require_channel_tag(tag, self.channel)
        return self._discover(pinned_tag=tag, purpose=purpose)

    def mirror_for(
        self, expected: LatestRelease, *, purpose: UpdatePurpose = "incremental",
        cpu_size: int | None = None,
    ) -> tuple[MirrorClient, MirrorRelease]:
        """Bind to the selected CPU ZIP and, for incremental downloads, any known index."""
        return self._mirror_metadata(
            expected_tag=expected.tag, expected=expected, cpu_size=cpu_size,
            refresh=False, operation="下载或校验更新", match_index=purpose != "full",
        )
