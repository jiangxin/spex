"""Verify modification through the normal publication and recovery commands."""

import json
import shutil
from io import StringIO
from pathlib import Path
from unittest.mock import Mock

import create_helper
import hooks
import meta_helper
import modify_session
import modify_stage
import pytest
import spec_lock
import todo_helper
from published_revision import fingerprint, install
from spec_session import SESSION_ENV, guard_spec, read_session


@pytest.fixture
def publication(tmp_path, monkeypatch):
    spec = tmp_path / "specs" / "example"
    spec.mkdir(parents=True)
    (spec / "spec.md").write_text("# Original\n")
    (spec / "todo.json").write_text(json.dumps([
        {"id": 1, "name": "Step", "details": "Work", "completed_at": "", "commit_title": ""},
    ]))
    (spec / "meta.json").write_text('{"version": 1, "custom": true}')
    assets = spec / "assets"
    assets.mkdir()
    (assets / "original.txt").write_text("Original asset")
    monkeypatch.setattr(create_helper, "get_spex_root", lambda **_: str(tmp_path))
    monkeypatch.setattr(create_helper, "resolve_spec_dir", lambda _name, **_kwargs: spec)
    monkeypatch.setattr(hooks, "run_pre_action", Mock())
    notification = Mock()
    monkeypatch.setattr(hooks, "run_post_action", notification)
    install(spec, 1, fingerprint(spec))
    return spec, notification


def _command(command, *args):
    create_helper.main([command, "example", *args])


def _change(spec):
    todo_helper.cmd_transaction(spec / "todo.json", "start")
    (spec / "spec.md").write_text("# Revised\n")
    (spec / "assets" / "original.txt").unlink()
    (spec / "assets" / "new.txt").write_text("New asset")


def _version(spec):
    return json.loads((spec / "meta.json").read_text())["version"]


def test_publication_preserves_registered_paths(publication):
    spec, _ = publication
    _command("begin-modify")
    (spec / "guide").mkdir()
    (spec / "guide/start.md").write_text("[Notes](notes.md)\n")
    (spec / "guide/notes.md").write_text("# Notes\n")
    meta_path = spec / "meta.json"
    meta = json.loads(meta_path.read_text())
    meta["artifacts"] = [
        {"path": "guide/start.md", "role": "main", "kind": "specification", "format": "markdown"},
        {"path": "guide/notes.md", "kind": "design"},
    ]
    meta_path.write_text(json.dumps(meta))
    _command("finalize-modify")
    snapshot = spec / "versions/2"
    assert (snapshot / "guide/start.md").read_text() == "[Notes](notes.md)\n"
    assert (snapshot / "guide/notes.md").read_text() == "# Notes\n"
    assert not (snapshot / "spec.md").exists()


def test_consecutive_modifications_preserve_published_versions(publication, monkeypatch):
    spec, notification = publication
    original = fingerprint(spec / "versions/1")
    todo = spec / "todo.json"
    data = json.loads(todo.read_text())
    data[0]["completed_at"] = "2026-12-01"
    todo.write_text(json.dumps(data))
    monkeypatch.setattr("sys.stdin", StringIO("Revise the spec\n"))
    _command("begin-modify", "--stdin")
    assert _version(spec) == 1
    assert json.loads((spec / "meta.json").read_text())["prompts"][0]["text"] == "Revise the spec\n"
    assert not (spec / "versions/2").exists()
    _change(spec)
    _command("finalize-modify")
    second = fingerprint(spec / "versions/2")
    assert fingerprint(spec) == second
    assert (spec / "versions/2/assets/new.txt").read_text() == "New asset"
    assert not (spec / "versions/2/assets/original.txt").exists()
    assert json.loads(todo.read_text())[0]["completed_at"] == "2026-12-01"
    _command("begin-modify")
    (spec / "spec.md").write_text("# Third\n")
    (spec / "assets" / "new.txt").write_text("Updated asset")
    _command("finalize-modify")
    assert _version(spec) == 3
    assert fingerprint(spec / "versions/1") == original
    assert fingerprint(spec / "versions/2") == second
    assert fingerprint(spec / "versions/3") == fingerprint(spec)
    assert notification.call_count == 2


@pytest.mark.parametrize("installed", [False, True])
def test_recovers_both_sides_of_atomic_rename(publication, monkeypatch, installed):
    spec, notification = publication
    _command("begin-modify")
    _change(spec)
    target = spec / "versions/2"
    rename = Path.rename

    def interrupt(source, destination):
        if destination != target:
            return rename(source, destination)
        if installed:
            rename(source, destination)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", interrupt)
        with pytest.raises(KeyboardInterrupt):
            _command("finalize-modify")
    assert target.exists() is installed
    if installed:
        assert fingerprint(target) == fingerprint(spec)
        with pytest.raises(SystemExit, match="Revision is already installed"):
            _command("rollback-modify")

    todo_helper.cmd_transaction(spec / "todo.json", "commit")
    assert fingerprint(target) == fingerprint(spec)
    notification.assert_called_once()
    assert not (spec / ".modify-baseline").exists()


