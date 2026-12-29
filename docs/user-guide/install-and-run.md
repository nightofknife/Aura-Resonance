# Install and Run

## From Source

```powershell
.\scripts\setup_dev_environment.ps1 -VisionProvider cpu
.\scripts\run_cli.ps1 gui resonance
```

`setup_dev_environment.ps1` creates the repository-local `.venv`, installs the
Python runtime and test dependencies, and runs the development preflight. Install the .NET 10 SDK and PowerShell 7 to launch the WPF desktop from source. Use
`-VisionProvider cuda` on a CUDA 13-capable development machine, or
`-VisionProvider none` when no OCR/YOLO runtime is needed.

## CLI Examples

```powershell
.\scripts\run_cli.ps1 games --all
.\scripts\run_cli.ps1 tasks resonance_pc
```

日常启动请使用根目录的 `AuraResonanceGui.exe`。v1.12.2 用户可以运行原安装目录中的 `更新.exe`，选择「正式版」直接升级到 v1.13.0。正式版 CPU 包在 `runtime/AuraResonanceRuntime.exe` 保留同一启动器的副本，供旧更新器校验和旧快捷方式启动 WPF。测试版请使用根目录入口。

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
