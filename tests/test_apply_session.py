"""Verify apply ownership across task selection and todo completion."""

import json
import os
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
import review_helper
import spec_lock
import todo_helper
from spec_session import SESSION_ENV


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    spec = tmp_path / "specs" / "example"
    spec.mkdir(parents=True)
    todo = [{"id": i, "name": f"Task {i}", "details": "Implement", "completed_at": "",
             "commit_title": ""} for i in (1, 2)]
    (spec / "todo.json").write_text(json.dumps(todo), encoding="utf-8")
    (spec / "meta.json").write_text("{}", encoding="utf-8")
    (spec / "spec.md").write_text("# Requirements", encoding="utf-8")
    for module in (common, create_helper, prompt, review_helper, todo_helper):
        monkeypatch.setattr(module, "resolve_spec_dir", lambda *_a, **_kw: spec)
    return spec


def test_activity_and_completion_share_task_writes(bundle, monkeypatch):
    import step_timing

    session = spec_lock.acquire(bundle, "apply")
    task = common.load_todo(bundle)[0]
    step_timing.start(task, "2026-12-23T10:00:00+08:00", session["id"])
    lock = spec_lock.read_lock(bundle)
    assert todo_helper.record_activity(task, lock, "2026-12-23T10:05:00+08:00")
    assert task["timing"]["last_active_at"] == "2026-12-23T10:05:00+08:00"
    monkeypatch.setattr(todo_helper, "local_iso_timestamp", lambda: "2026-12-23T10:08:00+08:00")
    args = SimpleNamespace(acceptance_evidence_stdin=False, commit_title=None)
    todo_helper.prepare_completion(bundle / "todo.json", [task], task, args, allow_implemented=True)
    assert task["timing"]["elapsed_seconds"] == 480
    assert task["timing"]["running_since"] is None
    assert not todo_helper.record_activity(task, lock, task["completed_at"])


@pytest.mark.parametrize("interrupt", [True, False])
def test_prompt_timing_across_sessions(bundle, monkeypatch, capsys, interrupt):
    import apply_recovery

    monkeypatch.setattr(prompt, "bind_task", lambda *_: {"base_head": "1" * 40})
    monkeypatch.setattr(apply_commit, "task_source_checkout", lambda *_: {})
    monkeypatch.setattr(apply_recovery, "recover", lambda *_a, **_kw: {"resume_phase": "implement"})
    clock = ["2026-12-23T10:00:00+08:00"]
    monkeypatch.setattr(todo_helper, "local_iso_timestamp", lambda: clock[0])
    args = ["apply-one-task", "example", "--json"]
    prompt.main(args)
    assert "timing" not in common.load_todo(bundle)[0]
    first = spec_lock.acquire(bundle, "apply")
    monkeypatch.setenv(SESSION_ENV, first["owner"])
    prompt.main(args)
    clock[0] = "2026-12-23T10:05:00+08:00"
    prompt.main(args)
    tasks = common.load_todo(bundle)
    assert tasks[0]["timing"]["session_id"] == first["id"]
    assert tasks[0]["timing"]["running_since"].startswith("2026-12-23T10:00")
    todo_helper.record_activity(tasks[0], spec_lock.read_lock(bundle), clock[0])
    common.atomic_write_json(bundle / "todo.json", tasks)
    if interrupt:
        second = spec_lock.takeover(bundle, first["id"], confirm_stopped=True)
    else:
        spec_lock.release(bundle, first["owner"])
        second = spec_lock.acquire(bundle, "apply-one-step")
    clock[0] = "2026-12-23T10:35:00+08:00"
    monkeypatch.setenv(SESSION_ENV, second["owner"])
    apply_helper.main(["resume", "example"])
    apply_helper.main(["resume", "example"])
    assert common.load_todo(bundle)[0]["timing"]["elapsed_seconds"] == 300
    prompt.main(args)
    clock[0] = "2026-12-23T10:38:00+08:00"
    spec_lock.release(bundle, second["owner"])
    tasks = common.load_todo(bundle)
    assert tasks[0]["timing"]["elapsed_seconds"] == 480
    assert tasks[0]["timing"]["estimated"] is interrupt
    assert "timing" not in tasks[1]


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
                              spex_root=str(bundle.parent))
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
    monkeypatch.setattr("config.get_project_context", lambda *_a: project)
    monkeypatch.setattr("apply_recovery.get_project_context", lambda: project)
    owner = spec_lock.acquire(bundle, "apply")["owner"]
    monkeypatch.setenv(SESSION_ENV, owner)
    if linked:
        repo = worktree
    else:
        (bundle / "meta.json").write_text(json.dumps({
            "workdir": str(repo), "workspace_bound": True,
        }))
    prompt._build_metadata("apply-one-task", "example")
    (repo / "new.txt").write_text("Chosen changes\n", encoding="utf-8")
    _git(repo, "add", "new.txt")
    return repo


