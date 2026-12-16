"""Verify task progress across planning, editing, and transaction recovery."""

import json
from types import SimpleNamespace

import apply_helper
import common
import prompt
import pytest
import todo_helper
from modify_publish import _verify_todo_progress

STAMP = "2026-12-16T08:00:00+08:00"
TASK = {"id": 1, "name": "Task", "details": "Build", "completed_at": "", "commit_title": ""}


@pytest.mark.parametrize("stamp", [None, 0, False, [], {}, " ", "now", "2026-02-30T10:00:00Z",
                                   "2026-01-01", "2026-12-16T08:00:00", "2026-12-16T08:00+24:00"])
def test_invalid_stamp(stamp):
    with pytest.raises(ValueError, match="implemented_at"):
        todo_helper.validate_todo_fields([dict(TASK, implemented_at=stamp)], on_error=ValueError)
    with pytest.raises(ValueError, match="implemented_at"):
        common.task_phase(dict(TASK, implemented_at=stamp))


@pytest.mark.parametrize("mode", ["software", "general"])
def test_progress_precedence_and_selection(tmp_path, mode):
    (tmp_path / "meta.json").write_text(json.dumps({"task_mode": mode}))
    task = TASK.copy()
    path = tmp_path / "todo.json"
    for updates, phase, status in [
        ({}, "implement", "pending"),
        ({"implemented_at": ""}, "implement", "pending"),
        ({"implemented_at": "2026-12-16T00:00:00.123Z"}, "commit", "commit_pending"),
        ({"commit_title": "abc: title"}, "review", "review_pending"),
        ({"completed_at": STAMP}, "completed", "completed"),
    ]:
        task.update(updates)
        path.write_text(json.dumps([task, dict(TASK, id=2)]))
        todo_helper.validate_todo(path)
        assert common.task_phase(task) == phase
        assert common.Spec.step_summary(task)["status"] == status
        done = int(phase == "completed")
        assert common.get_todo_progress(tmp_path) == (done, 2)
        context = prompt._build_task_context(tmp_path)
        assert context["current_task_id"] == 1 + done
        assert context["resume_phase"] == ("implement" if done else phase)


@pytest.mark.parametrize("args", [
    ["edit", "--id", "1", "--step-name", "Other"],
    ["edit", "--id", "1", "--commit-title", "fake"],
    ["move", "--from", "1", "--to", "2"],
    ["remove", "--id", "1"],
    ["complete", "--id", "1"],
])
def test_edit_cannot_change_implemented_task(tmp_path, args):
    path = tmp_path / "todo.json"
    original = json.dumps([dict(TASK, implemented_at=STAMP), dict(TASK, id=2)])
    path.write_text(original)
    with pytest.raises(SystemExit):
        todo_helper.main([*args, "--todo-file", str(path)])
    assert path.read_text() == original


@pytest.mark.parametrize("backup", ["", "[]", json.dumps([TASK])])
def test_stale_rollback_keeps_implementation_and_backup(tmp_path, backup):
    path = tmp_path / "todo.json"
    original = json.dumps([dict(TASK, implemented_at=STAMP)])
    path.write_text(original)
    lock = tmp_path / "todo.json.lock"
    lock.write_text(backup)
    with pytest.raises(SystemExit):
        todo_helper.cmd_transaction(path, "rollback")
    assert path.read_text() == original
    assert lock.read_text() == backup


@pytest.mark.parametrize("title", ["", "abc: recorded"])
def test_transaction_rejects_forged_progress(tmp_path, title):
    path = tmp_path / "todo.json"
    task = dict(TASK, implemented_at=STAMP, commit_title=title)
    original = json.dumps([task])
    path.write_text(original)
    todo_helper.cmd_transaction(path, "start")
    path.write_text(json.dumps([dict(task, commit_title=title or "fake", completed_at="fake")]))
    with pytest.raises(SystemExit):
        todo_helper.cmd_transaction(path, "commit")
    assert (tmp_path / "todo.json.lock").read_text() == original


def test_apply_can_complete_implemented_task(tmp_path):
    path = tmp_path / "todo.json"
    task = dict(TASK, implemented_at=STAMP, commit_title="abc: recorded")
    path.write_text(json.dumps([task]))
    args = SimpleNamespace(id=1, commit_title=None, acceptance_evidence_stdin=False)
    assert apply_helper._complete_step_transaction(
        tmp_path, args, allow_implemented=True,
    ) == (True, 0)
    completed, = json.loads(path.read_text())
    assert completed["completed_at"]
    assert completed == dict(task, completed_at=completed["completed_at"])
    assert not (tmp_path / "todo.json.lock").exists()


def test_candidate_cannot_forge_modify_or_move_implementation():
    marked = dict(TASK, implemented_at=STAMP)
    for candidate in [[TASK], [dict(marked, details="Changed")], [TASK, marked]]:
        with pytest.raises(ValueError, match="protected"):
            _verify_todo_progress([marked], candidate)
        with pytest.raises(ValueError, match="protected"):
            _verify_todo_progress(candidate, [marked])
