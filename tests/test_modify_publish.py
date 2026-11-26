"""Verify staged publication rejects invalid inputs before changing live files."""

import json
import subprocess
from dataclasses import asdict
from types import SimpleNamespace

import modify_publish
import pytest
import todo_helper
from common import SpecMeta
from config import ProjectContext
from modify_publish import prepare_publication
from modify_stage import bundle_files, fingerprint, materialize
from spec_artifacts import DEFAULT_MAIN, ArtifactError
from spec_session import SESSION_ENV, read_session, start_session, update_session


@pytest.fixture
def draft(tmp_path):
    live = tmp_path / "spec"
    live.mkdir()
    (live / "spec.md").write_text("# Original", encoding="utf-8")
    (live / "meta.json").write_text('{"custom": true}', encoding="utf-8")
    tasks = [{"id": index, "name": f"Task {index}", "details": "Verify",
              "completed_at": "saved" if index == 1 else "", "commit_title": ""}
             for index in (1, 2)]
    (live / "todo.json").write_text(json.dumps(tasks), encoding="utf-8")

    def stage():
        active = start_session(live, "modify", phase="editing")
        candidate, files = materialize(live, active)
        active.update(staged=True, baseline_files=files, pre_action="not_needed")
        return candidate, active

    return live, stage


@pytest.fixture
def owned_draft(draft, monkeypatch):
    import create_helper

    live, stage = draft
    candidate, record = stage()
    owner = record["owner"]
    update_session(
        live, owner, staged=True, baseline_files=record["baseline_files"], pre_action="not_needed",
    )
    monkeypatch.setenv(SESSION_ENV, owner)
    monkeypatch.setattr(create_helper, "resolve_spec_dir", lambda _name, **_: live)
    monkeypatch.setattr(create_helper, "_modify_spec_dir", lambda _name: live)
    def finalize():
        create_helper.main(["finalize-modify", live.name])

    return live, candidate, finalize


def test_staged_finalize_publishes_move_addition_and_todo(owned_draft, monkeypatch):
    live, candidate, finalize = owned_draft
    (candidate / "docs").mkdir()
    (candidate / "spec.md").rename(candidate / "docs/main.md")
    (candidate / "assets").mkdir()
    (candidate / "assets/map.png").write_bytes(b"image")
    (candidate / "docs/main.md").write_text(
        "---\ndescription: Moved\n---\n![Map](../assets/map.png)", encoding="utf-8",
    )
    (candidate / "meta.json").write_text(json.dumps({
        "version": 2, "custom": True,
        "artifacts": [{**asdict(DEFAULT_MAIN), "path": "docs/main.md"}],
    }), encoding="utf-8")
    todo = candidate / "todo.json"
    todo_helper.cmd_transaction(todo, "start")
    tasks = json.loads(todo.read_text())
    tasks[1]["name"] = "Revised task"
    todo.write_text(json.dumps(tasks), encoding="utf-8")
    hooks = []

    def post(_event, _payload, _worktree, _name, *, before_execute, require_success):
        assert require_success
        assert read_session(live)["post_action"] == "pending"
        assert (candidate / "todo.json.lock").exists()
        before_execute()
        assert read_session(live)["post_action"] == "started"
        hooks.append(True)

    monkeypatch.setattr("hooks.run_post_action", post)
    finalize()
    assert hooks == [True]
    assert not candidate.exists() and not (live / "spec.md").exists()
    assert read_session(live) is None
    assert json.loads((live / "meta.json").read_text())["description"] == "Moved"
    assert json.loads((live / "todo.json").read_text()) == tasks
    assert (live / "assets/map.png").read_bytes() == b"image"
    assert not (live / "versions/1").exists()
    assert fingerprint(live / "versions/2", bundle_files(live)) == fingerprint(
        live, bundle_files(live),
    )