@pytest.mark.slow
def test_execution_reads_published_design_after_main_and_repository_move(
    bundle, monkeypatch, owned_checkout,
):
    repo = owned_checkout
    _git(repo, "commit", "-m", "Add reference")
    todo = bundle / "todo.json"
    tasks = json.loads(todo.read_text(encoding="utf-8"))
    tasks[0]["completed_at"] = "saved"
    todo.write_text(json.dumps(tasks), encoding="utf-8")
    original_todo = todo.read_bytes()
    (bundle / "spec.md").write_text(
        "# Design at A\n[Reference](spex-repo:/new.txt)", encoding="utf-8",
    )
    prompt._build_metadata("apply-one-task", "example")
    assert todo.read_bytes() == original_todo
    metadata = json.loads((bundle / "meta.json").read_text(encoding="utf-8"))
    assert "execution_bindings" not in metadata
    assert not (bundle / ".executions").exists()

    _git(repo, "rm", "new.txt")
    _git(repo, "commit", "-m", "Remove reference")
    (bundle / "spec.md").rename(bundle / "replacement.md")
    (bundle / "replacement.md").write_text("# New design", encoding="utf-8")
    metadata["artifacts"] = [
        {"path": "replacement.md", "role": "main", "kind": "specification", "format": "markdown"},
    ]
    metadata["execution_bindings"] = {"2": {"snapshot": "unavailable legacy snapshot"}}
    (bundle / "meta.json").write_text(json.dumps(metadata), encoding="utf-8")
    for template in ("apply-review", "apply-fix"):
        context = prompt._build_metadata(template, "example")
        assert "# New design" in context["spec_content"]

    with monkeypatch.context() as patch:
        second_oid = _git(repo, "rev-parse", "HEAD")
        patch.setattr(prompt, "bind_task", lambda *_: {"base_head": second_oid})
        context = prompt._build_metadata("apply-one-task", "example")
        assert context["implementation_spec_path"] == str(bundle / "replacement.md")


def test_execute_fails_before_rendering_if_design_anchor_is_missing(
    bundle, monkeypatch, capsys,
):
    active = spec_lock.acquire(bundle, "apply")
    monkeypatch.setenv(SESSION_ENV, active["owner"])
    monkeypatch.setattr(prompt, "bind_task", lambda *_: {"base_head": "1" * 40})

    todo = bundle / "todo.json"
    tasks = json.loads(todo.read_text())
    tasks[0]["details"] = "[Missing design](spec.md#missing)"
    todo.write_text(json.dumps(tasks))
    with pytest.raises(SystemExit, match="spec.md#missing"):
        prompt.main(["apply-one-task", "example", "--json"])
    assert capsys.readouterr().out == ""
    metadata = json.loads((bundle / "meta.json").read_text(encoding="utf-8"))
    assert "execution_bindings" not in metadata


def test_owned_apply_fails_before_rendering_if_implicit_main_is_missing(
    bundle, monkeypatch, capsys,
):
    active = spec_lock.acquire(bundle, "apply")
    monkeypatch.setenv(SESSION_ENV, active["owner"])
    monkeypatch.setattr(prompt, "bind_task", lambda *_: {"base_head": "1" * 40})
    (bundle / "spec.md").unlink()

    with pytest.raises(SystemExit, match=r"spec\.md not found"):
        prompt.main(["apply-one-task", "example", "--json"])
    assert capsys.readouterr().out == ""


