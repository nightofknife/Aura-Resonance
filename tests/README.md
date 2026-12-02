# Test layers

The repository separates tests by the kind of guarantee they provide:

- `contracts/`: static architecture and release-policy invariants. Update these
  deliberately when the corresponding design decision changes.
- `unit/`: deterministic business, GUI-state, and algorithm behavior. Prefer
  public inputs and observable outputs over private helper names or source text.
- `smoke/`: minimal startup, discovery, runner, GUI self-check, and filesystem
  compatibility checks. These answer whether the source runtime can operate.

Packaged executable smoke checks remain in `scripts/release/validate_release.py`
and run after PyInstaller assembly. GitHub Actions uses
`.github/ci-test-groups.json` to select the affected contract and behavior tests
plus basic source smoke for mapped changes. Formal releases run every source
suite. Experimental releases can reuse successful source CI from the same
`main` commit. Each release also requires the packaged checks to pass.

Test doubles for framework services should implement the public interface they
stand in for. Avoid assertions on raw workflow source or private implementation
details unless that exact structure is the documented contract.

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
