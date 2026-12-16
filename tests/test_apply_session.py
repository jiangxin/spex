"""Verify apply ownership across task selection and todo completion."""

import json
import subprocess
import sys
from io import StringIO
from types import SimpleNamespace

import apply_commit
import apply_helper
import apply_tail
import common
import create_helper
import hooks
import prompt
import pytest
import review_helper
import todo_helper
from spec_session import SESSION_ENV, read_session, update_session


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
    monkeypatch.setattr(apply_helper, "_prepare_workspace", reject_branch)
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
    monkeypatch.setattr(apply_helper, "_prepare_workspace", lambda *_a, **_kw: None)
    with pytest.raises(SystemExit, match="hook interrupted"):
        apply_helper.main(precheck)
    assert read_session(bundle)["phase"] == "precheck-hook-running"
    with pytest.raises(SystemExit, match="pre-action outcome is unverified"):
        apply_helper.main(["abandon", "example"])
    with pytest.raises(SystemExit, match="branch setup cannot start"):
        apply_helper.main(precheck)
    assert calls == ["hook"]


@pytest.fixture
def clean_checkout(bundle, monkeypatch):
    checkout = {"worktree": str(bundle), "branch": "main", "base_head": "a" * 40}
    monkeypatch.setattr(apply_commit, "git_checkout", lambda _spec, **_kwargs: checkout)
    monkeypatch.setattr(apply_helper, "collect_dirty", lambda root, cwd: (False, [], root))


def test_apply_retains_ownership_until_authorized_step_completion(
    bundle, capsys, monkeypatch, clean_checkout,
):
    apply_helper.main(["start-session", "--name", "example"])
    owner = json.loads(capsys.readouterr().out)["owner"]
    start = ["finish-session", "--name", "example"]
    monkeypatch.setenv(SESSION_ENV, owner)
    with pytest.raises(SystemExit, match="no verified completed step"):
        apply_helper.main(start)
    assert prompt._build_metadata("apply-one-task", "example")["current_task_id"] == 1
    todo_helper.main(["edit", "example", "--id", "1", "--skip-commit", "true"])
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
    assert not task["commit_title"] and task["completed_at"]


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
def test_execution_reads_published_design_after_main_and_repository_move(
    bundle, monkeypatch, owned_checkout,
):
    repo = owned_checkout
    _git(repo, "commit", "-m", "Add reference")
    read_session_before = read_session(bundle)
    # Start an independent task selection at the new repository tip.
    update_session(bundle, read_session_before["owner"], phase="selected")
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
    from spec_session import start_session

    active = start_session(bundle, "apply", phase="selected")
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
    from spec_session import start_session

    active = start_session(bundle, "apply", phase="selected")
    monkeypatch.setenv(SESSION_ENV, active["owner"])
    monkeypatch.setattr(prompt, "bind_task", lambda *_: {"base_head": "1" * 40})
    (bundle / "spec.md").unlink()

    with pytest.raises(SystemExit, match=r"spec\.md not found"):
        prompt.main(["apply-one-task", "example", "--json"])
    assert capsys.readouterr().out == ""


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
    assert _git(repo, "log", "-1", "--format=%B") == "feat: apply changes"
    assert before["commit_intent"]["reflog_action"] in _git(repo, "reflog", "-1", "--format=%gs")
    assert read_session(bundle)["commit_intent"]["committed_head"] == head
    assert _git(repo, "log", "-1", "--format=%an <%ae>") == "Apply Test <test@example.invalid>"


@pytest.mark.slow
def test_owned_commit_uses_recorded_author(bundle, monkeypatch, owned_checkout):
    (bundle / "meta.json").write_text(json.dumps({
        "user_name": "Recorded Author", "user_email": "author@example.invalid",
    }), encoding="utf-8")
    monkeypatch.setattr("sys.stdin", StringIO("feat: record authored work"))
    apply_helper.main(["commit-task", "--name", "example", "--id", "1"])
    assert _git(owned_checkout, "log", "-1", "--format=%an <%ae>") == (
        "Recorded Author <author@example.invalid>"
    )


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


