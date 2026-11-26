"""Exercise session ownership and directory-level interprocess locking."""

import subprocess
import sys
from pathlib import Path

import pytest
import spec_session
from spec_artifacts import SESSION_FILE
from spec_session import SESSION_ENV, SessionError, guard_spec


def _child(spec_dir, action):
    script = (
        "import os, sys\nfrom pathlib import Path\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from spec_session import guard_spec, start_session\n"
        "spec = Path(sys.argv[2])\n" + action
    )
    scripts = str(Path(spec_session.__file__).resolve().parent)
    return subprocess.run(
        [sys.executable, "-c", script, scripts, str(spec_dir)], capture_output=True, text=True,
    )


def test_idle_read_is_unchanged_and_cannot_upgrade(tmp_path):
    with guard_spec(tmp_path), guard_spec(tmp_path):
        with pytest.raises(SessionError, match="cannot upgrade"):
            with guard_spec(tmp_path, write=True):
                pytest.fail("exclusive access granted under a reader")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("replacement", ["none", "directory", "symlink"])
def test_rejects_path_changed_while_acquiring_directory_lock(tmp_path, monkeypatch, replacement):
    spec = tmp_path / "active"
    spec.mkdir()
    archived = tmp_path / "archived"
    flock = spec_session.fcntl.flock

    def archive_before_lock(descriptor, mode):
        spec.rename(archived)
        if replacement == "directory":
            spec.mkdir()
        elif replacement == "symlink":
            spec.symlink_to(archived, target_is_directory=True)
        flock(descriptor, mode)

    monkeypatch.setattr(spec_session.fcntl, "flock", archive_before_lock)
    with pytest.raises(SessionError, match="cannot verify locked|changed while acquiring"):
        with guard_spec(spec, write=True):
            pytest.fail("exclusive access granted for a stale path")


def test_durable_owner_protects_state_and_allows_nested_helpers(tmp_path, monkeypatch):
    record = spec_session.start_session(tmp_path, "modify")
    owner = record["owner"]
    with pytest.raises(SessionError, match=f"occupied by modify session {owner}"):
        with guard_spec(tmp_path, write=True, owner="wrong"):
            pytest.fail("wrong ownership accepted")
    monkeypatch.setenv(SESSION_ENV, owner)
    with guard_spec(tmp_path, write=True):
        spec_session.update_session(tmp_path, owner, phase="prepared")
        with guard_spec(tmp_path) as active:
            assert active == {**record, "phase": "prepared"}
        spec_session.finish_session(tmp_path, owner)
    with pytest.raises(SessionError, match="no longer active"), guard_spec(tmp_path):
        pytest.fail("stale ownership accepted")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("invalid", ["{", "[]", '{"kind":"apply","owner":""}'])
def test_corrupt_session_blocks_access_and_preserves_evidence(tmp_path, invalid):
    path = tmp_path / SESSION_FILE
    path.write_text(invalid, encoding="utf-8")
    with pytest.raises(SessionError, match=SESSION_FILE), guard_spec(tmp_path):
        pytest.fail("invalid session accepted")
    assert path.read_text(encoding="utf-8") == invalid


@pytest.mark.slow
def test_cross_process_lock_and_interrupted_owner(tmp_path):
    with guard_spec(tmp_path):
        assert _child(tmp_path, "with guard_spec(spec): pass").returncode == 0
        conflict = _child(tmp_path, "with guard_spec(spec, write=True): pass")
        assert conflict.returncode != 0 and "lock held" in conflict.stderr
    interrupted = _child(tmp_path, '''
record = start_session(spec, "apply")
with guard_spec(spec, write=True, owner=record["owner"]):
    os._exit(0)
''')
    assert interrupted.returncode == 0
    owner = spec_session.read_session(tmp_path)["owner"]
    with pytest.raises(SessionError, match="occupied by apply session"), guard_spec(tmp_path):
        pytest.fail("incomplete session accepted by a reader")
    spec_session.finish_session(tmp_path, owner)
    with guard_spec(tmp_path, write=True):
        conflict = _child(tmp_path, "with guard_spec(spec): pass")
        assert conflict.returncode != 0 and "lock held" in conflict.stderr
    assert list(tmp_path.iterdir()) == []
