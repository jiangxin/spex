"""Verify staged publication rejects invalid inputs before changing live files."""

import json
import os
import subprocess
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import modify_publish
import modify_stage
import pytest
import spec_lock
import todo_helper
from common import SpecMeta
from config import ProjectContext
from hooks import PostActionFailed
from modify_publish import prepare_publication
from modify_stage import begin_stage, bundle_files, fingerprint, materialize
from spec_artifacts import DEFAULT_MAIN, DESIGN_FORMAT, ArtifactError
from spec_session import SESSION_ENV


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
        active = begin_stage(live)
        candidate, files = materialize(live, active)
        active = modify_stage.update_stage(
            live, active, phase="editing", baseline_files=files, pre_action="not_needed",
        )
        return candidate, active

    return live, stage


@pytest.fixture
def owned_draft(draft, monkeypatch):
    import create_helper

    live, stage = draft
    candidate, _ = stage()
    monkeypatch.setenv(SESSION_ENV, spec_lock.acquire(live, "modify")["owner"])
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
        assert modify_stage.read_stage(live)["post_action"] == "pending"
        assert (candidate / "todo.json.lock").exists()
        before_execute()
        assert modify_stage.read_stage(live)["post_action"] == "started"
        hooks.append(True)

    monkeypatch.setattr("hooks.run_post_action", post)
    finalize()
    assert hooks == [True]
    assert not candidate.exists() and not (live / "spec.md").exists()
    assert modify_stage.read_stage(live) is None
    assert json.loads((live / "meta.json").read_text())["description"] == "Moved"
    assert json.loads((live / "todo.json").read_text()) == tasks
    assert (live / "assets/map.png").read_bytes() == b"image"
    assert not (live / "versions/1").exists()
    assert fingerprint(live / "versions/2", bundle_files(live)) == fingerprint(
        live, bundle_files(live),
    )


def test_publication_rejects_project_name_changes(draft):
    live, stage = draft
    metadata = {"project_name": "org/repo", "version": 1}
    (live / "meta.json").write_text(json.dumps(metadata), encoding="utf-8")
    candidate, active = stage()
    proposed = {**metadata, "project_name": "another/repo", "version": 2}
    (candidate / "meta.json").write_text(json.dumps(proposed), encoding="utf-8")
    with pytest.raises(ValueError, match="protected metadata field 'project_name'"):
        prepare_publication(live, active)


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
            raise PostActionFailed("post-action exited with status 8")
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
        assert modify_stage.read_stage(live) is None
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
    record = modify_stage.read_stage(live)
    assert record["phase"] == {
        "install": "publishing", "unknown-hook": "publish-hook", "todo": "publish-commit",
    }[failure]
    assert (candidate / "todo.json.lock").exists()
    assert not (live / "versions/2").exists()
    if failure == "unknown-hook":
        import create_helper

        with pytest.raises(SystemExit, match="verify post-action"):
            finalize()
        create_helper.main(["resume-modify", live.name, "--confirm-hook-succeeded"])
    else:
        finalize()
    assert modify_stage.read_stage(live) is None
    assert (live / "versions/2").is_dir()
    assert hooks == [True]