@pytest.mark.parametrize("action", [None, {"action": "post", "started": False},
                                    {"action": "post", "started": True}])
def test_pending_tail_precedes_completion(bundle, action):
    path = bundle / "todo.json"
    tasks = common.load_todo(bundle)
    for item in tasks:
        item["completed_at"] = "2026-12-16T00:00:00Z"
    tasks[-1]["pending_action"] = action
    original = json.dumps(tasks)
    path.write_text(original)
    spec = common.Spec.from_dir(bundle)
    assert spec.todo_progress == (2, 2)
    assert not spec.is_completed and not common.is_spec_completed(bundle)
    assert common.has_undone_tasks(bundle)
    assert not common.find_completed_specs(bundle.parent, None, force=True, all_projects=True)
    with pytest.raises(SystemExit, match="pending_action"):
        apply_helper.main(["start-session", "--name", "example"])
    with pytest.raises(SystemExit, match="pending_action"):
        prompt._build_metadata("apply-one-task", "example")
    assert path.read_text() == original
    del tasks[-1]["pending_action"]
    path.write_text(json.dumps(tasks))
    assert common.Spec.from_dir(bundle).is_completed and common.is_spec_completed(bundle)
    assert not common.has_undone_tasks(bundle)


@pytest.mark.slow
@pytest.mark.parametrize("untracked", [False, True])
def test_recovery_checks_changes_before_dispatch(
    bundle, owned_checkout, capsys, monkeypatch, untracked,
):
    if untracked:
        _git(owned_checkout, "config", "status.showUntrackedFiles", "no")
        _git(owned_checkout, "rm", "--cached", "new.txt")
    # Keep the test repository outside the directory ignored by dirty checks.
    active = read_session(bundle)
    update_session(bundle, active["owner"], spex_root=str(bundle.parent))
    resume = ["resume", "example", "--confirm-stopped"]
    with pytest.raises(SystemExit, match="inspect existing changes.*new.txt"):
        prompt._build_metadata("apply-one-task", "example")
    monkeypatch.delenv(SESSION_ENV)
    with pytest.raises(SystemExit, match="inspect existing changes.*new.txt"):
        apply_helper.main(resume)
    tasks = common.load_todo(bundle)
    tasks[0]["implemented_at"] = "2026-12-16T00:00:00Z"
    (bundle / "todo.json").write_text(json.dumps(tasks))
    apply_helper.main(resume)
    result = json.loads(capsys.readouterr().out)
    assert result["resume_phase"] == "commit"
    monkeypatch.setenv(SESSION_ENV, result["owner"])
    assert prompt._build_metadata("apply-one-task", "example")["resume_phase"] == "commit"
    if untracked:
        (owned_checkout / "new.txt").unlink()
    else:
        _git(owned_checkout, "rm", "-f", "new.txt")
    with pytest.raises(SystemExit, match="cannot verify implemented changes"):
        prompt._build_metadata("apply-one-task", "example")
    monkeypatch.delenv(SESSION_ENV)
    with pytest.raises(SystemExit, match="cannot verify implemented changes"):
        apply_helper.main(resume)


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
    if not recorded:
        tasks = common.load_todo(bundle)
        tasks[0]["implemented_at"] = "2026-12-16T00:00:00Z"
        (bundle / "todo.json").write_text(json.dumps(tasks))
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
    active = read_session(bundle)
    update_session(bundle, active["owner"], commit_intent={
        "tree": _git(repo, "write-tree"),
        "reflog_action": f"spex apply {active['session_id']}/1",
    })
    _git(repo, "commit", "-m", "unrelated commit")
    before = read_session(bundle)
    monkeypatch.delenv(SESSION_ENV)
    with pytest.raises(SystemExit, match="cannot verify apply commit"):
        apply_helper.main(["resume", "example", "--confirm-stopped"])
    assert read_session(bundle) == before
    assert not json.loads((bundle / "todo.json").read_text())[0]["commit_title"]


