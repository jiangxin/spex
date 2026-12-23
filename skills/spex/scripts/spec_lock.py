"""Per-specification ownership across independent CLI invocations."""

import hashlib
import json
import os
import re
import secrets
import stat
import tempfile
from datetime import datetime
from pathlib import Path

from cli import ArgumentParser
from common import atomic_json_text, get_spex_root, local_iso_timestamp, resolve_spec_dir
from spec_session import SESSION_ENV, SessionError, _directory_lock

LOCK_FILE = ".spex.lock"
MAX_LOCK_BYTES = 1024
COMMANDS = ("apply", "apply-one-step", "modify", "review-plan")


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def read_lock(spec_dir: Path):
    """Inspect the record under the caller's directory lock."""
    path = spec_dir / LOCK_FILE
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise SessionError(f"{path}: cannot open lock: {exc}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(MAX_LOCK_BYTES + 1)
        if len(data) > MAX_LOCK_BYTES:
            raise ValueError
        record = json.loads(data)
        if (not isinstance(record, dict) or set(record) != {"owner", "command", "created_at"}
                or record["command"] not in COMMANDS
                or not re.fullmatch("[0-9a-f]{64}", record["owner"])
                or datetime.fromisoformat(record["created_at"]).tzinfo is None
                or data != atomic_json_text(record).encode()):
            raise ValueError
        return record
    except (ValueError, TypeError, OSError, RecursionError) as exc:
        raise SessionError(f"{path}: invalid specification lock") from exc
    finally:
        os.close(fd)


def lock_id(record):
    """Return the public session identifier for a lock or enriched guard record."""
    fields = {key: value for key, value in record.items() if key != "kind"}
    return _digest(atomic_json_text(fields))


def _status(record):
    if record is None:
        return {"locked": False}
    return {
        "locked": True, "command": record["command"], "created_at": record["created_at"],
        "id": lock_id(record),
    }


def status(spec_dir: Path):
    with _directory_lock(spec_dir, write=False):
        return _status(read_lock(spec_dir))


def conflict(spec_dir, record):
    return SessionError(
        f"{spec_dir}: locked by {record['command']} since {record['created_at']}. "
        "Use spex lock status to inspect."
    )


def authorize(spec_dir, record, owner, *, write, commands=None):
    """Authorize a protected operation under its existing short lock."""
    if not owner or not secrets.compare_digest(record["owner"], _digest(owner)):
        raise conflict(spec_dir, record)
    command = record["command"]
    if write and command == "review-plan":
        raise SessionError(f"{spec_dir}: review-plan lock is read-only")
    if commands is not None and command not in commands:
        raise SessionError(f"{spec_dir}: {command} lock cannot authorize this operation")


def acquire(spec_dir: Path, command: str):
    if command not in COMMANDS:
        raise SessionError("Invalid specification lock command")
    with _directory_lock(spec_dir, write=True):
        active = read_lock(spec_dir)
        if active:
            raise conflict(spec_dir, active)
        if command != "modify":
            from modify_stage import guard_no_stage

            guard_no_stage(spec_dir)
        return _publish(spec_dir, command, replace=False)


def takeover(spec_dir: Path, expected: str, *, confirm_stopped: bool = False):
    """Rotate ownership only for the exact lock inspected by the operator."""
    if confirm_stopped is not True:
        raise SessionError("Confirm the agent and its children stopped with --confirm-stopped")
    with _directory_lock(spec_dir, write=True):
        active = read_lock(spec_dir)
        if not active or _status(active)["id"] != expected:
            raise SessionError(f"{spec_dir}: lock missing or changed. Run spex lock status.")
        return _publish(spec_dir, active["command"], replace=True)


def _publish(spec_dir: Path, command: str, *, replace: bool):
    """Publish a complete record under the directory write lock."""
    owner = secrets.token_hex(32)
    record = {"command": command, "owner": _digest(owner), "created_at": local_iso_timestamp()}
    temp = tempfile.NamedTemporaryFile(dir=spec_dir, mode="wb", suffix=".tmp", delete=False)
    try:
        with temp:
            os.fchmod(temp.fileno(), 0o600)
            temp.write(atomic_json_text(record).encode())
        if replace:
            os.replace(temp.name, spec_dir / LOCK_FILE)
        else:
            os.link(temp.name, spec_dir / LOCK_FILE)
    finally:
        Path(temp.name).unlink(missing_ok=True)
    return {**_status(record), "owner": owner}


def release(spec_dir: Path, owner: str):
    with _directory_lock(spec_dir, write=True):
        record = read_lock(spec_dir)
        if not record or not owner or not secrets.compare_digest(record["owner"], _digest(owner)):
            raise SessionError(f"{spec_dir}: no matching lock owner")
        if record["command"] in ("apply", "apply-one-step"):
            from todo_helper import settle_session

            settle_session(spec_dir, record, releasing=True)
        (spec_dir / LOCK_FILE).unlink()
        return {"released": True}


def _build_parser():
    parser = ArgumentParser(prog="spex lock")
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("acquire", "status", "release", "takeover"):
        sub = actions.add_parser(action, allow_abbrev=False)
        sub.add_argument("spec", help="Spec name or absolute directory")
        if action == "acquire":
            sub.add_argument("--command", required=True, choices=COMMANDS)
        elif action == "takeover":
            sub.add_argument("--expected", required=True, help="Lock id returned by status")
            sub.add_argument("--confirm-stopped", action="store_true", required=True,
                             help="Confirm the previous agent and its children have stopped")
    return parser


def main(argv=None):
    """Manage ownership without initializing storage or tracing credentials."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        directory = Path(args.spec)
        if not directory.is_absolute():
            if directory.name != args.spec or args.spec in ("", ".."):
                parser.error("Expected a spec name or absolute directory")
            root = Path(get_spex_root(auto_init=False))
            directory = resolve_spec_dir(args.spec, root / "specs")
        if args.action == "acquire":
            result = acquire(directory, args.command)
        elif args.action == "status":
            result = status(directory)
        elif args.action == "release":
            result = release(directory, os.environ.get(SESSION_ENV))
        else:
            result = takeover(directory, args.expected, confirm_stopped=args.confirm_stopped)
    except (SessionError, OSError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from exc
    print(json.dumps(result))
