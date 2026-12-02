from __future__ import annotations

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import subprocess
import sys
import time
from typing import Mapping
import uuid

from packages.aura_core.update_route import NoChannelRelease, UpdatePurpose, UpdateRoute, require_channel_tag
from updater import aura_updater as updater


RESULT_PATH = (".update-work", "desktop-update-result.json")
APPROVAL_TIMEOUT = 120.0
SHUTDOWN_TIMEOUT = 30_000
PENDING_STATES = {"installing", "rolling_back", "rollback_failed"}
_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")
_LEGACY_GUI_EXECUTABLE = "AuraResonanceGui.exe"
# Required self-contained WPF files in the CPU release contract, besides the executables.
_WPF_RUNTIME_FILES = (
    "Aura.Wpf.deps.json",
    "Aura.Wpf.dll",
    "Aura.Wpf.runtimeconfig.json",
    "coreclr.dll",
    "hostfxr.dll",
    "hostpolicy.dll",
    "PresentationFramework.dll",
    "wpfgfx_cor3.dll",
)


class _Cancelled(Exception):
    pass


def _emit(event: str, *, detached: bool = False, **fields: object) -> None:
    if sys.stdout is None:
        if detached:
            return
        raise updater.UpdateError("桌面更新助手需要重定向输出")
    line = json.dumps({"event": event, **fields}, ensure_ascii=False, separators=(",", ":")) + "\n"
    try:
        pending = memoryview(line.encode("utf-8", errors="backslashreplace"))
        while pending:
            written = os.write(sys.stdout.fileno(), pending)
            if not written:
                raise BrokenPipeError("Desktop update output is closed")
            pending = pending[written:]
    except (OSError, ValueError):
        if not detached:
            raise _Cancelled from None


def _source_tree(root: Path) -> bool:
    return (root / "updater" / "aura_updater.py").is_file() and (root / "packages" / "resonance_desktop").is_dir()


def _require_desktop_files(root: Path) -> Path:
    executable = updater._confined_child(root, *Path(updater.WPF_EXECUTABLE).parts)
    host = updater._confined_child(root, *Path(updater.WPF_HOST_EXECUTABLE).parts)
    for path in (executable, host):
        if not updater._filesystem_path(path).is_file():
            raise updater.UpdateError(f"缺少桌面客户端组件：{path.name}")
    return executable


def _staged_restart_target(stage: Path) -> str:
    runtime = Path(updater.WPF_EXECUTABLE).parent
    wpf_dir = updater._confined_child(stage, *runtime.parts)
    host = updater._confined_child(stage, *Path(updater.WPF_HOST_EXECUTABLE).parts)
    if os.path.lexists(updater._filesystem_path(wpf_dir)) or os.path.lexists(updater._filesystem_path(host)):
        _require_desktop_files(stage)
        for name in _WPF_RUNTIME_FILES:
            path = updater._confined_child(stage, *runtime.parts, name)
            if not updater._filesystem_path(path).is_file():
                raise updater.UpdateError(f"缺少桌面客户端组件：{name}")
        return updater.WPF_EXECUTABLE

    build_info = updater._filesystem_path(updater._confined_child(stage, "BUILD-INFO.txt"))
    for line in build_info.read_text(encoding="utf-8-sig").splitlines():
        key, _, value = line.partition("=")
        if key == "gui_runtime" and PureWindowsPath(value.strip()) == PureWindowsPath(updater.WPF_EXECUTABLE):
            raise updater.UpdateError("发布包标记为 WPF 版本，但缺少桌面客户端组件")
    return _LEGACY_GUI_EXECUTABLE


def _require_install(root: Path) -> str:
    if _source_tree(root) or os.path.lexists(updater._filesystem_path(root / ".git")):
        raise updater.UpdateError("源码工作树仅支持检查版本，请使用 CPU 便携版进行更新")
    updater._confined_child(root, "BUILD-INFO.json")
    tag, profile = updater.load_installed_release(root)
    _require_desktop_files(root)
    updater.validate_staged_release(root, tag=tag, profile=profile)
    for name in updater.MANAGED_PATHS:
        updater._confined_child(root, name)
    return tag


