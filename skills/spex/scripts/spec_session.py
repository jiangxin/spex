"""Serialize access to a specification directory and persist its session owner."""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import stat
import tempfile
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from common import atomic_write_json
from spec_artifacts import SESSION_FILE

SESSION_ENV = "SPEX_SPEC_SESSION"
_HOOK_LOCKS_ENV = "SPEX_HOOK_READ_LOCKS"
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


def require_settled(spec_dir, *, editing_allowed=False):
    """Reject unrelated work while publication or task recovery is pending."""
    from common import load_todo, require_no_pending
    from modify_session import guard_modify
    from modify_stage import staged_spec_directory
    from published_revision import guard_create
    from spec_artifacts import TODO_LOCK

    if staged_spec_directory(spec_dir.resolve()):
        raise SessionError(f"{spec_dir}: unpublished modify candidate")
    if os.path.lexists(spec_dir / TODO_LOCK):
        raise SessionError(f"{spec_dir}: open todo transaction at {spec_dir / TODO_LOCK}")
    try:
        guard_create(spec_dir)
        guard_modify(spec_dir, editing_allowed=editing_allowed)
        require_no_pending(load_todo(spec_dir))
    except ValueError as exc:
        raise SessionError(str(exc)) from exc


def _check_owner(spec_dir, owner, *, write, commands, require_idle):
    from spec_lock import authorize, conflict, read_lock

    lock = read_lock(spec_dir)
    if lock:
        if require_idle:
            raise conflict(spec_dir, lock)
        authorize(spec_dir, lock, owner, write=write, commands=commands)
        if lock["command"] == "modify":
            from modify_stage import read_stage

            try:
                return read_stage(spec_dir) or {"kind": "modify", "phase": "selected"}
            except (ValueError, OSError) as exc:
                raise SessionError(str(exc)) from exc
        return {**lock, "kind": "lock"}
    if write or require_idle:
        from modify_stage import guard_no_stage

        guard_no_stage(spec_dir)
    record = read_session(spec_dir)
    if record is not None and (require_idle or commands is not None or owner != record["owner"]):
        diagnostic = (
            f"{spec_dir}: occupied by {record['kind']} session {record['owner']}. "
            f"Inspect {spec_dir / SESSION_FILE}."
        )
        if record["kind"] == "apply":
            diagnostic += " Use apply-helper resume to recover execution."
        elif record.get("staged") or record.get("phase") == "selected":
            diagnostic += (
                " Use create-helper resume-modify or rollback-modify with the recorded owner."
            )
        raise SessionError(diagnostic)
    if record is None and owner is not None:
        raise SessionError(f"{spec_dir}: specification ownership is no longer active")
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
            raise SessionError(f"{spec_dir}: specification lock held by another process") from exc
        try:
            locked = os.fstat(descriptor)
            current = spec_dir.lstat()
        except OSError as exc:
            raise SessionError(f"{spec_dir}: cannot verify locked directory: {exc}") from exc
        if not os.path.samestat(locked, current):
            raise SessionError(f"{spec_dir}: directory changed while acquiring its lock")
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def hook_lock_options():
    """Delegate nested reads while the synchronous hook is running."""
    identities = []
    for write, descriptor in _HELD.get().values():
        if write:
            info = os.fstat(descriptor)
            identities.append(f"{info.st_dev}:{info.st_ino}")
    if not identities:
        yield {}
        return
    with tempfile.NamedTemporaryFile() as gate:
        reader, writer = os.pipe()
        try:
            os.set_blocking(reader, False)
            lease = json.dumps([gate.name, reader, identities])
            env = {**os.environ, _HOOK_LOCKS_ENV: lease}
            yield {"env": env, "pass_fds": (reader,)}
        finally:
            os.close(writer)
            os.close(reader)
            # Finish admitted readers under the parent guard after blocking new ones.
            fcntl.flock(gate.fileno(), fcntl.LOCK_EX)


def _hook_is_running(descriptor: int) -> bool:
    if not stat.S_ISFIFO(os.fstat(descriptor).st_mode) or os.get_blocking(descriptor):
        return False
    try:
        os.read(descriptor, 1)
    except BlockingIOError:
        return True
    return False


def _admit_hook_read(spec_dir: Path) -> int | None:
    lease = os.environ.get(_HOOK_LOCKS_ENV)
    if not lease:
        return None
    descriptor = None
    try:
        gate, reader, identities = json.loads(lease)
        current = spec_dir.lstat()
        if f"{current.st_dev}:{current.st_ino}" in identities and _hook_is_running(reader):
            descriptor = os.open(gate, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            if stat.S_ISREG(os.fstat(descriptor).st_mode):
                fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
                if _hook_is_running(reader):
                    return descriptor
    except (OSError, TypeError, ValueError, OverflowError):
        pass
    if descriptor is not None:
        os.close(descriptor)
    return None


@contextmanager
def _spec_lock(spec_dir: Path, write: bool):
    delegated = None if write else _admit_hook_read(spec_dir)
    if delegated is None:
        with _directory_lock(spec_dir, write) as descriptor:
            yield descriptor
    else:
        try:
            yield delegated
        finally:
            os.close(delegated)


@contextmanager
def guard_spec(
    spec_dir: Path, *, write: bool = False, owner: str | None = None,
    require_idle=False, commands=None,
):
    """Hold the requested lock and verify ownership or require an idle bundle."""
    spec_dir = spec_dir.parent.resolve() / spec_dir.name
    if owner is None:
        owner = os.environ.get(SESSION_ENV) or None

    def check():
        return _check_owner(
            spec_dir, owner, write=write, commands=commands,
            require_idle=require_idle,
        )

    held = _HELD.get()
    if spec_dir in held:
        if write and not held[spec_dir][0]:
            raise SessionError(f"{spec_dir}: cannot upgrade a specification read lock")
        yield check()
        return
    with _spec_lock(spec_dir, write) as descriptor:
        token = _HELD.set({**held, spec_dir: (write, descriptor)})
        try:
            yield check()
        finally:
            _HELD.reset(token)


@contextmanager
def guard_spec_command(
    spec_dir: Path, *, write: bool = False, require_idle=False,
    commands=None,
):
    """Use the session guard with a CLI diagnostic on ownership failures."""
    try:
        with guard_spec(
            spec_dir, write=write, require_idle=require_idle,
            commands=commands,
        ) as active:
            yield active
    except SessionError as exc:
        raise SystemExit(str(exc)) from exc


def start_session(
    spec_dir: Path, kind: str, *, phase: str | None = None, owner_pid: int | None = None,
) -> dict:
    """Record ownership across successive commands."""
    if kind not in _KINDS:
        raise SessionError(f"{spec_dir}: unknown specification session kind {kind!r}")
    with guard_spec(spec_dir, write=True) as active:
        if active:
            raise SessionError(f"{spec_dir}: {active['kind']} session is already active")
        record = {
            "kind": kind, "owner": secrets.token_hex(16),
        }
        if phase is not None:
            record["phase"] = phase
        if owner_pid is not None:
            record["owner_pid"] = owner_pid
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


def rotate_owner(spec_dir: Path, owner: str, owner_pid: int | None) -> dict:
    """Replace the private owner while preserving ongoing work."""
    with guard_spec(spec_dir, write=True, owner=owner) as active:
        record = {**active, "owner": secrets.token_hex(16)}
        record.pop("owner_pid", None)
        if owner_pid is not None:
            record["owner_pid"] = owner_pid
        atomic_write_json(spec_dir / SESSION_FILE, record)
        return record