def test_rollback_restores_live_state_and_reuses_version(publication, monkeypatch):
    spec, notification = publication
    original = fingerprint(spec / "versions/1")
    todo = spec / "todo.json"
    data = json.loads(todo.read_text())
    data[0]["completed_at"] = "2026-12-01"
    todo.write_text(json.dumps(data))
    before = fingerprint(spec)
    _command("begin-modify")
    _change(spec)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", Mock(side_effect=OSError("rename failed")))
        with pytest.raises(SystemExit) as error:
            _command("finalize-modify")
        assert error.value.code == 3
    assert not (spec / "versions/2").exists()
    _command("rollback-modify")
    assert fingerprint(spec) == before
    assert fingerprint(spec / "versions/1") == original
    assert not (spec / "todo.json.lock").exists()
    _command("begin-modify")
    _change(spec)
    _command("finalize-modify")
    assert fingerprint(spec / "versions/2") == fingerprint(spec)
    assert notification.call_count == 2


@pytest.mark.parametrize("interrupted", [False, True])
def test_notification_does_not_control_publication(publication, interrupted):
    spec, notification = publication
    notification.side_effect = KeyboardInterrupt if interrupted else OSError("notification failed")
    _command("begin-modify")
    _change(spec)
    if interrupted:
        with pytest.raises(KeyboardInterrupt):
            _command("finalize-modify")
        _command("finalize-modify")
    else:
        _command("finalize-modify")
    assert fingerprint(spec / "versions/2") == fingerprint(spec)
    notification.assert_called_once()


def test_rejects_conflicting_new_revision(publication):
    spec, notification = publication
    _command("begin-modify")
    _change(spec)
    target = spec / "versions/2"
    target.mkdir()
    marker = target / "keep"
    marker.touch()
    with pytest.raises(SystemExit, match="Modify revision already exists"):
        _command("finalize-modify")
    assert marker.is_file()
    notification.assert_not_called()


@pytest.mark.parametrize("has_history", [False, True])
def test_disabled_snapshots_leave_history_alone(publication, monkeypatch, has_history):
    spec, notification = publication
    versions = spec / "versions"
    original = fingerprint(versions / "1")
    if not has_history:
        shutil.rmtree(versions)
    settings = {"save_spec_versions": False}
    monkeypatch.setattr("config.load_config", lambda *_: settings)

    _command("begin-modify")
    _change(spec)
    _command("finalize-modify")
    assert _version(spec) == 2
    if has_history:
        assert list(versions.iterdir()) == [versions / "1"]
        assert fingerprint(versions / "1") == original
    else:
        assert not versions.exists()

    settings["save_spec_versions"] = True
    _command("begin-modify")
    _command("finalize-modify")
    assert _version(spec) == 3
    assert not (versions / "2").exists()
    assert fingerprint(versions / "3") == fingerprint(spec)
    assert notification.call_count == 2


@pytest.mark.parametrize("enabled", [False, True])
def test_recovery_uses_recorded_snapshot_setting(publication, monkeypatch, enabled):
    spec, notification = publication
    settings = {"save_spec_versions": enabled}
    monkeypatch.setattr("config.load_config", lambda *_: settings)
    notification.side_effect = KeyboardInterrupt
    _command("begin-modify")
    _change(spec)
    with pytest.raises(KeyboardInterrupt):
        _command("finalize-modify")
    settings["save_spec_versions"] = not enabled
    todo_helper.cmd_transaction(spec / "todo.json", "commit")
    assert _version(spec) == 2
    assert (spec / "versions/2").exists() is enabled
    notification.assert_called_once()


def test_rollback_without_snapshot_directory(publication, monkeypatch):
    spec, notification = publication
    shutil.rmtree(spec / "versions")
    monkeypatch.setattr("config.load_config", lambda *_: {"save_spec_versions": False})
    notification.side_effect = KeyboardInterrupt
    original = fingerprint(spec)
    _command("begin-modify")
    _change(spec)
    with pytest.raises(KeyboardInterrupt):
        _command("finalize-modify")
    _command("rollback-modify")
    assert fingerprint(spec) == original
    assert not (spec / "versions").exists()
    assert not (spec / "todo.json.lock").exists()


