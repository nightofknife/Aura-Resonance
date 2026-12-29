"""Exercise the source CLI and the portable WPF launcher without starting a game."""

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
        var file = Environment.GetEnvironmentVariable("WPF_TEST_RECORD");
        File.WriteAllLines(file + ".tmp",
            new[] { Environment.CurrentDirectory, Environment.GetEnvironmentVariable("AURA_WPF_ROOT"), String.Join("|", args) });
        File.Move(file + ".tmp", file);
        return 23;
    }
}
''', encoding="utf-8")
    compile_exe(fake, wpf)
    for index, (entry, options, expected, code) in enumerate([
        (launcher, [], [], 0),
        (launcher, ["--runtime-self-check"], ["--self-check"], 23),
        (historical, ["--self-check"], ["--self-check"], 23),
        (launcher, ["--self-check", '带 "引号" 的路径' + chr(92)], ["--self-check", '带 "引号" 的路径' + chr(92)], 23),
    ]):
        record = tmp_path / f"invocation-{index}.txt"
        env["WPF_TEST_RECORD"] = str(record)
        result = subprocess.run([str(entry), *options], cwd=tmp_path, env=env, timeout=30)
        assert result.returncode == code
        deadline = time.monotonic() + 5
        while not record.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert record.read_text(encoding="utf-8-sig").splitlines() == [str(install), str(install), "|".join(expected)]

@pytest.mark.skipif(sys.platform != "win32", reason="WPF is a Windows frontend")
def test_wpf_self_check_exercises_desktop_host_protocol(tmp_path):
    dotnet = shutil.which("dotnet") or ROOT / ".runtime-tools/dotnet-wpf/dotnet.exe"
    if not Path(dotnet).is_file():
        pytest.skip("The .NET 10 SDK is needed for the WPF source smoke check")
    env = dict(os.environ, TEMP=str(tmp_path), TMP=str(tmp_path), TMPDIR=str(tmp_path),
               DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_NOLOGO="1")
    output = tmp_path / "build"
    subprocess.run([str(dotnet), "build", "desktop/Aura.Wpf/Aura.Wpf.csproj", "--artifacts-path",
                    str(output), "-p:NuGetAudit=false", "-v:q"], cwd=ROOT, env=env, check=True, timeout=180)
    wpf = output / "bin/Aura.Wpf/debug/Aura.Wpf.exe"
    root = tmp_path / "offline WPF"
    runtime = root / "runtime"
    plan = root / "plans/resonance_pc"
    runtime.mkdir(parents=True)
    plan.mkdir(parents=True)
    (plan / "manifest.yaml").write_text("id: fixture", encoding="utf-8")
    (root / "BUILD-INFO.json").write_text("{}", encoding="utf-8")
    trace = tmp_path / "protocol.txt"
    env.update(AURA_WPF_ROOT=str(root), AURA_SMOKE_TRACE=str(trace))
    probe = tmp_path / "Host.cs"
    probe.write_text('''
using System;
using System.Collections.Generic;
using System.IO;
using System.Web.Script.Serialization;
class Host {
    static int Main() {
        var json = new JavaScriptSerializer();
        string line;
        while ((line = Console.ReadLine()) != null) {
            var request = json.Deserialize<Dictionary<string,object>>(line);
            string command = (string)request["command"];
            File.AppendAllText(Environment.GetEnvironmentVariable("AURA_SMOKE_TRACE"), command + Environment.NewLine);
            object result;
            switch (command) {
                case "get_state": result = new {busy=false, workflow_active=false, tasks=new object[0]}; break;
                case "history": result = new {rows=new object[0]}; break;
                case "shutdown": result = new {accepted=true}; break;
                default: return 13;
            }
            Console.WriteLine(json.Serialize(new {id=request["id"],ok=true,result=result}));
            if (command=="shutdown") return 0;
        }
        return 9;
    }
}
''', encoding="utf-8")
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(compiler), "/nologo", "/target:exe", "/reference:System.Web.Extensions.dll",
                    "/out:" + str(runtime / "AuraDesktopHost.exe"), str(probe)],
                   env=env, check=True, timeout=30)
    subprocess.run([str(wpf), "--self-check"], cwd=tmp_path, env=env, timeout=30, check=True)
    commands = trace.read_text(encoding="utf-8-sig").splitlines()
    assert commands[0] == "get_state"
    assert commands[-2:] == ["history", "shutdown"]

@pytest.mark.skipif(sys.platform != "win32", reason="WPF controls require a Windows desktop")
def test_workflow_setup_progress_and_stop_through_wpf_controls(tmp_path):
    dotnet = shutil.which("dotnet") or ROOT / ".runtime-tools/dotnet-wpf/dotnet.exe"
    if not Path(dotnet).is_file():
        pytest.skip("The .NET 10 SDK is needed for the WPF controls check")
    env = dict(os.environ, TEMP=str(tmp_path), TMP=str(tmp_path), TMPDIR=str(tmp_path),
               DOTNET_CLI_HOME=str(tmp_path), DOTNET_CLI_TELEMETRY_OPTOUT="1")
    project = ROOT / "tests/smoke/DesktopParityChecks/DesktopParityChecks.csproj"
    subprocess.run([str(dotnet), "build", str(project), "--artifacts-path", str(tmp_path / "build")],
                   cwd=ROOT, env=env, check=True, timeout=180)
    entry = tmp_path / "build/bin/DesktopParityChecks/debug/DesktopParityChecks.exe"
    subprocess.run([str(entry)], cwd=ROOT, env=env, check=True, timeout=90)
