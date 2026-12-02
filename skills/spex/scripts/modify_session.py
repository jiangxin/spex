"""Freeze the live baseline and publish completed modifications."""

from __future__ import annotations

import json
import shutil
from tempfile import NamedTemporaryFile

from artifact_context import validate_task_references
from common import atomic_write_json
from published_revision import (
    bundle_copy,
    fingerprint,
    finish_publication,
    publication_files,
    revision_path,
)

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


def _next_version(spec_dir, record):
    version = record.get("version")
    if type(version) is not int or version < 1:
        raise ValueError(f"Invalid modify version: {_pending(spec_dir)}")
    return version + 1


def begin(spec_dir, *, baseline_version=None):
    """Keep a private copy of the live files without publishing a version."""
    pending = _pending(spec_dir)
    if _present(pending):
        record = _read(pending)
        if (
            baseline_version == record.get("version") and "publication" not in record
            and fingerprint(_baseline(spec_dir)) == record.get("baseline")
        ):
            return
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
    if baseline_version is not None and version != baseline_version:
        raise ValueError(f"{spec_dir}: version changed since the modify session started")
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


def prepare(spec_dir, todo_data, has_transaction, *, save_versions):
    """Record the final bytes before attempting a notification or installation."""
    pending = _pending(spec_dir)
    record = _read(pending)
    version = _next_version(spec_dir, record)
    if save_versions:
        target = revision_path(spec_dir, version)
        if _present(target):
            raise ValueError(f"Modify revision already exists: {target}")
    meta_path = spec_dir / "meta.json"
    meta = _read(meta_path)
    validate_task_references(spec_dir, meta.get("artifacts", []), todo_data, skip_completed=True)
    meta.pop("execution_bindings", None)
    atomic_write_json(meta_path, {**meta, "version": version})
    expected = publication_files(spec_dir, todo_data, has_transaction)
    atomic_write_json(pending, {
        **record, "publication": expected, "save_spec_versions": save_versions,
    })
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
    """Commit the verified publication, then clear recovery state."""
    pending = _pending(spec_dir)
    record = _read(pending)
    if not record.get("committed"):
        finish_publication(
            spec_dir, _next_version(spec_dir, record), record["publication"], record,
        )
        if not record.get("save_spec_versions", True):
            atomic_write_json(pending, {**record, "committed": True})
    _remove_tree(_baseline(spec_dir))
    pending.unlink()


def rollback(spec_dir, restore_branch_description):
    """Restore the frozen live state before publication commits."""
    pending = _pending(spec_dir)
    record = _read(pending)
    if record.get("committed"):
        raise ValueError(f"Modification is already committed; resume publication: {pending}")
    target = None
    version = _next_version(spec_dir, record)
    if "publication" in record and record.get("save_spec_versions", True):
        target = revision_path(spec_dir, version)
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
    if target is not None:
        _remove_tree(target.with_name(f".publish-{target.name}"))
    pending.unlink()
    _remove_tree(baseline)
