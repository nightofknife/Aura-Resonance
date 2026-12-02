from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from packages.aura_core.release_manifest import (
    EXPERIMENTAL_INDEX_URL,
    LATEST_CHECKSUMS_URL,
    MAX_CHECKSUM_BYTES,
    RELEASES_URL,
    experimental_channel_tags,
    parse_cpu_manifest,
    release_version_key,
)
from packages.aura_core.update_mirror import (
    MAX_MIRROR_ASSET_BYTES,
    MAX_MIRROR_INDEX_BYTES,
    MAX_REPLY_BYTES,
    NETWORK_ERRORS,
    parse_mirror_release,
)


def file_index_name(archive_name):
    return f"{archive_name.removesuffix('.zip')}.files.json.gz"


def immutable_asset(path, digest):
    return path.with_name(f"{digest}-{path.name}")


def release_asset_url(tag, filename):
    return f"{RELEASES_URL}/download/{quote(tag, safe='')}/{quote(filename, safe='')}"


def read_source(url, limit):
    request = Request(url, headers={"User-Agent": "AuraResonanceMirror/1"})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=20) as response:
                content = response.read(limit + 1)
            if len(content) > limit:
                raise ValueError("Upstream metadata is too large")
            return content
        except NETWORK_ERRORS as exc:
            if isinstance(exc, HTTPError):
                exc.close()
                if exc.code < 500:
                    raise
            if attempt == 2:
                raise
            time.sleep(2 ** (attempt + 1))


def sync_target(channel, expected=None):
    manifest_url = release_asset_url(expected, "SHA256SUMS.txt") if expected else LATEST_CHECKSUMS_URL
    tag, checksums = parse_cpu_manifest(read_source(manifest_url, MAX_CHECKSUM_BYTES))
    version = release_version_key(tag)
    if len(tag) > 48 or version is None or version.stable != (channel == "stable"):
        raise ValueError("Upstream manifest returned the wrong channel")
    if expected is not None and tag != expected:
        raise ValueError("Upstream index and manifest disagree")
    filename = f"AuraResonance-{tag}-win-x64-cpu.zip"
    return tag, filename, checksums[filename.casefold()], checksums.get(file_index_name(filename).casefold())


def verified_size(path, expected_digest, limit, *, durable=False):
    with path.open("r+b" if durable else "rb") as asset:
        size = os.fstat(asset.fileno()).st_size
        if not 0 < size <= limit:
            raise ValueError("Unexpected release asset size")
        if file_digest(asset, "sha256").hexdigest() != expected_digest:
            raise ValueError("SHA-256 verification failed")
        if durable:
            os.fsync(asset.fileno())
    return size


def download_package(partial, tag, filename, expected_digest, limit):
    # A resumed partial belongs to the same immutable upstream checksum.
    cmd = [
        "curl", "--fail", "--silent", "--location",
        "--proto", "=https", "--proto-redir", "=https", "--connect-timeout", "15",
        "--speed-limit", "1024", "--speed-time", "60",
        "--max-time", "1500", "--max-filesize", str(limit),
        "--continue-at", "-", "--output", str(partial),
        release_asset_url(tag, filename),
    ]
    if partial.is_file():
        try:
            return verified_size(partial, expected_digest, limit, durable=True)
        except ValueError:
            if partial.stat().st_size >= limit:
                partial.unlink()
    result = subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if result.returncode:
        if result.returncode in {22, 33, 63}:
            partial.unlink(missing_ok=True)
        result.check_returncode()
    try:
        return verified_size(partial, expected_digest, limit, durable=True)
    except ValueError:
        partial.unlink(missing_ok=True)
        raise


