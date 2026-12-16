"""Exercise directory-level interprocess locking."""

import subprocess
import sys
from pathlib import Path

import pytest
import spec_session
from spec_session import SessionError, guard_spec


def _child(spec_dir, action):
    script = (
        "import os, sys\nfrom pathlib import Path\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from spec_session import guard_spec\n"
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


@pytest.mark.slow
def test_cross_process_directory_lock(tmp_path):
    with guard_spec(tmp_path):
        assert _child(tmp_path, "with guard_spec(spec): pass").returncode == 0
        conflict = _child(tmp_path, "with guard_spec(spec, write=True): pass")
        assert conflict.returncode != 0 and "lock held" in conflict.stderr
    with guard_spec(tmp_path, write=True):
        conflict = _child(tmp_path, "with guard_spec(spec): pass")
        assert conflict.returncode != 0 and "lock held" in conflict.stderr
    assert list(tmp_path.iterdir()) == []
