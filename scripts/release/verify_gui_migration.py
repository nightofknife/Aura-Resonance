"""Verify the complete CPU archive before uploading any of the three migration releases."""
import argparse
from hashlib import file_digest
import json
from pathlib import Path
from zipfile import ZipFile

STAGES = {"v1.12.2-E.8": (True, True), "v1.12.2-E.9": (False, True), "v1.12.2-E.10": (False, False)}
CONTRACT = Path(__file__).resolve().parents[2] / "packaging/gui-migration-bridge.json"


def verify(archive, tag, contract):
    want_qt, want_old_entry = STAGES[tag]
    top = f"AuraResonance-{tag}-win-x64-cpu/"
    prefix = contract["directory"] + "/"
    required = {"AuraResonanceGui.exe", "更新.exe", "runtime/wpf/Aura.Wpf.exe",
                "runtime/AuraDesktopHost.exe", "runtime/aura.exe"}
    if not want_qt:
        required.add("runtime/AuraActionWorker.exe")
    names, retained = set(), {}
    has_qt = False
    with ZipFile(archive) as package:
        for info in package.infolist():
            if info.is_dir():
                continue
            if not info.filename.startswith(top):
                raise ValueError(f"Unexpected archive root: {info.filename}")
            name = info.filename.removeprefix(top)
            if name.casefold() in names:
                raise ValueError(f"Duplicate archive entry: {name}")
            names.add(name.casefold())
            parts = name.casefold().split("/")
            has_qt |= bool({"pyside6", "shiboken6", "pyqt6"}.intersection(parts)) or (
                parts[-1].startswith("qt6") and parts[-1].endswith(".dll"))
            if name.startswith(prefix):
                with package.open(info) as resource:
                    retained[name.removeprefix(prefix)] = file_digest(resource, "sha256").hexdigest()
    expected = contract["sha256"]
    changed = sorted(k for k in retained.keys() | expected.keys() if retained.get(k) != expected.get(k))
    if changed:
        raise ValueError(f"Game bridge differs from {contract['source_commit']}: {changed}")
    missing = {key for key in required if key.casefold() not in names}
    old_entry = "runtime/AuraResonanceRuntime.exe".casefold()
    if missing or has_qt != want_qt or (old_entry in names) != want_old_entry:
        raise ValueError(f"Incorrect {tag} desktop layout: missing={missing}, Qt={has_qt}, old_entry={old_entry in names}")
    print(f"{tag}: matched all {len(retained)} retained bridge files, Qt={has_qt}, old entry={old_entry in names}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("tag", choices=STAGES)
    args = parser.parse_args()
    verify(args.archive, args.tag, json.loads(CONTRACT.read_text(encoding="utf-8")))