@pytest.mark.slow
def test_resume_defers_clean_branch_switch_to_precheck(bundle, owned_checkout, monkeypatch, capsys):
    repo = owned_checkout
    _git(repo, "switch", "-c", "spex/example")
    _git(repo, "commit", "-m", "Finish first step")
    _git(repo, "switch", "main")
    meta = common.load_meta(bundle)
    meta.spex_branch = "spex/example"
    meta.main_worktree = str(repo)
    common.atomic_write_json(bundle / "meta.json", meta.to_dict())
    tasks = common.load_todo(bundle)
    tasks[0]["completed_at"] = "saved"
    common.atomic_write_json(bundle / "todo.json", tasks)
    resume = ["resume", "example"]

    pending = repo / "pending.txt"
    pending.write_text("Unrelated work")
    with pytest.raises(SystemExit, match="inspect existing changes.*pending.txt"):
        apply_helper.main(resume)
    assert pending.read_text() == "Unrelated work"
    pending.unlink()
    apply_helper.main(resume)
    assert json.loads(capsys.readouterr().out) == {"resume_phase": "precheck"}
    assert _git(repo, "branch", "--show-current") == "main"
    monkeypatch.setattr(hooks, "run_pre_action", lambda *_a, **_kw: None)
    apply_helper.main(["precheck", "--name", "example", "--json"])
    assert json.loads(capsys.readouterr().out)["spex_branch"] == "spex/example"
    assert _git(repo, "branch", "--show-current") == "spex/example"
    assert common.load_todo(bundle) == tasks


@pytest.mark.slow
def test_resume_requires_bound_branch_after_implementation(bundle, owned_checkout):
    meta = common.load_meta(bundle)
    meta.spex_branch = "spex/example"
    common.atomic_write_json(bundle / "meta.json", meta.to_dict())
    tasks = common.load_todo(bundle)
    tasks[0]["implemented_at"] = "2026-12-16T00:00:00Z"
    for title in ("", "1234567: First step"):
        tasks[0]["commit_title"] = title
        common.atomic_write_json(bundle / "todo.json", tasks)
        with pytest.raises(SystemExit, match="branch 'main' does not match 'spex/example'"):
            apply_helper.main(["resume", "example"])


@pytest.mark.slow
@pytest.mark.parametrize("untracked", [False, True])
def test_recovery_checks_changes_before_dispatch(
    bundle, owned_checkout, capsys, monkeypatch, untracked,
):
    if untracked:
        _git(owned_checkout, "config", "status.showUntrackedFiles", "no")
        _git(owned_checkout, "rm", "--cached", "new.txt")
    resume = ["resume", "example"]
    with pytest.raises(SystemExit, match="inspect existing changes.*new.txt"):
        prompt._build_metadata("apply-one-task", "example")
    with pytest.raises(SystemExit, match="inspect existing changes.*new.txt"):
        apply_helper.main(resume)
    tasks = common.load_todo(bundle)
    tasks[0]["implemented_at"] = "2026-12-16T00:00:00Z"
    (bundle / "todo.json").write_text(json.dumps(tasks))
    apply_helper.main(resume)
    result = json.loads(capsys.readouterr().out)
    assert result["resume_phase"] == "commit"
    assert prompt._build_metadata("apply-one-task", "example")["resume_phase"] == "commit"
    if untracked:
        (owned_checkout / "new.txt").unlink()
    else:
        _git(owned_checkout, "rm", "-f", "new.txt")
    with pytest.raises(SystemExit, match="cannot verify implemented changes"):
        prompt._build_metadata("apply-one-task", "example")
    apply_helper.main(resume)
    assert json.loads(capsys.readouterr().out)["resume_phase"] == "commit"
    assert not common.load_todo(bundle)[0]["commit_title"]


