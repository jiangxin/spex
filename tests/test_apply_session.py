"""Verify apply ownership across task selection and todo completion."""

import json
import subprocess
import sys
from io import StringIO
from types import SimpleNamespace

import apply_commit
import apply_helper
import common
import create_helper
import hooks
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


def test_branch_validation_failure_can_retry_without_rerunning_uncertain_hook(
    bundle, capsys, monkeypatch,
):
    apply_helper.main(["start-session", "--name", "example"])
    owner = json.loads(capsys.readouterr().out)["owner"]
    monkeypatch.setenv(SESSION_ENV, owner)
    calls = []

    def reject_branch(*_args, **_kwargs):
        raise SystemExit("branch validation failed")

    def reject_hook(*_args, **_kwargs):
        calls.append("hook")
        raise SystemExit("hook interrupted")

    precheck = ["precheck", "--name", "example"]
    monkeypatch.setattr(apply_helper, "validate_apply_branch", reject_branch)
    monkeypatch.setattr(hooks, "run_pre_action", reject_hook)
    with pytest.raises(SystemExit, match="branch validation failed"):
        apply_helper.main(precheck)
    assert read_session(bundle)["phase"] == "precheck-validating"
    assert not calls
    apply_helper.main(["abandon", "example"])
    assert read_session(bundle) is None

    monkeypatch.delenv(SESSION_ENV)
    capsys.readouterr()
    apply_helper.main(["start-session", "--name", "example"])
    owner = json.loads(capsys.readouterr().out)["owner"]
    monkeypatch.setenv(SESSION_ENV, owner)
    with pytest.raises(SystemExit, match="branch validation failed"):
        apply_helper.main(precheck)
    monkeypatch.delenv(SESSION_ENV)
    apply_helper.main(["resume", "example", "--confirm-stopped"])
    result = json.loads(capsys.readouterr().out)
    assert result["owner"] != owner and result["resume_phase"] == "precheck"
    monkeypatch.setenv(SESSION_ENV, result["owner"])
    monkeypatch.setattr(apply_helper, "validate_apply_branch", lambda *_a, **_kw: None)
    with pytest.raises(SystemExit, match="hook interrupted"):
        apply_helper.main(precheck)
    assert read_session(bundle)["phase"] == "precheck-hook-running"
    with pytest.raises(SystemExit, match="pre-action outcome is unverified"):
        apply_helper.main(["abandon", "example"])
    with pytest.raises(SystemExit, match="branch setup cannot start"):
        apply_helper.main(precheck)
    assert calls == ["hook"]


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
def owned_checkout(bundle, capsys, monkeypatch, request):
    repo = bundle.parents[1] / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Apply Test")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "commit", "--allow-empty", "-m", "Initial")
    project = SimpleNamespace(top_workdir=repo, cwd=repo, config={"branch_management": False},
                              spex_root=str(bundle.parents[1]))
    monkeypatch.setattr(apply_commit, "get_project_context", lambda: project)
    linked = getattr(request, "param", None) == "linked"
    if linked:
        worktree = repo.with_name("linked")
        _git(repo, "worktree", "add", "-b", "spex/example", str(worktree))
        (bundle / "meta.json").write_text(json.dumps({
            "spex_worktree": str(worktree), "spex_branch": "spex/example",
        }), encoding="utf-8")
        monkeypatch.setattr("config.get_project_context", lambda *_a: project)
        monkeypatch.setattr(hooks, "run_pre_action", lambda *_a, **_kw: None)
    apply_helper.main(["start-session", "--name", "example"])
    owner = json.loads(capsys.readouterr().out)["owner"]
    monkeypatch.setenv(SESSION_ENV, owner)
    if linked:
        apply_helper.main(["precheck", "--name", "example", "--json"])
        capsys.readouterr()
        repo = worktree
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
def test_resume_requires_prior_executor_to_exit(bundle, capsys):
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        apply_helper.main(["start-session", "--name", "example", "--owner-pid", str(process.pid)])
        old_owner = json.loads(capsys.readouterr().out)["owner"]
        with pytest.raises(SystemExit, match="executor PID .* is active"):
            apply_helper.main(["resume", "example", "--confirm-stopped"])
        assert read_session(bundle)["owner"] == old_owner
    finally:
        process.terminate()
        process.wait(timeout=5)
    apply_helper.main(["resume", "example"])
    result = json.loads(capsys.readouterr().out)
    assert result["owner"] != old_owner and result["resume_phase"] == "precheck"


@pytest.mark.slow
def test_recover_precommit_preserves_worktree_and_can_abandon(
    bundle, capsys, monkeypatch, owned_checkout,
):
    repo = owned_checkout
    old = read_session(bundle)
    todo = (bundle / "todo.json").read_bytes()
    git_status = _git(repo, "status", "--porcelain")
    monkeypatch.delenv(SESSION_ENV)
    with pytest.raises(SystemExit, match="cannot verify"):
        apply_helper.main(["resume", "example"])
    apply_helper.main(["resume", "example", "--confirm-stopped"])
    result = json.loads(capsys.readouterr().out)
    assert result["resume_phase"] == "implement"
    assert result["owner"] != old["owner"]
    assert read_session(bundle)["session_id"] == old["session_id"]
    monkeypatch.setenv(SESSION_ENV, result["owner"])
    apply_helper.main(["abandon", "example"])
    assert read_session(bundle) is None
    assert (bundle / "todo.json").read_bytes() == todo
    assert _git(repo, "status", "--porcelain") == git_status
    assert (repo / "new.txt").read_bytes() == b"Chosen changes\n"