@pytest.mark.parametrize("committed", [False, True])
def test_disabled_snapshot_commit_boundary(publication, monkeypatch, committed):
    spec, notification = publication
    shutil.rmtree(spec / "versions")
    monkeypatch.setattr("config.load_config", lambda *_: {"save_spec_versions": False})
    original = fingerprint(spec)
    _command("begin-modify")
    _change(spec)
    pending = spec / modify_session.PENDING_NAME
    baseline = spec / modify_session.BASELINE

    def interrupt_before_commit(path, data):
        if data.get("committed"):
            raise KeyboardInterrupt
        return write_record(path, data)

    def interrupt_cleanup(path):
        assert path == baseline
        (baseline / "spec.md").unlink()
        raise KeyboardInterrupt

    write_record = modify_session.atomic_write_json
    with monkeypatch.context() as patch:
        if committed:
            patch.setattr(modify_session, "_remove_tree", interrupt_cleanup)
        else:
            patch.setattr(modify_session, "atomic_write_json", interrupt_before_commit)
        with pytest.raises(KeyboardInterrupt):
            _command("finalize-modify")

    assert bool(json.loads(pending.read_text()).get("committed")) is committed
    assert not (spec / "todo.json.lock").exists()
    if committed:
        with pytest.raises(SystemExit, match="Modification is already committed"):
            _command("rollback-modify")
        todo_helper.cmd_transaction(spec / "todo.json", "commit")
        assert _version(spec) == 2
    else:
        assert fingerprint(baseline) == original
        _command("rollback-modify")
        assert fingerprint(spec) == original
    assert not baseline.exists()
    assert not pending.exists()
    assert not (spec / "versions").exists()
    notification.assert_called_once()


def test_todo_edit_is_serialized_with_publication(publication, monkeypatch):
    from contextvars import Context

    spec, notification = publication
    todo = spec / "todo.json"
    _command("begin-modify")
    _change(spec)

    edit = todo_helper.cmd_edit

    def finalize_during_edit(*args):
        with pytest.raises(SystemExit, match="Another publication operation is active"):
            Context().run(_command, "finalize-modify")
        notification.assert_not_called()
        return edit(*args)

    monkeypatch.setattr(todo_helper, "cmd_edit", finalize_during_edit)
    todo_helper.main(["edit", "--todo-file", str(todo), "--id", "1", "--step-name", "Updated"])
    _command("finalize-modify")
    assert json.loads(todo.read_text())[0]["name"] == "Updated"
    assert fingerprint(spec / "versions/2") == fingerprint(spec)


@pytest.fixture
def spec_dir(publication):
    return publication[0]


def _meta(spec_dir):
    return json.loads((spec_dir / "meta.json").read_text())


@pytest.mark.parametrize("problem", [
    None, "multiple", "live-backup", "candidate-backup", "drift", "pending", "request",
])
def test_modify_candidate_after_lock_takeover(spec_dir, monkeypatch, capsys, problem):
    calls = []

    def pre_action(*args, before_execute, **kwargs):
        before_execute()
        assert modify_stage.read_stage(spec_dir)["pre_action"] == "started"
        calls.append("executed")
        return True

    monkeypatch.setattr(hooks, "run_pre_action", pre_action)
    original = spec_lock.acquire(spec_dir, "modify")
    with guard_spec(spec_dir, write=True, owner=original["owner"], commands={"modify"}):
        create_helper._prepare_staged_modify(spec_dir, modify_stage.begin_stage(spec_dir), "Revise")
    candidate = Path(json.loads(capsys.readouterr().out)["staging_path"])
    (candidate / "spec.md").write_text("# Edited")
    record = candidate.parent / modify_stage.STAGE_RECORD
    evidence = record.read_bytes()
    assert original["owner"].encode() not in evidence
    if problem == "multiple":
        shutil.copytree(candidate.parent, spec_dir / (".modify-" + "a" * 32))
    elif problem == "live-backup":
        (spec_dir / "todo.json.lock").touch()
    elif problem == "candidate-backup":
        (candidate / "todo.json.lock").touch()
    elif problem == "drift":
        (spec_dir / "spec.md").write_text("# External edit")
    elif problem == "pending":
        (spec_dir / "modify-pending.json").touch()
    elif problem == "request":
        meta = _meta(candidate)
        meta["prompts"][-1]["text"] = "Replacement"
        (candidate / "meta.json").write_text(json.dumps(meta))
    new = spec_lock.takeover(spec_dir, original["id"], confirm_stopped=True)
    with guard_spec(spec_dir, write=True, owner=new["owner"], commands={"modify"}):
        def resume():
            active = modify_stage.read_stage(spec_dir)
            create_helper._prepare_staged_modify(spec_dir, active, None)

        if problem:
            with pytest.raises(ValueError, match="multiple|unfinished|changed|request differs"):
                resume()
        else:
            resume()
            assert Path(json.loads(capsys.readouterr().out)["staging_path"]) == candidate
            assert len(_meta(candidate)["prompts"]) == 1
    assert calls == ["executed"]
    assert record.read_bytes() == evidence
    assert (candidate / "spec.md").read_text() == "# Edited"


