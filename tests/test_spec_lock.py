"""Check long-lived ownership independently of a CLI process."""

import hashlib
import json
import multiprocessing
import stat

import pytest
from common import atomic_json_text
from spec_lock import COMMANDS, LOCK_FILE, SessionError, acquire, release, status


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
    for operation in (status, lambda p: acquire(p, "modify"), lambda p: release(p, "invalid")):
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


def _compete(path, barrier, queue):
    barrier.wait(timeout=10)
    try:
        queue.put(acquire(path, "modify")["owner"])
    except SessionError:
        queue.put(None)


@pytest.mark.slow
def test_exclusive_acquisition(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    args = tmp_path, ctx.Barrier(2), ctx.Queue()
    contenders = [ctx.Process(target=_compete, args=args) for _ in range(2)]
    for process in contenders:
        process.start()
    for process in contenders:
        process.join(20)
        assert process.exitcode == 0
    owners = [args[2].get(timeout=2) for _ in contenders]
    assert owners.count(None) == 1
    release(tmp_path, next(filter(None, owners)))