@pytest.mark.slow
def test_resume_accepts_legacy_commit_trailer(bundle, capsys, monkeypatch, owned_checkout):
    repo = owned_checkout
    active = read_session(bundle)
    marker = f"Spex-Apply-Task: {active['session_id']}/1"
    update_session(bundle, active["owner"], commit_intent={
        "tree": _git(repo, "write-tree"),
        "marker": marker,
    })
    _git(repo, "commit", "-m", "feat: complete legacy task", "-m", marker)
    monkeypatch.delenv(SESSION_ENV)
    apply_helper.main(["resume", "example", "--confirm-stopped"])
    assert json.loads(capsys.readouterr().out)["resume_phase"] == "review"


@pytest.fixture
def owned_last_step(bundle, capsys, monkeypatch, clean_checkout):
    todo = bundle / "todo.json"
    todo.write_text(json.dumps(json.loads(todo.read_text())[:1]), encoding="utf-8")
    monkeypatch.setattr(apply_helper, "has_apply_post_action", lambda _spec: True)
    apply_helper.main(["start-session", "--name", "example"])
    monkeypatch.setenv(SESSION_ENV, json.loads(capsys.readouterr().out)["owner"])
    prompt._build_metadata("apply-one-task", "example")
    return ["complete-step", "--name", "example", "--id", "1"]


@pytest.mark.parametrize("hook_exists", [False, True])
def test_resume_after_todo_persistence_leaves_hook_manual(
    bundle, capsys, monkeypatch, owned_last_step, hook_exists,
):
    calls = []
    transaction = apply_helper._complete_step_transaction

    def interrupt(spec, args, **kwargs):
        transaction(spec, args, **kwargs)
        raise KeyboardInterrupt

    def hook(spec, *, before_execute, require_success):
        assert require_success
        before_execute()
        calls.append(spec)

    monkeypatch.setattr(apply_helper, "has_apply_post_action", lambda _spec: hook_exists)
    monkeypatch.setattr(apply_helper, "_complete_step_transaction", interrupt)
    monkeypatch.setattr(apply_helper, "_run_post_action", hook)
    with pytest.raises(KeyboardInterrupt):
        apply_helper.main(owned_last_step)
    path = bundle / "todo.json"
    completed = path.read_bytes()
    assert json.loads(completed)[0]["completed_at"]
    assert read_session(bundle)["phase"] == "completing"
    assert not calls
    monkeypatch.delenv(SESSION_ENV)
    apply_helper.main(["resume", "example", "--confirm-stopped"])
    result = json.loads(capsys.readouterr().out)
    assert not calls
    if hook_exists:
        assert result["resume_phase"] == "post-action" and result["post_action"] == "pending"
        monkeypatch.setenv(SESSION_ENV, result["owner"])
        apply_helper.main(["post-action", "--name", "example"])
        assert calls == [bundle]
    else:
        assert result["resume_phase"] == "finished"
    assert read_session(bundle) is None
    assert path.read_bytes() == completed