@pytest.fixture
def owned_modify(spec_dir, monkeypatch, capsys):
    monkeypatch.setattr(create_helper, "resolve_spec_dir", lambda *_args, **_kwargs: spec_dir)
    create_helper.main(["start-modify", "example"])
    return json.loads(capsys.readouterr().out)["owner"]


def test_modify_selection_permits_pending_review_to_reach_publication_gate(
    spec_dir, monkeypatch, capsys,
):
    monkeypatch.setattr(create_helper, "resolve_spec_dir", lambda *_args, **_kwargs: spec_dir)
    todo = spec_dir / "todo.json"
    todo.write_text(json.dumps([
        {"name": "Completed", "commit_title": "ab: completed", "completed_at": "done"},
        {"name": "Pending review", "commit_title": "cd: pending", "completed_at": ""},
    ]), encoding="utf-8")
    before = fingerprint(spec_dir)

    create_helper.main(["start-modify", "example"])
    owner = json.loads(capsys.readouterr().out)["owner"]
    monkeypatch.setenv(SESSION_ENV, owner)
    with guard_spec(spec_dir, write=True) as active:
        assert active["phase"] == "selected"
    create_helper.main(["cancel-modify", "example"])

    assert fingerprint(spec_dir) == before
    monkeypatch.delenv(SESSION_ENV)
    with guard_spec(spec_dir, write=True) as active:
        assert active is None


def test_owned_modify_blocks_other_commands_and_allows_early_cancel(
    spec_dir, owned_modify, monkeypatch,
):
    import prompt

    monkeypatch.setattr(prompt, "resolve_spec_dir", lambda _name: spec_dir)
    with pytest.raises(SystemExit, match="occupied by modify session"):
        prompt._build_metadata("modify-spec", "example")
    with pytest.raises(SystemExit, match="occupied by modify session"):
        create_helper.main(["begin-modify", "example"])
    assert read_session(spec_dir)["phase"] == "selected"
    monkeypatch.setenv(SESSION_ENV, owned_modify)
    assert "# Original" in prompt._build_metadata("modify-spec", "example")["spec_content"]
    create_helper.main(["cancel-modify", "example"])
    assert read_session(spec_dir) is None
    assert _meta(spec_dir) == {"custom": True, "version": 1}


@pytest.mark.parametrize("interrupted", ["snapshot", "request"])
def test_owned_modify_recovers_without_duplicate_snapshot_or_request(
    spec_dir, owned_modify, monkeypatch, interrupted,
):
    monkeypatch.setenv(SESSION_ENV, owned_modify)
    calls = []
    monkeypatch.setattr(hooks, "run_pre_action", lambda *args, **kwargs: calls.append(args))
    module, name = (
        (modify_session, "atomic_write_json")
        if interrupted == "snapshot" else (meta_helper, "atomic_write_json")
    )
    original = getattr(module, name)

    def terminate(*args):
        original(*args)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(module, name, terminate)
        patch.setattr("sys.stdin", StringIO("Revise this"))
        with pytest.raises(SystemExit, match="Check the spec state"):
            create_helper.main(["begin-modify", "example", "--stdin"])
    monkeypatch.setattr("sys.stdin", StringIO("Revise this"))
    create_helper.main(["begin-modify", "example", "--stdin"])
    assert read_session(spec_dir)["phase"] == "editing"
    assert _meta(spec_dir)["version"] == 1
    assert not (spec_dir / "versions/2").exists()
    assert [entry["text"] for entry in _meta(spec_dir)["prompts"]] == ["Revise this"]
    assert len(calls) == 1


def test_owned_finalize_retries_commit_only_and_releases_session(
    spec_dir, owned_modify, monkeypatch, caplog,
):
    monkeypatch.setenv(SESSION_ENV, owned_modify)
    todo = spec_dir / "todo.json"
    task = {"id": 1, "name": "Task", "details": "", "completed_at": "", "commit_title": ""}
    todo.write_text(json.dumps([task]), encoding="utf-8")
    create_helper.main(["begin-modify", "example"])
    todo_helper.cmd_transaction(todo, "start")
    calls = []
    monkeypatch.setattr(hooks, "run_post_action", lambda *args, **kwargs: calls.append(args))
    def fail(*_, **_kwargs):
        raise SystemExit(1)

    with monkeypatch.context() as patch:
        patch.setattr(todo_helper, "cmd_transaction", fail)
        with pytest.raises(SystemExit) as error:
            create_helper.main(["finalize-modify", "example"])
    assert error.value.code == 3
    assert "finalize-modify example" in caplog.text
    assert read_session(spec_dir)["phase"] == "committing"
    create_helper.main(["finalize-modify", "example"])
    assert len(calls) == 1
    assert read_session(spec_dir) is None
    assert not (spec_dir / "todo.json.lock").exists()


