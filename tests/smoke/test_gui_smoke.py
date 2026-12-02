"""Exercise the source CLI and both portable WPF launch paths without starting a game."""

from pathlib import Path
import os
import shutil
import subprocess
import sys
import time

from click.testing import CliRunner
import pytest

import cli


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(sys.platform != "win32", reason="WPF is a Windows frontend")
def test_source_cli_uses_the_current_python_for_wpf(monkeypatch):
    calls = []
    monkeypatch.setattr(shutil, "which", lambda name: "pwsh.exe")
    monkeypatch.setattr(subprocess, "run", lambda args, cwd: calls.append((args, cwd)) or subprocess.CompletedProcess(args, 0))
    result = CliRunner().invoke(cli.gui_resonance_command)
    assert result.exit_code == 0, result.output
    assert calls == [(["pwsh.exe", "-NoProfile", "-File", str(ROOT / "scripts/run_wpf.ps1"),
                       "-Python", sys.executable], ROOT)]


@pytest.mark.skipif(sys.platform != "win32", reason="Portable launchers use the Windows .NET Framework")
def test_packaged_launchers_forward_and_propagate_self_check_exit(tmp_path):
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    install = tmp_path / "安装路径 with spaces"
    wpf = install / "runtime/wpf/Aura.Wpf.exe"
    wpf.parent.mkdir(parents=True)
    launcher = install / "AuraResonanceGui.exe"
    historical = install / "runtime/AuraResonanceRuntime.exe"
    env = dict(os.environ, TEMP=str(tmp_path), TMP=str(tmp_path), TMPDIR=str(tmp_path))
    def compile_exe(source, target, *args):
        subprocess.run([str(compiler), "/nologo", "/target:winexe", "/out:" + str(target),
                        *args, str(source)], env=env, check=True, timeout=30)

    compile_exe(ROOT / "packaging/launcher/Launcher.cs", launcher, "/reference:System.Windows.Forms.dll")
    shutil.copyfile(launcher, historical)
    fake = tmp_path / "WpfProbe.cs"
    fake.write_text('''
using System;
using System.IO;
class WpfProbe {
    static int Main(string[] args) {
        File.WriteAllLines(Environment.GetEnvironmentVariable("WPF_TEST_RECORD"),
            new[] { Environment.CurrentDirectory, Environment.GetEnvironmentVariable("AURA_WPF_ROOT"), String.Join("|", args) });
        return 23;
    }
}
''', encoding="utf-8")
    compile_exe(fake, wpf)
    for index, (entry, options, expected, code) in enumerate([
        (launcher, [], [], 0),
        (launcher, ["--runtime-self-check"], ["--self-check"], 23),
        (historical, ["--self-check", '带 "引号" 的路径' + chr(92)], ["--self-check", '带 "引号" 的路径' + chr(92)], 23),
    ]):
        record = tmp_path / f"invocation-{index}.txt"
        env["WPF_TEST_RECORD"] = str(record)
        result = subprocess.run([str(entry), *options], cwd=tmp_path, env=env, timeout=30)
        assert result.returncode == code
        deadline = time.monotonic() + 5
        while not record.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert record.read_text(encoding="utf-8-sig").splitlines() == [str(install), str(install), "|".join(expected)]