@pytest.mark.parametrize("failure", ["install", "hook", "unknown-hook", "todo"])
def test_publication_retains_progress_without_repeating_hook(owned_draft, monkeypatch, failure):
    live, candidate, finalize = owned_draft
    path = candidate / "todo.json"
    todo_helper.cmd_transaction(path, "start")
    hooks = []

    def post(*args, before_execute, require_success):
        before_execute()
        hooks.append(True)
        if failure == "hook":
            raise RuntimeError("post-action exited with status 8")
        if failure == "unknown-hook":
            raise KeyboardInterrupt

    def interrupt_copy(source, target, names, **options):
        copy(source, target, names, **options)
        if target == live:
            raise KeyboardInterrupt

    def fail_commit(*args, **kwargs):
        raise SystemExit(1)

    copy = modify_publish.copy_managed_files
    monkeypatch.setattr("hooks.run_post_action", post)
    if failure == "hook":
        finalize()
        assert read_session(live) is None
        assert (live / "versions/2").is_dir()
        assert hooks == [True]
        return
    with monkeypatch.context() as patch:
        if failure == "install":
            patch.setattr(modify_publish, "copy_managed_files", interrupt_copy)
        elif failure == "todo":
            patch.setattr(todo_helper, "cmd_transaction", fail_commit)
        with pytest.raises(SystemExit if failure == "todo" else KeyboardInterrupt):
            finalize()
    record = read_session(live)
    assert record["phase"] == {
        "install": "publishing", "unknown-hook": "publish-hook", "todo": "publish-commit",
    }[failure]
    assert (candidate / "todo.json.lock").exists()
    assert not (live / "versions/2").exists()
    finalize()
    assert read_session(live) is None
    assert (live / "versions/2").is_dir()
    assert hooks == ([] if failure == "install" else [True])


def test_staged_finalize_without_numbered_snapshots(owned_draft, monkeypatch):
    live, _, finalize = owned_draft
    monkeypatch.setattr(modify_publish, "load_config", lambda: {"save_spec_versions": False})
    finalize()
    assert read_session(live) is None
    assert not (live / "versions").exists()
    assert json.loads((live / "meta.json").read_text())["version"] == 2


@pytest.mark.parametrize("phase", ["publish-hook", "published"])
def test_recover_around_publication_marker(owned_draft, monkeypatch, phase, capsys):
    import create_helper

    live, candidate, finalize = owned_draft
    original = fingerprint(live, bundle_files(live))
    (live / "unmanaged.txt").write_text("keep")
    (candidate / "docs").mkdir()
    (candidate / "spec.md").rename(candidate / "docs/main.md")
    (candidate / "meta.json").write_text(json.dumps({
        "version": 2, "artifacts": [{**asdict(DEFAULT_MAIN), "path": "docs/main.md"}],
    }))
    (candidate / "docs/main.md").write_text("# Revised")
    attempts = []

    def interrupt_post(*_args, before_execute, require_success):
        before_execute()
        attempts.append(True)
        raise KeyboardInterrupt

    def interrupt_cleanup(*_args):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        if phase == "publish-hook":
            patch.setattr("hooks.run_post_action", interrupt_post)
        else:
            patch.setattr(modify_publish, "cleanup_published", interrupt_cleanup)
        with pytest.raises(KeyboardInterrupt):
            finalize()
    record = read_session(live)
    assert record["phase"] == phase
    assert fingerprint(live, bundle_files(live)) == record["publish_files"]
    rollback = ["rollback-modify", live.name]
    resume = ["resume-modify", live.name]
    if phase == "publish-hook":
        with monkeypatch.context() as patch:
            patch.setattr(modify_publish, "finish_session", interrupt_cleanup)
            with pytest.raises(KeyboardInterrupt):
                create_helper.main(rollback)
        assert read_session(live)["phase"] == "rolled-back"
        create_helper.main(rollback)
        assert attempts == [True]
        assert fingerprint(live, bundle_files(live)) == original
        assert not (live / "versions" / "2").exists()
        assert not (live / "docs").exists()
        create_helper.main(rollback)
    else:
        with pytest.raises(SystemExit, match="use resume-modify"):
            create_helper.main(rollback)
        create_helper.main(resume)
        assert fingerprint(live, bundle_files(live)) == record["publish_files"]
        revision = live / "versions" / "2"
        assert fingerprint(revision, record["publish_files"]) == record["publish_files"]
        create_helper.main(resume)
    assert not candidate.exists()
    assert (live / "unmanaged.txt").read_text() == "keep"
    assert read_session(live) is None
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {"already_clean": True}


def test_recover_interrupted_post_action_skips_the_hook(owned_draft, monkeypatch):
    import create_helper

    live, candidate, finalize = owned_draft
    todo_helper.cmd_transaction(candidate / "todo.json", "start")
    attempts = []

    def interrupt(*_args, before_execute, require_success):
        before_execute()
        attempts.append(True)
        raise KeyboardInterrupt

    monkeypatch.setattr("hooks.run_post_action", interrupt)
    with pytest.raises(KeyboardInterrupt):
        finalize()
    create_helper.main(["resume-modify", live.name])
    assert attempts == [True]
    assert read_session(live) is None
    assert not candidate.exists()