def test_staged_prepare_keeps_registered_bundle_and_metadata_isolated(
    spec_dir, owned_modify, capsys, monkeypatch,
):
    metadata = {
        "version": 3, "execution_bindings": {"1": {"version": 2}},
        "artifacts": [{"path": "design/计划.md", "role": "main",
                       "kind": "specification", "format": "markdown"}],
    }
    (spec_dir / "meta.json").write_text(json.dumps(metadata), encoding="utf-8")
    (spec_dir / "design").mkdir()
    (spec_dir / "design/计划.md").write_bytes(b"# Plan\r\n![Map](../assets/map.png)\r\n")
    (spec_dir / "assets").mkdir(exist_ok=True)
    (spec_dir / "assets/map.png").write_bytes(b"\xff\x00")
    managed = modify_stage.bundle_files(spec_dir)
    originals = {path: (spec_dir / path).read_bytes() for path in managed}
    monkeypatch.setenv(SESSION_ENV, owned_modify)
    calls = []
    monkeypatch.setattr(hooks, "run_pre_action", lambda *args, **kwargs: calls.append(args))
    monkeypatch.setattr("sys.stdin", StringIO("Revise the candidate"))
    command = ["begin-modify", "example", "--staged", "--stdin"]
    create_helper.main(command)
    result = json.loads(capsys.readouterr().out)
    stage = Path(result["staging_path"])
    assert result["main_path"] == "design/计划.md"
    baseline, candidate = modify_stage.verify_baseline(spec_dir, read_session(spec_dir))
    assert stage == candidate
    assert _meta(candidate)["version"] == 4
    assert _meta(candidate)["execution_bindings"] == metadata["execution_bindings"]
    assert _meta(candidate)["prompts"][-1]["text"] == "Revise the candidate"
    assert all((baseline / path).read_bytes() == value for path, value in originals.items())
    (candidate / "design/计划.md").write_text("# Revised", encoding="utf-8")
    monkeypatch.setattr("sys.stdin", StringIO("Revise the candidate"))
    create_helper.main(command)
    assert json.loads(capsys.readouterr().out) == result
    assert (candidate / "design/计划.md").read_text() == "# Revised"
    assert len(calls) == 1
    assert all((spec_dir / path).read_bytes() == value for path, value in originals.items())


@pytest.mark.parametrize("replay", ["different-request", "symlinked-meta"])
def test_stage_prepare_rejects_invalid_replay_without_losing_edits(
    spec_dir, owned_modify, capsys, monkeypatch, replay,
):
    monkeypatch.setenv(SESSION_ENV, owned_modify)
    calls = []
    monkeypatch.setattr(hooks, "run_pre_action", lambda *args, **kwargs: calls.append(args))
    command = ["begin-modify", "example", "--staged", "--stdin"]
    monkeypatch.setattr("sys.stdin", StringIO("Original request"))
    create_helper.main(command)
    candidate = Path(json.loads(capsys.readouterr().out)["staging_path"])
    document = candidate / "spec.md"
    document.write_text("# Candidate edits", encoding="utf-8")
    meta = candidate / "meta.json"
    before = meta.read_bytes()
    active = read_session(spec_dir)
    if replay == "symlinked-meta":
        external = spec_dir.parent / "external.json"
        meta.rename(external)
        meta.symlink_to(external)
        request = "Original request"
        diagnostic = "meta.json: symbolic link"
    else:
        request = "Different request"
        diagnostic = "request differs from staged preparation"
    monkeypatch.setattr("sys.stdin", StringIO(request))

    with pytest.raises(SystemExit, match=diagnostic):
        create_helper.main(command)

    assert document.read_text(encoding="utf-8") == "# Candidate edits"
    assert meta.read_bytes() == before
    assert read_session(spec_dir) == active
    assert len(calls) == 1


