# Validation and Release

## Plan Validation

```powershell
python -m packages.aura_core.cli.package_cli check plans/resonance
python -m packages.aura_core.cli.package_cli validate plans/resonance
python tools\plan_doctor.py --plan resonance

python -m packages.aura_core.cli.package_cli check plans/resonance_pc
python -m packages.aura_core.cli.package_cli validate plans/resonance_pc
python tools\plan_doctor.py --plan resonance_pc
```

## Project Smoke Tests

所有测试、验证、冒烟检查和打包检查都必须从仓库根目录运行，测试产生的临时文件、
缓存、截图、日志和其他产物也必须保存在当前仓库内。禁止把系统临时目录、桌面、
其他 checkout 或外部项目目录作为测试工作目录。

`pytest.ini` 将默认临时目录设为 `.pytest_tmp`。显式指定 `tests/smoke`
可以运行源码冒烟，覆盖计划发现、Runner 执行、桌面入口及 Unicode 路径。
完整游戏流程仍需实机验证。隔离运行时可把 `--basetemp` 设为 `.pytest_tmp/<scope>`。

```powershell
New-Item -ItemType Directory -Force -Path .pytest_tmp | Out-Null
python -m pytest tests\smoke -q --basetemp .pytest_tmp\smoke
```

非 pytest 工具如果会调用操作系统临时目录，运行前必须把临时环境变量指向仓库内的
专用目录，例如：

```powershell
$testTemp = Join-Path $PWD ".pytest_tmp\manual"
New-Item -ItemType Directory -Force -Path $testTemp | Out-Null
$env:TEMP = $testTemp
$env:TMP = $testTemp
$env:TMPDIR = $testTemp
```

日常验证应使用 `.\.venv\Scripts\python.exe`，不要从历史 `.venv-*` 或
`.runtime-*` 目录中挑选解释器。

## CLI Smoke

```powershell
.\scripts\run_cli.ps1 games --all
.\scripts\run_cli.ps1 tasks resonance
.\scripts\run_cli.ps1 tasks resonance_pc
```

## 发布版本号

本轮包含 WPF、货运求解器与增量更新的 CPU 包全部通过测试版通道发布。编号及升级步骤见[CPU 客户端分步升级](integrated-upgrade-rollout.md)。

- 源码中的应用版本使用 `vX.X.X`，例如 `v1.12.1`。同一基础版本的测试包沿用该源码版本。
- 正式包、Git 标签和 GitHub Release 标题使用 `vX.X.X`。测试包使用 `vX.X.X-E.N`，其中 `N` 是不带前导零的正整数。
- 测试版以最新正式版为基础，编号从 1 开始递增。例如 `v1.12.1-E.2` 之后发布 `v1.12.1-E.3`，切换到新的正式版本后重新从 `E.1` 开始。
- GitHub Release 标题与标签完全一致。功能说明写在发布说明里，平台和构建类型按打包约定写在附件名里。例如 `AuraResonance-v1.12.1-E.3-win-x64-cpu.zip`。
- 编号测试版以 GitHub 预发布形式进入测试版更新通道，正式版通道继续指向正式版本。

## Release Smoke

PR、`main` 推送和版本标签默认运行同一组源码检查。CI 核对已生成的计划清单，
并运行启动与任务执行、目标窗口识别、货运采购、深潜事件、委托派遣和更新回滚等核心用例。
手动选择 `scope=ci` 和 `test_scope=full` 可以运行全量源码测试，包含需 OCR 模型的离线回放。

版本标签和手动 `scope=full` 的 CPU 打包与源码 CI 并行。每份 CPU 包执行冻结运行时、
GUI、更新器和 ZIP 检查。发布作业下载产物后核对 SHA-256，再上传到 GitHub Release。
预演打包时可选择 `scope=full` 和 `publish_release=false`。

更新器优先使用 GitHub 检查所选通道和下载更新。GitHub 源不可用时，
更新器会尝试对应通道的 VPS 镜像。GitHub 沿用系统默认信任和代理。

启用 VPS 镜像时，将 HTTPS 站点地址保存在仓库的 Actions secret
`AURA_UPDATE_VPS_URL` 中。允许发布的构建会将地址编码到 `更新.exe` 的资源里。
使用专用 CA 时，把 CA 的公开 PEM 证书保存为 Actions secret `AURA_UPDATE_VPS_CA_PEM`。
更新器直连 VPS，并仅在这条连接使用专用 CA。
本地构建或试跑可通过同名环境变量指定地址。没有配置地址的构建直接使用 GitHub。
地址编码用于避免源码扫描，发行包中仍可还原该地址。

VPS 上用 `python -m scripts.release.serve_update_mirror` 启动下载服务。
正式版和测试版分别读取镜像目录中的 `channels/stable.json` 和
`channels/experimental.json`。索引保留 CPU ZIP 的 `tag`、`size`（字节）和
`sha256`。两个通道使用同一个服务进程，安装包通过下载队列交付。
ZIP 可以用 HTTP `Range` 和 `If-Range` 下载指定字节段或断点续传，
校验标识 `ETag` 基于 ZIP 的 SHA-256。

用 `python -m scripts.release.sync_update_mirror --mirror <镜像目录>` 同步两个通道。
同步从该版本的 GitHub `SHA256SUMS.txt` 取 CPU ZIP 的校验值。如果同一清单列出
`AuraResonance-<tag>-win-x64-cpu.files.json.gz`，同步也按清单校验这份文件索引。
每个通道分别同步，确认要发布的文件可用后才原子替换该通道索引。
文件索引随对应版本一起公布。只有 CPU ZIP 的历史版本仍可通过镜像整包更新。

本地打包统一从高层入口开始，它会按 profile 创建并复用隔离的发布环境：

```powershell
.\scripts\package_release.ps1 -Profile cpu -ReleaseLabel local
.\scripts\package_release.ps1 -Profile gpu -ReleaseLabel local
.\scripts\package_release.ps1 -Profile all -ReleaseLabel local
```

`build_release.ps1` 是内部目录构建器，不应作为本地或 CI 的发行入口。

```powershell
pwsh -NoProfile -File <release>\run.ps1 games --all
pwsh -NoProfile -File <release>\run.ps1 tasks resonance
pwsh -NoProfile -File <release>\run.ps1 tasks resonance_pc
pwsh -NoProfile -File <release>\run.ps1 doctor --ocr --ocr-provider cpu
& <release>\runtime\AuraResonanceRuntime.exe --self-check
& <release>\更新.exe --self-check
```

The root launcher opens `runtime\wpf\Aura.Wpf.exe`. The historical `runtime\AuraResonanceRuntime.exe` path forwards to the same desktop for older updaters.
