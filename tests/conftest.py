"""Shared test configuration — ensure scripts/ is importable."""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def export_metadata():
    return {
        "user_name": "Export Author", "user_email": "author@example.com",
        "project_name": "export-project", "remote_url": "", "task_mode": "software",
        "branch": "export-base",
    }


@pytest.fixture
def export_context(monkeypatch, tmp_path, export_metadata):
    context = SimpleNamespace(cwd=tmp_path, top_workdir=tmp_path, **export_metadata)
    monkeypatch.setattr("export_sources.get_project_context", lambda: context)
    return context

# Add skills/spex/scripts/ to sys.path so tests can import modules directly.
_scripts_dir = str(Path(__file__).resolve().parent.parent / "skills" / "spex" / "scripts")
if _scripts_dir not in sys.path:
    sys.path.insert(0, _scripts_dir)

# eval/spex is a loose script directory rather than an installed package, so the
# eval tests share this bootstrap instead of repeating it in every module.
_eval_spex_dir = str(Path(__file__).resolve().parent.parent / "eval" / "spex")
if _eval_spex_dir not in sys.path:
    sys.path.insert(0, _eval_spex_dir)

import manual  # noqa: E402  imported after the eval/spex path is published

_PYTHON_CLI_SUITE = (
    Path(__file__).resolve().parent.parent / "eval" / "spex" / "suites" / "python-cli"
)


@pytest.fixture(scope="module")
def acceptance_checker():
    """Load the Python CLI acceptance script once for the whole test module."""
    spec = importlib.util.spec_from_file_location(
        "python_cli_acceptance", _PYTHON_CLI_SUITE / "acceptance.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def manual_action(sandbox, *arguments):
    """Dispatch one manual batch command against a prepared sandbox."""
    return manual.dispatch(manual.parse_arguments([
        "--sandbox", str(sandbox), *arguments,
    ]), sandbox)


@pytest.fixture(autouse=True)
def _no_real_cli_install(monkeypatch):
    """Keep tests hermetic: never touch the real ~/.local/bin.

    Tests that exercise the CLI install hook re-patch
    ``init._install_cli`` with the real function explicitly.
    """
    monkeypatch.setattr("init._install_cli", MagicMock())


@pytest.fixture
def isolated_home(monkeypatch, tmp_path):
    """Keep automatic user configuration writes inside the test directory."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


@pytest.fixture
def git_test_identity(monkeypatch):
    """Give temporary Git repositories an identity independent of user config."""
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test User")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "test@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test User")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "test@example.com")