def _check(root: Path, channel: updater.UpdateChannel) -> None:
    try:
        current = _require_install(root)
        reason = "" if os.name == "nt" else "CPU 便携版需要在 Windows 上安装更新"
    except updater.UpdateError as exc:
        reason = str(exc)
        if _source_tree(root):
            from packages.resonance_desktop.update_checker import current_version_label

            current = current_version_label(base_path=root)
        else:
            try:
                info = updater._load_json(updater._confined_child(root, "BUILD-INFO.json"))
            except updater.UpdateError:
                current = ""
            else:
                current = str(info.get("release_label") or "").strip()
    try:
        release = UpdateRoute(channel, timeout_sec=5.0).latest()
    except NoChannelRelease:
        _emit("check", current=current, target="", available=False, installable=False, reason=reason,
              full_available=False, delta_available=False,
              cpu_sha256=None, sidecar_sha256=None)
        return
    available = updater.parse_version(current) is not None and updater.is_newer_release(current, release.tag, channel)
    sidecar_sha256 = release.sidecar_sha256
    full_available = available and not reason
    delta_available = full_available and sidecar_sha256 is not None
    if not reason and not available:
        reason = "所选通道没有比当前版本更新的版本"
    _emit("check", current=current, target=release.tag, available=available, installable=full_available, reason=reason,
          full_available=full_available, delta_available=delta_available,
          cpu_sha256=release.cpu_sha256, sidecar_sha256=sidecar_sha256)


@contextmanager
def _open_shell(pid: int, expected: Path):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    )
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel.GetExitCodeProcess.restype = wintypes.BOOL
    handle = kernel.OpenProcess(0x00100000 | 0x1000, False, pid)  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
    if not handle:
        raise updater.UpdateError("找不到发起更新的桌面客户端")
    try:
        size = wintypes.DWORD(32768)
        image = ctypes.create_unicode_buffer(size.value)
        if (not kernel.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size))
                or updater._normalize_windows_path(expected) != updater._normalize_windows_path(image.value)):
            raise updater.UpdateError("发起更新的进程不属于此安装目录的桌面客户端")
        yield kernel, handle
    finally:
        kernel.CloseHandle(handle)


class _ApprovalPipe:
    def __init__(self, kernel, shell_handle):
        import msvcrt

        self._kernel = kernel
        self._shell_handle = shell_handle
        if sys.stdin is None:
            raise updater.UpdateError("桌面更新助手需要重定向输入")
        self._fd = sys.stdin.fileno()
        msvcrt.setmode(self._fd, os.O_BINARY)
        self._pipe = msvcrt.get_osfhandle(self._fd)
        kernel.PeekNamedPipe.argtypes = (
            wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
        )
        kernel.PeekNamedPipe.restype = wintypes.BOOL

    def ensure_alive(self) -> None:
        result = self._kernel.WaitForSingleObject(self._shell_handle, 0)
        if result == 0:
            raise _Cancelled("桌面客户端已退出，更新未获授权")
        if result != 258:  # WAIT_TIMEOUT: the shell is still running.
            raise updater.UpdateError("无法确认桌面客户端的运行状态")

    def _available(self) -> int | None:
        available = wintypes.DWORD()
        if not self._kernel.PeekNamedPipe(self._pipe, None, 0, None, ctypes.byref(available), None):
            if ctypes.get_last_error() in (109, 232, 233):  # Disconnected pipe / EOF.
                return None
            raise updater.UpdateError("无法读取桌面客户端的更新授权管道")
        return available.value

    def ensure_preparing(self) -> None:
        self.ensure_alive()
        if self._available() != 0:
            raise _Cancelled("桌面客户端在更新准备完成前取消了操作")

    def await_apply(self) -> None:
        deadline = time.monotonic() + APPROVAL_TIMEOUT
        commands = (b"apply\n", b"apply\r\n")
        command = bytearray()
        shell_exited = False
        while shell_exited or time.monotonic() < deadline:
            available = self._available()
            if available:
                if len(command) + available > len(commands[-1]):
                    raise _Cancelled("更新授权指令无效")
                chunk = os.read(self._fd, available)
                if not chunk:
                    raise _Cancelled
                command.extend(chunk)
                if command in commands:
                    if self._available():
                        raise _Cancelled("更新授权指令无效")
                    return
                if not any(expected.startswith(command) for expected in commands):
                    raise _Cancelled("更新授权指令无效")
                continue
            if available is None or shell_exited:
                raise _Cancelled("桌面客户端已关闭授权管道，更新未获授权")
            try:
                self.ensure_alive()
            except _Cancelled:
                # The shell may have flushed apply between the empty peek and the exit check.
                shell_exited = True
                continue
            time.sleep(0.05)
        raise _Cancelled("等待桌面客户端授权超时")

    def await_clean_exit(self) -> None:
        result = self._kernel.WaitForSingleObject(self._shell_handle, SHUTDOWN_TIMEOUT)
        if result != 0:
            raise updater.UpdateError("未能确认桌面客户端在限定时间内退出，已取消更新")
        code = wintypes.DWORD()
        if not self._kernel.GetExitCodeProcess(self._shell_handle, ctypes.byref(code)) or code.value != 0:
            raise updater.UpdateError("桌面客户端没有正常退出，已取消更新")


