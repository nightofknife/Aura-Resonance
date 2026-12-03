"""Check the archived bridge against the release source and its native trust chain."""
import argparse
from hashlib import file_digest
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
ASSETS = Path("plans/resonance_pc/assets/input_bridge")
LOADER = "resonance_bridge_loader.exe"
LIBRARIES = ("resonance_bridge_bootstrap.dll", "resonance_bridge_host.dll")


def verify_bridge_bundle(archive: Path) -> None:
    source = ROOT / ASSETS
    expected = {path.relative_to(source).as_posix(): path for path in source.rglob("*") if path.is_file()}
    native = {name for name in expected if Path(name).suffix.lower() in {".exe", ".dll"}}
    if native != {LOADER, *LIBRARIES}:
        raise ValueError("Unexpected executable in bridge release source")
    prefix = f"{archive.stem}/{ASSETS.as_posix()}/"
    scratch = ROOT / ".pytest_tmp" / "release-bridge-check"
    scratch.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=scratch) as temp, ZipFile(archive) as package:
        seen = set()
        for member in package.infolist():
            if member.is_dir() or not member.filename.casefold().startswith(prefix.casefold()):
                continue
            name = member.filename[len(prefix):]
            if name in seen or name not in expected:
                raise ValueError(f"Unexpected bridge archive member: {name}")
            seen.add(name)
            with expected[name].open("rb") as reference, package.open(member) as content:
                if file_digest(reference, "sha256").digest() != file_digest(content, "sha256").digest():
                    raise ValueError(f"Packaged bridge differs from release source: {name}")
            if name in LIBRARIES:
                with package.open(member) as content, (Path(temp) / name).open("wb") as output:
                    shutil.copyfileobj(content, output)
        if seen != expected.keys():
            raise ValueError(f"Missing bridge files: {sorted(expected.keys() - seen)}")
        subprocess.run([str(source / LOADER), "--verify-bundle", temp], check=True, timeout=30)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    verify_bridge_bundle(parser.parse_args().archive)
