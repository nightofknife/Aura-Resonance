from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
import logging
from contextlib import contextmanager, nullcontext
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import stat
import sys
import subprocess
import time
import uuid
from typing import Any, Callable, Iterable, Mapping
from urllib.error import HTTPError
import zipfile


if not getattr(sys, "frozen", False) and "--desktop-mode" in sys.argv[1:]:
    sys.dont_write_bytecode = True
    if not __package__:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


from packages.aura_core.release_manifest import (
    EXPERIMENTAL_INDEX_URL,
    LATEST_CHECKSUMS_URL,
    MAX_CHECKSUM_BYTES,
    RELEASES_URL,
    release_version_key,
)
from packages.aura_core.update_mirror import (
    MIRROR_CA_FILE_ENV, MIRROR_URL_ENV, NETWORK_ERRORS, MirrorClient, MirrorError, MirrorRelease,
)
from packages.aura_core.update_route import (
    MIRROR_CA_RESOURCE,
    MIRROR_ENDPOINT_RESOURCE,
    AssetVerificationError,
    BothSourcesUnavailable,
    GitHubUnavailable,
    LatestRelease,
    NoChannelRelease,
    ReleaseAsset,
    UpdateChannel,
    UpdateError,
    UpdatePurpose as UpdateMethod,
    UpdateRoute,
    _configured_mirror_ca,
    _configured_mirror_url,
    _open_url,
    _request,
    fetch_latest_release,
    is_newer_release,
    require_channel_tag,
)


CHANNEL_LABELS = {"stable": "正式版", "experimental": "测试版"}
FAILURE_MESSAGE = "更新失败，请前往 GitHub Releases 手动下载最新版本。"
MAX_ARCHIVE_ENTRIES = 200_000
MAX_EXTRACTED_BYTES = 16 * 1024 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024 * 1024
DOWNLOAD_PROGRESS_BYTES = 16 * 1024 * 1024
MIRROR_DOWNLOAD_ATTEMPTS = 3
WINDOWS_DIRECTORY_PATH_LIMIT = 248
LOG = logging.getLogger("AuraUpdater")

MANAGED_PATHS = (
    "runtime",
    "plans",
    "models",
    "config.yaml",
    "AuraResonanceGui.exe",
    "更新.exe",
    "run.ps1",
    "README.md",
    "LICENSE",
    "BUILD-INFO.json",
    "BUILD-INFO.txt",
)
REQUIRED_RELEASE_PATHS = (
    "runtime/aura.exe",
    "plans",
    "models",
    "config.yaml",
    "AuraResonanceGui.exe",
    "更新.exe",
    "run.ps1",
    "README.md",
    "LICENSE",
    "BUILD-INFO.json",
    "BUILD-INFO.txt",
)
WPF_EXECUTABLE = "runtime/wpf/Aura.Wpf.exe"
WPF_HOST_EXECUTABLE = "runtime/AuraDesktopHost.exe"
MANAGED_PROCESS_PATHS = (
    "AuraResonanceGui.exe",
    "runtime/AuraResonanceRuntime.exe",
    "runtime/aura.exe",
    WPF_EXECUTABLE,
    WPF_HOST_EXECUTABLE,
    "runtime/AuraActionWorker.exe",
)


def parse_version(value: Any) -> tuple[int, int, int] | None:
    key = release_version_key(value)
    return key[:3] if key is not None else None


def _filesystem_path(path: Path, *, recursive: bool = False) -> Path:
    if os.name != "nt":
        return path
    path = Path(os.path.abspath(path))
    value = str(path)
    if value.startswith(("\\\\?\\", "\\\\.\\")):
        return path
    # Directory creation has a lower limit than file I/O. For tree operations,
    # use the extended form even if only the descendants need it.
    path_units = len(value.encode("utf-16-le", errors="surrogatepass")) // 2
    if not recursive and path_units < WINDOWS_DIRECTORY_PATH_LIMIT:
        return path
    if value.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + value[2:])
    return Path("\\\\?\\" + value)


def _plain_path(path: Path) -> Path:
    value = str(path)
    if value[:8].upper() == "\\\\?\\UNC\\":
        return Path("\\\\" + value[8:])
    if value.startswith("\\\\?\\") and value[5:7] == ":\\":
        return Path(value[4:])
    return path


def _resolve_path(path: Path) -> Path:
    # Keep process paths and the install_root recorded by older updaters comparable.
    return _plain_path(_filesystem_path(path, recursive=True).resolve())


def application_root() -> Path:
    if getattr(sys, "frozen", False):
        return _resolve_path(Path(sys.executable)).parent
    return Path(__file__).resolve().parents[1]


def select_asset(release: LatestRelease, suffix: str, *, exact: bool = False) -> ReleaseAsset:
    expected = suffix.casefold()
    matches = [
        asset
        for asset in release.assets
        if (asset.name.casefold() == expected if exact else asset.name.casefold().endswith(expected))
    ]
    if len(matches) != 1:
        raise UpdateError(f"Expected exactly one release asset ending with {suffix!r}")
    return matches[0]