@pytest.mark.parametrize("hook_exists", [False, True])
def test_stage_request_write_failure_preserves_hook_outcome(
    spec_dir, owned_modify, monkeypatch, capsys, hook_exists,
):
    monkeypatch.setenv(SESSION_ENV, owned_modify)
    calls = []

    def pre_action(*_args, before_execute, **_kwargs):
        if hook_exists:
            before_execute()
            assert read_session(spec_dir)["pre_action"] == "started"
            calls.append("executed")
        return hook_exists

    def fail_write(*_args):
        raise OSError("Cannot save candidate request")

    monkeypatch.setattr(hooks, "run_pre_action", pre_action)
    command = ["begin-modify", "example", "--staged", "--stdin"]
    monkeypatch.setattr("sys.stdin", StringIO("Keep the verified hook outcome"))
    with monkeypatch.context() as failing:
        failing.setattr(meta_helper, "atomic_write_json", fail_write)
        with pytest.raises(SystemExit, match="Cannot save candidate request"):
            create_helper.main(command)
    active = read_session(spec_dir)
    outcome = "succeeded" if hook_exists else "not_needed"
    assert active["phase"] == "stage-request-saving" and active["pre_action"] == outcome
    _, candidate = modify_stage.verify_baseline(spec_dir, active)
    assert "prompts" not in _meta(candidate)
    monkeypatch.setattr("sys.stdin", StringIO("Different request"))
    with pytest.raises(SystemExit, match="retry with the original staged request"):
        create_helper.main(command)
    monkeypatch.setattr("sys.stdin", StringIO("Keep the verified hook outcome"))
    create_helper.main(command)

    assert json.loads(capsys.readouterr().out)["staging_path"] == str(candidate)
    assert [entry["text"] for entry in _meta(candidate)["prompts"]] == [
        "Keep the verified hook outcome",
    ]
    assert read_session(spec_dir)["pre_action"] == outcome
    assert len(calls) == int(hook_exists)


def test_cancel_failed_pre_action_requires_verified_no_effect(spec_dir, owned_modify, monkeypatch):
    monkeypatch.setenv(SESSION_ENV, owned_modify)
    attempts = []
    original = fingerprint(spec_dir)

    def veto(*args, before_execute, **kwargs):
        before_execute()
        attempts.append(True)
        raise SystemExit("veto")

    monkeypatch.setattr(hooks, "run_pre_action", veto)
    monkeypatch.setattr("sys.stdin", StringIO("Original request"))
    with pytest.raises(SystemExit):
        _command("begin-modify", "--staged", "--stdin")
    assert modify_stage.read_stage(spec_dir)["pre_action"] == "failed"
    with pytest.raises(SystemExit, match="verify"):
        _command("rollback-modify")
    _command("rollback-modify", "--confirm-hook-no-effect")
    assert fingerprint(spec_dir) == original and attempts == [True]
    assert modify_stage.read_stage(spec_dir) is None


def test_resume_interrupted_pre_action_verifies_outcome_and_request(
    spec_dir, owned_modify, monkeypatch,
):
    monkeypatch.setenv(SESSION_ENV, owned_modify)
    attempts = []

    def interrupt(*_args, before_execute, **_kwargs):
        before_execute()
        attempts.append(True)
        raise KeyboardInterrupt

    monkeypatch.setattr(hooks, "run_pre_action", interrupt)
    monkeypatch.setattr("sys.stdin", StringIO("Original request"))
    with pytest.raises(SystemExit, match="request save interrupted"):
        create_helper.main(["begin-modify", "example", "--staged", "--stdin"])
    active = read_session(spec_dir)
    assert active["phase"] == "stage-request-running"
    resume = ["resume-modify", "example"]
    with pytest.raises(SystemExit, match="pre-action may have external side effects"):
        create_helper.main(resume)
    confirmed = [*resume, "--confirm-hook-succeeded", "--stdin"]
    monkeypatch.setattr("sys.stdin", StringIO("A different request"))
    with pytest.raises(SystemExit, match="supply the original request"):
        create_helper.main(confirmed)
    assert read_session(spec_dir) == active
    monkeypatch.setattr("sys.stdin", StringIO("Original request"))
    create_helper.main(confirmed)
    recovered = read_session(spec_dir)
    _, candidate = modify_stage.verify_baseline(spec_dir, recovered)
    assert recovered["phase"] == "editing"
    assert _meta(candidate)["prompts"][0]["text"] == "Original request"
    assert attempts == [True]