@pytest.mark.parametrize("save_versions", [False, True])
def test_recover_after_publication_boundary(owned_draft, monkeypatch, save_versions):
    import create_helper

    live, _, finalize = owned_draft
    settings = {"save_spec_versions": save_versions}
    monkeypatch.setattr(modify_publish, "load_config", lambda: settings)
    action = "verify_published_contents" if save_versions else "cleanup_published"
    with monkeypatch.context() as patch:
        def interrupt(*_args):
            raise KeyboardInterrupt

        patch.setattr(modify_publish, action, interrupt)
        with pytest.raises(KeyboardInterrupt):
            finalize()
    record = read_session(live)
    target = live / "versions/2"
    if save_versions:
        assert fingerprint(target, record["publish_files"]) == record["publish_files"]
    else:
        assert not (live / "versions").exists()
    with pytest.raises(SystemExit, match="use resume-modify"):
        create_helper.main(["rollback-modify", live.name])
    settings["save_spec_versions"] = not save_versions
    create_helper.main(["resume-modify", live.name])
    assert target.exists() is save_versions
    assert read_session(live) is None


def test_publication_plan_validates_moves_and_normalizes_candidate(draft):
    live, stage = draft
    candidate, active = stage()
    (candidate / "notes").mkdir()
    (candidate / "spec.md").rename(candidate / "notes/entry.md")
    (candidate / "notes/entry.md").write_text(
        '---\ndescription: Updated\n---\n<a id="ready"></a>\n# Ready\n',
        encoding="utf-8",
    )
    metadata = {"version": 2, "custom": True,
                "artifacts": [{**asdict(DEFAULT_MAIN), "path": "notes/entry.md"}]}
    (candidate / "meta.json").write_text(json.dumps(metadata), encoding="utf-8")
    tasks = json.loads((candidate / "todo.json").read_text())
    tasks[1]["details"] = "[Ready](notes/entry.md#ready)"
    (candidate / "todo.json").write_text(json.dumps(tasks), encoding="utf-8")

    plan = prepare_publication(live, active)
    assert plan.version == 1 and plan.metadata == {**metadata, "description": "Updated"}
    assert plan.todo == tasks
    assert set(plan.candidate_files) == {"notes/entry.md", "meta.json", "todo.json"}
    assert fingerprint(live, bundle_files(live)) == active["baseline_files"]
    assert fingerprint(candidate, bundle_files(candidate)) == plan.candidate_files


@pytest.mark.parametrize(("invalid", "message"), [
    ("completed", "step-1: protected"),
    ("anchor", "step-2/2: .*missing explicit anchor"),
    ("collision", "conflicts with live path"),
    ("drift", "live specification changed"),
])
def test_bad_publication_plan_preserves_live_files(draft, invalid, message):
    live, stage = draft
    candidate, active = stage()
    tasks = json.loads((candidate / "todo.json").read_text())
    if invalid == "completed":
        tasks[0]["details"] = "Changed historical evidence"
    elif invalid == "anchor":
        tasks[1]["details"] = "[Missing](spec.md#missing)"
    elif invalid == "collision":
        (live / "existing.md").write_text("Unmanaged live file", encoding="utf-8")
        (candidate / "existing.md").write_text("Proposed collision", encoding="utf-8")
        entry = {**asdict(DEFAULT_MAIN), "path": "existing.md", "role": "supporting"}
        (candidate / "meta.json").write_text(json.dumps({
            "version": 2, "artifacts": [asdict(DEFAULT_MAIN), entry],
        }), encoding="utf-8")
    else:
        (live / "spec.md").write_text("Changed live", encoding="utf-8")
    (candidate / "todo.json").write_text(json.dumps(tasks), encoding="utf-8")
    before = {path: path.read_bytes() for path in live.iterdir() if path.is_file()}
    with pytest.raises(ValueError, match=message):
        prepare_publication(live, active)
    assert {path: path.read_bytes() for path in live.iterdir() if path.is_file()} == before


def test_saving_request_may_fill_legacy_metadata_defaults(draft):
    live, stage = draft
    candidate, active = stage()
    meta_path = candidate / "meta.json"
    metadata = SpecMeta.from_dict(json.loads(meta_path.read_text()))
    metadata.prompts.append({"text": "Update", "timestamp": "now"})
    meta_path.write_text(json.dumps(metadata.to_dict()), encoding="utf-8")
    assert prepare_publication(live, active).metadata["prompts"][-1]["text"] == "Update"