def commit_first(repo, capsys, monkeypatch):
    head = _git(repo, "rev-parse", "HEAD")
    args = ["--name", "example", "--id", "1", "--head", head]
    apply_helper.main(["record-implementation", *args])
    assert json.loads(capsys.readouterr().out)["implemented_at"]
    monkeypatch.setattr(sys, "stdin", StringIO("feat: record authored work"))
    apply_helper.main(["commit-task", *args])
    return json.loads(capsys.readouterr().out)


@pytest.mark.slow
def test_owned_commit_uses_recorded_author(capsys, bundle, monkeypatch, owned_checkout):
    (bundle / "meta.json").write_text(json.dumps({
        "user_name": "Recorded Author", "user_email": "author@example.invalid",
    }), encoding="utf-8")
    commit_first(owned_checkout, capsys, monkeypatch)
    assert _git(owned_checkout, "log", "-1", "--format=%an <%ae>") == (
        "Recorded Author <author@example.invalid>"
    )


@pytest.mark.slow
def test_apply_review_rejects_unrelated_head_and_accepts_verified_amend(
    bundle, capsys, monkeypatch, owned_checkout,
):
    repo = owned_checkout
    result = commit_first(repo, capsys, monkeypatch)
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

    original = (bundle / "todo.json").read_bytes()
    try:
        apply_helper.main(["complete-step", "--name", "example", "--id", "1", "--head", fixed])
        assert common.load_todo(bundle)[0]["commit_title"].startswith(fixed[:7])
    finally:
        (bundle / "todo.json").write_bytes(original)
    _git(repo, "commit", "--allow-empty", "-m", "Unrelated")
    with pytest.raises(SystemExit, match="HEAD moved.*recover step 1 review"):
        prompt._build_metadata("apply-one-task", "example")
    assert common.load_todo(bundle)[0]["commit_title"] == result["commit_title"]


@pytest.mark.slow
@pytest.mark.parametrize("owned_checkout", ["linked", "in-place"], indirect=True)
def test_hold_across_steps_and_resume_tail(bundle, capsys, monkeypatch, owned_checkout):
    repo = owned_checkout
    with apply_helper.guard_apply(bundle, write=True, required=True) as active:
        monkeypatch.setattr(todo_helper, "local_iso_timestamp", lambda: "2026-12-23T10:00:00+08:00")
        todo_helper.start_step(bundle, active, 1)
    monkeypatch.setattr(common, "local_iso_timestamp", lambda: "2026-12-23T10:05:00+08:00")
    result = commit_first(repo, capsys, monkeypatch)
    timing = common.load_todo(bundle)[0]["timing"]
    assert timing["last_active_at"] == "2026-12-23T10:05:00+08:00"
    assert timing["estimated"] is False
    monkeypatch.setattr(todo_helper, "local_iso_timestamp", lambda: "2026-12-23T10:08:00+08:00")
    head = result["commit_oid"]
    args = ["--name", "example", "--head", head]
    lock = spec_lock.status(bundle)
    apply_helper.main(["resume", "example"])
    assert json.loads(capsys.readouterr().out)["resume_phase"] == "review"
    apply_helper.main(["complete-step", *args, "--id", "1"])
    assert json.loads(capsys.readouterr().out)["remaining"] == 1
    assert spec_lock.status(bundle) == lock
    timing = common.load_todo(bundle)[0]["timing"]
    assert timing["elapsed_seconds"] == 480
    assert timing["running_since"] is None
    assert prompt._build_metadata("apply-one-task", "example")["current_task_id"] == 2
    spec_lock.release(bundle, os.environ[SESSION_ENV])
    owner = spec_lock.acquire(bundle, "apply-one-step")["owner"]
    monkeypatch.setenv(SESSION_ENV, owner)
    tasks = common.load_todo(bundle)
    tasks[-1]["skip_commit"] = "auto"
    (bundle / "todo.json").write_text(json.dumps(tasks))
    calls = []

    def fail_hook(spec, *, require_success):
        assert require_success
        calls.append(spec)
        raise OSError("hook interrupted")

    monkeypatch.setattr(apply_helper, "_run_post_action", fail_hook)
    with pytest.raises(SystemExit) as failure:
        apply_helper.main(["complete-step", *args, "--id", "2"])
    assert failure.value.code == 5
    assert common.is_spec_completed(bundle)
    spec_lock.release(bundle, owner)
    owner = spec_lock.acquire(bundle, "apply-one-step")["owner"]
    monkeypatch.setenv(SESSION_ENV, owner)
    apply_helper.main(["resume", "example"])
    assert json.loads(capsys.readouterr().out)["all_done"]
    assert calls == [bundle]
    spec_lock.release(bundle, owner)
    assert not spec_lock.read_lock(bundle)


