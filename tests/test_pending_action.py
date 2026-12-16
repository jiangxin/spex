"""Crash boundaries and ownership for ephemeral apply records."""

import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import common
import pending_action as actions
import pytest
import spec_lock
import todo_helper
from spec_session import SESSION_ENV

TASK = {"id": 1, "name": "Task", "details": "Build", "completed_at": "", "commit_title": ""}
GIT = dict(worktree="/repo", branch="main", base_head="base", tree="tree",
           head_history="history", reflog_action="unique")
TITLE = "abcdef0: Build"


@pytest.fixture
def spec(tmp_path, monkeypatch):
    task = dict(TASK, implemented_at="2026-12-16T00:00:00+08:00")
    (tmp_path / "todo.json").write_text(json.dumps([task]))
    monkeypatch.setenv(SESSION_ENV, spec_lock.acquire(tmp_path, "apply")["owner"])
    return tmp_path


def test_retry_crashes_and_rotation(spec, monkeypatch):
    invoke = Mock()
    action = actions.begin_action(spec, 1, git=GIT)
    invoke()
    assert action["retry_count"] == 0
    with monkeypatch.context() as patch:
        patch.setattr(actions, "atomic_write_json", Mock(side_effect=OSError))
        with pytest.raises(OSError):
            actions.authorize_attempt(spec, 1, action, retry=True)
            invoke()
    assert actions.inspect_action(spec) == (1, action)
    write = common.atomic_write_json

    def crash(path, data):
        write(path, data)
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(actions, "atomic_write_json", crash)
        with pytest.raises(InterruptedError):
            actions.authorize_attempt(spec, 1, action, retry=True)
            invoke()
    spec_lock.release(spec, os.environ[SESSION_ENV])
    lock = spec_lock.acquire(spec, "apply-one-step")
    monkeypatch.setenv(SESSION_ENV, lock["owner"])
    assert actions.inspect_action(spec) == (1, dict(action, retry_count=1))
    new = spec_lock.takeover(spec, lock["id"], confirm_stopped=True)
    with pytest.raises(ValueError, match="locked"):
        actions.inspect_action(spec)
    monkeypatch.setenv(SESSION_ENV, new["owner"])
    with pytest.raises(ValueError, match="pending_action"):
        actions.begin_action(spec, 1, git=GIT)
    with pytest.raises(ValueError, match="changed"):
        actions.authorize_attempt(spec, 1, action, retry=True)
    step, saved = actions.inspect_action(spec)
    with pytest.raises(ValueError, match="exhausted"):
        actions.authorize_attempt(spec, step, saved, retry=True)
        invoke()
    invoke.assert_called_once()
    assert "retry_count" not in (spec / spec_lock.LOCK_FILE).read_text()


@pytest.mark.parametrize("count", [None, False, -1, 0.0, "0", 1, 2])
def test_bad_budget_still_allows_verified_result(spec, count, monkeypatch):
    actions.begin_action(spec, 1, git=GIT)
    tasks = common.load_todo(spec)
    record = tasks[0]["pending_action"]
    if count is None:
        del record["retry_count"]
    else:
        record["retry_count"] = count
    common.atomic_write_json(spec / "todo.json", tasks)
    assert actions.inspect_action(spec) == (1, record)
    with pytest.raises(ValueError, match="retry_count"):
        actions.authorize_attempt(spec, 1, record, retry=True)
    with pytest.raises(ValueError, match="title"):
        actions.resolve_action(spec, 1, record)
    write = Mock(wraps=common.atomic_write_json)
    monkeypatch.setattr(actions, "atomic_write_json", write)
    actions.resolve_action(spec, 1, record, commit_title=TITLE)
    write.assert_called_once()
    task, = common.load_todo(spec)
    assert task["commit_title"] == TITLE and "pending_action" not in task
    assert actions.inspect_action(spec) is None


def test_final_completion_and_hook(spec, monkeypatch):
    path = spec / "todo.json"
    path.write_text(json.dumps([dict(TASK, skip_commit="true")]))
    args = SimpleNamespace(id=1, commit_title=None, acceptance_evidence_stdin=False)
    write = Mock(wraps=common.atomic_write_json)
    monkeypatch.setattr(actions, "atomic_write_json", write)
    action = actions.queue_post_action(spec, args)
    write.assert_called_once()
    task, = common.load_todo(spec)
    assert task["completed_at"] and task["pending_action"] == action
    assert not common.is_spec_completed(spec)
    with pytest.raises(ValueError, match="started"):
        actions.resolve_action(spec, 1, action)
    started = actions.authorize_attempt(spec, 1, action)
    assert started == {"kind": "post-action", "started": True}
    with pytest.raises(ValueError, match="retry"):
        actions.authorize_attempt(spec, 1, started)
    actions.resolve_action(spec, 1, started)
    assert common.is_spec_completed(spec)


def test_transaction_edit_and_publication_conflicts(spec):
    path = spec / "todo.json"
    backup = spec / "todo.json.lock"
    backup.write_bytes(path.read_bytes())
    with pytest.raises(ValueError, match="transaction"):
        actions.begin_action(spec, 1)
    backup.unlink()
    with pytest.raises(ValueError):
        actions.begin_action(spec, 1, git=dict(GIT, owner="forbidden"))
    action = actions.begin_action(spec, 1)
    original = path.read_bytes()
    with pytest.raises(SystemExit):
        todo_helper.cmd_transaction(path, "start")
    assert not backup.exists()
    with pytest.raises(SystemExit):
        todo_helper.cmd_remove(path, SimpleNamespace(id=1))
    with pytest.raises(SystemExit):
        todo_helper.validate_todo(path, allow_empty=False)
    backup.write_text(json.dumps([TASK]))
    for operation in ("commit", "rollback"):
        with pytest.raises(SystemExit):
            todo_helper.cmd_transaction(path, operation)
    with pytest.raises(ValueError, match="transaction"):
        actions.authorize_attempt(spec, 1, action)
    assert path.read_bytes() == original
