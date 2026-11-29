import os
import subprocess
import sys
from pathlib import Path

import pytest

from zhisway import __version__


@pytest.mark.parametrize("entry", ["module", "console"])
def test_version_entry_runs_without_model_config(tmp_path, entry):
    if entry == "module":
        command = [sys.executable, "-m", "zhisway"]
    else:
        executable = "zhisway.exe" if os.name == "nt" else "zhisway"
        command = [str(Path(sys.executable).with_name(executable))]
    result = subprocess.run(
        [*command, "--version"],
        cwd=tmp_path,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"Zhisway {__version__}"
    assert result.stderr == ""


def test_permission_write_smoke_runs_without_model_config(tmp_path):
    script = Path(__file__).resolve().parents[1] / "examples" / "smoke.py"
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(script), "--permission-write"],
        cwd=tmp_path,
        capture_output=True,
        encoding="utf-8",
        timeout=20,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "permission write smoke passed" in result.stdout
    assert list(tmp_path.iterdir()) == []
