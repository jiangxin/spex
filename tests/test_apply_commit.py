"""Exercise first-commit crash recovery against real Git history."""

import json

import apply_commit as commits
import common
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


def test_commit_without_reflog(staged):
    spec, git, commit = staged
    git("config", "core.logAllRefUpdates", "false")
    result = commit()
    assert result["commit_oid"] == git("rev-parse", "HEAD")
    task = common.load_todo(spec)[0]
    assert task["commit_title"] == git("log", "-1", "--format=%h: %s")
    assert not task["completed_at"] and "pending_action" not in task


def test_record_existing_commit_checks_head_and_progress(staged):
    spec, git, commit = staged
    base = git("rev-parse", "HEAD")
    git("commit", "-m", "Build")
    head = git("rev-parse", "HEAD")
    with pytest.raises(ValueError, match="HEAD changed"):
        commits.commit_step(spec, 1, None, base_head=base)
    with pytest.raises(ValueError, match="first implemented"):
        commits.commit_step(spec, 2, None, base_head=head)
    assert not common.load_todo(spec)[0]["commit_title"]
    result = commits.commit_step(spec, 1, None, base_head=head)
    assert result["commit_title"] == git("log", "-1", "--format=%h: %s")
    with pytest.raises(ValueError, match="first implemented"):
        commits.commit_step(spec, 1, None, base_head=head)
    assert git("rev-parse", "HEAD") == head


def test_open_transaction_blocks_commit(staged):
    spec, git, commit = staged
    base = git("rev-parse", "HEAD")
    (spec / "todo.json.lock").touch()
    with pytest.raises(ValueError, match="unfinished todo transaction"):
        commit()
    assert git("rev-parse", "HEAD") == base
