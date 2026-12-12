"""Exercise the production publication step with an in-memory gh command."""
import base64
import json
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(("active", "candidate", "expected"), [
    ({"tag": "v1.12.2-E.9"}, "v1.12.2-E.10",
     {"tag": "v1.12.2-E.9", "current_tag": "v1.12.2-E.10"}),
    ({"tag": "v1.12.2-E.9", "current_tag": "v1.12.2-E.11"}, "v1.12.2-E.10", None),
    ({"tag": "v1.12.2-E.8"}, "v1.12.2-E.10", "reject"),
    ({"tag": "v1.12.2-E.25"}, "v1.12.2-E.26", {"tag": "v1.12.2-E.26"}),
    ({"tag": "v1.12.2-E.26"}, "v1.12.2-E.25", None),
    ({"tag": "v1.12.2-E.9", "current_tag": "v1.12.2-E.25"}, "v1.12.2-E.26",
     {"tag": "v1.12.2-E.9", "current_tag": "v1.12.2-E.26"}),
])
def test_channel_publication_preserves_the_compatibility_target(tmp_path, active, candidate, expected):
    shell = shutil.which("pwsh")
    if not shell:
        pytest.skip("pwsh is required to exercise the Windows release job")
    workflow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text("utf-8"))
    production = next(step["run"] for step in workflow["jobs"]["publish"]["steps"]
                      if step.get("name") == "Update experimental channel index")
    script = tmp_path / "channel.ps1"
    receipt = tmp_path / "write.txt"
    blob = base64.b64encode(json.dumps(active).encode()).decode()
    mock = """
$ErrorActionPreference = 'Stop'
function gh {
    $global:LASTEXITCODE = 0
    if ($args -contains 'GET') {
        return (@{sha='source-blob'; content='BLOB'} | ConvertTo-Json -Compress)
    }
    if ($args -contains 'PUT') {
        if ($args -notcontains 'sha=source-blob') { throw 'No compare-and-swap guard' }
        $content = ($args | Where-Object { $_ -like 'content=*' }).Substring(8)
        [IO.File]::WriteAllText('RECEIPT', $content)
    }
}
"""
    script.write_text(mock.replace("BLOB", blob).replace("RECEIPT", str(receipt).replace("'", "''"))
                      + f"\n$env:RELEASE_LABEL='{candidate}'\n" + production, encoding="utf-8-sig")
    result = subprocess.run([shell, "-NoProfile", "-File", str(script)], cwd=ROOT, capture_output=True, timeout=30)
    if expected == "reject":
        assert result.returncode != 0 and not receipt.exists()
    elif expected is None:
        assert result.returncode == 0 and not receipt.exists()
    else:
        assert result.returncode == 0, result.stderr.decode(errors="replace")
        assert json.loads(base64.b64decode(receipt.read_text())) == expected
