# Install and Run

## From Source

```powershell
.\scripts\setup_dev_environment.ps1 -VisionProvider cpu
.\scripts\run_cli.ps1 tasks resonance
.\scripts\run_cli.ps1 tasks resonance_pc
.\scripts\run_cli.ps1 gui resonance
```

`setup_dev_environment.ps1` creates the repository-local `.venv`, installs the
Python runtime and test dependencies, and runs the development preflight. Install the .NET 10 SDK and PowerShell 7 to launch the WPF desktop from source. Use
`-VisionProvider cuda` on a CUDA 13-capable development machine, or
`-VisionProvider none` when no OCR/YOLO runtime is needed.

## CLI Examples

```powershell
.\scripts\run_cli.ps1 tasks resonance
.\scripts\run_cli.ps1 run resonance tasks:market_data.yaml:market_data_get_latest --timeout-sec 120
.\scripts\run_cli.ps1 run resonance tasks:auto_battle_input_preview.yaml:auto_battle_input_preview --inputs '{"jobs":[{"route_id":"gp.action_summary.global_supply.savior","difficulty":1}],"stop_on_failure":true}'
```

E.10 起，请将指向 `runtime/AuraResonanceRuntime.exe` 的旧快捷方式改为安装目录下的 `AuraResonanceGui.exe`。E.8 及更早版本首次检查更新会收到 E.9，启动 E.9 后再检查一次即可继续升级。

## Release Layout

```text
AuraResonanceGui.exe
runtime/
  aura.exe
  AuraActionWorker.exe
  AuraDesktopHost.exe
  wpf/Aura.Wpf.exe
plans/
  aura_base/
  resonance_pc/
models/
  ocr/
  yolo/
run.ps1
config.yaml
更新.exe
BUILD-INFO.txt
BUILD-INFO.json
```

Use the root `AuraResonanceGui.exe` for the desktop workflow. Use `run.ps1` for CLI commands inside a release bundle.