@pytest.mark.parametrize("boundary", ["after-validation", "during-normalization"])
def test_publish_rejects_candidate_drift_before_install(owned_draft, monkeypatch, boundary):
    import create_helper

    live, candidate, finalize = owned_draft
    original = fingerprint(live, bundle_files(live))
    document = candidate / "spec.md"
    broken = "[Broken](missing.md)"
    if boundary == "after-validation":
        capture = create_helper.capture_branch_description

        def edit_after_validation(plan):
            result = capture(plan)
            document.write_text(broken, encoding="utf-8")
            return result

        monkeypatch.setattr(create_helper, "capture_branch_description", edit_after_validation)
    else:
        write = modify_publish.atomic_write_json

        def edit_during_json_write(path, data):
            write(path, data)
            if path == candidate / "todo.json":
                document.write_text(broken, encoding="utf-8")

        monkeypatch.setattr(modify_publish, "atomic_write_json", edit_during_json_write)
    before = read_session(live)

    with pytest.raises(SystemExit, match="staged candidate changed after validation"):
        finalize()

    assert fingerprint(live, bundle_files(live)) == original
    assert read_session(live) == before
    assert not (live / "versions").exists()
    assert document.read_text(encoding="utf-8") == broken


@pytest.mark.slow
def test_publish_plan_uses_bound_repository_commit(draft, tmp_path, monkeypatch):
    live, stage = draft
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init")
    git("config", "user.name", "Publish Test")
    git("config", "user.email", "test@example.invalid")
    reference = repo / "design.md"
    reference.write_text('<a id="contract"></a>\n# Committed', encoding="utf-8")
    git("add", "design.md")
    git("commit", "-m", "Document contract")
    oid = git("rev-parse", "HEAD")
    (live / "meta.json").write_text(json.dumps({"workdir": str(repo)}), encoding="utf-8")
    candidate, active = stage()
    (candidate / "spec.md").write_text(
        "[Contract](spex-repo:/design.md#contract)", encoding="utf-8",
    )
    reference.write_text("# Uncommitted replacement", encoding="utf-8")
    ctx = SimpleNamespace(top_workdir=repo, is_related_to=lambda _meta: True)
    monkeypatch.setattr(modify_publish, "get_project_context", lambda: ctx)
    plan = prepare_publication(live, active)
    assert (plan.repository_worktree, plan.repository_oid) == (repo, oid)
    ctx.is_related_to = lambda _meta: False
    with pytest.raises(ArtifactError, match="design.md#contract.*no bound Git checkout"):
        prepare_publication(live, active)


@pytest.mark.slow
def test_publication_selects_bound_checkout_over_related_linked_worktree(
    draft, tmp_path, monkeypatch,
):
    live, stage = draft
    main = tmp_path / "repo"
    main.mkdir()
    bound = tmp_path / "bound"
    sibling = tmp_path / "sibling"

    def git(cwd, *args):
        return subprocess.check_output(["git", "-C", str(cwd), *args], text=True).strip()

    git(main, "init")
    git(main, "config", "user.name", "Publish Test")
    git(main, "config", "user.email", "test@example.invalid")
    git(main, "commit", "--allow-empty", "-m", "Initial")
    git(main, "worktree", "add", "-b", "spec-branch", str(bound))
    git(main, "worktree", "add", "-b", "unrelated-branch", str(sibling))
    for checkout, anchor in ((bound, "contract"), (sibling, "sibling-only")):
        (checkout / "design.md").write_text(f'<a id="{anchor}"></a>\n# Design', encoding="utf-8")
        git(checkout, "add", "design.md")
        git(checkout, "commit", "-m", f"Add {anchor}")
    (live / "meta.json").write_text(json.dumps({
        "workdir": str(main), "main_worktree": str(main), "spex_worktree": str(bound),
    }), encoding="utf-8")
    candidate, active = stage()
    context = ProjectContext(
        cwd=sibling, top_workdir=sibling, main_worktree=main,
        remote_url="", branch="unrelated-branch", user_name="", user_email="",
    )
    monkeypatch.setattr(modify_publish, "get_project_context", lambda: context)
    spec = candidate / "spec.md"
    spec.write_text("[Contract](spex-repo:/design.md#contract)", encoding="utf-8")
    plan = prepare_publication(live, active)
    assert plan.repository_worktree == bound
    assert plan.repository_oid == git(bound, "rev-parse", "HEAD")

    spec.write_text("[Other](spex-repo:/design.md#sibling-only)", encoding="utf-8")
    with pytest.raises(ArtifactError, match="missing explicit anchor #sibling-only"):
        prepare_publication(live, active)