def download_asset(
    asset: ReleaseAsset,
    destination: Path,
    *,
    opener: Callable[..., Any] | None = None,
    timeout_sec: float = 60.0,
    max_bytes: int | None = None,
    progress: Callable[[int, int | None], None] | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> str:
    if check_cancelled is not None:
        check_cancelled()
    destination = _filesystem_path(_resolve_path(destination))
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = _filesystem_path(destination.with_name(destination.name + ".part"))
    partial.unlink(missing_ok=True)

    digest = hashlib.sha256()
    size = 0
    request = _request(asset.url, accept="application/octet-stream")
    request.add_header("Accept-Encoding", "identity")
    try:
        try:
            response = _open_url(request, opener=opener, timeout_sec=timeout_sec)
        except (OSError, *NETWORK_ERRORS) as exc:
            if isinstance(exc, HTTPError):
                exc.close()
            raise GitHubUnavailable("无法从 GitHub 下载 CPU 完整包") from None
        with response:
            if getattr(response, "status", None) not in (None, 200):
                raise AssetVerificationError(f"Unexpected download status for {asset.name}")
            expected_size = asset.size
            headers = getattr(response, "headers", None) or {}
            length_header = headers.get("Content-Length")
            if length_header is not None:
                if not isinstance(length_header, str) or re.fullmatch(r"[0-9]{1,19}", length_header) is None:
                    raise AssetVerificationError(f"Invalid download size for {asset.name}")
                declared_size = int(length_header)
                if declared_size == 0:
                    raise AssetVerificationError(f"Invalid download size for {asset.name}")
                if expected_size is not None and declared_size != expected_size:
                    raise AssetVerificationError(f"Download size does not match {asset.name}")
                expected_size = declared_size
            if expected_size is not None and max_bytes is not None and expected_size > max_bytes:
                raise AssetVerificationError(f"Release asset is too large: {asset.name}")
            if progress is not None:
                progress(0, expected_size)
            with partial.open("xb") as handle:
                while True:
                    if check_cancelled is not None:
                        check_cancelled()
                    try:
                        chunk = response.read(1024 * 1024)
                    except (OSError, *NETWORK_ERRORS):
                        raise GitHubUnavailable("从 GitHub 下载 CPU 完整包时连接中断") from None
                    if not chunk:
                        break
                    size += len(chunk)
                    if ((max_bytes is not None and size > max_bytes)
                            or (expected_size is not None and size > expected_size)):
                        raise AssetVerificationError(f"Release asset is too large: {asset.name}")
                    digest.update(chunk)
                    handle.write(chunk)
                    if progress is not None:
                        progress(size, expected_size)
            if expected_size is not None and size != expected_size:
                raise AssetVerificationError(f"Download size does not match {asset.name}")
        if check_cancelled is not None:
            check_cancelled()
        if progress is not None and expected_size is None and size:
            progress(size, size)
        os.replace(partial, destination)
    except (Exception, KeyboardInterrupt):
        try:
            partial.unlink(missing_ok=True)
        except OSError:
            LOG.warning("phase=download_partial_cleanup_deferred path=%s", partial)
        raise
    return digest.hexdigest()


def expected_checksum(checksums: dict[str, str], asset: ReleaseAsset) -> str:
    digest = checksums.get(asset.name.casefold())
    if digest is None:
        raise UpdateError(f"SHA256SUMS.txt does not contain {asset.name}")
    return digest


def _safe_zip_parts(filename: str) -> tuple[str, ...]:
    normalized = filename.replace("\\", "/")
    if not normalized or normalized.startswith(("/", "//")) or re.match(r"^[A-Za-z]:", normalized):
        raise UpdateError(f"Unsafe ZIP entry: {filename!r}")
    pure = PurePosixPath(normalized)
    if not pure.parts:
        raise UpdateError(f"Unsafe ZIP entry: {filename!r}")
    for part in pure.parts:
        # Extended paths bypass Win32 name normalization. Require ordinary
        # Windows names so extraction and later use agree on each filename.
        if (
            part in {"", ".", ".."}
            or part.endswith((".", " "))
            or re.search(r'[<>:"|?*\x00-\x1f]', part)
            or PureWindowsPath(part).is_reserved()
        ):
            raise UpdateError(f"Unsafe ZIP entry: {filename!r}")
    return tuple(pure.parts)


def _validate_zip_member(info: zipfile.ZipInfo) -> tuple[str, ...]:
    parts = _safe_zip_parts(info.filename)
    unix_mode = info.external_attr >> 16
    file_type = stat.S_IFMT(unix_mode)
    if file_type not in {0, stat.S_IFREG, stat.S_IFDIR}:
        raise UpdateError(f"Unsupported ZIP entry type: {info.filename!r}")
    return parts


def extract_release_archive(
    archive_path: Path,
    destination: Path,
    *,
    expected_top_level: str | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> Path:
    """Extract the validated wrapper's contents directly into destination."""
    if check_cancelled is not None:
        check_cancelled()
    archive_path = _filesystem_path(_resolve_path(archive_path))
    destination = _resolve_path(destination)
    staging = _filesystem_path(destination, recursive=True)

    seen: set[str] = set()
    members: list[tuple[zipfile.ZipInfo, tuple[str, ...]]] = []
    top_levels: set[str] = set()
    total_size = 0
    with zipfile.ZipFile(archive_path) as archive:
        infos = archive.infolist()
        if not infos or len(infos) > MAX_ARCHIVE_ENTRIES:
            raise UpdateError("Release ZIP has an invalid number of entries")
        for info in infos:
            if check_cancelled is not None:
                check_cancelled()
            parts = _validate_zip_member(info)
            key = "/".join(parts).rstrip("/").casefold()
            if key in seen:
                raise UpdateError(f"Release ZIP contains a duplicate entry: {info.filename!r}")
            seen.add(key)
            top_levels.add(parts[0])
            total_size += int(info.file_size)
            if total_size > MAX_EXTRACTED_BYTES:
                raise UpdateError("Release ZIP expands beyond the supported size")
            members.append((info, parts))

        if len(top_levels) != 1:
            raise UpdateError("Release ZIP must contain exactly one top-level directory")
        top_level = next(iter(top_levels))
        if expected_top_level is not None and top_level.casefold() != expected_top_level.casefold():
            raise UpdateError("Release ZIP top-level directory does not match its asset name")
        if any(len(parts) == 1 and not info.is_dir() for info, parts in members):
            raise UpdateError("Release ZIP top-level entry is not a directory")

        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True)
        for info, parts in members:
            if check_cancelled is not None:
                check_cancelled()
            # The archive wrapper is validated above. Stage its contents directly.
            if len(parts) == 1:
                continue
            target = staging.joinpath(*parts[1:])
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info, "r") as source, target.open("wb") as output:
                while chunk := source.read(1024 * 1024):
                    if check_cancelled is not None:
                        check_cancelled()
                    output.write(chunk)

    if check_cancelled is not None:
        check_cancelled()
    return destination


