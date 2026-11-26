"""Atomically install complete specification revision directories."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
from contextlib import contextmanager

from common import atomic_write_json
from spec_artifacts import resolve_artifacts

CREATE_PENDING = "create-pending.json"
BUNDLE_FILES = ("meta.json", "todo.json")


class PublicationBusyError(OSError):
    """Another process is actively changing publication state."""


@contextmanager
def publication_lock(spec_dir):
    """Exclude competing publication and metadata operations for a spec."""
    directory_fd = os.open(spec_dir, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(directory_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise PublicationBusyError(
                f"Another publication operation is active: {spec_dir}"
            ) from exc
        yield
    finally:
        os.close(directory_fd)


def guard_create(spec_dir):
    """Require commit-only recovery before modifying a pending create."""
    pending = spec_dir / CREATE_PENDING
    if pending.exists() or pending.is_symlink():
        raise ValueError(
            f"Creation publication is pending: {pending}. "
            f"Run spex todo-helper transaction commit {spec_dir.name} to recover."
        )


def _file_digest(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a regular revision file: {path}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fingerprint(directory):
    """Return the digests of the specification and its managed assets."""
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f"Expected a revision directory: {directory}")
    result = {name: _file_digest(directory / name) for name in BUNDLE_FILES}
    try:
        metadata = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Revision metadata does not match JSON: {directory}") from exc
    for artifact in resolve_artifacts(directory, metadata.get("artifacts", [])):
        result[artifact.path] = _file_digest(directory / artifact.path)
    assets = directory / "assets"
    if assets.is_symlink() or (assets.exists() and not assets.is_dir()):
        raise ValueError(f"Expected a revision assets directory: {assets}")
    for path in sorted(assets.rglob("*")):
        if path.is_symlink() or not path.is_dir():
            result[path.relative_to(directory).as_posix()] = _file_digest(path)
    return result


def revision_path(spec_dir, version):
    """Return the target path for a published revision."""
    versions = spec_dir / "versions"
    if versions.is_symlink() or (versions.exists() and not versions.is_dir()):
        raise ValueError(f"Expected a revision history directory: {versions}")
    return versions / str(version)


def _verify(directory, expected):
    if fingerprint(directory) != expected:
        raise ValueError(f"Revision files do not match publication: {directory}")


def bundle_copy(source, destination, expected):
    """Copy the managed files, preserving their paths."""
    for name in expected:
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, path)
    _verify(destination, expected)


def install(spec_dir, version, expected):
    """Install a validated revision or verify a revision already installed."""
    _verify(spec_dir, expected)
    target = revision_path(spec_dir, version)
    target.parent.mkdir(exist_ok=True)
    directory_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory_fd, fcntl.LOCK_EX)
        staged = target.with_name(f".publish-{target.name}")
        if staged.exists() or staged.is_symlink():
            shutil.rmtree(staged)
        if target.exists() or target.is_symlink():
            _verify(target, expected)
            return
        staged.mkdir()
        try:
            bundle_copy(spec_dir, staged, expected)
            staged.rename(target)
        finally:
            if staged.exists():
                shutil.rmtree(staged)
        _verify(target, expected)
    finally:
        os.close(directory_fd)


def publication_files(spec_dir, todo_data, has_transaction):
    """Fingerprint the bytes expected after the todo transaction closes."""
    expected = fingerprint(spec_dir)
    if has_transaction:
        committed = json.dumps(todo_data, indent=2, ensure_ascii=False) + "\n"
        expected["todo.json"] = hashlib.sha256(committed.encode("utf-8")).hexdigest()
    return expected


def prepare_create(spec_dir, todo_data, has_transaction, *, save_versions):
    """Record the files to publish before attempting the create notification."""
    expected = publication_files(spec_dir, todo_data, has_transaction)
    if save_versions:
        target = revision_path(spec_dir, 1)
        if target.exists() or target.is_symlink():
            _verify(target, expected)
            return False
    atomic_write_json(spec_dir / CREATE_PENDING, {
        "files": expected, "save_spec_versions": save_versions,
    })
    return True


def finish_create(spec_dir):
    """Complete an initial publication after the todo transaction closes."""
    pending = spec_dir / CREATE_PENDING
    if pending.is_symlink():
        raise ValueError(f"Publication record is a symlink: {pending}")
    record = json.loads(pending.read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise ValueError(f"Invalid publication record: {pending}")
    finish_publication(spec_dir, 1, record.get("files", record), record)
    pending.unlink()


def finish_publication(spec_dir, version, expected, record):
    """Complete publication using the recorded snapshot policy."""
    if record.get("save_spec_versions", True):
        install(spec_dir, version, expected)
    else:
        _verify(spec_dir, expected)
