"""Serialize access to a specification directory and persist its session owner."""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import stat
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from common import atomic_write_json
from spec_artifacts import SESSION_FILE

SESSION_ENV = "SPEX_SPEC_SESSION"
_HELD = ContextVar("spex_held_spec_guards", default={})
_KINDS = ("apply", "modify")


class SessionError(ValueError):
    """A specification session prevents the requested operation."""


def read_session(spec_dir: Path) -> dict | None:
    """Inspect a single atomic session record without acquiring ownership."""
    path = spec_dir / SESSION_FILE
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise ValueError("expected a regular file")
            with os.fdopen(descriptor, encoding="utf-8", closefd=False) as handle:
                record = json.load(handle)
        finally:
            os.close(descriptor)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise SessionError(f"{path}: cannot read specification session: {exc}") from exc
    if not isinstance(record, dict) or record.get("kind") not in _KINDS or (
        not isinstance(record.get("owner"), str) or not record["owner"]
    ):
        raise SessionError(f"{path}: invalid specification session record")
    return record


def _check_owner(spec_dir: Path, owner: str | None) -> dict | None:
    record = read_session(spec_dir)
    if record is not None and owner != record["owner"]:
        raise SessionError(
            f"{spec_dir}: occupied by {record['kind']} session {record['owner']}",
        )
    if record is None and owner is not None:
        raise SessionError(f"{spec_dir}: session {owner} is no longer active")
    return record


@contextmanager
def _directory_lock(spec_dir: Path, write: bool):
    try:
        descriptor = os.open(spec_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        raise SessionError(f"{spec_dir}: cannot open specification directory: {exc}") from exc
    try:
        mode = fcntl.LOCK_EX if write else fcntl.LOCK_SH
        try:
            fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            record = read_session(spec_dir)
            held = f"{record['kind']} session {record['owner']}" if record else "another process"
            raise SessionError(f"{spec_dir}: specification lock held by {held}") from exc
        try:
            locked = os.fstat(descriptor)
            current = spec_dir.lstat()
        except OSError as exc:
            raise SessionError(f"{spec_dir}: cannot verify locked directory: {exc}") from exc
        if not os.path.samestat(locked, current):
            raise SessionError(f"{spec_dir}: directory changed while acquiring its lock")
        yield
    finally:
        os.close(descriptor)


@contextmanager
def guard_spec(spec_dir: Path, *, write: bool = False, owner: str | None = None):
    """Hold a shared read or exclusive write lock and verify session ownership."""
    spec_dir = spec_dir.parent.resolve() / spec_dir.name
    owner = owner if owner is not None else (os.environ.get(SESSION_ENV) or None)
    held = _HELD.get()
    if spec_dir in held:
        if write and not held[spec_dir]:
            raise SessionError(f"{spec_dir}: cannot upgrade a specification read lock")
        yield _check_owner(spec_dir, owner)
        return
    with _directory_lock(spec_dir, write):
        token = _HELD.set({**held, spec_dir: write})
        try:
            yield _check_owner(spec_dir, owner)
        finally:
            _HELD.reset(token)


def start_session(spec_dir: Path, kind: str) -> dict:
    """Record ownership across successive commands."""
    if kind not in _KINDS:
        raise SessionError(f"{spec_dir}: unknown specification session kind {kind!r}")
    with guard_spec(spec_dir, write=True) as active:
        if active:
            raise SessionError(f"{spec_dir}: {active['kind']} session is already active")
        record = {"kind": kind, "owner": secrets.token_hex(16)}
        atomic_write_json(spec_dir / SESSION_FILE, record)
        return record


def update_session(spec_dir: Path, owner: str, **changes) -> dict:
    """Update durable phase data while preserving ownership."""
    if "kind" in changes:
        raise SessionError(f"{spec_dir}: cannot change the session kind")
    with guard_spec(spec_dir, write=True, owner=owner) as active:
        record = {**active, **changes}
        atomic_write_json(spec_dir / SESSION_FILE, record)
        return record


def finish_session(spec_dir: Path, owner: str) -> None:
    """Clear the durable session after its owner finishes."""
    with guard_spec(spec_dir, write=True, owner=owner):
        (spec_dir / SESSION_FILE).unlink()
