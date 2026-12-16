"""Check long-lived ownership independently of a CLI process."""

import hashlib
import json
import multiprocessing
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from common import atomic_json_text
from spec_lock import COMMANDS, LOCK_FILE, SessionError, acquire, release, status, takeover
from spec_session import SESSION_ENV, guard_spec


def test_nested_authorization(tmp_path, monkeypatch):
    owner = acquire(tmp_path, "apply")["owner"]
    monkeypatch.setenv(SESSION_ENV, owner)
    with guard_spec(tmp_path, write=True):
        with guard_spec(tmp_path, write=True, commands=("apply", "apply-one-step")) as active:
            assert active["command"] == "apply"
        with pytest.raises(SessionError, match="cannot authorize"), guard_spec(
            tmp_path, commands=("modify",)
        ):
            pytest.fail("incorrect command")
        with pytest.raises(SessionError, match="locked"), guard_spec(tmp_path, require_idle=True):
            pytest.fail("busy lock")
        monkeypatch.setenv(SESSION_ENV, "forged")
        with pytest.raises(SessionError, match="locked by"), guard_spec(tmp_path):
            pytest.fail("forged owner")
    release(tmp_path, owner)
    monkeypatch.setenv(SESSION_ENV, owner)
    with pytest.raises(SessionError, match="no longer active") as error, guard_spec(tmp_path):
        pytest.fail("released owner")
    assert owner not in str(error.value)


def test_review_cannot_write(tmp_path, monkeypatch):
    monkeypatch.setenv(SESSION_ENV, acquire(tmp_path, "review-plan")["owner"])
    with guard_spec(tmp_path, commands=("review-plan",)):
        pass
    with pytest.raises(SessionError, match="read-only"), guard_spec(tmp_path, write=True):
        pytest.fail("review write")


@pytest.mark.slow
def test_lock_cli(tmp_path):
    spec = tmp_path / "example"
    spec.mkdir()
    cli = Path(__file__).resolve().parents[1] / "skills/spex/scripts/spex"
    trace = tmp_path / "trace"
    env = dict(os.environ, HOME=str(tmp_path), SPEX_TRACE_FILE=str(trace))
    env.pop(SESSION_ENV, None)

    def run(action, *args, fail=False):
        result = subprocess.run(
            [sys.executable, str(cli), "-d", "lock", action, str(spec), *args],
            capture_output=True, text=True, env=env, cwd=tmp_path,
        )
        assert (result.returncode != 0) == fail, result.stderr
        if env.get(SESSION_ENV):
            assert env[SESSION_ENV] not in result.stderr + result.stdout
        if fail:
            assert result.stderr and not result.stdout
            return result.stderr
        return json.loads(result.stdout)

    assert run("status") == {"locked": False}
    acquired = run("acquire", "--command", "modify")
    env[SESSION_ENV] = acquired.pop("owner")
    assert run("status") == acquired
    assert "locked by modify" in run("acquire", "--command", "apply", fail=True)
    run("takeover", "--expected", acquired["id"], fail=True)
    rotated = run("takeover", "--expected", acquired["id"], "--confirm-stopped")
    run("release", fail=True)
    env[SESSION_ENV] = rotated["owner"]
    assert run("release") == {"released": True}
    run("release", fail=True)
    assert list(tmp_path.iterdir()) == [spec]
    assert not list(spec.iterdir())


@pytest.mark.parametrize("command", COMMANDS)
def test_lock_lifetime(tmp_path, command):
    spec = tmp_path / "spec"
    spec.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path)
    assert status(spec) == {"locked": False}
    result = acquire(spec, command)
    owner = result.pop("owner")
    path = spec / LOCK_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_bytes()) == {
        "command": command, "created_at": result["created_at"],
        "owner": hashlib.sha256(owner.encode()).hexdigest(),
    }
    assert status(alias / "spec") == result
    assert result["id"] == hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(SessionError, match="locked by"):
        acquire(alias / "spec", command)
    with pytest.raises(SessionError):
        release(spec, result["id"])
    assert release(spec, owner) == {"released": True}
    with pytest.raises(SessionError):
        release(spec, owner)
    assert not list(spec.iterdir())


@pytest.mark.parametrize("kind", ["directory", "symlink", "broken", "mode"])
def test_unsafe_lock(tmp_path, kind):
    path = tmp_path / LOCK_FILE
    if kind == "directory":
        path.mkdir()
    elif kind == "symlink":
        path.symlink_to(tmp_path / "missing")
    else:
        acquire(tmp_path, "apply")
        if kind == "mode":
            path.chmod(0o644)
        else:
            path.write_text("{}")
    inode = path.lstat().st_ino
    for operation in (status, lambda p: acquire(p, "modify"), lambda p: release(p, "invalid"),
                      lambda p: takeover(p, "invalid", confirm_stopped=True)):
        with pytest.raises(SessionError):
            operation(tmp_path)
        assert path.lstat().st_ino == inode