@pytest.mark.slow
@pytest.mark.parametrize("recorded", [False, True])
def test_resume_recovers_commit_and_never_creates_a_second_one(
    bundle, capsys, monkeypatch, owned_checkout, recorded,
):
    repo = owned_checkout
    cmd = ["commit-task", "--name", "example", "--id", "1"]
    git = apply_commit._git

    def interrupt_after_commit(cwd, *args, **kwargs):
        output = git(cwd, *args, **kwargs)
        if args[0] == "commit":
            raise KeyboardInterrupt
        return output

    with monkeypatch.context() as patch:
        patch.setattr("sys.stdin", StringIO("feat: commit once"))
        if recorded:
            apply_helper.main(cmd)
            title = json.loads(capsys.readouterr().out)["commit_title"]
            todo_helper.main(["edit", "example", "--id", "1", "--commit-title", title])
        else:
            patch.setattr(apply_commit, "_git", interrupt_after_commit)
            with pytest.raises(KeyboardInterrupt):
                apply_helper.main(cmd)
            assert not read_session(bundle)["commit_intent"].get("committed_head")
    head = _git(repo, "rev-parse", "HEAD")
    with pytest.raises(SystemExit, match="cannot abandon"):
        apply_helper.main(["abandon", "example"])
    monkeypatch.delenv(SESSION_ENV)
    apply_helper.main(["resume", "example", "--confirm-stopped"])
    result = json.loads(capsys.readouterr().out)
    assert result["resume_phase"] == "review"
    assert read_session(bundle)["commit_intent"]["committed_head"] == head
    assert _git(repo, "rev-list", "--count", "HEAD") == "2"
    monkeypatch.setenv(SESSION_ENV, result["owner"])
    assert prompt._build_metadata("apply-one-task", "example")["resume_phase"] == "review"


@pytest.mark.slow
def test_resume_rejects_commit_not_matched_to_intent(bundle, monkeypatch, owned_checkout):
    repo = owned_checkout
    _git(repo, "commit", "-m", "unrelated commit")
    before = read_session(bundle)
    monkeypatch.delenv(SESSION_ENV)
    with pytest.raises(SystemExit, match="cannot verify apply commit"):
        apply_helper.main(["resume", "example", "--confirm-stopped"])
    assert read_session(bundle) == before
    assert not json.loads((bundle / "todo.json").read_text())[0]["commit_title"]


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


@pytest.mark.slow
@pytest.mark.parametrize("commit", [True, False])
def test_resume_between_steps_keeps_completed_task_and_selects_next(
    bundle, capsys, monkeypatch, owned_checkout, commit,
):
    repo = owned_checkout
    if commit:
        monkeypatch.setattr("sys.stdin", StringIO("feat: apply first step"))
        apply_helper.main(["commit-task", "--name", "example", "--id", "1"])
        result = json.loads(capsys.readouterr().out)
        todo_helper.main(["edit", "example", "--id", "1", "--commit-title", result["commit_title"]])
    else:
        _git(repo, "rm", "--cached", "new.txt")
        (repo / "new.txt").unlink()
        todo_helper.main(["edit", "example", "--id", "1", "--skip-commit", "true"])
    apply_helper.main(["complete-step", "--name", "example", "--id", "1"])
    assert json.loads(capsys.readouterr().out)["remaining"] == 1
    prior = read_session(bundle)
    assert prior["phase"] == "step-completed"
    todo = (bundle / "todo.json").read_bytes()
    head = _git(repo, "rev-parse", "HEAD")

    monkeypatch.delenv(SESSION_ENV)
    if commit:
        _git(repo, "update-ref", "refs/heads/main", f"{head}^")
    else:
        _git(repo, "commit", "--allow-empty", "-m", "Unrelated")
    with pytest.raises(SystemExit, match="differs from completed step 1 tip"):
        apply_helper.main(["resume", "example", "--confirm-stopped"])
    assert read_session(bundle) == prior
    _git(repo, "update-ref", "refs/heads/main", head)
    apply_helper.main(["resume", "example", "--confirm-stopped"])
    resumed = json.loads(capsys.readouterr().out)
    assert resumed["owner"] != prior["owner"]
    assert resumed["resume_phase"] == "select-task"
    assert resumed["task_id"] == 2
    assert (bundle / "todo.json").read_bytes() == todo
    assert _git(repo, "rev-parse", "HEAD") == head
    monkeypatch.setenv(SESSION_ENV, resumed["owner"])
    assert prompt._build_metadata("apply-one-task", "example")["current_task_id"] == 2


@pytest.mark.slow
@pytest.mark.parametrize("owned_checkout", ["linked"], indirect=True)
def test_resume_returns_bound_paths_without_precheck_output(
    bundle, capsys, monkeypatch, owned_checkout,
):
    old = read_session(bundle)
    monkeypatch.delenv(SESSION_ENV)
    apply_helper.main(["resume", "example", "--confirm-stopped"])
    result = json.loads(capsys.readouterr().out)
    assert result["owner"] != old["owner"]
    assert result["resume_phase"] == "implement"
    assert result["spex_root"] == old["spex_root"] == str(bundle.parents[1])
    assert result["spex_worktree"] == str(owned_checkout)
