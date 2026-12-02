import hashlib
from zipfile import ZipFile

import pytest

from scripts.release.verify_gui_migration import STAGES, verify


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("fault", ["", "missing", "changed", "extra", "layout", "qt"])
def test_migration_guards_complete_archive(tmp_path, stage, fault):
    qt, old = STAGES[stage]
    paths = {"AuraResonanceGui.exe", "更新.exe", "runtime/wpf/Aura.Wpf.exe", "runtime/aura.exe",
             "runtime/AuraDesktopHost.exe", "runtime/AuraActionWorker.exe"}
    if qt != (fault == "qt"):
        paths.add("runtime/_internal/PySide6/Qt6Core.dll")
    if old != (fault == "layout"):
        paths.add("runtime/AuraResonanceRuntime.exe")
    contract = {"source_commit": "example", "directory": "retained",
                "sha256": {"one": hashlib.sha256(b"original").hexdigest()}}
    archive = tmp_path / "test.zip"
    root = f"AuraResonance-{stage}-win-x64-cpu/"
    with ZipFile(archive, "w") as package:
        for path in paths:
            package.writestr(root + path, b"fixture")
        if fault != "missing":
            package.writestr(root + "retained/one", b"changed" if fault == "changed" else b"original")
        if fault == "extra":
            package.writestr(root + "retained/added", b"extra")
    if fault:
        with pytest.raises(ValueError):
            verify(archive, stage, contract)
    else:
        verify(archive, stage, contract)