@pytest.mark.parametrize("kind", ["oversized", "nested"])
def test_corrupt_lock_preserved_for_owner(tmp_path, kind):
    owner = acquire(tmp_path, "apply")["owner"]
    path = tmp_path / LOCK_FILE
    if kind == "oversized":
        record = json.loads(path.read_bytes())
        record["created_at"] = "2026-12-16T00:00:00.+00:00"
        padding = "0" * (1025 - len(atomic_json_text(record)))
        record["created_at"] = record["created_at"].replace(".", "." + padding)
        data = atomic_json_text(record).encode() + b"junk"
    else:
        data = b"[" * 1024
    path.write_bytes(data)
    with pytest.raises(SessionError):
        status(tmp_path)
    with pytest.raises(SessionError):
        release(tmp_path, owner)
    assert path.read_bytes() == data


def test_takeover_requires_current_id_and_confirmation(tmp_path, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr("spec_lock.local_iso_timestamp", lambda: "2000-01-01T00:00:00+00:00")
        old = acquire(tmp_path, "review-plan")
    with pytest.raises(SessionError, match="locked by"):
        acquire(tmp_path, "apply")
    with pytest.raises(SessionError, match="confirm-stopped"):
        takeover(tmp_path, old["id"])
    with pytest.raises(SessionError, match="changed"):
        takeover(tmp_path, "wrong", confirm_stopped=True)
    assert status(tmp_path)["id"] == old["id"]
    new = takeover(tmp_path, old["id"], confirm_stopped=True)
    assert new["command"] == old["command"]
    for key in ("id", "owner", "created_at"):
        assert new[key] != old[key]
    with pytest.raises(SessionError):
        release(tmp_path, old["owner"])
    with pytest.raises(SessionError, match="changed"):
        takeover(tmp_path, old["id"], confirm_stopped=True)
    assert status(tmp_path)["id"] == new["id"]
    release(tmp_path, new["owner"])
    with pytest.raises(SessionError, match="missing"):
        takeover(tmp_path, new["id"], confirm_stopped=True)
    assert not list(tmp_path.iterdir())


def test_failed_takeover_preserves_lock(tmp_path, monkeypatch):
    old = acquire(tmp_path, "modify")
    path = tmp_path / LOCK_FILE
    original = path.read_bytes()

    def fail_replace(source, destination):
        assert destination == path and path.read_bytes() == original
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        takeover(tmp_path, old["id"], confirm_stopped=True)
    assert list(tmp_path.iterdir()) == [path]
    release(tmp_path, old["owner"])


def _crash(path):
    acquire(path, "apply")
    os._exit(42)


def _compete(path, barrier, queue, expected):
    barrier.wait(timeout=10)
    try:
        if expected:
            result = takeover(path, expected, confirm_stopped=True)
        else:
            result = acquire(path, "modify")
        queue.put(result["owner"])
    except SessionError:
        queue.put(None)


@pytest.mark.slow
@pytest.mark.parametrize("after_crash", [False, True])
def test_exclusive_acquisition(tmp_path, after_crash, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    ctx = multiprocessing.get_context("spawn")
    expected = None
    if after_crash:
        process = ctx.Process(target=_crash, args=(tmp_path,))
        process.start()
        process.join(20)
        assert process.exitcode == 42
        expected = status(tmp_path)["id"]
        with pytest.raises(SessionError, match="locked by"):
            acquire(tmp_path, "modify")
    args = tmp_path, ctx.Barrier(2), ctx.Queue(), expected
    contenders = [ctx.Process(target=_compete, args=args) for _ in range(2)]
    for process in contenders:
        process.start()
    for process in contenders:
        process.join(20)
        assert process.exitcode == 0
    owners = [args[2].get(timeout=2) for _ in contenders]
    assert owners.count(None) == 1
    release(tmp_path, next(filter(None, owners)))


@pytest.mark.parametrize("blocker", ["backup", "pending", "review-plan", "modify", "apply"])
def test_independent_writes_and_publication(tmp_path, monkeypatch, export_metadata, blocker):
    import archive
    import meta_helper
    import review_helper
    from export_sources import open_native_candidate

    spec = tmp_path / "example"
    spec.mkdir()
    (spec / "meta.json").write_text(json.dumps(export_metadata))
    (spec / "spec.md").write_text("# Spec")
    monkeypatch.setattr(meta_helper, "resolve_spec_dir", lambda name: spec)
    task = {"completed_at": "2026-12-16"}
    if blocker == "pending":
        task["pending_action"] = {"kind": "post-action", "started": True}
    elif blocker == "backup":
        (spec / "todo.json.lock").touch()
    else:
        lock = acquire(spec, blocker)
        if blocker != "apply":
            monkeypatch.setenv(SESSION_ENV, lock["owner"])
    (spec / "todo.json").write_text(json.dumps([task]))
    before = {p: p.read_bytes() for p in spec.iterdir()}
    with pytest.raises(SystemExit):
        meta_helper.main([spec.name, "description", "changed"])
    with pytest.raises(SystemExit):
        review_helper.save_review(spec / "review-step-1.json", {"findings": []})
    with pytest.raises(ValueError, match="locked|transaction|pending"), open_native_candidate(spec):
        pytest.fail("busy export")
    assert archive.archive_single_spec(spec.name, tmp_path, tmp_path / "out", force=True) is None
    assert {p: p.read_bytes() for p in spec.iterdir()} == before