def _verify_helper(root: Path) -> None:
    helper = updater._resolve_path(Path(sys.executable))
    name = helper.parent.name
    try:
        identity = uuid.UUID(name)
    except ValueError:
        identity = None
    if (not getattr(sys, "frozen", False) or identity is None or name.lower() not in (identity.hex, str(identity))
            or helper != updater._confined_child(root, ".update-work", "helpers", name, "AuraUpdateHelper.exe")):
        raise updater.UpdateError("请通过桌面客户端启动此安装目录的更新助手")
    with updater._filesystem_path(helper).open("rb") as copy, updater._filesystem_path(root / "更新.exe").open("rb") as original:
        if hashlib.file_digest(copy, "sha256").digest() != hashlib.file_digest(original, "sha256").digest():
            raise updater.UpdateError("桌面更新助手已过期，请重新检查更新")


def _has_pending_transaction(root: Path) -> bool:
    transactions = updater._filesystem_path(updater._confined_child(root, ".update-work", "transactions"), recursive=True)
    return any(
        updater._load_json(updater._confined_child(root, ".update-work", "transactions", journal.parent.name,
                                                    "transaction.json")).get("status") in PENDING_STATES
        for journal in transactions.glob("*/transaction.json")
    )


def _require_closed_processes(root: Path) -> None:
    relative_paths = (*updater.MANAGED_PROCESS_PATHS, "更新.exe")
    names = {Path(path).name.casefold() for path in relative_paths}
    targets = {updater._normalize_windows_path(root / path) for path in relative_paths}
    for pid, image in updater._iter_windows_process_paths(strict_names=names):
        if Path(image).name.casefold() in names and updater._normalize_windows_path(image) in targets:
            raise updater.UpdateError(f"{Path(image).name}（PID {pid}）仍在运行，请关闭后重试")


def _require_idle_files(root: Path) -> None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
        wintypes.DWORD, wintypes.HANDLE,
    )
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    invalid = ctypes.c_void_p(-1).value
    paths = [updater._filesystem_path(updater._confined_child(root, name), recursive=True)
             for name in updater.MANAGED_PATHS]
    while paths:
        path = paths.pop()
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise updater.UpdateError(f"更新文件不能包含重解析点：{path.name}")
        # Request DELETE access with all sharing enabled to detect handles that would block a rename.
        handle = kernel.CreateFileW(str(path), 0x10000, 0x7, None, 3, 0x02200000, None)
        if handle == invalid:
            raise updater.UpdateError(f"无法替换 {path.name}，请关闭占用文件的程序后重试（系统错误 {ctypes.get_last_error()}）")
        kernel.CloseHandle(handle)
        if stat.S_ISDIR(info.st_mode):
            paths.extend(path.iterdir())


def _record_result(root: Path, target: str, error: str) -> None:
    path = updater._confined_child(root, *RESULT_PATH)
    updater._confined_child(root, *RESULT_PATH[:-1], path.with_suffix(".tmp").name)
    updater._journal_write(path, {"event": "error" if error else "complete", "target": target, "message": error})