def test_staged_finalize_without_numbered_snapshots(owned_draft, monkeypatch):
    live, _, finalize = owned_draft
    monkeypatch.setattr(modify_publish, "load_config", lambda: {"save_spec_versions": False})
    finalize()
    assert modify_stage.read_stage(live) is None
    assert not (live / "versions").exists()
    metadata = json.loads((live / "meta.json").read_text())
    assert metadata["version"] == 2
    assert "execution_bindings" not in metadata
    assert not (live / ".executions").exists()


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
    record = modify_stage.read_stage(live)
    assert record["phase"] == phase
    spec_lock.release(live, os.environ[SESSION_ENV])
    with pytest.raises(ValueError, match="pending modification"):
        spec_lock.acquire(live, "apply")
    monkeypatch.setenv(SESSION_ENV, spec_lock.acquire(live, "modify")["owner"])
    assert fingerprint(live, bundle_files(live)) == record["publish_files"]
    rollback = ["rollback-modify", live.name]
    resume = ["resume-modify", live.name]
    if phase == "publish-hook":
        with monkeypatch.context() as patch:
            patch.setattr(modify_publish, "_cleanup_stage", interrupt_cleanup)
            with pytest.raises(KeyboardInterrupt):
                create_helper.main(rollback)
        assert modify_stage.read_stage(live)["phase"] == "rolled-back"
        create_helper.main(rollback)
        assert attempts == [True]
        assert fingerprint(live, bundle_files(live)) == original
        assert not (live / "versions" / "2").exists()
        assert not (live / "docs").exists()
        retry = rollback
    else:
        with pytest.raises(SystemExit, match="use resume-modify"):
            create_helper.main(rollback)
        create_helper.main(resume)
        assert fingerprint(live, bundle_files(live)) == record["publish_files"]
        revision = live / "versions" / "2"
        assert fingerprint(revision, record["publish_files"]) == record["publish_files"]
        retry = resume
    assert spec_lock.status(live)["locked"]
    spec_lock.release(live, os.environ[SESSION_ENV])
    with pytest.raises(SystemExit, match="no longer active"):
        create_helper.main(retry)
    monkeypatch.delenv(SESSION_ENV)
    create_helper.main(retry)
    assert not candidate.exists()
    assert (live / "unmanaged.txt").read_text() == "keep"
    assert modify_stage.read_stage(live) is None
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {"already_clean": True}


@pytest.mark.parametrize("error", [KeyboardInterrupt, OSError])
def test_recover_interrupted_post_action_requires_confirmation(owned_draft, monkeypatch, error):
    import create_helper

    live, candidate, finalize = owned_draft
    todo_helper.cmd_transaction(candidate / "todo.json", "start")
    attempts = []

    def interrupt(*_args, before_execute, require_success):
        before_execute()
        attempts.append(True)
        raise error

    monkeypatch.setattr("hooks.run_post_action", interrupt)
    with pytest.raises(KeyboardInterrupt if error is KeyboardInterrupt else SystemExit):
        finalize()
    assert modify_stage.read_stage(live)["post_action"] == "started"
    for command in ("resume-modify", "rollback-modify"):
        with pytest.raises(SystemExit, match="verify"):
            create_helper.main([command, live.name])
    create_helper.main(["resume-modify", live.name, "--confirm-hook-succeeded"])
    assert attempts == [True]
    assert modify_stage.read_stage(live) is None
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
    record = modify_stage.read_stage(live)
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
    assert modify_stage.read_stage(live) is None


@pytest.mark.parametrize("rollback", [True, False])
def test_partial_install_rechecks_every_live_file(owned_draft, monkeypatch, rollback):
    import create_helper

    live, candidate, finalize = owned_draft
    original = fingerprint(live, bundle_files(live))
    document = live / "spec.md"
    (candidate / "spec.md").write_text("# Changed")
    replace = modify_publish.os.replace

    def interrupt(source, target):
        replace(source, target)
        if target == document:
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(modify_publish.os, "replace", interrupt)
        with pytest.raises(KeyboardInterrupt):
            finalize()
    record = modify_stage.read_stage(live)
    assert record["phase"] == "publishing"
    assert document.read_text() == "# Changed"
    assert fingerprint(live, ["meta.json"])["meta.json"] == original["meta.json"]
    command = ["rollback-modify" if rollback else "resume-modify", live.name]
    todo = live / "todo.json"
    saved = todo.read_bytes()
    todo.write_text("external")
    with pytest.raises(SystemExit, match="changed unexpectedly"):
        create_helper.main(command)
    assert todo.read_text() == "external" and document.read_text() == "# Changed"
    todo.write_bytes(saved)
    if rollback:
        with monkeypatch.context() as patch:
            patch.setattr(modify_publish.os, "replace", interrupt)
            with pytest.raises(KeyboardInterrupt):
                create_helper.main(command)
        assert modify_stage.read_stage(live)["phase"] == "rolling-back"
    inode = document.stat().st_ino
    create_helper.main(command)
    assert document.stat().st_ino == inode
    assert fingerprint(live, bundle_files(live)) == (
        original if rollback else record["publish_files"]
    )
    assert modify_stage.read_stage(live) is None


