"""Tests for project identity checks before apply changes Git state."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from apply_helper import _confirm_project_identity, cli_precheck
from common import SpecMeta
from config import ProjectContext


@pytest.fixture
def context(tmp_path):
    return ProjectContext(
        cwd=tmp_path,
        top_workdir=tmp_path,
        main_worktree=tmp_path,
        remote_url="https://host/fork/repo",
        branch="main",
        user_name="",
        user_email="",
        project_name="group/repo",
    )


def test_precheck_mismatch_requires_confirmation_before_git_or_hooks(
    context, tmp_path, monkeypatch, caplog,
):
    meta = SpecMeta(
        project_name="group/repo",
        remote_url="https://password@host/other/group/repo.git?token=secret",
    )
    spec_dir = tmp_path / "spec"
    spec_dir.mkdir()
    monkeypatch.setattr("common.resolve_spec_dir", lambda _: spec_dir)
    from common import atomic_write_json, load_meta

    atomic_write_json(spec_dir / "meta.json", meta.to_dict())
    before = (spec_dir / "meta.json").read_bytes()
    context.config = {"branch_management": False}
    context.top_workdir = context.main_worktree = None
    monkeypatch.setattr("config.get_project_context", lambda *args: context)
    monkeypatch.setattr("config.project_remote_urls", lambda _: ["git@host:one/group/repo.git"])
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    validate = Mock()
    hook = Mock()
    monkeypatch.setattr("apply_helper.validate_apply_branch", validate)
    monkeypatch.setattr("hooks.run_pre_action", hook)

    with pytest.raises(SystemExit, match="project identity was not confirmed"):
        cli_precheck(["--name", "spec"])
    validate.assert_not_called()
    hook.assert_not_called()
    assert "host/other/group/repo" in caplog.text
    assert "password" not in caplog.text
    assert "secret" not in caplog.text
    assert (spec_dir / "meta.json").read_bytes() == before

    cli_precheck(["--name", "spec", "--confirm-project-mismatch"])
    assert load_meta(spec_dir).workdir == str(context.cwd)
    validate.assert_not_called()
    hook.assert_called_once()


@pytest.mark.parametrize("answer, proceed", [("yes", True), ("no", False), ("", False)])
def test_confirmation_from_terminal(context, tmp_path, monkeypatch, answer, proceed):
    meta = SpecMeta(project_name="other")
    monkeypatch.setattr("config.project_remote_urls", lambda _: [context.remote_url])
    monkeypatch.setattr("sys.stdin", Mock(isatty=lambda: True, readline=lambda: answer))
    if proceed:
        _confirm_project_identity(tmp_path, meta, context, confirmed=False)
    else:
        with pytest.raises(SystemExit, match="was not confirmed"):
            _confirm_project_identity(tmp_path, meta, context, confirmed=False)


def test_name_only_mismatch_reports_current_remote(context, tmp_path, monkeypatch, caplog):
    monkeypatch.setattr("config.project_remote_urls", lambda _: [context.remote_url])

    _confirm_project_identity(tmp_path, SpecMeta(project_name="other"), context, confirmed=True)

    assert "remotes host/fork/repo" in caplog.text


def test_matching_upstream_and_executed_legacy_spec(context, tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(
        "config.project_remote_urls",
        lambda _: [context.remote_url, "git@HOST:namespace/group/repo.git"],
    )
    meta = SpecMeta(project_name="group/repo", remote_url="https://host/namespace/group/repo")
    _confirm_project_identity(tmp_path, meta, context, confirmed=False)

    meta = SpecMeta(
        workdir=str(Path("/another/checkout")), spex_branch="spex/legacy",
        remote_url="https://another/current/project",
    )
    _confirm_project_identity(tmp_path, meta, context, confirmed=False)
    assert not caplog.records
