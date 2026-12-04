# Test layers

The repository separates tests by the kind of guarantee they provide:

- `contracts/`: static architecture and release-policy invariants. Update these
  deliberately when the corresponding design decision changes.
- `unit/`: deterministic business, GUI-state, and algorithm behavior. Prefer
  public inputs and observable outputs over private helper names or source text.
- `smoke/`: minimal startup, discovery, runner, GUI self-check, and filesystem
  compatibility checks. These answer whether the source runtime can operate.

Packaged executable smoke checks remain in `scripts/release/validate_release.py`
and run after PyInstaller assembly. GitHub Actions runs a small source suite from
`.github/workflows/release.yml` on pull requests, pushes to `main`, and releases.
It covers runner startup and task execution, Unicode paths, input target identity,
freight purchases, Deep Dive events, commission dispatch, and update recovery.
Use `scope=ci` and `test_scope=full` to run every source test in Actions, or run
`python -m pytest tests -q --basetemp .pytest_tmp/full` from the repository root.

Test doubles for framework services should implement the public interface they
stand in for. Exercise rejected inputs at the boundary that accepts them and
use inputs that can reach downstream helpers. Keep separate cases for distinct
failure modes. Check related outputs from the same execution together and use
representative inputs when they exercise the same path.

### Freight tree in the Windows status page

From the repository root with the project Python environment and .NET 10, the
following replays both the completed run and a failure on the second cup through
the WPF status page. The fixture supplies offline game I/O.

```powershell
$tempDir = (New-Item -ItemType Directory -Force .pytest_tmp/freight-tree-check/temp).FullName
$env:TEMP = $env:TMP = $env:TMPDIR = $tempDir
$traces = '.pytest_tmp/freight-tree-check/protocol'
python -m pytest -q tests/unit/test_freight_desktop_progress.py --basetemp=$traces
$success = (Get-ChildItem $traces -Recurse -Filter runner.jsonl).FullName
$failure = (Get-ChildItem $traces -Recurse -Filter failure.jsonl).FullName
dotnet run --project tests/smoke/FreightProgressTreeChecks -- $success $failure --screenshots .pytest_tmp/freight-tree-check/screenshots
```

With FFmpeg on PATH, the same WPF harness can record two focused clips from
the successful offline trace. The first follows market refresh into planning.
The second follows recruitment, departure and passenger settlement. The
recorder feeds the original packets in order and holds selected receipts long
enough to read. Both MP4 and looping GIF preserve the camera animation.

```powershell
dotnet run --project tests/smoke/FreightProgressTreeChecks -- --record $success .pytest_tmp/freight-ergonomics/media
```

Use the entrance replay to see child steps unfold from their parent. This saves
a short GIF and MP4, along with the per-frame opacity and position samples in
the adjacent recording-frames directory.

```powershell
dotnet run --project tests/smoke/FreightProgressTreeChecks -- --record-reveal $success .pytest_tmp/freight-reveal/media
```