@pytest.mark.parametrize("save_versions", [True, False])
def test_terminal_cleanup_verifies_live_or_snapshot(owned_draft, monkeypatch, save_versions):
    live, candidate, finalize = owned_draft
    settings = {"save_spec_versions": save_versions}
    monkeypatch.setattr(modify_publish, "load_config", lambda: settings)
    remove = modify_publish.shutil.rmtree
    calls = []

    def notify(*args, before_execute, **kwargs):
        before_execute()
        calls.append(True)

    def interrupt(path):
        remove(path)
        raise KeyboardInterrupt

    monkeypatch.setattr("hooks.run_post_action", notify)
    with monkeypatch.context() as patch:
        patch.setattr(modify_publish.shutil, "rmtree", interrupt)
        with pytest.raises(KeyboardInterrupt):
            finalize()
    record = modify_stage.read_stage(live)
    assert record["phase"] == "published" and record["post_action"] == "succeeded"
    path = (live / "versions/2" if save_versions else live) / "spec.md"
    saved = path.read_bytes()
    path.write_text("external")
    with pytest.raises(SystemExit, match="cannot verify published"):
        finalize()
    assert path.read_text() == "external"
    path.write_bytes(saved)
    finalize()
    assert not candidate.parent.exists() and calls == [True]


@pytest.mark.parametrize("boundary", ["unlink", "rmdir"])
@pytest.mark.parametrize("rollback", [True, False])
def test_retired_stage_blocks_new_candidate(owned_draft, monkeypatch, boundary, rollback):
    import create_helper

    live, candidate, finalize = owned_draft
    monkeypatch.setattr(modify_publish, "load_config", lambda: {"save_spec_versions": False})
    original = fingerprint(live, bundle_files(live))
    calls = []

    def notify(*args, before_execute, **kwargs):
        before_execute()
        calls.append(True)
        if rollback:
            raise KeyboardInterrupt

    monkeypatch.setattr("hooks.run_post_action", notify)
    command = ["rollback-modify" if rollback else "resume-modify", live.name]
    if rollback:
        with pytest.raises(KeyboardInterrupt):
            finalize()
        with pytest.raises(SystemExit, match="verify"):
            create_helper.main(command)
    operation = getattr(Path, boundary)
    retired = candidate.parent.with_name(candidate.parent.name + "-retired")

    def interrupt(path, *args, **kwargs):
        if path in (retired, retired / modify_stage.STAGE_RECORD):
            raise KeyboardInterrupt
        return operation(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, boundary, interrupt)
        with pytest.raises(KeyboardInterrupt):
            if rollback:
                create_helper.main([*command, "--confirm-hook-no-effect"])
            else:
                finalize()
    terminal = "rolled-back" if rollback else "published"
    expected = terminal if boundary == "unlink" else "retired"
    assert modify_stage.read_stage(live)["phase"] == expected
    with pytest.raises(ValueError, match="another pending"):
        begin_stage(live)
    create_helper.main(command)
    assert not retired.exists() and modify_stage.read_stage(live) is None
    assert calls == [True]
    if rollback:
        assert fingerprint(live, bundle_files(live)) == original