@pytest.mark.parametrize("phase", ["stage-copy", "stage-ready"])
@pytest.mark.parametrize("request_text", ["Revise", None])
def test_takeover_before_pre_action(spec_dir, monkeypatch, phase, request_text):
    calls = []

    def pre_action(*args, before_execute, **kwargs):
        before_execute()
        calls.append("executed")
        return True

    monkeypatch.setattr(hooks, "run_pre_action", pre_action)
    original = spec_lock.acquire(spec_dir, "modify")
    with guard_spec(spec_dir, write=True, owner=original["owner"], commands={"modify"}):
        active = modify_stage.begin_stage(spec_dir)
        operation = "_assemble_stage" if phase == "stage-copy" else "update_stage"
        install = getattr(modify_stage, operation)

        def interrupt(*args, **kwargs):
            install(*args, **kwargs)
            raise KeyboardInterrupt

        with monkeypatch.context() as patch:
            patch.setattr(modify_stage, operation, interrupt)
            with pytest.raises(KeyboardInterrupt):
                create_helper._prepare_staged_modify(spec_dir, active, request_text)

    new = spec_lock.takeover(spec_dir, original["id"], confirm_stopped=True)
    with guard_spec(spec_dir, write=True, owner=new["owner"], commands={"modify"}):
        active = modify_stage.read_stage(spec_dir)
        assert active["phase"] == phase
        for wrong in ([None, "Changed"] if request_text else ["Added"]):
            with pytest.raises(ValueError, match="original staged request"):
                create_helper._prepare_staged_modify(spec_dir, active, wrong)
            assert modify_stage.read_stage(spec_dir) == active
            assert not calls
        create_helper._prepare_staged_modify(spec_dir, active, request_text)
        editing = modify_stage.read_stage(spec_dir)
        assert editing["phase"] == "editing"
        create_helper._prepare_staged_modify(spec_dir, editing, None)
        assert calls == (["executed"] if request_text else [])


def test_stage_prepare_reuses_verified_interrupted_copy(spec_dir, owned_modify, monkeypatch):
    monkeypatch.setenv(SESSION_ENV, owned_modify)
    prepare = modify_stage.materialize

    def interrupt(*args):
        prepare(*args)
        raise KeyboardInterrupt

    command = ["begin-modify", "example", "--staged"]
    with monkeypatch.context() as patch:
        patch.setattr(modify_stage, "materialize", interrupt)
        with pytest.raises(KeyboardInterrupt):
            create_helper.main(command)
    active = read_session(spec_dir)
    stage = modify_stage.stage_root(spec_dir, active)
    identity = stage.stat().st_ino
    assert active["phase"] == "stage-copy"
    create_helper.main(command)
    assert stage.stat().st_ino == identity
    baseline, _ = modify_stage.verify_baseline(spec_dir, read_session(spec_dir))
    (baseline / "spec.md").write_text("Corrupted", encoding="utf-8")
    with pytest.raises(SystemExit, match="baseline no longer matches"):
        create_helper.main(command)


@pytest.mark.parametrize("recovery", ["resume", "rollback"])
def test_staging_copy_recovery_removes_only_owned_scratch(
    spec_dir, owned_modify, capsys, monkeypatch, recovery,
):
    monkeypatch.setenv(SESSION_ENV, owned_modify)
    managed = modify_stage.bundle_files(spec_dir)
    original = {name: (spec_dir / name).read_bytes() for name in managed}
    unrelated = spec_dir / ".modify-copy-unrelated"
    unrelated.mkdir()
    (unrelated / "keep").write_text("Unrelated", encoding="utf-8")

    def interrupt(_source, target, *_args, **_kwargs):
        target.write_bytes(b"partial copy")
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(modify_stage.shutil, "copyfile", interrupt)
        with pytest.raises(KeyboardInterrupt):
            create_helper.main(["begin-modify", "example", "--staged"])
    active = read_session(spec_dir)
    assert active["phase"] == "stage-copy"
    stage = modify_stage.stage_root(spec_dir, active)
    scratch = modify_stage.stage_copy_path(stage)
    assert (scratch / "baseline/meta.json").read_bytes() == b"partial copy"

    if recovery == "resume":
        monkeypatch.setattr("sys.stdin", StringIO("Retain the live files"))
        create_helper.main(["resume-modify", "example", "--stdin"])
        result = json.loads(capsys.readouterr().out)
        assert Path(result["staging_path"]) == stage / "candidate"
        assert (stage / "baseline/meta.json").read_bytes() == original["meta.json"]
    else:
        create_helper.main(["rollback-modify", "example"])
        assert read_session(spec_dir) is None
        assert not stage.exists()
    assert not scratch.exists()
    assert (unrelated / "keep").read_text(encoding="utf-8") == "Unrelated"
    assert all((spec_dir / name).read_bytes() == content for name, content in original.items())


def test_stage_prepare_rejects_symlinked_assets(spec_dir, owned_modify, monkeypatch):
    monkeypatch.setenv(SESSION_ENV, owned_modify)
    assets = spec_dir / "assets"
    assets.mkdir(exist_ok=True)
    (assets / "alias.png").symlink_to(spec_dir / "spec.md")
    with pytest.raises(SystemExit, match="expected a regular file or directory"):
        create_helper.main(["begin-modify", "example", "--staged"])
    active = read_session(spec_dir)
    assert not modify_stage.stage_root(spec_dir, active).exists()
    assert _meta(spec_dir) == {"custom": True, "version": 1}


