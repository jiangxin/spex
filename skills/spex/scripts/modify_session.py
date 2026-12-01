"""Freeze the live baseline and publish completed modifications."""

from __future__ import annotations

import json
import shutil
from tempfile import NamedTemporaryFile

from common import atomic_write_json
from published_revision import bundle_copy, fingerprint, install, publication_files, revision_path

PENDING_NAME = "modify-pending.json"
BASELINE = ".modify-baseline"


def _present(path):
    return path.exists() or path.is_symlink()


def _read(path):
    if path.is_symlink():
        raise ValueError(f"Unexpected symbolic link: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid record: {path}")
    return data


def _pending(spec_dir):
    return spec_dir / PENDING_NAME


def _baseline(spec_dir):
    return spec_dir / BASELINE


def _remove_tree(path):
    if _present(path):
        shutil.rmtree(path)


def _target(spec_dir, record):
    version = record.get("version")
    if type(version) is not int or version < 1:
        raise ValueError(f"Invalid modify version: {_pending(spec_dir)}")
    return revision_path(spec_dir, version + 1)


def begin(spec_dir):
    """Keep a private copy of the live files without publishing a version."""
    pending = _pending(spec_dir)
    if _present(pending):
        raise ValueError(
            f"Modification is pending: {pending}. "
            "Finish or roll back the existing modification first."
        )
    todo_backup = spec_dir / "todo.json.lock"
    if _present(todo_backup):
        raise ValueError(f"Unfinished todo transaction: {todo_backup}")
    meta = _read(spec_dir / "meta.json")
    version = meta.get("version", 1)
    if type(version) is not int or version < 1:
        raise ValueError(f"Invalid spec version in {spec_dir / 'meta.json'}")
    target = revision_path(spec_dir, version + 1)
    if _present(target):
        raise ValueError(f"Modify revision already exists: {target}")
    baseline = _baseline(spec_dir)
    _remove_tree(baseline)
    expected = fingerprint(spec_dir)
    baseline.mkdir()
    bundle_copy(spec_dir, baseline, expected)
    atomic_write_json(pending, {"version": version, "baseline": expected})


def publication_pending(spec_dir):
    pending = _pending(spec_dir)
    return _present(pending) and "publication" in _read(pending)


def guard_modify(spec_dir, *, editing_allowed=False):
    pending = _pending(spec_dir)
    if _present(pending) and (not editing_allowed or publication_pending(spec_dir)):
        raise ValueError(
            f"Modification is pending: {pending}. "
            "Finish with finalize-modify or roll back before installation."
        )


def prepare(spec_dir, todo_data, has_transaction):
    """Record the final bytes before attempting a notification or installation."""
    pending = _pending(spec_dir)
    record = _read(pending)
    target = _target(spec_dir, record)
    if _present(target):
        raise ValueError(f"Modify revision already exists: {target}")
    meta_path = spec_dir / "meta.json"
    meta = _read(meta_path)
    atomic_write_json(meta_path, {**meta, "version": record["version"] + 1})
    expected = publication_files(spec_dir, todo_data, has_transaction)
    atomic_write_json(pending, {**record, "publication": expected})
    return True


def remember_branch_description(spec_dir, worktree, branch, value):
    """Record the actual Git value before the first publication attempt changes it."""
    pending = _pending(spec_dir)
    record = _read(pending)
    if "branch_description" not in record:
        record["branch_description"] = {
            "worktree": str(worktree), "branch": branch, "value": value,
        }
        atomic_write_json(pending, record)


def finish(spec_dir):
    """Verify or install the numbered revision, then clear recovery state."""
    pending = _pending(spec_dir)
    record = _read(pending)
    target = _target(spec_dir, record)
    install(spec_dir, int(target.name), record["publication"])
    _remove_tree(_baseline(spec_dir))
    pending.unlink()


def rollback(spec_dir, restore_branch_description):
    """Restore the frozen live state before the new revision is installed."""
    pending = _pending(spec_dir)
    record = _read(pending)
    target = _target(spec_dir, record)
    if _present(target):
        raise ValueError(f"Revision is already installed; resume publication: {target}")
    baseline = _baseline(spec_dir)
    expected = record.get("baseline")
    if fingerprint(baseline) != expected:
        raise ValueError(f"Cannot verify modify baseline: {baseline}")
    if "branch_description" in record:
        restore_branch_description(**record["branch_description"])
    _remove_tree(spec_dir / "assets")
    for name in expected:
        destination = spec_dir / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=destination.parent, delete=False) as temporary:
            temporary_path = destination.parent / temporary.name
            try:
                temporary.write((baseline / name).read_bytes())
                temporary.close()
                temporary_path.replace(destination)
            finally:
                temporary_path.unlink(missing_ok=True)
    if fingerprint(spec_dir) != expected:
        raise ValueError(f"Cannot verify restored specification: {spec_dir}")
    backup = spec_dir / "todo.json.lock"
    if backup.is_dir() and not backup.is_symlink():
        backup.rmdir()
    else:
        backup.unlink(missing_ok=True)
    _remove_tree(target.with_name(f".publish-{target.name}"))
    pending.unlink()
    _remove_tree(baseline)
