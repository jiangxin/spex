"""Exercise the protected handoff between validation and staging."""

import io
import json
import sys
from datetime import datetime
from types import SimpleNamespace

import apply_helper
import branch
import common
import config
import pytest
from spec_lock import acquire
from spec_session import SESSION_ENV

TASK = {"id": 1, "name": "Task", "details": "Build", "completed_at": "", "commit_title": ""}
EVIDENCE = [{"kind": "command", "command": "check", "criterion": "passes", "exit_code": 0}]


@pytest.fixture(params=["general", "software"])
def handoff(request, tmp_path, monkeypatch):
    mode = request.param
    (tmp_path / "meta.json").write_text(json.dumps({"task_mode": mode}))
    ctx = SimpleNamespace(top_workdir=tmp_path, spex_root=tmp_path.parent)
    monkeypatch.setattr(config, "get_project_context", lambda: ctx)
    monkeypatch.setattr(common, "resolve_spec_dir", lambda name: tmp_path)
    monkeypatch.setattr(apply_helper.subprocess, "check_output", lambda *a, **kw: "base")
    monkeypatch.delenv(SESSION_ENV, raising=False)
    path = tmp_path / "todo.json"
    path.write_text(json.dumps([TASK]))

    def run(dirty=True, step=1, evidence=EVIDENCE):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(evidence)))
        monkeypatch.setattr(apply_helper, "collect_dirty", lambda *a, **kw: (dirty, [], ""))
        apply_helper.main([
            "record-implementation", "--name", "spec", "--id", str(step), "--head", "base",
        ])

    return path, mode, run


@pytest.mark.parametrize("command", ["apply", "apply-one-step"])
@pytest.mark.parametrize("skip,dirty,result", [
    ("false", True, "commit"), ("false", False, "stop"),
    ("true", True, "stop"), ("true", False, "skip"),
    ("auto", True, "commit"), ("auto", False, "skip"),
])
def test_decision(handoff, monkeypatch, capsys, command, skip, dirty, result):
    path, mode, run = handoff
    monkeypatch.setenv(SESSION_ENV, acquire(path.parent, command)["owner"])
    tasks = [dict(TASK, completed_at="done"), dict(TASK, id=2, name="Narrowed", skip_commit=skip),
             dict(TASK, id=3, name="Remainder")]
    original = json.dumps(tasks)
    path.write_text(original)
    if result == "stop":
        with pytest.raises(SystemExit):
            run(dirty, 2)
        assert path.read_text() == original
        return
    run(dirty, 2)
    payload = json.loads(capsys.readouterr().out)
    assert payload["skip_commit"] == (result == "skip")
    if result == "commit":
        stamp = payload["implemented_at"]
        assert datetime.fromisoformat(stamp).tzinfo
        tasks[1]["implemented_at"] = stamp
        monkeypatch.setattr(common, "atomic_write_json", lambda *_: pytest.fail("duplicate write"))
        run(dirty, 2)
        with pytest.raises(SystemExit):
            run(False, 2)
        assert json.loads(path.read_text()) == tasks
        tasks[1]["commit_title"] = "abc: subject"
        path.write_text(json.dumps(tasks))
    else:
        assert path.read_text() == original
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(EVIDENCE)))
    args = SimpleNamespace(id=2, acceptance_evidence_stdin=mode == "general", commit_title=None)
    apply_helper._complete_step_transaction(path.parent, args, allow_implemented=True)
    final = json.loads(path.read_text())[1]
    assert final["completed_at"]
    assert final.get("implemented_at") == tasks[1].get("implemented_at")
    if mode == "general":
        assert final["acceptance_evidence"] == EVIDENCE


@pytest.mark.parametrize("case", ["idle", "modify", "forged", "backup", "step", "pending", "title"])
def test_refuse_unsafe_write(handoff, monkeypatch, case):
    path, _, run = handoff
    if case != "idle":
        owner = acquire(path.parent, "modify" if case == "modify" else "apply")["owner"]
        monkeypatch.setenv(SESSION_ENV, "invalid" if case == "forged" else owner)
    if case == "backup":
        path.with_name("todo.json.lock").write_text("[]")
    if case == "pending":
        path.write_text(json.dumps([dict(TASK, pending_action={"started": True})]))
    if case == "title":
        path.write_text(json.dumps([dict(TASK, commit_title="abc: subject")]))
    original = path.read_bytes()
    with pytest.raises(SystemExit):
        run(step=2 if case == "step" else 1)
    assert path.read_bytes() == original


@pytest.mark.parametrize("current_branch,head,error", [
    ("spec", "changed", "HEAD changed"),
    ("other", "base", "no longer on the spec branch"),
])
def test_refuse_checkout_drift(handoff, monkeypatch, current_branch, head, error):
    path, mode, run = handoff
    path.with_name("meta.json").write_text(json.dumps({"task_mode": mode, "spex_branch": "spec"}))
    monkeypatch.setenv(SESSION_ENV, acquire(path.parent, "apply")["owner"])
    monkeypatch.setattr(branch, "get_current_branch", lambda cwd: current_branch)
    monkeypatch.setattr(apply_helper.subprocess, "check_output", lambda *a, **kw: head)
    original = path.read_bytes()
    with pytest.raises(SystemExit, match=error):
        run(dirty=True)
    assert path.read_bytes() == original


def test_evidence_required_only_for_general(handoff, monkeypatch):
    path, mode, run = handoff
    monkeypatch.setenv(SESSION_ENV, acquire(path.parent, "apply")["owner"])
    if mode == "general":
        with pytest.raises(SystemExit, match="acceptance_evidence"):
            run(evidence=[])
        assert json.loads(path.read_text()) == [TASK]
    else:
        run(evidence=[])
