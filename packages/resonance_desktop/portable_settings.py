"""Portable UTF-8 INI storage compatible with the desktop console's QSettings file."""

from __future__ import annotations

from contextlib import contextmanager
from enum import IntEnum
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import Any, Protocol


class Status(IntEnum):
    NoError = 0
    AccessError = 1
    FormatError = 2


class SettingsStorage(Protocol):
    def value(self, key: str, default: Any = None) -> Any: ...
    def contains(self, key: str) -> bool: ...
    def setValue(self, key: str, value: Any) -> None: ...
    def remove(self, key: str) -> None: ...
    def sync(self) -> None: ...
    def status(self) -> Any: ...
    def fileName(self) -> str: ...


_DELETE = object()
_KEY_ESCAPE = re.compile(r"%U([0-9a-fA-F]{4})|%([0-9a-fA-F]{2})")
_ESCAPES = {"0": "\0", "a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r",
            "t": "\t", "v": "\v", "\\": "\\", '"': '"', "'": "'"}
_ENCODE = {v: "\\" + k for k, v in _ESCAPES.items() if k != "'"}


def _name(raw: str) -> str:
    text = _KEY_ESCAPE.sub(lambda m: chr(int(m[1] or m[2], 16)), raw.replace("\\", "/"))
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")


def _key(text: str) -> str:
    chars = []
    data = text.encode("utf-16-le", "surrogatepass")
    for i in range(0, len(data), 2):
        code = data[i] | data[i + 1] << 8
        char = chr(code)
        if char == "/":
            chars.append("\\")
        elif char.isascii() and (char.isalnum() or char in "_.-"):
            chars.append(char)
        else:
            chars.append(f"%{code:02X}" if code < 256 else f"%U{code:04X}")
    return "".join(chars)


def _string(value: str) -> str:
    if value.startswith("@@"):
        return value[1:]
    if value.startswith("@String(") and value.endswith(")"):
        return value[8:-1]
    return value


def _value(raw: str) -> Any:
    if raw == "@Invalid()":
        return None
    values, chars, spaces = [], [], []
    quoted, index = False, 0
    while index < len(raw):
        char = raw[index]
        index += 1
        if not quoted and char in " \t":
            if chars:
                spaces.append(char)
            continue
        if not quoted and char in ",;":
            if char == ";":
                break
            values.append(_string("".join(chars)))
            chars, spaces = [], []
            continue
        chars.extend(spaces)
        spaces.clear()
        if char == '"':
            quoted = not quoted
            continue
        if char == "\\" and index < len(raw):
            escape = raw[index]
            index += 1
            if escape == "x":
                digits = re.match(r"[a-fA-F0-9]{1,4}", raw[index:])
                if digits:
                    chars.append(chr(int(digits[0], 16)))
                    index += len(digits[0])
            elif escape in _ESCAPES:
                chars.append(_ESCAPES[escape])
            continue
        chars.append(char)
    last = _string("".join(chars))
    return [*values, last] if values else last


def _encode(value: Any) -> str:
    if value is None:
        return "@Invalid()"
    if isinstance(value, (list, tuple)):
        return ", ".join(_encode(v) for v in value)
    if isinstance(value, bool):
        return str(value).lower()
    raw = str(value)
    if "\0" in raw:
        raw = f"@String({raw})"
    elif raw.startswith("@"):
        raw = "@" + raw
    encoded = "".join(_ENCODE.get(c, c) for c in raw)
    if raw != raw.strip() or any(c in raw for c in ',;='):
        return f'"{encoded}"'
    return encoded


