"""Verify apply ownership across task selection and todo completion."""

import json
import subprocess
from io import StringIO
from types import SimpleNamespace

import apply_commit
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


def _git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


@pytest.fixture
def owned_checkout(bundle, capsys, monkeypatch):
    repo = bundle.parents[1] / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Apply Test")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "commit", "--allow-empty", "-m", "Initial")
    monkeypatch.setattr(apply_commit, "get_project_context",
                        lambda: SimpleNamespace(top_workdir=repo, cwd=repo))
    apply_helper.main(["start-session", "--name", "example"])
    owner = json.loads(capsys.readouterr().out)["owner"]
    monkeypatch.setenv(SESSION_ENV, owner)
    prompt._build_metadata("apply-one-task", "example")
    (repo / "new.txt").write_text("Chosen changes\n", encoding="utf-8")
    _git(repo, "add", "new.txt")
    return repo


@pytest.mark.slow
def test_apply_records_intent_before_git_and_retries_unchanged_head(
    bundle, capsys, monkeypatch, owned_checkout,
):
    repo = owned_checkout
    call = ["commit-task", "--name", "example", "--id", "1"]
    base = _git(repo, "rev-parse", "HEAD")
    git = apply_commit._git

    def interrupt(cwd, *args, **kwargs):
        if args[0] == "commit":
            active = read_session(bundle)
            assert active["git"]["base_head"] == base
            assert active["commit_intent"]["tree"] == _git(repo, "write-tree")
            raise KeyboardInterrupt
        return git(cwd, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(apply_commit, "_git", interrupt)
        patch.setattr("sys.stdin", StringIO("feat: apply changes"))
        with pytest.raises(KeyboardInterrupt):
            apply_helper.main(call)
    before = read_session(bundle)
    assert _git(repo, "rev-parse", "HEAD") == base
    monkeypatch.setattr("sys.stdin", StringIO("feat: apply changes"))
    apply_helper.main(call)
    result = json.loads(capsys.readouterr().out)
    head = _git(repo, "rev-parse", "HEAD")
    assert result["commit_oid"] == head
    assert _git(repo, "rev-parse", "HEAD^") == base
    assert before["commit_intent"]["marker"] in _git(repo, "log", "-1", "--format=%B")
    assert before["owner"] not in _git(repo, "log", "-1", "--format=%B")
    assert read_session(bundle)["commit_intent"]["committed_head"] == head


@pytest.mark.slow
def test_apply_commit_rejects_checkout_drift(bundle, monkeypatch, owned_checkout):
    repo = owned_checkout
    call = ["commit-task", "--name", "example", "--id", "1"]
    _git(repo, "switch", "-c", "drift")
    monkeypatch.setattr("sys.stdin", StringIO("feat: rejected"))
    with pytest.raises(SystemExit, match="branch drift"):
        apply_helper.main(call)
    _git(repo, "switch", "main")
    _git(repo, "commit", "--allow-empty", "-m", "Unrelated")
    monkeypatch.setattr("sys.stdin", StringIO("feat: rejected"))
    with pytest.raises(SystemExit, match="HEAD changed before commit"):
        apply_helper.main(call)
    with pytest.raises(SystemExit, match="recover the apply session"):
        prompt._build_metadata("apply-one-task", "example")
    assert read_session(bundle)["commit_intent"] is None


@pytest.mark.slow
def test_apply_review_rejects_unrelated_head_and_accepts_verified_amend(
    bundle, capsys, monkeypatch, owned_checkout,
):
    repo = owned_checkout
    monkeypatch.setattr("sys.stdin", StringIO("feat: apply changes"))
    apply_helper.main(["commit-task", "--name", "example", "--id", "1"])
    result = json.loads(capsys.readouterr().out)
    todo_helper.main(["edit", "example", "--id", "1", "--commit-title", result["commit_title"]])
    assert prompt._build_metadata("apply-one-task", "example")["resume_phase"] == "review"

    _git(repo, "commit", "--amend", "-m", "feat: amend the task")
    fixed = _git(repo, "rev-parse", "HEAD")
    with pytest.raises(SystemExit, match="HEAD moved.*recover step 1 review"):
        prompt._build_metadata("apply-one-task", "example")
    (bundle / "review-step-1.json").write_text(json.dumps({
        "original_commit_sha": result["commit_sha"],
        "commit_sha": fixed,
        "fixed_commit_sha": fixed,
        "check_evidence": {"commit_sha": fixed, "checks": [{"command": "test", "exit_code": 0}]},
        "findings": [],
    }), encoding="utf-8")
    assert prompt._build_metadata("apply-one-task", "example")["resume_phase"] == "review"

    _git(repo, "commit", "--allow-empty", "-m", "Unrelated")
    with pytest.raises(SystemExit, match="HEAD moved.*recover step 1 review"):
        prompt._build_metadata("apply-one-task", "example")
    assert read_session(bundle)["commit_intent"]["committed_head"] == result["commit_oid"]


@pytest.mark.slow
def test_same_named_tag_does_not_change_owned_branch(bundle, owned_checkout):
    before = read_session(bundle)["git"]
    _git(owned_checkout, "tag", before["branch"])
    assert apply_commit.git_checkout(bundle) == before
    assert prompt._build_metadata("apply-one-task", "example")["resume_phase"] == "implement"