def _load_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(_filesystem_path(path).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise UpdateError(f"Invalid JSON file: {path.name}") from exc
    if not isinstance(payload, dict):
        raise UpdateError(f"Invalid JSON object: {path.name}")
    return payload


def load_installed_release(root: Path) -> tuple[str, str]:
    info = _load_json(root / "BUILD-INFO.json")
    tag = str(info.get("release_label") or "").strip()
    profile = str(info.get("profile") or "").strip().lower()
    if parse_version(tag) is None or profile != "cpu":
        raise UpdateError("更新器支持 vX.X.X 或 vX.X.X-E.编号 版本的 CPU 完整包")
    return tag, profile


def validate_staged_release(root: Path, *, tag: str, profile: str) -> None:
    info = _load_json(root / "BUILD-INFO.json")
    if (
        str(info.get("release_label") or "").strip() != tag
        or str(info.get("profile") or "").strip().lower() != profile
    ):
        raise UpdateError("Downloaded release does not match the selected tag and profile")
    # A WPF package must have both the UI and JSONL host. Qt-only historical
    # packages used a single runtime entry point.
    wpf = (WPF_EXECUTABLE, WPF_HOST_EXECUTABLE)
    has_wpf = any(_filesystem_path(root / name).exists() for name in wpf)
    if info.get("desktop_layout") == "wpf":
        desktop = (*wpf, "runtime/AuraActionWorker.exe")
    else:
        desktop = wpf if has_wpf else ("runtime/AuraResonanceRuntime.exe",)
    for relative in (*REQUIRED_RELEASE_PATHS, *desktop):
        path = _filesystem_path(root.joinpath(*PurePosixPath(relative).parts))
        valid = path.is_dir() if relative in {"plans", "models"} else path.is_file()
        if not valid:
            raise UpdateError(f"Downloaded release is missing {relative}")


def _normalize_windows_path(path: Path | str) -> str:
    return os.path.normcase(str(_resolve_path(Path(path))))


def _confined_child(root: Path, *parts: str) -> Path:
    resolved_root = _resolve_path(root)
    candidate = resolved_root.joinpath(*parts)
    for parent in (candidate, *candidate.parents):
        if parent == resolved_root:
            break
        filesystem_parent = _filesystem_path(parent)
        if filesystem_parent.is_symlink() or filesystem_parent.is_junction():
            raise UpdateError(f"更新路径不能穿过链接：{parent}")
    candidate = _resolve_path(candidate)
    try:
        candidate.relative_to(resolved_root)
    except ValueError as exc:
        raise UpdateError("Updater work path is outside the installation directory") from exc
    return candidate


def managed_process_targets(root: Path) -> set[str]:
    return {
        _normalize_windows_path(root.joinpath(*PurePosixPath(relative).parts))
        for relative in MANAGED_PROCESS_PATHS
    }


def _iter_windows_process_paths(*, strict_names: Iterable[str] = ()) -> Iterable[tuple[int, str]]:
    if os.name != "nt":
        return ()

    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    strict_names = {name.casefold() for name in strict_names}

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = (
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        )

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    )
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL

    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == INVALID_HANDLE_VALUE:
        raise UpdateError("Could not enumerate running processes")
    records: list[tuple[int, str]] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        has_entry = bool(kernel32.Process32FirstW(snapshot, ctypes.byref(entry)))
        while has_entry:
            pid = int(entry.th32ProcessID)
            if pid and pid != os.getpid():
                strict = entry.szExeFile.casefold() in strict_names
                process = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                if process:
                    try:
                        size = wintypes.DWORD(32768)
                        buffer = ctypes.create_unicode_buffer(size.value)
                        if kernel32.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
                            records.append((pid, buffer.value))
                        elif strict:
                            raise UpdateError(f"无法确认正在运行的 {entry.szExeFile}（PID {pid}）的路径")
                    finally:
                        kernel32.CloseHandle(process)
                elif strict and ctypes.get_last_error() != 87:  # ERROR_INVALID_PARAMETER: process exited.
                    raise UpdateError(f"无法检查正在运行的 {entry.szExeFile}（PID {pid}）")
            has_entry = bool(kernel32.Process32NextW(snapshot, ctypes.byref(entry)))
        if strict_names and ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
            raise UpdateError("无法完整检查正在运行的进程")
    finally:
        kernel32.CloseHandle(snapshot)
    return records


def _terminate_windows_pid(pid: int, expected_path: str | None = None) -> None:
    if os.name != "nt":
        return
    PROCESS_TERMINATE = 0x0001
    SYNCHRONIZE = 0x00100000
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    )
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    process = kernel32.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE | 0x1000, False, int(pid))
    if not process:
        if ctypes.get_last_error() == 87:  # Process already exited.
            return
        raise UpdateError("Could not open an Aura process for termination")
    try:
        size = wintypes.DWORD(32768)
        image = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(process, 0, image, ctypes.byref(size)):
            raise UpdateError(f"无法确认进程 {pid} 的程序路径")
        if expected_path is not None and _normalize_windows_path(image.value) != expected_path:
            return  # PID was reused by another program.
        if not kernel32.TerminateProcess(process, 1):
            raise UpdateError("Could not terminate an Aura process")
        if kernel32.WaitForSingleObject(process, 10_000) != 0:
            raise UpdateError(f"Aura 进程 {pid} 未在限定时间内退出")
    finally:
        kernel32.CloseHandle(process)


def terminate_installed_processes(
    root: Path,
    *,
    process_provider: Callable[[], Iterable[tuple[int, str]]] | None = None,
    terminator: Callable[[int], None] | None = None,
) -> list[int]:
    targets = managed_process_targets(root)
    desktop_targets = {_normalize_windows_path(root / relative) for relative in (WPF_EXECUTABLE, WPF_HOST_EXECUTABLE)}
    running = process_provider() if process_provider is not None else _iter_windows_process_paths(
        strict_names=(Path(WPF_EXECUTABLE).name, Path(WPF_HOST_EXECUTABLE).name),
    )
    matches = []
    for pid, image_path in running:
        if int(pid) == os.getpid():
            continue
        normalized = _normalize_windows_path(image_path)
        if normalized in desktop_targets:
            raise UpdateError("请先正常退出此安装目录的 Aura 桌面客户端和后台任务，再运行独立更新器")
        if normalized in targets:
            matches.append((int(pid), image_path, normalized))
    terminated: list[int] = []
    for pid, image_path, normalized in matches:
        if terminator is None:
            _terminate_windows_pid(pid, normalized)
        else:
            terminator(pid)
        LOG.info("phase=process_stopped pid=%s path=%s", pid, image_path)
        terminated.append(pid)
    if process_provider is None:
        remaining = [(pid, path) for pid, path in _iter_windows_process_paths()
                     if _normalize_windows_path(path) in targets]
        if remaining:
            raise UpdateError(f"安装目录仍有 Aura 进程运行：{remaining}")
    return terminated


def _remove_managed_target(path: Path) -> None:
    path = _filesystem_path(path, recursive=True)
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _journal_write(path: Path, state: dict) -> None:
    path = _filesystem_path(path)
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(state, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    # Retry only this atomic journal replacement, never the update transaction.
    # Windows watchers can briefly deny delete sharing on the existing journal.
    for attempt in range(5):
        try:
            os.replace(temporary, path)
            break
        except OSError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33) or attempt == 4:
                raise
            time.sleep(0.05)


def _tree_hash(path: Path) -> dict[str, str]:
    path = _filesystem_path(path, recursive=True)
    if not path.exists():
        raise UpdateError(f"更新文件缺失：{path}")
    if path.is_symlink() or path.is_junction():
        raise UpdateError(f"更新路径不能是链接：{path}")
    files = [path] if path.is_file() else sorted(path.rglob("*"))
    result = {}
    for item in files:
        if item.is_symlink() or item.is_junction():
            raise UpdateError(f"更新路径不能包含链接：{item}")
        if item.is_file():
            with item.open("rb") as stream:
                result[item.relative_to(path).as_posix() if item != path else "."] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def _rollback(install_root: Path, journal: Path, state: dict) -> None:
    state["status"] = "rolling_back"
    _journal_write(journal, state)
    errors = []
    for entry in reversed(state["entries"]):
        if entry["state"] in {"pending", "restored"}:
            continue
        name = entry["name"]
        target = _filesystem_path(_confined_child(install_root, name))
        backup = _filesystem_path(_confined_child(journal.parent, "backup", name))
        try:
            if backup.exists():
                entry["state"] = "restoring"
                _journal_write(journal, state)
                if not (backup.is_file() and target.is_file()):
                    _remove_managed_target(target)
                os.replace(backup, target)
            elif entry["had_old"]:
                # A rename is atomic: either the backup exists, or the original
                # never moved / was already restored before the last journal write.
                if entry["state"] not in {"backing_up", "restoring"} or not target.exists():
                    raise UpdateError(f"缺少恢复备份：{name}")
            else:
                _remove_managed_target(target)
            entry["state"] = "restored"
            _journal_write(journal, state)
            LOG.info("phase=restored path=%s", name)
        except Exception as exc:
            LOG.exception("phase=rollback_failed path=%s", name)
            errors.append(f"{name}: {exc}")
    state["status"] = "rollback_failed" if errors else "rolled_back"
    state["rollback_errors"] = errors
    _journal_write(journal, state)
    if errors:
        raise UpdateError(f"回滚未完成，备份保留在 {journal.parent}：" + "; ".join(errors))


