"""Verify the export phases through the normal Spex executable."""

import subprocess
from pathlib import Path

import pytest

SPEX = Path(__file__).resolve().parents[1] / "skills" / "spex" / "scripts" / "spex"


@pytest.fixture
def cli(tmp_path, monkeypatch):
    tmp_path = tmp_path.resolve()
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("SPEX_LOG_DIR", str(tmp_path / "forced logs"))
    monkeypatch.delenv("SPEX_SPEC_SESSION", raising=False)

    def run(*args, stdin=None, ok=True):
        result = subprocess.run(
            [str(SPEX), *map(str, args)], input=stdin, cwd=tmp_path,
            capture_output=True, text=True, check=False,
        )
        if ok:
            assert result.returncode == 0, result.stderr
        else:
            assert result.returncode != 0
            assert result.stdout == ""
            assert result.stderr
            assert "Traceback" not in result.stderr
        return result

    return run


def test_export_help(cli):
    assert "export --candidate" in cli("--help").stdout
    help_text = cli("export", "--help").stdout
    assert "--candidate" in help_text
    assert "--prepare" in help_text
    assert "--meta" not in help_text
    assert "--task " in help_text
    assert "--tasks" not in help_text
    assert "--plan " not in help_text


@pytest.mark.parametrize("arguments", [
    ["--meta", "meta.json", "out"],
    ["--candidate", "native"],
    ["--candidate", "native", "--name", "other", "out"],
    ["--prepare", "--candidate", "native", "out"],
    ["--prepare", "--source-dir", ".", "--name", "external"],
    ["--prepare", "--source-dir", ".", "--name", "x", "--spec", "x.md", "out"],
    ["--prepare", "--plan", "plan.md"],
    ["--prepare", "--tasks", "tasks.md"],
])
def test_export_argument_errors(cli, arguments):
    cli("export", *arguments, ok=False)
