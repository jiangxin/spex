"""Crash boundaries and ownership for ephemeral apply records."""

import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import apply_hooks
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
    monkeypatch.setattr("apply_helper.has_apply_post_action", lambda spec: True)
    assert actions.complete_step(spec, args) == 0
    action = {"kind": "post-action", "started": False}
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


def test_final_hook_with_already_completed_suffix(spec, monkeypatch):
    suffix = dict(TASK, id=2, completed_at="2026-12-15T10:00:00+08:00", skip_commit="true")
    common.atomic_write_json(spec / "todo.json", [dict(TASK, skip_commit="true"), suffix])
    monkeypatch.setattr("apply_helper.has_apply_post_action", lambda spec: True)
    run = Mock(side_effect=lambda spec, **kwargs: kwargs["before_execute"]())
    monkeypatch.setattr("apply_helper._run_post_action", run)
    args = SimpleNamespace(id=1, commit_title=None, acceptance_evidence_stdin=False)
    assert actions.complete_step(spec, args) == 0
    assert actions.inspect_action(spec) == (2, {"kind": "post-action", "started": False})
    apply_hooks.recover_hook(spec, "post-action")
    run.assert_called_once()
    first, last = common.load_todo(spec)
    assert first["completed_at"] and last == suffix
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


@pytest.mark.parametrize("kind", ["pre-action", "post-action"])
@pytest.mark.parametrize("retry", [False, True])
def test_hook_interruption_and_takeover(spec, monkeypatch, kind, retry):
    path = spec / "todo.json"
    path.write_text(json.dumps([dict(TASK, skip_commit="true")]))
    meta = common.SpecMeta(workdir=str(spec))
    monkeypatch.setattr(apply_hooks, "load_meta", lambda spec: meta)
    called = Mock(side_effect=[KeyboardInterrupt, None])

    def run(*args, before_execute, **kwargs):
        before_execute()
        assert actions.inspect_action(spec) == (1, {"kind": kind, "started": True})
        called()

    if kind == "post-action":
        monkeypatch.setattr("apply_helper.has_apply_post_action", lambda spec: True)
        monkeypatch.setattr("apply_helper._run_post_action", run)
        args = SimpleNamespace(id=1, commit_title=None, acceptance_evidence_stdin=False)
        assert actions.complete_step(spec, args) == 0
        with pytest.raises(ValueError, match="not started"):
            apply_hooks.recover_hook(spec, kind, confirm_succeeded=True)
        with pytest.raises(KeyboardInterrupt):
            apply_hooks.recover_hook(spec, kind)
    else:
        monkeypatch.setattr("hooks.run_pre_action", run)
        with pytest.raises(KeyboardInterrupt):
            apply_hooks.pre_action(spec, meta, spec)

    original = path.read_bytes()
    lock = spec_lock.takeover(spec, spec_lock.status(spec)["id"], confirm_stopped=True)
    monkeypatch.setenv(SESSION_ENV, lock["owner"])
    with pytest.raises(ValueError, match="verify external"):
        apply_hooks.recover_hook(spec, kind)
    with pytest.raises(ValueError, match="abandon"):
        apply_hooks.recover_hook(spec, kind, abandon=True)
    with pytest.raises(ValueError, match="pending_action"):
        apply_hooks.pre_action(spec, meta, spec)
    assert path.read_bytes() == original
    called.assert_called_once()
    apply_hooks.recover_hook(spec, kind, retry=retry, confirm_succeeded=not retry)
    assert called.call_count == 1 + retry
    assert actions.inspect_action(spec) is None
    assert common.is_spec_completed(spec) == (kind == "post-action")


def test_empty_and_finished_hooks(spec, monkeypatch):
    run = Mock()
    monkeypatch.setattr("hooks.run_pre_action", run)
    for tasks in ([], [dict(TASK, completed_at="done")]):
        (spec / "todo.json").write_text(json.dumps(tasks))
        apply_hooks.pre_action(spec, common.SpecMeta(), spec)
        with pytest.raises(ValueError, match="no matching"):
            apply_hooks.recover_hook(spec, "post-action")
    run.assert_not_called()


def test_unstarted_pre_hook_missing_then_restored(spec, monkeypatch):
    action = actions.begin_action(spec, 1)
    monkeypatch.setattr(apply_hooks, "load_meta", lambda spec: common.SpecMeta(workdir=str(spec)))
    monkeypatch.setattr("hooks.run_pre_action", Mock(return_value=False))
    with pytest.raises(ValueError, match="restore"):
        apply_hooks.recover_hook(spec, "pre-action")
    assert actions.inspect_action(spec) == (1, action)
    monkeypatch.setattr("hooks.run_pre_action", lambda *a, **kw: kw["before_execute"]())
    apply_hooks.recover_hook(spec, "pre-action")
    assert actions.inspect_action(spec) is None