def download_file_index(partial, tag, filename, expected_digest, limit):
    try:
        content = read_source(release_asset_url(tag, filename), limit)
    except HTTPError as exc:
        raise ValueError("Advertised file index could not be downloaded") from exc
    if not content or sha256(content).hexdigest() != expected_digest:
        raise ValueError("File index SHA-256 verification failed")
    with partial.open("wb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    return len(content)


def sync_asset(path, partial, tag, filename, digest, limit, download, *, legacy=None):
    try:
        size = verified_size(path, digest, limit)
    except (FileNotFoundError, ValueError):
        size = None
    if size is not None:
        partial.unlink(missing_ok=True)
        return size

    if legacy is not None:
        try:
            size = verified_size(legacy, digest, limit)
        except (FileNotFoundError, ValueError):
            pass
        else:
            partial.unlink(missing_ok=True)
            try:
                os.link(legacy, partial)
            except OSError:
                size = None
    if size is None:
        size = download(partial, tag, filename, digest, limit)
    partial.replace(path)
    return size


def publish_index(index, payload):
    pending = index.with_suffix(".new")
    try:
        with index.open("rb") as stream:
            current = stream.read(MAX_REPLY_BYTES + 1)
        if len(current) <= MAX_REPLY_BYTES and json.loads(current) == payload:
            pending.unlink(missing_ok=True)
            return False
    except (FileNotFoundError, ValueError):
        pass
    with pending.open("w", encoding="utf-8") as stream:
        json.dump(payload, stream)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    pending.replace(index)
    return True


def publish_archive_alias(archive, alias, digest):
    # Release notifications and older mirror services look up the public ZIP name.
    if alias.is_file() and alias.samefile(archive):
        return
    pending = alias.with_suffix(".zip.new")
    pending.unlink(missing_ok=True)
    try:
        try:
            os.link(archive, pending)
        except OSError:
            try:
                verified_size(alias, digest, MAX_MIRROR_ASSET_BYTES)
                return
            except (FileNotFoundError, ValueError):
                pass
            shutil.copyfile(archive, pending)
            verified_size(pending, digest, MAX_MIRROR_ASSET_BYTES, durable=True)
        pending.replace(alias)
    finally:
        pending.unlink(missing_ok=True)


def prune_packages(versions, channel, keep):
    for directory in versions.iterdir():
        if directory.is_symlink() or not directory.is_dir() or len(directory.name) > 48:
            continue
        version = release_version_key(directory.name)
        if (directory.name != directory.name.strip() or version is None
                or version.stable != (channel == "stable")):
            continue
        archive_name = f"AuraResonance-{directory.name}-win-x64-cpu.zip"
        filenames = {archive_name, file_index_name(archive_name)}
        # Remove legacy paths before digest-specific paths so a retired digest cannot fall back to them.
        for filename in filenames:
            path = directory / filename
            if path not in keep and not path.is_symlink() and path.is_file():
                path.unlink(missing_ok=True)
        for path in directory.iterdir():
            digest, _, filename = path.name.partition("-")
            if (path not in keep and filename in filenames and re.fullmatch(r"[0-9a-f]{64}", digest)
                    and not path.is_symlink() and path.is_file()):
                path.unlink(missing_ok=True)
        if not any(directory.iterdir()):
            directory.rmdir()


@contextmanager
def lock_channel(path):
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def sync_channel(root, channel):
    stage = root / ".staging" / channel
    stage.mkdir(parents=True, exist_ok=True)
    with lock_channel(stage / ".lock"):
        sync_locked_channel(root, channel, stage)


def sync_locked_channel(root, channel, stage):
    if channel == "experimental":
        tags = experimental_channel_tags(json.loads(read_source(EXPERIMENTAL_INDEX_URL, MAX_REPLY_BYTES)))
        targets = [sync_target(channel, tag) for tag in dict.fromkeys(tags)]
    else:
        targets = [sync_target(channel)]
    versions = root / "releases" / "download"
    channel_file = root / "channels" / f"{channel}.json"
    channel_file.parent.mkdir(parents=True, exist_ok=True)
    published = []
    keep = set()
    partials = set()
    for target in targets:
        metadata, paths, partial = prepare_target(channel, stage, versions, target)
        published.append(metadata)
        keep.update(paths)
        partials.update(partial)
    payload = dict(published[0])
    if len(published) > 1:
        payload["current"] = published[-1]
    # Switch the single pointer only once both sets of immutable assets exist.
    changed = publish_index(channel_file, payload)
    prune_packages(versions, channel, keep)
    for old in stage.glob("*.part"):
        if (old not in partials and not old.is_symlink() and old.is_file()
                and re.fullmatch(r"v[0-9.]+(?:-E(?:\.[0-9]+)?)?-[0-9a-f]{64}(?:\.files)?\.part", old.name)):
            old.unlink(missing_ok=True)
    status = "published and verified" if changed else "reverified"
    print(f"{channel}: {status} {', '.join(item['tag'] for item in published)}", flush=True)


def prepare_target(channel, stage, versions, target):
    tag, filename, digest, index_digest = target
    legacy_archive = versions / tag / filename
    archive = immutable_asset(legacy_archive, digest)
    archive.parent.mkdir(parents=True, exist_ok=True)
    partial = stage / f"{tag}-{digest}.part"
    partial_index = stage / f"{tag}-{index_digest}.files.part" if index_digest is not None else None
    size = sync_asset(
        archive, partial, tag, filename, digest, MAX_MIRROR_ASSET_BYTES, download_package, legacy=legacy_archive
    )
    payload = {"tag": tag, "size": size, "sha256": digest}
    keep = {archive, legacy_archive}
    if index_digest is not None:
        index_name = file_index_name(filename)
        index = immutable_asset(archive.with_name(index_name), index_digest)
        index_size = sync_asset(
            index, partial_index, tag, index_name, index_digest, MAX_MIRROR_INDEX_BYTES, download_file_index
        )
        payload.update(index_sha256=index_digest, index_size=index_size)
        keep.add(index)

    ready = parse_mirror_release(payload, channel)
    publish_archive_alias(archive, legacy_archive, digest)
    metadata = {key: value for key, value in asdict(ready).items() if value is not None}
    return metadata, keep, {partial, partial_index}



def main():
    parser = argparse.ArgumentParser(description="Synchronize and verify Aura CPU releases from GitHub")
    parser.add_argument("--mirror", required=True, type=Path)
    args = parser.parse_args()
    failed = False
    for channel in ("stable", "experimental"):
        try:
            sync_channel(args.mirror, channel)
        except HTTPError as exc:
            if channel == "experimental" and exc.code == 404 and not (
                args.mirror / "channels" / "experimental.json"
            ).exists():
                print("experimental: no test release is available", flush=True)
            else:
                print(f"{channel}: upstream HTTP {exc.code}", flush=True)
                failed = True
        except subprocess.CalledProcessError as exc:
            print(f"{channel}: upstream asset download failed (curl exit {exc.returncode})", flush=True)
            failed = True
        except (*NETWORK_ERRORS, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"{channel}: synchronization failed ({type(exc).__name__})", flush=True)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