@pytest.mark.parametrize("state", ["started", "failed", "succeeded"])
def test_resume_does_not_repeat_a_started_or_completed_hook(
    bundle, capsys, monkeypatch, owned_last_step, state,
):
    calls = []
    finish = apply_tail.finish_post_action

    def hook(spec, *, before_execute, require_success):
        assert require_success
        before_execute()
        calls.append(spec)
        if state == "started":
            raise KeyboardInterrupt
        if state == "failed" and len(calls) == 1:
            raise RuntimeError("post-action exited with status 7")

    def interrupt_after_success(*args):
        finish(*args)
        raise KeyboardInterrupt

    monkeypatch.setattr(apply_helper, "_run_post_action", hook)
    if state == "succeeded":
        monkeypatch.setattr(apply_tail, "finish_post_action", interrupt_after_success)
    interruption = KeyboardInterrupt if state == "succeeded" else SystemExit
    with pytest.raises(interruption):
        apply_helper.main(owned_last_step)
    path = bundle / "todo.json"
    completed = path.read_bytes()
    assert read_session(bundle)["post_action"] == state
    monkeypatch.delenv(SESSION_ENV)
    apply_helper.main(["resume", "example", "--confirm-stopped"])
    result = json.loads(capsys.readouterr().out)
    assert calls == [bundle]
    if state == "succeeded":
        assert result["resume_phase"] == "finished"
    else:
        assert result["resume_phase"] == "post-action" and result["post_action"] == state
        monkeypatch.setenv(SESSION_ENV, result["owner"])
        recovery = ["post-action", "--name", "example"]
        with pytest.raises(SystemExit):
            apply_helper.main(recovery)
        assert calls == [bundle]
        uncertain = read_session(bundle)
        with monkeypatch.context() as patch:
            patch.setattr(apply_helper, "_run_post_action", lambda *_a, **_kw: None)
            with pytest.raises(SystemExit, match="5"):
                apply_helper.main([*recovery, "--retry"])
        assert read_session(bundle) == uncertain
        selector = "--retry" if state == "failed" else "--confirm-succeeded"
        apply_helper.main([*recovery, selector])
        assert len(calls) == (2 if state == "failed" else 1)
    assert read_session(bundle) is None
    assert path.read_bytes() == completed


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
@pytest.mark.parametrize("committed", [True, False])
def test_normal_completion_and_release_reject_same_branch_drift(
    bundle, capsys, monkeypatch, owned_checkout, committed,
):
    repo = owned_checkout
    if committed:
        monkeypatch.setattr("sys.stdin", StringIO("feat: apply first step"))
        apply_helper.main(["commit-task", "--name", "example", "--id", "1"])
        title = json.loads(capsys.readouterr().out)["commit_title"]
        todo_helper.main(["edit", "example", "--id", "1", "--commit-title", title])
    else:
        _git(repo, "rm", "--cached", "new.txt")
        (repo / "new.txt").unlink()
        todo_helper.main(["edit", "example", "--id", "1", "--skip-commit", "true"])
    expected = _git(repo, "rev-parse", "HEAD")
    _git(repo, "commit", "--allow-empty", "-m", "Unrelated")
    unrelated = _git(repo, "rev-parse", "HEAD")
    complete = ["complete-step", "--name", "example", "--id", "1"]
    todo_path = bundle / "todo.json"
    original = todo_path.read_bytes()

    with pytest.raises(SystemExit, match="HEAD .* (recover step|completion tip)"):
        apply_helper.main(complete)
    assert todo_path.read_bytes() == original
    assert read_session(bundle)["phase"] == "running"
    assert not (bundle / "todo.json.lock").exists()

    _git(repo, "update-ref", "refs/heads/main", expected)
    apply_helper.main(complete)
    assert json.loads(capsys.readouterr().out)["remaining"] == 1
    _git(repo, "update-ref", "refs/heads/main", unrelated)
    with pytest.raises(SystemExit, match="differs from completed step 1 tip"):
        apply_helper.main(["finish-session", "--name", "example"])
    assert read_session(bundle)["phase"] == "step-completed"
    _git(repo, "update-ref", "refs/heads/main", expected)
    apply_helper.main(["finish-session", "--name", "example"])
    assert read_session(bundle) is None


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
    assert result["coding_path"] == str(owned_checkout)


@pytest.mark.slow
@pytest.mark.parametrize("workspace_bound", [False, True])
def test_resume_in_place_from_another_checkout(
    bundle, capsys, monkeypatch, owned_checkout, workspace_bound,
):
    other = owned_checkout.with_name("other")
    _git(owned_checkout, "worktree", "add", "-b", "other", str(other))
    if workspace_bound:
        (bundle / "meta.json").write_text(json.dumps({
            "workspace_bound": True, "workdir": str(owned_checkout),
        }), encoding="utf-8")
    project = SimpleNamespace(top_workdir=other, cwd=other)
    monkeypatch.setattr(apply_commit, "get_project_context", lambda: project)
    monkeypatch.delenv(SESSION_ENV)

    apply_helper.main(["resume", "example", "--confirm-stopped"])
    result = json.loads(capsys.readouterr().out)
    assert result["resume_phase"] == "implement"
    assert result["spex_worktree"] == ""
    assert result["coding_path"] == str(owned_checkout)