def _restart(root: Path, target: str) -> None:
    executable = updater._confined_child(root, *Path(target).parts)
    if not updater._filesystem_path(executable).is_file():
        raise updater.UpdateError(f"缺少桌面客户端组件：{executable.name}")
    image = updater._normalize_windows_path(executable)
    for _, path in updater._iter_windows_process_paths(strict_names=(executable.name,)):
        if Path(path).name.casefold() == executable.name.casefold() and updater._normalize_windows_path(path) == image:
            return
    _require_closed_processes(root)
    # A PyInstaller parent changes the Windows DLL directory for its own bundle.
    ctypes.windll.kernel32.SetDllDirectoryW(None)
    env = os.environ.copy()
    env["AURA_BASE_PATH"] = str(root)
    if target == updater.WPF_EXECUTABLE:
        env["AURA_WPF_ROOT"] = str(root)
    else:
        env.pop("AURA_WPF_ROOT", None)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    subprocess.Popen(
        [str(updater._filesystem_path(executable))],
        cwd=updater._filesystem_path(root),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


def _update(
    root: Path, channel: updater.UpdateChannel, tag: str, pid: int, *,
    update_method: UpdatePurpose, expected_cpu_sha256: str, expected_sidecar_sha256: str | None,
) -> int:
    if os.name != "nt":
        raise updater.UpdateError("CPU 便携版需要在 Windows 上安装更新")
    require_channel_tag(tag, channel)
    current = _require_install(root)
    executable = _require_desktop_files(root)
    error = ""
    with _open_shell(pid, executable) as (kernel, shell):
        approval = _ApprovalPipe(kernel, shell)
        approval.ensure_preparing()
        with updater.update_lock(root):
            _verify_helper(root)
            updater._cleanup_idle_helpers(root)
            if _require_install(root) != current:
                raise updater.UpdateError("已安装版本发生变化，请重新检查更新")
            if _has_pending_transaction(root):
                raise updater.UpdateError("检测到中断的更新，请退出桌面客户端后运行独立更新器恢复")
            if not updater.is_newer_release(current, tag, channel):
                raise updater.UpdateError("目标版本没有比当前版本更新，请重新检查更新")
            route = UpdateRoute(channel, timeout_sec=5.0)
            release = route.pinned(tag, purpose=update_method)
            if (
                release.tag != tag or release.cpu_sha256 != expected_cpu_sha256
                or (update_method == "incremental" and release.sidecar_sha256 != expected_sidecar_sha256)
            ):
                raise updater.UpdateError("目标版本或发布清单与检查结果不一致，请重新检查更新")
            approval.ensure_preparing()
            route.latest(expected=release, purpose=update_method)

            work = updater._confined_child(root, ".update-work", "downloads", uuid.uuid4().hex)
            stage = work / "staging"
            next_full_progress = 0.0
            last_full_progress: tuple[int, int] | None = None

            def progress(done: int, total: int) -> None:
                nonlocal next_full_progress, last_full_progress
                approval.ensure_preparing()
                if update_method == "full":
                    # Zero represents an unknown total in the WPF progress protocol.
                    total = max(total, 0)
                    if (done, total) == last_full_progress:
                        return
                    now = time.monotonic()
                    finished = total > 0 and done == total
                    if now < next_full_progress and not finished:
                        return
                    next_full_progress = now + 0.25
                    last_full_progress = done, total
                _emit("progress", done=done, total=total)

            def mirror_provider() -> tuple[updater.MirrorClient, updater.MirrorRelease]:
                approval.ensure_preparing()
                return route.mirror_for(release, purpose="incremental")

            def before_install() -> None:
                _require_closed_processes(root)
                _require_idle_files(root)
                _require_closed_processes(root)
                if updater.recover_pending_updates(root):
                    raise updater.UpdateError("已恢复上次中断的更新，请重新检查版本")
                if _require_install(root) != current:
                    raise updater.UpdateError("已安装版本发生变化，请重新检查更新")

            try:
                approval.ensure_preparing()
                expected_hashes: Mapping[str, Mapping[str, str]]
                if update_method == "full":
                    updater.stage_full_package(
                        root, work, stage, release, route, progress=progress, check_cancelled=approval.ensure_preparing,
                    )
                    expected_hashes = updater.snapshot_staged_release(stage, check_cancelled=approval.ensure_preparing)
                else:
                    from updater.delta_files import stage_delta

                    expected_hashes = stage_delta(
                        root, stage, release, progress, check_cancelled=approval.ensure_preparing,
                        mirror_provider=mirror_provider, prefer_mirror=route.using_mirror,
                    )
                updater.validate_staged_release(stage, tag=tag, profile="cpu")
                staged_restart_target = _staged_restart_target(stage)
                approval.ensure_preparing()
                route.latest(expected=release, purpose=update_method)
                approval.ensure_preparing()
                _emit("ready", target=tag)
                approval.await_apply()
                _emit("accepted", detached=True, target=tag)
                clean_exit = False
                restart_target = updater.WPF_EXECUTABLE
                try:
                    approval.await_clean_exit()
                    clean_exit = True
                    _require_closed_processes(root)
                    updater.install_staged_release(
                        stage, root, before_install=before_install, expected_hashes=expected_hashes,
                    )
                    restart_target = staged_restart_target
                except (Exception, KeyboardInterrupt) as exc:
                    error = _error_message(exc)
                try:
                    _record_result(root, tag, error)
                except (OSError, updater.UpdateError) as exc:
                    if error:
                        error = f"{error}\n无法保存更新结果：{exc}"
                if clean_exit:
                    try:
                        if _has_pending_transaction(root):
                            raise updater.UpdateError("恢复所需的文件已保留，请运行独立更新器恢复")
                        if restart_target == _LEGACY_GUI_EXECUTABLE:
                            updater.validate_staged_release(root, tag=tag, profile="cpu")
                        else:
                            _require_install(root)
                        _restart(root, restart_target)
                    except (Exception, KeyboardInterrupt) as exc:
                        error = f"{error}\n无法重新启动桌面客户端：{exc}".strip()
                        try:
                            _record_result(root, tag, error)
                        except (OSError, updater.UpdateError):
                            pass
            finally:
                try:
                    cleanup = updater._confined_child(root, ".update-work", "downloads", work.name)
                    shutil.rmtree(updater._filesystem_path(cleanup, recursive=True), ignore_errors=True)
                except (OSError, updater.UpdateError):
                    pass

    if error:
        ctypes.windll.user32.MessageBoxW(None, error, "Aura 桌面更新", 0x00010010)
        _emit("error", detached=True, message=error)
        return 1
    _emit("complete", detached=True, target=tag)
    return 0


def _error_message(error: BaseException) -> str:
    if isinstance(error, updater.NETWORK_ERRORS):
        return "无法下载更新，请检查网络连接后重试"
    return f"桌面更新失败：{str(error).strip() or type(error).__name__}"


def run_desktop_update(
    mode: str, root: Path | None, channel: updater.UpdateChannel | None,
    target_tag: str | None, parent_pid: int | None, *,
    expected_tag: str | None = None, expected_channel: str | None = None,
    expected_cpu_sha256: str | None = None, expected_sidecar_sha256: str | None = None,
    update_method: UpdatePurpose = "incremental",
) -> int:
    try:
        if os.name == "nt" and sys.stdout is not None:
            import msvcrt

            msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
        if root is None or channel is None:
            raise updater.UpdateError("桌面更新需要指定安装目录及更新通道")
        root = updater._resolve_path(root)
        if mode == "check":
            _check(root, channel)
            return 0
        if update_method not in ("full", "incremental"):
            raise updater.UpdateError("更新方式无效，请选择完整包或增量更新")
        if target_tag is None or parent_pid is None or not 0 < parent_pid <= 0xFFFFFFFF:
            raise updater.UpdateError("桌面更新需要选定目标版本并提供桌面客户端的进程 ID")
        if (
            expected_tag != target_tag or expected_channel != channel
            or expected_cpu_sha256 is None or _SHA256_RE.fullmatch(expected_cpu_sha256) is None
        ):
            raise updater.UpdateError("缺少与所选版本及更新通道匹配的有效校验值，请重新检查更新")
        sidecar_sha256 = None
        if update_method == "incremental":
            if expected_sidecar_sha256 is None or _SHA256_RE.fullmatch(expected_sidecar_sha256) is None:
                raise updater.UpdateError("缺少有效的增量文件索引校验值，请重新检查更新")
            sidecar_sha256 = expected_sidecar_sha256.lower()
        return _update(
            root, channel, target_tag, parent_pid, update_method=update_method,
            expected_cpu_sha256=expected_cpu_sha256.lower(), expected_sidecar_sha256=sidecar_sha256,
        )
    except (_Cancelled, KeyboardInterrupt) as exc:
        _emit("cancelled", detached=True, message=str(exc) or "已取消桌面更新")
        return 0
    except Exception as exc:
        _emit("error", detached=True, message=_error_message(exc))
        return 1
