"""Desktop contracts remain readable by shipped QSettings clients and work without Qt."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from packages.resonance_desktop.config_repository import PORTABLE_SETTINGS_FILENAME
from packages.resonance_desktop.hotkeys import validate_hotkeys
from packages.resonance_desktop.portable_settings import PortableSettings
from packages.resonance_desktop_host.settings import Settings


def test_desktop_contracts_import_with_qt_and_external_plans_blocked():
    code = '''
import importlib, importlib.abc, pkgutil, sys
class NoGuiOrPlan(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in {"PySide6", "shiboken6", "plans"} or name.startswith("packages.resonance_gui"):
            raise AssertionError(name)
sys.meta_path.insert(0, NoGuiOrPlan())
import packages.resonance_desktop as desktop
for module in pkgutil.iter_modules(desktop.__path__, desktop.__name__ + "."):
    importlib.import_module(module.name)
from packages.resonance_desktop_host import settings, tasks
'''
    subprocess.run([sys.executable, "-B", "-c", code], check=True, timeout=45)


def test_read_legacy_qsettings_and_preserve_opaque_unknown_values(tmp_path):
    # Raw bytes from Qt 6 IniFormat, including an opaque binary value and a nested Unicode key.
    ini = tmp_path / PORTABLE_SETTINGS_FILENAME
    content = (
        '[game]\r\nexecutable_path=C:\\\\游戏\\\\客户端.exe\r\nlaunch_if_not_running=false\r\n'
        '[workflow]\r\ntask_order="trade,battle,close"\r\n'
        '[execution]\r\nhotkeys_json="{\\"start\\": \\"Ctrl++\\", \\"stop\\": \\"F8\\"}"\r\n'
        '[foreign]\r\n; keep the original bytes\r\nother\\%U4E2D=@ByteArray(\\x0\\xff)\r\n'
        '[player_data]\r\ninputs_json="{\\"stages\\":[\\"profile\\"]}"\r\n'
    ).encode()
    ini.write_bytes(content)
    host = Settings(tmp_path)
    assert host.get("game")["executable_path"] == r"C:\游戏\客户端.exe"
    assert host.get("game")["launch_if_not_running"] is False
    assert host.get("settings")["hotkeys"] == {"start": "Ctrl++", "stop": "F8"}
    assert "characters" in host.get("tools", "player_data")["stages"]
    assert host.get("trade_preview")["fatigue_budget"] == 700
    assert ini.read_bytes() == content
    host.save("settings", {"hotkeys": {"start": "Alt+F7", "stop": "Ctrl+F8"}, "history_limit": 87})
    assert b"; keep the original bytes\r\nother\\%U4E2D=@ByteArray(\\x0\\xff)\r\n" in ini.read_bytes()
    saved = Settings(tmp_path).get("settings")
    assert saved["history_limit"] == 87
    assert saved["hotkeys"] == {"start": "Alt+F7", "stop": "Ctrl+F8"}


def test_real_old_qt_and_new_reader_roundtrip_when_legacy_client_available(tmp_path):
    pytest.importorskip("PySide6.QtCore")
    path = tmp_path / PORTABLE_SETTINGS_FILENAME
    # Fresh Qt processes have no in-process QSettings cache hiding encoding errors.
    script = '''
import json, sys
from PySide6.QtCore import QSettings
q = QSettings(sys.argv[1], QSettings.Format.IniFormat)
data = json.loads(sys.argv[3])
if sys.argv[2] == "write":
    for k,v in data.items():
        q.setValue(k,v)
    q.sync()
else:
    for k,v in data.items():
        assert q.value(k)==v, (k,q.value(k),v)
assert q.status()==QSettings.Status.NoError
'''
    values = {"nested/物料/站点": ' 货,柜;="台" ', "game/executable_path": "C:\\游戏\\客户端.exe",
              "execution/hotkeys_json": json.dumps({"start": "Ctrl++"}, ensure_ascii=False),
              "General/at": "@test", "notes/line": "a\nb\tc", "names": ["一", "二"]}
    run = lambda mode, data: subprocess.run(
        [sys.executable, "-B", "-c", script, str(path), mode, json.dumps(data)], check=True, timeout=30)
    run("write", values)
    storage = PortableSettings(path)
    for key, value in values.items():
        assert storage.value(key) == value
    values.update({"General/at": "@new", "nested/分组/值": ' 文,号;" \n', "flags/enabled":"true", "numbers/n":"42"})
    with storage.transaction():
        for key, value in values.items():
            storage.setValue(key, value)
    run("read", values)


def test_merges_fresh_values_when_two_instances_save(tmp_path):
    path = tmp_path / PORTABLE_SETTINGS_FILENAME
    one, two = PortableSettings(path), PortableSettings(path)
    one.setValue("a/first", "new")
    two.setValue("b/second", "second")
    one.sync()
    two.sync()
    one.sync()
    assert (one.value("a/first"), one.value("b/second")) == ("new", "second")


def test_multi_section_save_failure_keeps_file_and_cached_values(tmp_path, monkeypatch):
    host = Settings(tmp_path)
    host.save("settings", {"history_limit": 25})
    path = tmp_path / PORTABLE_SETTINGS_FILENAME
    before = path.read_bytes()
    def fail(_source, _target):
        raise PermissionError("locked")
    monkeypatch.setattr("packages.resonance_desktop.portable_settings.os.replace", fail)
    with pytest.raises(OSError):
        host.save("settings", {"history_limit": 40, "hotkeys":{"start":"Ctrl+F8","stop":"F7"}})
    assert path.read_bytes() == before
    assert host.get("settings")["history_limit"] == 25
    assert host.get("settings")["hotkeys"] == {"start": "", "stop": ""}
    assert not list(tmp_path.glob("*.tmp"))
    monkeypatch.undo()
    assert host.save("settings", {"hotkeys": {"start":"Ctrl+F8","stop":"F7"}})["hotkeys"]["stop"] == "F7"


def test_overlapping_process_writes_retain_each_process_keys(tmp_path):
    import time

    script = '''
import sys, time
from pathlib import Path
from packages.resonance_desktop.portable_settings import PortableSettings, Status
root, name = Path(sys.argv[1]), sys.argv[2]
storage = PortableSettings(root / "gui-settings-layout-v2.ini")
storage.setValue("workflow/" + name, name)
(root / (name + ".ready")).touch()
deadline = time.monotonic() + 15
while not (root / "go").exists() and time.monotonic() < deadline:
    time.sleep(.01)
storage.sync()
assert storage.status() == Status.NoError
'''
    procs = [subprocess.Popen([sys.executable, "-B", "-c", script, str(tmp_path), key])
             for key in ("first", "second")]
    try:
        limit = time.monotonic() + 15
        while len(list(tmp_path.glob("*.ready"))) < 2:
            assert time.monotonic() < limit
            time.sleep(.02)
        (tmp_path / "go").touch()
        for proc in procs:
            assert proc.wait(timeout=20) == 0
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    storage = PortableSettings(tmp_path / PORTABLE_SETTINGS_FILENAME)
    assert [storage.value("workflow/" + k) for k in ("first", "second")] == ["first", "second"]


@pytest.mark.parametrize(("first","second"), [("Ctrl++","Ctrl+Shift+="),("Return","Enter"),("Shift+Tab","Backtab")])
def test_shortcuts_compare_physical_keys(first, second):
    with pytest.raises(ValueError, match="不能相同"):
        validate_hotkeys(first,second)