@pytest.mark.parametrize("include_main", [False, True])
def test_modify_prompts_and_writers_use_only_the_owned_candidate(
    spec_dir, owned_modify, capsys, monkeypatch, include_main,
):
    import prompt
    import todo_helper

    (spec_dir / "todo.json").write_text("[]\n", encoding="utf-8")

    for module in (meta_helper, prompt, todo_helper):
        monkeypatch.setattr(module, "resolve_spec_dir", lambda _name: spec_dir)
    custom = (
        "{{ spec_name }}\n{{ spec_content }}\n{{ current_task_description }}"
        if include_main else "Static modify instructions"
    )
    monkeypatch.setattr(prompt, "get_template", lambda _template: custom)
    monkeypatch.setenv(SESSION_ENV, owned_modify)
    create_helper.main(["begin-modify", "example", "--staged"])
    candidate = Path(json.loads(capsys.readouterr().out)["staging_path"])
    baseline, _ = modify_stage.verify_baseline(spec_dir, read_session(spec_dir))
    live = {name: (spec_dir / name).read_bytes() for name in modify_stage.bundle_files(spec_dir)}
    (candidate / "design").mkdir()
    main = candidate / "design/main.md"
    (candidate / "spec.md").rename(main)
    main.write_text("# Revised main", encoding="utf-8")
    (candidate / "design/notes.md").write_text("# Supporting guide", encoding="utf-8")
    artifact = {"path": "design/main.md", "role": "main",
                "kind": "specification", "format": "markdown"}
    support = {**artifact, "path": "design/notes.md", "role": "supporting", "kind": "design"}
    register = ["stage-artifacts", "example", "--stdin"]
    monkeypatch.setattr("sys.stdin", StringIO(json.dumps({"artifacts": [artifact, support]})))
    create_helper.main(register)

    meta_helper.main(["example", "description", "A candidate only"])
    assert _meta(candidate)["description"] == "A candidate only"
    capsys.readouterr()
    todo_helper.main(["append", "example", "--step-name", "Draft step", "--details", "Check"])
    monkeypatch.setattr("sys.stdin", StringIO(""))
    for name in ("modify-spec", "modify-todo"):
        prompt.main([name, "example", "--json"])
        result = json.loads(capsys.readouterr().out)["prompt"]
        assert result.count("Revised main") == 1 and "Supporting guide" in result
        assert ("Draft step" in result) is include_main
        assert ("<specification>" in result) is not include_main
        assert result.startswith("example\n" if include_main else custom)

    (candidate / "design/notes.md").unlink()
    monkeypatch.setattr("sys.stdin", StringIO(json.dumps({"artifacts": [artifact]})))
    create_helper.main(register)
    assert _meta(candidate)["artifacts"] == [artifact]
    assert all((spec_dir / name).read_bytes() == value for name, value in live.items())
    assert all((baseline / name).read_bytes() == value for name, value in live.items())


def test_static_modify_templates_receive_the_single_candidate_document(
    spec_dir, owned_modify, capsys, monkeypatch,
):
    import prompt

    monkeypatch.setattr(prompt, "resolve_spec_dir", lambda _name: spec_dir)
    monkeypatch.setattr(prompt, "get_template", lambda _template: "Static modify instructions")
    monkeypatch.setenv(SESSION_ENV, owned_modify)
    create_helper.main(["begin-modify", "example", "--staged"])
    candidate = Path(json.loads(capsys.readouterr().out)["staging_path"])
    (candidate / "spec.md").write_text("# Candidate only", encoding="utf-8")
    monkeypatch.setattr("sys.stdin", StringIO(""))
    for name in ("modify-spec", "modify-todo"):
        prompt.main([name, "example", "--json"])
        result = json.loads(capsys.readouterr().out)["prompt"]
        assert "<specification>\n# Candidate only\n</specification>" in result
        assert "# Original" not in result


def test_explicit_staged_todo_paths_require_the_owning_candidate(
    spec_dir, owned_modify, monkeypatch,
):
    import todo_helper

    monkeypatch.setenv(SESSION_ENV, owned_modify)
    create_helper.main(["begin-modify", "example", "--staged"])
    baseline, candidate = modify_stage.verify_baseline(spec_dir, read_session(spec_dir))
    args = ["show", "--todo-file"]
    with pytest.raises(SystemExit, match="only the owned candidate todo"):
        todo_helper.main([*args, str(baseline / "todo.json")])
    monkeypatch.delenv(SESSION_ENV)
    with pytest.raises(SystemExit, match="occupied by modify session"):
        todo_helper.main([*args, str(candidate / "todo.json")])
