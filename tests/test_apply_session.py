"""Verify apply ownership across task selection and todo completion."""

import json

import apply_helper
import common
import create_helper
import prompt
import pytest
import todo_helper
from spec_session import SESSION_ENV, read_session


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    spec = tmp_path / "specs" / "example"
    spec.mkdir(parents=True)
    todo = [{"id": i, "name": f"Task {i}", "details": "Implement", "completed_at": "",
             "commit_title": ""} for i in (1, 2)]
    (spec / "todo.json").write_text(json.dumps(todo), encoding="utf-8")
    (spec / "meta.json").write_text("{}", encoding="utf-8")
    (spec / "spec.md").write_text("# Requirements", encoding="utf-8")
    for module in (common, create_helper, prompt, todo_helper):
        monkeypatch.setattr(module, "resolve_spec_dir", lambda *_a, **_kw: spec)
    return spec


def test_apply_rejects_active_modify_and_modify_rejects_active_apply(
    bundle, capsys, monkeypatch,
):
    create_helper.main(["start-modify", "example"])
    owner = json.loads(capsys.readouterr().out)["owner"]
    with pytest.raises(SystemExit, match="occupied by modify session"):
        apply_helper.main(["start-session", "--name", "example"])
    with monkeypatch.context() as patch:
        patch.setenv(SESSION_ENV, owner)
        create_helper.main(["cancel-modify", "example"])
    apply_helper.main(["start-session", "--name", "example"])
    with pytest.raises(SystemExit, match="occupied by apply session"):
        create_helper.main(["start-modify", "example"])
    with pytest.raises(SystemExit, match="occupied by apply session"):
        apply_helper.main(["precheck", "--name", "example", "--json"])
    assert read_session(bundle)["phase"] == "selected"


def test_apply_retains_ownership_until_authorized_step_completion(bundle, capsys, monkeypatch):
    apply_helper.main(["start-session", "--name", "example"])
    owner = json.loads(capsys.readouterr().out)["owner"]
    start = ["finish-session", "--name", "example"]
    monkeypatch.setenv(SESSION_ENV, owner)
    with pytest.raises(SystemExit, match="no verified completed step"):
        apply_helper.main(start)
    assert prompt._build_metadata("apply-one-task", "example")["current_task_id"] == 1
    title = "acbd: feat: implement current task"
    todo_helper.main(["edit", "example", "--id", "1", "--commit-title", title])
    apply_helper.main(["complete-step", "--name", "example", "--id", "1"])
    result = json.loads(capsys.readouterr().out)
    assert result["completion"] == "completed"
    assert result["remaining"] == 1
    path = bundle / "todo.json"
    completed = path.read_bytes()
    with monkeypatch.context() as patch:
        patch.delenv(SESSION_ENV)
        with pytest.raises(SystemExit, match="occupied by apply session"):
            todo_helper.main([
                "edit", "example", "--id", "1", "--commit-title", "", "--completed-at", "",
            ])
        assert path.read_bytes() == completed
    apply_helper.main(start)
    assert read_session(bundle) is None
    task = json.loads(completed)[0]
    assert task["commit_title"] == title and task["completed_at"]