def test_rollback_rechecks_branch_description(owned_draft, monkeypatch):
    import create_helper

    live, _, finalize = owned_draft
    state = {"worktree": str(live), "branch": "topic", "before": "old", "after": "new"}
    values = ["old"]
    monkeypatch.setattr(create_helper, "capture_branch_description", lambda plan: state)
    meta = SimpleNamespace(spex_branch="topic")
    monkeypatch.setattr(create_helper, "load_meta", lambda path: meta)
    monkeypatch.setattr(create_helper, "_description_worktree", lambda meta, env: live)
    monkeypatch.setattr("branch.has_local_branch", lambda *args, **kwargs: True)
    monkeypatch.setattr("branch.get_branch_description", lambda *args, **kwargs: values[-1])
    monkeypatch.setattr("branch.set_branch_description",
                        lambda branch, value, *args, **kwargs: values.append(value))

    def interrupt(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(modify_publish, "_run_publication_hook", interrupt)
    with pytest.raises(KeyboardInterrupt):
        finalize()
    assert values == ["old", "new"]
    assert modify_stage.read_stage(live)["branch_description"] == state
    values.append("external")
    with pytest.raises(SystemExit, match="branch description changed"):
        create_helper.main(["rollback-modify", live.name])
    assert values[-1] == "external"
    values.pop()
    create_helper.main(["rollback-modify", live.name])
    assert values == ["old", "new", "old"]


@pytest.mark.parametrize("failure", ["omitted", "corrupted"])
def test_resume_publication_after_invalid_snapshot_copy(draft, monkeypatch, failure):
    import create_helper
    import published_revision

    live, stage = draft
    meta_path = live / "meta.json"
    metadata = json.loads(meta_path.read_text())
    metadata["format"] = DESIGN_FORMAT
    meta_path.write_text(json.dumps(metadata))
    attachment = live / "assets/nested/input.bin"
    attachment.parent.mkdir(parents=True)
    attachment.write_bytes(b"unlinked attachment")
    stage()
    monkeypatch.setenv(SESSION_ENV, spec_lock.acquire(live, "modify")["owner"])
    monkeypatch.setattr(create_helper, "_modify_spec_dir", lambda _name: live)
    monkeypatch.setattr(create_helper, "resolve_spec_dir", lambda _name, **_: live)
    monkeypatch.setattr(modify_publish, "load_config", lambda: {"save_spec_versions": True})
    copyfile = published_revision.shutil.copyfile
    staged_attachment = live / "versions/.publish-2" / attachment.relative_to(live)

    def bad_copy(source, destination, *args, **kwargs):
        if source == attachment and destination == staged_attachment:
            if failure == "corrupted":
                destination.write_bytes(b"corrupted attachment")
            return destination
        return copyfile(source, destination, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(published_revision.shutil, "copyfile", bad_copy)
        with pytest.raises(SystemExit, match="input.bin|Revision files do not match"):
            create_helper.main(["finalize-modify", live.name])
    revision = live / "versions/2"
    assert not revision.exists()
    assert modify_stage.read_stage(live)["phase"] == "publish-commit"
    create_helper.main(["resume-modify", live.name])
    assert (revision / attachment.relative_to(live)).read_bytes() == b"unlinked attachment"
    assert modify_stage.read_stage(live) is None


def _open_modify(live, monkeypatch, capsys):
    import create_helper

    monkeypatch.setattr(create_helper, "_modify_spec_dir", lambda _name: live)
    monkeypatch.setattr(create_helper, "resolve_spec_dir", lambda _name: live)
    monkeypatch.setenv(SESSION_ENV, spec_lock.acquire(live, "modify")["owner"])
    create_helper.main(["begin-modify", live.name, "--staged"])
    path = json.loads(capsys.readouterr().out)["staging_path"]
    return live / path


@pytest.mark.parametrize("target_name", ["docs/Design.md", "Docs/revised.md"])
def test_case_alias_does_not_modify_live_bundle(draft, monkeypatch, capsys, target_name):
    import create_helper
    from published_revision import install

    live, _ = draft
    old_name = "docs/design.md"
    source = live / old_name
    source.parent.mkdir()
    (live / "spec.md").rename(source)

    def manifest(directory, name):
        meta_path = directory / "meta.json"
        metadata = json.loads(meta_path.read_text())
        metadata["artifacts"] = [{**asdict(DEFAULT_MAIN), "path": name}]
        meta_path.write_text(json.dumps(metadata))

    manifest(live, old_name)
    before = fingerprint(live, bundle_files(live))
    install(live, 1, before)
    candidate = _open_modify(live, monkeypatch, capsys)
    (candidate / old_name).unlink()
    (candidate / old_name).parent.rmdir()
    target = candidate / target_name
    target.parent.mkdir()
    target.write_text("# Original", encoding="utf-8")
    manifest(candidate, target_name)
    finalize = ["finalize-modify", live.name]
    alias = (live / ("Docs" if target_name.startswith("Docs/") else target_name)).exists()

    if alias:
        with pytest.raises(SystemExit, match="use a distinct destination spelling"):
            create_helper.main(finalize)
        assert fingerprint(live, bundle_files(live)) == before
        assert fingerprint(live / "versions/1", before) == before
        assert not (live / "versions/2").exists()
        assert modify_stage.read_stage(live)["phase"] == "editing"
        target_name = "separate/revised.md"
        replacement = candidate / target_name
        replacement.parent.mkdir()
        target.rename(replacement)
        manifest(candidate, target_name)

    create_helper.main(finalize)
    assert (live / target_name).read_text() == "# Original"
    assert (live / "versions/2" / target_name).read_text() == "# Original"
    assert fingerprint(live / "versions/1", before) == before
    assert modify_stage.read_stage(live) is None


@pytest.mark.parametrize("save_versions", [False, True])
def test_publication_clears_old_bindings_and_rollback_restores_metadata(
    draft, monkeypatch, capsys, save_versions,
):
    import create_helper
    from published_revision import install

    live, _ = draft
    metadata = live / "meta.json"
    metadata.write_text(json.dumps({"execution_bindings": {"2": {"snapshot": "legacy"}}}))
    original = metadata.read_bytes()
    old_snapshot = live / ".executions/legacy/spec.md"
    old_snapshot.parent.mkdir(parents=True)
    old_snapshot.write_text("# Historical")
    if save_versions:
        install(live, 1, fingerprint(live, bundle_files(live)))
    monkeypatch.setattr(modify_publish, "load_config", lambda: {
        "save_spec_versions": save_versions,
    })

    def interrupt(*_args, **_kwargs):
        raise KeyboardInterrupt

    candidate = _open_modify(live, monkeypatch, capsys)
    (candidate / "spec.md").write_text("# Revised")
    with monkeypatch.context() as patch:
        patch.setattr(modify_publish, "_run_publication_hook", interrupt)
        with pytest.raises(KeyboardInterrupt):
            create_helper.main(["finalize-modify", live.name])
    assert "execution_bindings" not in json.loads(metadata.read_bytes())
    create_helper.main(["rollback-modify", live.name])
    assert metadata.read_bytes() == original

    spec_lock.release(live, os.environ[SESSION_ENV])
    monkeypatch.delenv(SESSION_ENV)
    candidate = _open_modify(live, monkeypatch, capsys)
    (candidate / "spec.md").write_text("# Revised")
    create_helper.main(["finalize-modify", live.name])
    assert "execution_bindings" not in json.loads(metadata.read_bytes())
    assert old_snapshot.read_text() == "# Historical"
    assert (live / "versions/2").exists() is save_versions
    if save_versions:
        assert (live / "versions/1/meta.json").read_bytes() == original
        assert (live / "versions/2/meta.json").read_bytes() == metadata.read_bytes()


def test_candidate_validates_pending_review_references_against_current_design(
    draft, monkeypatch, capsys,
):
    import create_helper

    live, _ = draft
    todo = live / "todo.json"
    tasks = json.loads(todo.read_text())
    tasks[0]["details"] = "[Historical](removed.md#old)"
    tasks[1]["commit_title"] = "182938ab: implement behavior"
    tasks[1]["details"] = "[Design](spec.md#current)"
    todo.write_text(json.dumps(tasks))
    (live / "spec.md").write_text('<a id="current"></a>\n# Design\nOriginal')
    before = fingerprint(live, bundle_files(live))
    candidate = _open_modify(live, monkeypatch, capsys)
    (candidate / "spec.md").write_text("# Revised without anchor")
    with pytest.raises(SystemExit, match=r"step-2/2.*missing explicit anchor #current"):
        create_helper.main(["finalize-modify", live.name])
    assert fingerprint(live, bundle_files(live)) == before
    assert modify_stage.read_stage(live)["phase"] == "editing"

    (candidate / "spec.md").write_text('<a id="current"></a>\n# Design\nRevised')
    create_helper.main(["finalize-modify", live.name])
    assert json.loads(todo.read_text()) == tasks
    assert "Revised" in (live / "spec.md").read_text()


def test_implemented_task_freezes_only_referenced_design(draft):
    live, stage = draft
    path = live / "todo.json"
    tasks = json.loads(path.read_text())
    tasks[1].update(implemented_at="2026-12-16T10:00:00Z", details="[Plan](spec.md#plan)")
    path.write_text(json.dumps(tasks))
    design = '<a id="plan"></a>\n# Plan\nOriginal\n'
    (live / "spec.md").write_text(design)
    candidate, active = stage()
    (candidate / "spec.md").write_text(design.replace("Original", "Changed"))
    with pytest.raises(ValueError, match="protected implementation design"):
        prepare_publication(live, active)
    (candidate / "spec.md").write_text("Unrelated\n" + design)
    assert prepare_publication(live, active).todo == tasks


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
    assert plan.version == 1 and plan.metadata["description"] == "Updated"
    assert plan.metadata["artifacts"] == metadata["artifacts"]
    assert "execution_bindings" not in plan.metadata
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
    before = modify_stage.read_stage(live)

    with pytest.raises(SystemExit, match="staged candidate changed after"):
        finalize()

    assert fingerprint(live, bundle_files(live)) == original
    assert modify_stage.read_stage(live) == before
    assert modify_stage.read_stage(live)["phase"] == "editing"
    assert not (live / "versions").exists()
    assert document.read_text(encoding="utf-8") == broken


@pytest.mark.parametrize("boundary", ["meta.json", "todo.json", "transaction.json"])
def test_interrupted_freeze_revalidates_before_publication(owned_draft, monkeypatch, boundary):
    live, candidate, finalize = owned_draft
    original = fingerprint(live, bundle_files(live))
    before = modify_stage.read_stage(live)
    write = modify_publish.atomic_write_json

    def interrupt(path, data):
        if path.name == boundary:
            raise KeyboardInterrupt
        write(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(modify_publish, "atomic_write_json", interrupt)
        patch.setattr(modify_stage, "atomic_write_json", interrupt)
        with pytest.raises(KeyboardInterrupt):
            finalize()
    assert modify_stage.read_stage(live) == before
    assert modify_stage.read_stage(live)["phase"] == "editing"
    assert fingerprint(live, bundle_files(live)) == original
    assert not (live / "versions").exists()

    document = candidate / "spec.md"
    document.write_text("[Broken](missing.md)")
    with pytest.raises(SystemExit, match="missing.md"):
        finalize()
    assert fingerprint(live, bundle_files(live)) == original
    document.write_text("# Corrected")
    finalize()
    assert (live / "spec.md").read_text() == "# Corrected"


def test_install_requires_compact_frozen_intent(owned_draft, monkeypatch):
    live, candidate, finalize = owned_draft
    original = fingerprint(live, bundle_files(live))

    def stop_before_install(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(modify_publish, "_install_publication", stop_before_install)
    with pytest.raises(KeyboardInterrupt):
        finalize()
    assert fingerprint(live, bundle_files(live)) == original
    intent = modify_stage.read_stage(live)
    assert intent["phase"] == "publishing"
    assert intent["baseline_version"] == 1 and intent["save_spec_versions"] is True
    assert intent["baseline_files"] == original
    assert intent["publish_files"] == fingerprint(candidate, bundle_files(candidate))
    assert intent["pre_action"] == "not_needed" and intent["post_action"] == "pending"
    assert "candidate_normalization" not in intent and "candidate_files" not in intent
    assert "Task 2" not in json.dumps(intent) and "custom" not in json.dumps(intent)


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
