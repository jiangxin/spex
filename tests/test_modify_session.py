"""Verify modification through the normal publication and recovery commands."""

import json
import shutil
from io import StringIO
from pathlib import Path
from unittest.mock import Mock

import create_helper
import hooks
import modify_session
import pytest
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


@pytest.fixture
def owned_modify(spec_dir, monkeypatch, capsys):
    monkeypatch.setattr(create_helper, "resolve_spec_dir", lambda *_args, **_kwargs: spec_dir)
    create_helper.main(["start-modify", "example"])
    return json.loads(capsys.readouterr().out)["owner"]


def test_modify_gate_leaves_pending_review_available(spec_dir, monkeypatch):
    monkeypatch.setattr(create_helper, "resolve_spec_dir", lambda *_args, **_kwargs: spec_dir)
    todo = spec_dir / "todo.json"
    todo.write_text(json.dumps([
        {"name": "Completed", "commit_title": "ab: completed", "completed_at": "done"},
        {"name": "Pending review", "commit_title": "cd: pending", "completed_at": ""},
    ]), encoding="utf-8")
    before = fingerprint(spec_dir)

    with pytest.raises(SystemExit, match="step-2 is pending review.*apply-one-step example"):
        create_helper.main(["start-modify", "example"])

    assert fingerprint(spec_dir) == before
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
    import meta_helper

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