@pytest.mark.parametrize("command", ["apply", "apply-one-step"])
def test_precheck_failure_preserves_task_progress(bundle, capsys, monkeypatch, command):
    owner = spec_lock.acquire(bundle, command)["owner"]
    monkeypatch.setenv(SESSION_ENV, owner)
    calls = []

    def interrupt(*args, **kwargs):
        calls.append(kwargs["workdir"])
        raise SystemExit("interrupted")

    def fail(*args):
        raise SystemExit("branch validation failed")

    precheck = ["precheck", "--name", "example", "--json"]
    monkeypatch.setattr(apply_helper, "_prepare_workspace", fail)
    monkeypatch.setattr(hooks, "run_pre_action", interrupt)
    monkeypatch.setattr(apply_helper, "bind_task", lambda *_: {})
    with pytest.raises(SystemExit, match="branch validation failed"):
        apply_helper.main(precheck)
    assert not calls
    apply_helper.main(["abandon", "example"])
    assert json.loads(capsys.readouterr().out)["resume_phase"] == "precheck"
    monkeypatch.setattr(apply_helper, "_prepare_workspace", lambda *_: None)
    with pytest.raises(SystemExit, match="interrupted"):
        apply_helper.main(precheck)
    apply_helper.main(["resume", "example"])
    assert json.loads(capsys.readouterr().out)["resume_phase"] == "precheck"
    assert len(calls) == 1
    assert "pending_action" not in common.load_todo(bundle)[0]
    spec_lock.release(bundle, owner)


@pytest.mark.slow
def test_resume_uses_published_checkout_after_git_interrupt(
    bundle, owned_checkout, capsys, monkeypatch,
):
    repo = owned_checkout
    run = apply_commit._run_commit

    def interrupt(*args):
        run(*args)
        raise InterruptedError("after Git")

    monkeypatch.setattr(apply_commit, "_run_commit", interrupt)
    with pytest.raises(SystemExit, match="after Git"):
        commit_first(repo, capsys, monkeypatch)
    assert not common.load_todo(bundle)[0]["commit_title"]
    other = repo.with_name("other")
    _git(repo, "worktree", "add", "-b", "other", str(other))
    context = SimpleNamespace(top_workdir=other, cwd=other, config={})
    monkeypatch.setattr(apply_commit, "get_project_context", lambda: context)
    _git(repo, "tag", "main")
    apply_helper.main(["resume", "example"])
    result = json.loads(capsys.readouterr().out)
    assert result["coding_path"] == str(repo.resolve())
    assert result["resume_phase"] == "commit"
    assert not common.load_todo(bundle)[0]["commit_title"]
    head = _git(repo, "rev-parse", "HEAD")
    apply_helper.main(["record-commit", "--name", "example", "--id", "1", "--head", head])
    assert json.loads(capsys.readouterr().out)["commit_oid"] == head
    apply_helper.main(["resume", "example"])
    result = json.loads(capsys.readouterr().out)
    assert result["resume_phase"] == "review"
    assert _git(repo, "rev-list", "--count", "HEAD") == "2"
    assert "pending_action" not in common.load_todo(bundle)[0]
    with pytest.raises(SystemExit, match="HEAD changed"):
        apply_helper.main(["complete-step", "--name", "example", "--id", "1", "--head", "stale"])
    assert not common.load_todo(bundle)[0]["completed_at"]