def recover_pending_updates(root: Path) -> bool:
    recovered = False
    root = _resolve_path(root)
    transactions = _filesystem_path(_confined_child(root, ".update-work", "transactions"), recursive=True)
    for journal in sorted(transactions.glob("*/transaction.json")):
        state = _load_json(journal)
        status = state.get("status")
        recorded_root = state.get("install_root")
        # Completed transactions keep backups and can move with the installation.
        if (
            state.get("schema") != 1
            or not isinstance(recorded_root, str)
            or (status != "completed" and _plain_path(Path(recorded_root)) != root)
        ):
            raise UpdateError(f"无法识别更新记录：{journal}")
        entries = state.get("entries", [])
        if [entry.get("name") for entry in entries] != list(MANAGED_PATHS):
            raise UpdateError(f"更新记录的文件范围无效：{journal}")
        if status in {"installing", "rolling_back", "rollback_failed"}:
            LOG.warning("phase=recover_interrupted transaction=%s", journal.parent.name)
            _rollback(root, journal, state)
            recovered = True
    return recovered


def install_staged_release(
    staged_root: Path,
    install_root: Path,
    *,
    before_install: Callable[[], None] | None = None,
    expected_hashes: Mapping[str, Mapping[str, str]] | None = None,
) -> None:
    staged_root, install_root = _resolve_path(staged_root), _resolve_path(install_root)
    if expected_hashes is not None and set(expected_hashes) != set(MANAGED_PATHS):
        raise UpdateError("安装文件校验范围与受管路径不一致")
    hashes: dict[str, dict[str, str]] = {}
    entries = []
    for name in MANAGED_PATHS:
        source = _filesystem_path(_confined_child(staged_root, name))
        target = _filesystem_path(_confined_child(install_root, name))
        if not source.exists():
            raise UpdateError(f"Downloaded release is missing managed path {name}")
        actual_hashes = _tree_hash(source)
        if expected_hashes is None:
            hashes[name] = actual_hashes
        elif actual_hashes != expected_hashes[name]:
            raise UpdateError(f"安装前文件校验失败：{name}")
        entries.append({"name": name, "had_old": target.exists(), "state": "pending"})
    verification_hashes = hashes if expected_hashes is None else expected_hashes
    if before_install is not None:
        before_install()
    transaction = _confined_child(install_root, ".update-work", "transactions", uuid.uuid4().hex)
    _filesystem_path(transaction / "backup").mkdir(parents=True)
    journal = transaction / "transaction.json"
    state = {"schema": 1, "install_root": str(install_root), "status": "installing", "entries": entries}
    _journal_write(journal, state)
    try:
        for entry in entries:
            name = entry["name"]
            target = _filesystem_path(_confined_child(install_root, name))
            backup = _filesystem_path(_confined_child(transaction, "backup", name))
            entry["state"] = "backing_up"
            _journal_write(journal, state)
            if entry["had_old"]:
                if name == "更新.exe":
                    # Keep a runnable updater at the root even if power is lost
                    # between creating its backup and installing the new EXE.
                    temporary_backup = backup.with_suffix(".tmp")
                    with target.open("rb") as src, temporary_backup.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
                        dst.flush()
                        os.fsync(dst.fileno())
                    os.replace(temporary_backup, backup)
                else:
                    os.replace(target, backup)
            entry["state"] = "installing"
            _journal_write(journal, state)
            source = _filesystem_path(_confined_child(staged_root, name))
            os.replace(source, target)
            entry["state"] = "installed"
            _journal_write(journal, state)
            LOG.info("phase=installed path=%s", name)
        for name in MANAGED_PATHS:
            if _tree_hash(install_root / name) != verification_hashes[name]:
                raise UpdateError(f"安装后文件校验失败：{name}")
        state["status"] = "completed"
        _journal_write(journal, state)
        LOG.info("phase=completed backup=%s", transaction / "backup")
    except (Exception, KeyboardInterrupt) as exc:
        LOG.exception("phase=install_failed")
        try:
            _rollback(install_root, journal, state)
        except Exception as rollback_error:
            reason = "安装已中断" if isinstance(exc, KeyboardInterrupt) else f"安装失败：{exc}"
            raise UpdateError(f"{reason}；{rollback_error}") from exc
        if isinstance(exc, KeyboardInterrupt):
            raise
        raise UpdateError(f"安装失败，已恢复旧版本：{exc}") from exc
    # Retain this successful backup; older successful versions can now go.
    for old_journal in _filesystem_path(transaction.parent, recursive=True).glob("*/transaction.json"):
        if old_journal.parent.name == transaction.name:
            continue
        try:
            if _load_json(old_journal).get("status") == "completed":
                old_root = _confined_child(transaction.parent, old_journal.parent.name)
                shutil.rmtree(_filesystem_path(old_root, recursive=True))
        except Exception:
            LOG.warning("phase=old_backup_cleanup_deferred path=%s", old_journal.parent)


