"""Exercise first-commit crash recovery against real Git history."""

import json
import os
from unittest.mock import Mock

import apply_commit as commits
import common
import pending_action
import pytest
import spec_lock
from spec_session import SESSION_ENV

pytestmark = pytest.mark.slow


@pytest.fixture
def staged(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return commits._git(repo, *args)

    git("init")
    git("config", "user.name", "Tester")
    git("config", "user.email", "test@example.com")
    git("commit", "--allow-empty", "-m", "Base")
    (repo / "file").write_text("change")
    git("add", "file")
    spec = tmp_path / "spec"
    spec.mkdir()
    (spec / "meta.json").write_text(json.dumps({"workdir": str(repo)}))
    task = dict(id=1, name="Build", details="Implement", completed_at="", commit_title="",
                implemented_at="2026-12-16T00:00:00+08:00")
    (spec / "todo.json").write_text(json.dumps([task]))
    monkeypatch.setenv(SESSION_ENV, spec_lock.acquire(spec, "apply")["owner"])
    base = git("rev-parse", "HEAD")

    def commit():
        return commits.commit_step(spec, 1, "Build", base_head=base)

    return spec, git, commit


@pytest.mark.parametrize("lost", ["git", "title"])
def test_recover_success_only_writes_title(staged, monkeypatch, lost):
    spec, git, commit = staged
    run = commits._run_commit

    def interrupt(*args):
        run(*args)
        raise InterruptedError

    with monkeypatch.context() as patch:
        if lost == "git":
            patch.setattr(commits, "_run_commit", interrupt)
        else:
            patch.setattr(pending_action, "resolve_action", Mock(side_effect=InterruptedError))
        with pytest.raises(InterruptedError):
            commit()
    assert pending_action.inspect_action(spec)[1]["retry_count"] == 0
    monkeypatch.setattr(commits, "_run_commit", Mock(side_effect=AssertionError))
    result = commit() if lost == "git" else commits.recover_commit(spec, 1)
    assert result["commit_oid"] == git("rev-parse", "HEAD")
    task, = common.load_todo(spec)
    assert task["commit_title"] == git("show", "-s", "--format=%h: %s")
    assert not task["completed_at"] and "pending_action" not in task
    assert git("rev-list", "--count", "HEAD") == "2"


@pytest.mark.parametrize("drift", ["external", "reverted", "index", "branch"])
def test_unknown_never_retries(staged, monkeypatch, drift):
    spec, git, commit = staged
    invoke = Mock(side_effect=InterruptedError)
    monkeypatch.setattr(commits, "_run_commit", invoke)
    with pytest.raises(InterruptedError):
        commit()
    original = pending_action.inspect_action(spec)
    if drift == "index":
        git("restore", "--staged", "file")
    elif drift == "branch":
        git("switch", "-c", "other")
    else:
        git("commit", "-m", "Build")
        if drift == "reverted":
            git("reset", "--soft", "HEAD^")
    with pytest.raises(ValueError, match="inspect step 1"):
        commit()
    invoke.assert_called_once()
    assert pending_action.inspect_action(spec) == original


def test_index_changes_during_reservation(staged, monkeypatch):
    spec, git, commit = staged
    begin = pending_action.begin_action

    def reserve(*args, **kwargs):
        action = begin(*args, **kwargs)
        git("restore", "--staged", "file")
        return action

    monkeypatch.setattr(pending_action, "begin_action", reserve)
    monkeypatch.setattr(commits, "_run_commit", Mock(side_effect=AssertionError))
    with pytest.raises(ValueError, match="inspect step 1"):
        commit()
    assert pending_action.inspect_action(spec)[1]["retry_count"] == 0


@pytest.mark.parametrize("interrupted", [True, False])
def test_one_retry_across_lock_changes(staged, monkeypatch, interrupted):
    spec, git, commit = staged
    run = commits._run_commit
    invoke = Mock(side_effect=InterruptedError)
    monkeypatch.setattr(commits, "_run_commit", invoke)
    with pytest.raises(InterruptedError):
        commit()
    spec_lock.release(spec, os.environ[SESSION_ENV])
    lock = spec_lock.acquire(spec, "apply-one-step")
    monkeypatch.setenv(SESSION_ENV, lock["owner"])
    assert commits.recover_commit(spec, 1) is None
    if interrupted:
        with pytest.raises(InterruptedError):
            commit()
        new = spec_lock.takeover(spec, lock["id"], confirm_stopped=True)
        monkeypatch.setenv(SESSION_ENV, new["owner"])
        with pytest.raises(ValueError, match="exhausted"):
            commit()
        assert pending_action.inspect_action(spec)[1]["retry_count"] == 1
        assert git("rev-list", "--count", "HEAD") == "1"
    else:
        invoke.side_effect = run
        assert commit()["commit_title"].endswith(": Build")
        assert pending_action.inspect_action(spec) is None
        assert git("rev-list", "--count", "HEAD") == "2"
    assert invoke.call_count == 2
