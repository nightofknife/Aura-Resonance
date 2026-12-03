"""Validate the shipped DLL pair without starting a game or loading any DLL."""

import os
import shutil
import subprocess

import pytest

from plans.resonance_pc.src.bridge.native_bundle import ASSETS, BOOTSTRAP_DLL, HOST_DLL


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows native verifier")


def verify(directory):
    return subprocess.run([str(ASSETS / "resonance_bridge_loader.exe"), "--verify-bundle", str(directory)],
                          capture_output=True, text=True, timeout=15)


def test_approved_dlls_work_from_relocated_directory(tmp_path):
    moved = tmp_path / "带 空格的目录"
    moved.mkdir()
    for name in (BOOTSTRAP_DLL, HOST_DLL):
        shutil.copyfile(ASSETS / name, moved / name)
    result = verify(moved)
    assert result.returncode == 0 and "verified_project_bridge" in result.stdout, result.stderr


@pytest.mark.parametrize("name", [BOOTSTRAP_DLL, HOST_DLL])
@pytest.mark.parametrize("change", ["same_name", "one_byte", "swapped", "missing"])
def test_refuse_foreign_changed_swapped_or_missing_dll(tmp_path, name, change):
    other = HOST_DLL if name == BOOTSTRAP_DLL else BOOTSTRAP_DLL
    shutil.copyfile(ASSETS / other, tmp_path / other)
    candidate = tmp_path / name
    if change == "same_name":
        candidate.write_bytes(b"inert verification fixture")
    elif change == "one_byte":
        data = bytearray((ASSETS / name).read_bytes())
        data[-1] ^= 1
        candidate.write_bytes(data)
    elif change == "swapped":
        shutil.copyfile(ASSETS / other, candidate)
    result = verify(tmp_path)
    assert result.returncode != 0 and "verified_project_bridge" not in result.stdout