def _download_and_verify(
    asset: ReleaseAsset,
    destination: Path,
    checksums: dict[str, str],
    *,
    opener: Callable[..., Any] | None,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    progress: Callable[[int, int | None], None] | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> Path:
    LOG.info("phase=download asset=%s", asset.name)
    expected = expected_checksum(checksums, asset)
    actual = download_asset(
        asset, destination, opener=opener, max_bytes=max_bytes, progress=progress,
        check_cancelled=check_cancelled,
    )
    if actual.lower() != expected:
        _filesystem_path(destination).unlink(missing_ok=True)
        raise AssetVerificationError(f"SHA-256 verification failed for {asset.name}")
    return destination


def _mirror_partial_path(root: Path, channel: UpdateChannel, release: MirrorRelease) -> Path:
    partial = _filesystem_path(_confined_child(
        root, ".update-work", "mirror-downloads", channel, f"{release.tag}-{release.sha256}.zip.part",
    ))
    partial.parent.mkdir(parents=True, exist_ok=True)
    for old_partial in partial.parent.glob("*.zip.part"):
        if old_partial != partial:
            try:
                old_partial.unlink(missing_ok=True)
            except OSError:
                LOG.warning("phase=mirror_partial_cleanup_deferred path=%s", old_partial)
    return partial


class _MirrorDownloadInterrupted(MirrorError):
    pass


def _download_from_mirror(
    client: MirrorClient, release: MirrorRelease, destination: Path, partial: Path,
    *, progress: Callable[[int, int], None] | None = None,
    on_wait: Callable[[int | None], None] | None = None,
    on_start: Callable[[int, int], None] | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> Path:
    def waiting(ahead: int | None) -> None:
        LOG.info("phase=mirror_queue_wait ahead=%s", ahead)
        if on_wait is not None:
            on_wait(ahead)

    LOG.info("phase=download asset=%s", release.filename)
    for attempt in range(MIRROR_DOWNLOAD_ATTEMPTS):
        if check_cancelled is not None:
            check_cancelled()
        offset = partial.stat().st_size if partial.exists() else 0
        if offset > release.size:
            partial.unlink()
            offset = 0
        if offset == release.size:
            break
        downloaded = offset
        try:
            with client.stream(
                release, offset=offset, on_wait=waiting, timeout=60, check_cancelled=check_cancelled,
            ) as (response, start):
                downloaded = start
                LOG.info("phase=mirror_download_started tag=%s offset=%s size=%s", release.tag, start, release.size)
                if on_start is not None:
                    on_start(start, release.size)
                if progress is not None:
                    progress(downloaded, release.size)
                with partial.open("ab" if start else "wb") as handle:
                    while downloaded < release.size:
                        if check_cancelled is not None:
                            check_cancelled()
                        remaining = release.size - downloaded
                        try:
                            chunk = response.read(min(1024 * 1024, remaining))
                        except (OSError, *NETWORK_ERRORS) as exc:
                            raise _MirrorDownloadInterrupted(type(exc).__name__) from None
                        if not chunk:
                            raise _MirrorDownloadInterrupted("unexpected_eof")
                        if len(chunk) > remaining:
                            raise MirrorError("VPS 安装包大小与索引不符")
                        downloaded += handle.write(chunk)
                        if progress is not None:
                            progress(downloaded, release.size)
        except _MirrorDownloadInterrupted as exc:
            LOG.warning("phase=mirror_download_interrupted tag=%s attempt=%s received=%s size=%s reason=%s",
                        release.tag, attempt + 1, downloaded, release.size, exc)
            if attempt + 1 == MIRROR_DOWNLOAD_ATTEMPTS:
                raise
            time.sleep(0.5 * (attempt + 1))
        else:
            break

    digest = hashlib.sha256()
    with partial.open("rb") as handle:
        while True:
            if check_cancelled is not None:
                check_cancelled()
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    if digest.hexdigest() != release.sha256:
        partial.unlink()
        raise AssetVerificationError(f"SHA-256 verification failed for {release.filename}")
    if progress is not None:
        progress(release.size, release.size)
    if check_cancelled is not None:
        check_cancelled()
    filesystem_destination = _filesystem_path(destination)
    filesystem_destination.parent.mkdir(parents=True, exist_ok=True)
    os.replace(partial, filesystem_destination)
    return destination


def _report_github_fallback() -> None:
    LOG.info("phase=github_fallback source=vps")


def stage_full_package(
    root: Path, work: Path, stage: Path, release: LatestRelease, route: UpdateRoute,
    *, progress: Callable[[int, int], None] | None = None,
    on_mirror_wait: Callable[[int | None], None] | None = None,
    on_mirror_start: Callable[[int, int], None] | None = None,
    on_verified: Callable[[], None] | None = None,
    check_cancelled: Callable[[], None] | None = None, opener: Callable[..., Any] | None = None,
) -> None:
    """Verify a CPU ZIP and place its contents into fresh staging under work."""
    if check_cancelled is not None:
        check_cancelled()
    require_channel_tag(release.tag, route.channel)
    asset = select_asset(release, f"AuraResonance-{release.tag}-win-x64-cpu.zip", exact=True)

    root = _resolve_path(root)
    work, stage = (Path(os.path.abspath(_plain_path(path))) for path in (work, stage))
    try:
        work_parts = work.relative_to(root / ".update-work").parts
        stage_parts = stage.relative_to(work).parts
    except ValueError as exc:
        raise UpdateError("整包暂存路径不在安装目录的更新工作目录内") from exc
    if not work_parts or not stage_parts:
        raise UpdateError("整包下载和解压需要独立的工作及暂存目录")
    work = _confined_child(root, ".update-work", *work_parts)
    stage = _confined_child(work, *stage_parts)
    archive = _confined_child(work, asset.name)
    staged_path = _filesystem_path(stage, recursive=True)
    if stage.is_relative_to(archive) or os.path.lexists(staged_path):
        raise UpdateError("整包暂存目录必须是新的目录")

    previous_step: tuple[int, int] | None = None

    def report(done: int, total: int | None) -> None:
        nonlocal previous_step
        total = -1 if total is None else total
        step = (total, done * 100 // total if total > 0 else done // DOWNLOAD_PROGRESS_BYTES)
        if progress is not None and step != previous_step:
            previous_step = step
            progress(done, total)

    report_progress = report if progress is not None else None
    use_mirror = route.using_mirror
    if not use_mirror:
        try:
            _download_and_verify(
                asset, archive, release.checksums, opener=opener, progress=report_progress,
                check_cancelled=check_cancelled,
            )
        except (GitHubUnavailable, AssetVerificationError) as exc:
            LOG.warning("phase=github_download_failed reason=%s", type(exc).__name__)
            use_mirror = True
    if use_mirror:
        if check_cancelled is not None:
            check_cancelled()
        _report_github_fallback()
        mirror, mirrored = route.mirror_for(release, purpose="full")
        if check_cancelled is not None:
            check_cancelled()
        partial = _mirror_partial_path(root, route.channel, mirrored)
        try:
            _download_from_mirror(
                mirror, mirrored, archive, partial, progress=report_progress,
                on_wait=on_mirror_wait, on_start=on_mirror_start, check_cancelled=check_cancelled,
            )
        except (MirrorError, AssetVerificationError) as exc:
            LOG.warning("phase=mirror_download_failed reason=%s", type(exc).__name__)
            raise BothSourcesUnavailable("下载或校验所选版本的 CPU 完整包") from None

    if on_verified is not None:
        on_verified()
    unpack = _confined_child(work, f"unpack-{uuid.uuid4().hex}")
    try:
        extract_release_archive(archive, unpack, expected_top_level=archive.stem, check_cancelled=check_cancelled)
        validate_staged_release(unpack, tag=release.tag, profile="cpu")
        if check_cancelled is not None:
            check_cancelled()
        staged_path.parent.mkdir(parents=True, exist_ok=True)
        _promote_staging_tree(unpack, staged_path, check_cancelled=check_cancelled)
    except (Exception, KeyboardInterrupt):
        shutil.rmtree(_filesystem_path(unpack, recursive=True), ignore_errors=True)
        raise
    LOG.info("phase=staged tag=%s", release.tag)


def _promote_staging_tree(source: Path, target: Path, *, check_cancelled=None) -> None:
    # Windows can briefly deny a directory rename immediately after extraction.
    # Keep the verified tree private and never replace an existing staging path.
    for attempt in range(5):
        try:
            os.rename(_filesystem_path(source, recursive=True), target)
            return
        except PermissionError as error:
            if getattr(error, "winerror", None) not in (5, 32, 33) or attempt == 4 or target.exists():
                raise
            if check_cancelled is not None:
                check_cancelled()
            time.sleep(0.1 * (attempt + 1))


def snapshot_staged_release(
    stage: Path, *, check_cancelled: Callable[[], None] | None = None,
) -> dict[str, dict[str, str]]:
    """Capture managed file hashes before an updater waits for apply approval."""
    hashes = {}
    for name in MANAGED_PATHS:
        if check_cancelled is not None:
            check_cancelled()
        hashes[name] = _tree_hash(_confined_child(stage, name))
    if check_cancelled is not None:
        check_cancelled()
    return hashes


@contextmanager
def update_lock(root: Path):
    """An OS-owned lock survives stale files but is released on process exit."""
    import msvcrt
    lock_path = _filesystem_path(_confined_child(root, ".update-work", "update.lock"))
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as stream:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise UpdateError("此安装目录已有更新正在进行，请等待其完成") from exc
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def perform_update(
    root: Path,
    *,
    channel: UpdateChannel = "stable",
    opener: Callable[..., Any] | None = None,
    update_method: UpdateMethod = "full",
    report_status: Callable[[str, str], None] | None = None,
) -> bool:
    root = _resolve_path(root)
    with update_lock(root):
        _cleanup_idle_helpers(root)
        transactions = _filesystem_path(_confined_child(root, ".update-work", "transactions"), recursive=True)
        pending = any(_load_json(p).get("status") in {"installing", "rolling_back", "rollback_failed"}
                      for p in transactions.glob("*/transaction.json"))
        if pending:
            terminate_installed_processes(root)
        if recover_pending_updates(root):
            raise UpdateError("已恢复上次中断的更新，请重新运行更新器检查新版")
        return _perform_update_locked(
            root, channel=channel, opener=opener, update_method=update_method,
            report_status=report_status if report_status is not None else _write_console_line,
        )


def _perform_update_locked(
    root: Path, *, channel: UpdateChannel, opener: Callable[..., Any] | None,
    update_method: UpdateMethod = "full",
    report_status: Callable[[str, str], None] | None = None,
) -> bool:
    if update_method not in ("full", "incremental"):
        raise UpdateError("更新方式无效")
    current_tag, profile = load_installed_release(root)
    LOG.info("phase=check_version installed=%s profile=%s channel=%s method=%s",
             current_tag, profile, channel, update_method)
    route = UpdateRoute(channel, opener=opener)
    release = route.latest(purpose=update_method)
    selected_tag = release.tag
    if not is_newer_release(current_tag, selected_tag, channel):
        LOG.info("phase=already_current latest=%s", selected_tag)
        return False
    if update_method == "incremental" and release.sidecar_sha256 is None:
        raise UpdateError("所选版本没有增量文件索引，请重新运行更新器并选择完整包（--update-method full）")

    work = _confined_child(root, ".update-work", "downloads", uuid.uuid4().hex)
    stage = work / "staging"
    expected_hashes = None
    progress_label, ascii_progress_label = (
        ("完整包下载", "Full package download") if update_method == "full" else ("增量下载", "Incremental download")
    )
    reported_percent = 0
    reported_byte_step = 0

    def progress(done: int, total: int) -> None:
        nonlocal reported_percent, reported_byte_step
        if report_status is None:
            return
        if total > 0:
            percent = done * 100 // total
            if percent >= reported_percent + 10 or (percent == 100 and reported_percent != 100):
                reported_percent = percent
                report_status(f"{progress_label} {percent}%", f"{ascii_progress_label} {percent}%")
        else:
            byte_step = done // DOWNLOAD_PROGRESS_BYTES
            if byte_step > reported_byte_step:
                reported_byte_step = byte_step
                report_status(f"{progress_label} {done:,} 字节", f"{ascii_progress_label} {done:,} bytes")

    def mirror_waiting(ahead: int | None) -> None:
        if report_status is None:
            return
        if ahead is None:
            report_status("VPS 下载队列已满，正在等待入队。", "The VPS queue is full. Waiting to join.")
        else:
            report_status(
                f"下载排队中，前面还有 {ahead} 位。按 Ctrl+C 取消。",
                f"Waiting to download. {ahead} ahead. Press Ctrl+C to cancel.",
            )

    def mirror_started(offset: int, total: int) -> None:
        nonlocal reported_percent
        if report_status is None:
            return
        reported_percent = offset * 100 // total
        if offset:
            report_status(
                f"正在从 VPS 续传 {selected_tag}（{reported_percent}%）……",
                f"Resuming {selected_tag} from the VPS at {reported_percent}%...",
            )
        else:
            report_status(f"正在从 VPS 下载 {selected_tag}……", f"Downloading {selected_tag} from the VPS...")

    def before_install() -> None:
        route.latest(expected=release, purpose=update_method)
        LOG.info("phase=ready_to_install tag=%s method=%s", selected_tag, update_method)
        if report_status is not None:
            report_status("正在安装更新……", "Installing the update...")
        terminate_installed_processes(root)

    def download_verified() -> None:
        if report_status is not None:
            report_status("下载校验通过，正在解压更新包……", "Download verified. Extracting the update...")

    try:
        if update_method == "full":
            if report_status is not None and not route.using_mirror:
                report_status("正在从 GitHub 下载更新包……", "Downloading the update from GitHub...")
            progress_output = _console_download_progress() if report_status is _write_console_line else nullcontext(progress)
            with progress_output as report:
                stage_full_package(
                    root, work, stage, release, route, opener=opener, progress=report,
                    on_mirror_wait=mirror_waiting, on_mirror_start=mirror_started, on_verified=download_verified,
                )
        else:
            from updater.delta_files import stage_delta

            def mirror_provider() -> tuple[MirrorClient, MirrorRelease]:
                mirror = route.mirror_for(release, purpose="incremental")
                _report_github_fallback()
                return mirror

            expected_hashes = stage_delta(
                root, stage, release, progress,
                mirror_provider=mirror_provider, prefer_mirror=route.using_mirror,
            )

        validate_staged_release(stage, tag=selected_tag, profile=profile)
        install_staged_release(stage, root, before_install=before_install, expected_hashes=expected_hashes)
    finally:
        try:
            cleanup = _confined_child(root, ".update-work", "downloads", work.name)
            shutil.rmtree(_filesystem_path(cleanup, recursive=True))
        except FileNotFoundError:
            pass
        except (OSError, UpdateError):
            LOG.warning("phase=staging_cleanup_deferred path=%s", work)
    return True


def self_check() -> None:
    if parse_version("v1.2.3") != (1, 2, 3):
        raise UpdateError("Version parser self-check failed")
    if "更新.exe" not in MANAGED_PATHS or any(
        p in MANAGED_PATHS
        for p in ("gui-settings.ini", "gui-settings-layout-v2.ini", "logs", "user-data")
    ):
        raise UpdateError("Portable-data preservation self-check failed")


def _launch_helper(
    root: Path, *, channel: UpdateChannel = "stable", update_method: UpdateMethod = "full",
) -> None:
    # Start a standalone copy before downloading or modifying anything. Only
    # the helper acquires the install lock, so there is no lock handoff gap.
    directory = _confined_child(root, ".update-work", "helpers", uuid.uuid4().hex)
    _filesystem_path(directory).mkdir(parents=True)
    helper = directory / "AuraUpdateHelper.exe"
    try:
        shutil.copy2(_filesystem_path(Path(sys.executable)), _filesystem_path(helper))
    except (Exception, KeyboardInterrupt):
        shutil.rmtree(_filesystem_path(directory, recursive=True), ignore_errors=True)
        raise
    env = os.environ.copy()
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    env["TEMP"] = env["TMP"] = env["TMPDIR"] = str(directory)
    from packages.aura_core.observability.logging.coordinator import (
        close_session, make_resume_descriptor, session_environment, start_session,
    )
    from packages.aura_core.observability.logging.stream_capture import install_capture, uninstall_capture
    LOG.info("phase=helper_staged channel=%s method=%s path=%s", channel, update_method, helper)
    descriptor = make_resume_descriptor()
    env.update(session_environment(descriptor))
    # Transfer file ownership before spawning. The original executable must
    # exit so the staged helper can replace it; it cannot remain a collector.
    uninstall_capture()
    close_session()
    try:
        subprocess.Popen(
            [str(helper), "--apply-root", str(root), "--channel", channel, "--update-method", update_method],
            cwd=root, env=env, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0), close_fds=True,
        )
    except Exception:
        shutil.rmtree(_filesystem_path(directory, recursive=True), ignore_errors=True)
        start_session(descriptor["log_root"], descriptor=descriptor, cleanup=False, role="updater")
        install_capture(native_stderr=True, capture_stdout=False)
        raise


def _cleanup_idle_helpers(root: Path) -> None:
    helpers = _confined_child(root, ".update-work", "helpers")
    active = {_normalize_windows_path(path) for _, path in _iter_windows_process_paths()}
    active.add(_normalize_windows_path(sys.executable))
    for directory in _filesystem_path(helpers, recursive=True).glob("*"):
        try:
            directory = _filesystem_path(_confined_child(helpers, directory.name), recursive=True)
            if not directory.is_dir():
                continue
            # A newly launched starter may still be copying its helper before
            # it appears in the process list. Never race that handoff.
            if time.time() - directory.stat().st_mtime < 86400:
                continue
            if _normalize_windows_path(directory / "AuraUpdateHelper.exe") not in active:
                shutil.rmtree(directory)
        except Exception:
            LOG.warning("phase=helper_cleanup_deferred path=%s", directory)


def _wait_for_updater_exit(root: Path) -> None:
    # A onefile app has a bootloader parent as well as the Python process.
    # Wait for all processes using the original executable, not just one PID.
    original = _normalize_windows_path(root / "更新.exe")
    deadline = time.monotonic() + 30
    while any(_normalize_windows_path(path) == original for _, path in _iter_windows_process_paths()):
        if time.monotonic() >= deadline:
            raise UpdateError("原更新器仍在运行，请关闭其他更新窗口后重试")
        time.sleep(0.2)


def _setup_log(root: Path, *, resume: bool = False) -> Path:
    from packages.aura_core.config.loader import get_config_value
    from packages.aura_core.observability.logging.coordinator import get_current_log_path, start_session
    from packages.aura_core.observability.logging.log_session import resolve_log_root
    from packages.aura_core.observability.logging.stream_capture import install_capture
    log_root = resolve_log_root(root, os.environ.get("AURA_LOG_ROOT") or get_config_value(
        "logging.log_dir", "logs", base_path=str(root),
    ))
    start_session(log_root, cleanup=not resume,
                  descriptor=None if resume else {}, role="updater")
    install_capture(native_stderr=True, capture_stdout=False)
    LOG.setLevel(logging.INFO)
    return Path(get_current_log_path())


def _write_console_line(message: str, ascii_fallback: str) -> None:
    LOG.info("[UpdaterStatus] %s", message)
    try:
        sys.stdout.write(message + "\n")
    except UnicodeEncodeError:
        sys.stdout.write(ascii_fallback + "\n")
    sys.stdout.flush()


@contextmanager
def _console_download_progress():
    stream = sys.stdout
    interactive = stream.isatty()
    next_frame = 0.0
    next_log_percent = 10
    displayed = False

    def report(received: int, total: int | None) -> None:
        nonlocal next_frame, next_log_percent, displayed
        if total is not None and total <= 0:
            total = None
        now = time.monotonic()
        if displayed and now < next_frame and (total is None or received < total):
            return
        next_frame = now + (0.2 if interactive else 3.0)
        received_mib = received / (1024 * 1024)
        if total is None:
            line = f"Downloaded {received_mib:.1f} MiB"
        else:
            percent = min(100, received * 100 // total)
            filled = percent * 24 // 100
            bar = "#" * filled + "-" * (24 - filled)
            line = f"[{bar}] {percent:3d}%  {received_mib:.1f} / {total / (1024 * 1024):.1f} MiB"
            if percent >= next_log_percent:
                LOG.info("phase=download_progress received=%s total=%s percent=%s", received, total, percent)
                next_log_percent = (percent // 10 + 1) * 10
        stream.write(f"\r{line}" if interactive else f"{line}\n")
        displayed = True
        if interactive and total is not None and received >= total:
            stream.write("\n")
            displayed = False
        stream.flush()

    try:
        yield report
    finally:
        if displayed and interactive:
            stream.write("\n")
            stream.flush()


def _describe_error(error: BaseException) -> tuple[str, str]:
    details = str(error).strip() or "没有提供错误详情"
    name = type(error).__name__
    message = f"失败原因：{name}: {details}"
    ascii_details = details.encode("ascii", "backslashreplace").decode("ascii")
    return message, f"Failure reason: {name}: {ascii_details}"


def _wait_for_enter_after_failure() -> None:
    try:
        interactive = bool(sys.stdin and sys.stdin.isatty())
    except (AttributeError, OSError):
        interactive = False
    if not interactive:
        return
    _write_console_line("按回车键关闭窗口。", "Press Enter to close this window.")
    try:
        sys.stdin.readline()
    except (EOFError, OSError):
        return


def _report_failure(error: BaseException, *, wait_for_enter: bool) -> None:
    message, fallback = _describe_error(error)
    _write_console_line(message, fallback)
    _write_console_line(
        FAILURE_MESSAGE,
        "Update failed. Please download the latest release from GitHub Releases.",
    )
    if wait_for_enter:
        _wait_for_enter_after_failure()


def choose_update_channel(
    *, include_method: bool = False,
) -> UpdateChannel | tuple[UpdateChannel, UpdateMethod] | None:
    import tkinter as tk
    from tkinter import ttk

    window = tk.Tk()
    window.withdraw()
    window.title("Aura 更新")
    window.resizable(False, False)
    channel = tk.StringVar(master=window, value="stable")
    method = tk.StringVar(master=window, value="full") if include_method else None
    selection: UpdateChannel | tuple[UpdateChannel, UpdateMethod] | None = None

    def confirm(_event: object = None) -> None:
        nonlocal selection
        selected_channel: UpdateChannel = "experimental" if channel.get() == "experimental" else "stable"
        if method is None:
            selection = selected_channel
        else:
            selected_method: UpdateMethod = "incremental" if method.get() == "incremental" else "full"
            selection = (selected_channel, selected_method)
        window.destroy()

    content = ttk.Frame(window, padding=20)
    content.grid(sticky="nsew")
    ttk.Label(content, text="选择更新通道").grid(sticky="w", pady=(0, 12))
    ttk.Radiobutton(content, text="正式版（推荐）", variable=channel, value="stable").grid(sticky="w")
    ttk.Radiobutton(content, text="测试版（-E.编号）", variable=channel, value="experimental").grid(
        sticky="w", pady=(8, 0),
    )
    ttk.Label(content, text="测试版可提前体验新功能，可能不稳定。").grid(sticky="w", pady=(6, 16))

    if method is not None:
        ttk.Label(content, text="选择更新方式").grid(sticky="w", pady=(0, 12))
        ttk.Radiobutton(content, text="完整包更新", variable=method, value="full").grid(sticky="w")
        ttk.Radiobutton(content, text="增量更新", variable=method, value="incremental").grid(
            sticky="w", pady=(8, 16),
        )

    buttons = ttk.Frame(content)
    buttons.grid(sticky="e")
    cancel_button = ttk.Button(buttons, text="取消", command=window.destroy)
    cancel_button.grid(row=0, column=0, padx=(0, 8))
    cancel_button.bind("<Return>", lambda _event: window.destroy())
    continue_button = ttk.Button(buttons, text="继续", command=confirm)
    continue_button.grid(row=0, column=1)
    continue_button.bind("<Return>", confirm)
    window.bind("<Escape>", lambda _event: window.destroy())

    window.update_idletasks()
    x = max(0, (window.winfo_screenwidth() - window.winfo_reqwidth()) // 2)
    y = max(0, (window.winfo_screenheight() - window.winfo_reqheight()) // 2)
    window.geometry(f"+{x}+{y}")
    window.deiconify()
    continue_button.focus_set()
    window.mainloop()
    return selection


def main(
    argv: list[str] | None = None,
    *, channel_picker: Callable[[], UpdateChannel | tuple[UpdateChannel, UpdateMethod] | None] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description="Aura 独立更新器")
    parser.add_argument("--self-check", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--apply-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--channel", choices=CHANNEL_LABELS, help="指定更新通道并跳过选择窗口")
    parser.add_argument("--update-method", choices=("full", "incremental"), help="指定更新方式并跳过选择窗口")
    parser.add_argument("--desktop-mode", choices=("check", "update"), help=argparse.SUPPRESS)
    parser.add_argument("--target-tag", help=argparse.SUPPRESS)
    parser.add_argument("--parent-pid", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--expected-tag", help=argparse.SUPPRESS)
    parser.add_argument("--expected-channel", help=argparse.SUPPRESS)
    parser.add_argument("--expected-cpu-sha256", help=argparse.SUPPRESS)
    parser.add_argument("--expected-sidecar-sha256", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.desktop_mode != "update" and any(value is not None for value in (
        args.expected_tag, args.expected_channel, args.expected_cpu_sha256, args.expected_sidecar_sha256,
    )):
        parser.error("Expected release identity arguments require --desktop-mode update")
    if args.desktop_mode:
        from updater.desktop_update import run_desktop_update

        if args.desktop_mode == "check":
            return run_desktop_update(args.desktop_mode, args.apply_root, args.channel, args.target_tag, args.parent_pid)
        return run_desktop_update(
            args.desktop_mode, args.apply_root, args.channel, args.target_tag, args.parent_pid,
            expected_tag=args.expected_tag, expected_channel=args.expected_channel,
            expected_cpu_sha256=args.expected_cpu_sha256, expected_sidecar_sha256=args.expected_sidecar_sha256,
            update_method=args.update_method or "incremental",
        )
    if args.target_tag is not None or args.parent_pid is not None:
        parser.error("--target-tag and --parent-pid require --desktop-mode")
    if args.self_check:
        check_logging = bool(str(os.environ.get("AURA_LOG_ROOT") or "").strip())
        try:
            if check_logging:
                from packages.aura_core.observability.logging.coordinator import flush
                log_path = _setup_log(application_root())
            self_check()
            if check_logging:
                marker = f"[Updater] phase=self_check pid={os.getpid()}"
                LOG.info(marker)
                if not flush() or marker not in log_path.read_text(encoding="utf-8"):
                    raise UpdateError("Unified updater log self-check failed")
            _write_console_line("更新器自检通过。", "Aura updater self-check passed.")
            return 0
        except Exception as exc:
            if check_logging:
                LOG.exception("phase=self_check_failed")
            _report_failure(exc, wait_for_enter=False)
            return 1
        finally:
            if check_logging:
                from packages.aura_core.observability.logging.coordinator import close_session
                from packages.aura_core.observability.logging.stream_capture import uninstall_capture
                uninstall_capture()
                close_session()

    root = _resolve_path(args.apply_root) if args.apply_root else application_root()
    log_path = None
    try:
        channel = args.channel or "stable"
        update_method = args.update_method
        if args.channel is None and update_method is None and args.apply_root is None and channel_picker is not None:
            selection = channel_picker()
            if selection is None:
                return 0
            if isinstance(selection, tuple):
                channel, update_method = selection
            else:
                channel = selection
        method_option = {} if update_method is None else {"update_method": update_method}
        log_path = _setup_log(root, resume=bool(args.apply_root))
        if getattr(sys, "frozen", False) and args.apply_root is None:
            _launch_helper(root, channel=channel, **method_option)
            return 0
        if args.apply_root:
            _wait_for_updater_exit(root)
        _write_console_line(f"正在检查最新{CHANNEL_LABELS[channel]}……", f"Checking the {channel} channel...")
        try:
            updated = perform_update(root, channel=channel, report_status=_write_console_line, **method_option)
        except NoChannelRelease:
            _write_console_line("所选通道暂时没有可用版本。", "No release is currently available on the selected channel.")
        else:
            if updated:
                _write_console_line("更新完成。", "Update completed.")
            else:
                _write_console_line("所选通道没有比当前版本更新的版本。", "No newer release on the selected channel.")
        if args.apply_root:
            _wait_for_enter_after_failure()
        return 0
    except KeyboardInterrupt:
        _write_console_line("已取消更新。", "Update cancelled.")
        return 130
    except Exception as exc:
        LOG.exception("phase=failed")
        if log_path:
            _write_console_line(f"更新日志：{log_path}", f"Update log: {log_path}")
        _report_failure(exc, wait_for_enter=True)
        return 1
    finally:
        from packages.aura_core.observability.logging.coordinator import close_session
        from packages.aura_core.observability.logging.stream_capture import uninstall_capture
        uninstall_capture()
        close_session()


if __name__ == "__main__":
    raise SystemExit(main(channel_picker=lambda: choose_update_channel(include_method=True)))