class _Document:
    """Keep comments, unknown keys and opaque Qt variant values byte-for-byte."""

    def __init__(self, path: Path):
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            data = b""
        self.bom = data.startswith(b"\xef\xbb\xbf")
        text = data.decode("utf-8-sig")
        self.newline = "\r\n" if "\r\n" in text or not text else "\n"
        self.lines = text.splitlines(keepends=True)
        self.entries: dict[str, list[int]] = {}
        self.groups: dict[str, int] = {}
        self.values: dict[str, str] = {}
        group = ""
        for index, line in enumerate(self.lines):
            field = line.strip()
            if not field or field.startswith((";", "#")):
                continue
            if field.startswith("[") and field.endswith("]"):
                name = field[1:-1]
                group = "" if name == "General" else _name(name.removeprefix("%") if name == "%General" else name)
                self.groups[group] = index
            elif "=" in line:
                name, raw = line.split("=", 1)
                key = ((group + "/") if group else "") + _name(name.strip())
                self.entries.setdefault(key, []).append(index)
                self.values[key] = raw.strip()
            else:
                raise ValueError("无效的 INI 配置行")

    def update(self, pending: dict[str, Any]) -> bytes:
        insertions: dict[str, list[str]] = {}
        for key, value in pending.items():
            group, sep, name = key.partition("/")
            if not sep:
                group, name = "", key
            line = f"{_key(name)}={_encode(value)}{self.newline}" if value is not _DELETE else ""
            indices = self.entries.get(key)
            if indices:
                for index in indices[:-1]:
                    self.lines[index] = ""
                self.lines[indices[-1]] = line
            elif line:
                insertions.setdefault(group, []).append(line)
        for group, index in sorted(self.groups.items(), key=lambda item: -item[1]):
            if group in insertions:
                self.lines[index] = self.lines[index].rstrip("\r\n") + self.newline
                self.lines[index+1:index+1] = insertions.pop(group)
        text = "".join(self.lines)
        for group, lines in insertions.items():
            if text and not text.endswith(("\n", "\r")):
                text += self.newline
            title = "%General" if group == "General" else _key(group) if group else "General"
            text += (self.newline if text else "") + f"[{title}]{self.newline}" + "".join(lines)
        return text.encode("utf-8-sig" if self.bom else "utf-8")


@contextmanager
def _writer(path: Path):
    # Both desktop clients use this lock. OS releases it if a writer exits.
    with path.with_suffix(path.suffix + ".writer-lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


class PortableSettings:
    def __init__(self, path: Path):
        self.path = path
        self._pending: dict[str, Any] = {}
        self._values: dict[str, Any] = {}
        self._status = Status.NoError
        self._batched = False
        self.sync()

    def fileName(self) -> str:
        return str(self.path)

    def status(self) -> Status:
        return self._status

    def value(self, key: str, default: Any = None) -> Any:
        value = self._pending.get(key, self._values.get(key, _DELETE))
        return default if value is _DELETE else value

    def contains(self, key: str) -> bool:
        return self.value(key, _DELETE) is not _DELETE

    def setValue(self, key: str, value: Any) -> None:
        self._pending[key] = value

    def remove(self, key: str) -> None:
        self._pending[key] = _DELETE

    def _write(self, data: bytes) -> None:
        mode = stat.S_IMODE(self.path.stat().st_mode) if self.path.exists() else None
        if mode is not None and not mode & 0o222:
            raise PermissionError(f"配置文件只读：{self.path}")
        staged = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp", delete=False) as f:
                staged = Path(f.name)
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            if mode is not None:
                os.chmod(staged, mode)
            os.replace(staged, self.path)
        finally:
            if staged is not None and staged.exists():
                os.chmod(staged, stat.S_IWRITE | stat.S_IREAD)
                staged.unlink()

    def sync(self) -> None:
        if self._batched:
            return
        try:
            if self._pending:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with _writer(self.path):
                    doc = _Document(self.path)
                    self._write(doc.update(self._pending))
                    self._values = {k: _value(v) for k, v in doc.values.items()}
                    for key, value in self._pending.items():
                        if value is _DELETE:
                            self._values.pop(key, None)
                        else:
                            self._values[key] = value
                    self._pending.clear()
            else:
                self._values = {k: _value(v) for k, v in _Document(self.path).values.items()}
            self._status = Status.NoError
        except OSError:
            self._status = Status.AccessError
        except (UnicodeError, ValueError):
            self._status = Status.FormatError

    @contextmanager
    def transaction(self):
        previous = self._pending.copy()
        self._status = Status.NoError
        self._batched = True
        try:
            yield
            self._batched = False
            self.sync()
            if self._status != Status.NoError:
                raise OSError(f"配置保存失败：{self.path}")
        except BaseException:
            self._pending = previous
            raise
        finally:
            self._batched = False
