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

from common import atomic_json_text, local_iso_timestamp
from spec_session import SessionError, _directory_lock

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


def _status(record):
    if record is None:
        return {"locked": False}
    return {
        "locked": True, "command": record["command"], "created_at": record["created_at"],
        "id": _digest(atomic_json_text(record)),
    }


def status(spec_dir: Path):
    with _directory_lock(spec_dir, write=False):
        return _status(read_lock(spec_dir))


def acquire(spec_dir: Path, command: str):
    if command not in COMMANDS:
        raise SessionError("Invalid specification lock command")
    with _directory_lock(spec_dir, write=True):
        active = read_lock(spec_dir)
        if active:
            raise SessionError(
                f"{spec_dir}: locked by {active['command']} since {active['created_at']}. "
                "Use spex lock status to inspect."
            )
        owner = secrets.token_hex(32)
        record = {"command": command, "owner": _digest(owner), "created_at": local_iso_timestamp()}
        with tempfile.NamedTemporaryFile(dir=spec_dir, mode="wb") as temp:
            os.fchmod(temp.fileno(), 0o600)
            temp.write(atomic_json_text(record).encode())
            temp.flush()
            os.link(temp.name, spec_dir / LOCK_FILE)
        return {**_status(record), "owner": owner}


def release(spec_dir: Path, owner: str):
    with _directory_lock(spec_dir, write=True):
        record = read_lock(spec_dir)
        if not record or not owner or not secrets.compare_digest(record["owner"], _digest(owner)):
            raise SessionError(f"{spec_dir}: no matching lock owner")
        (spec_dir / LOCK_FILE).unlink()
        return {"released": True}
