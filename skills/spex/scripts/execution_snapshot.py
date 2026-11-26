"""Freeze managed specification files and bind them to task execution."""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from common import atomic_write_json
from modify_stage import bundle_files, fingerprint, read_bundle_metadata
from spec_artifacts import EXECUTIONS_DIR, META_FILE, VERSIONS_DIR

BINDINGS = "execution_bindings"
_SNAPSHOT = re.compile(r"[0-9a-f]{64}")
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


@dataclass(frozen=True)
class ExecutionSnapshot:
    directory: Path
    commit_oid: str | None


def _digest(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode("utf-8")).hexdigest()


def _location(spec_dir, identifier, *, legacy=False):
    if not isinstance(identifier, str) or not _SNAPSHOT.fullmatch(identifier):
        raise ValueError(f"{spec_dir}: invalid execution snapshot identifier: {identifier!r}")
    root = spec_dir / (VERSIONS_DIR if legacy else EXECUTIONS_DIR)
    target = root / (f"execution-{identifier}" if legacy else identifier)
    for directory in (root, target):
        if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
            raise ValueError(f"invalid execution snapshot directory: {directory}")
    return target


def _verify(directory, identifier):
    try:
        if _digest(fingerprint(directory, bundle_files(directory))) != identifier:
            raise ValueError("managed files differ from the saved snapshot")
    except (OSError, ValueError) as exc:
        raise ValueError(f"{directory}: cannot resolve execution snapshot: {exc}") from exc


def execution_bindings(metadata):
    bindings = metadata.get(BINDINGS, {})
    if not isinstance(bindings, dict):
        raise ValueError(f"expected an object in {BINDINGS}")
    return bindings


def resolve_execution_snapshot(spec_dir, task_id, metadata):
    """Resolve a recorded binding. Legacy tasks without one use the live bundle."""
    bindings = execution_bindings(metadata)
    key = str(task_id)
    if key not in bindings:
        return ExecutionSnapshot(spec_dir, None)
    record = bindings[key]
    if not isinstance(record, dict):
        raise ValueError(f"{spec_dir}: invalid execution binding for step {task_id}")
    oid = record.get("commit_oid")
    identifier = record.get("snapshot")
    baseline = record.get("origin") == "pre-modification"
    if not (baseline and oid is None) and (not isinstance(oid, str) or not _OID.fullmatch(oid)):
        raise ValueError(f"{spec_dir}: invalid execution binding for step {task_id}")
    if baseline and record.get("storage") != "execution":
        from modify_publish import history_path

        directory = history_path(spec_dir, record.get("version"))
    else:
        directory = _location(spec_dir, identifier)
        if not baseline and not directory.exists():
            previous = _location(spec_dir, identifier, legacy=True)
            if previous.exists():
                directory = previous
    _verify(directory, identifier)
    return ExecutionSnapshot(directory, oid)


def baseline_execution_binding(files, version, commit_oid):
    """Refer to an independent execution snapshot of the frozen baseline."""
    return {
        "snapshot": _digest(files), "commit_oid": commit_oid, "origin": "pre-modification",
        "version": version, "storage": "execution",
    }


def preserve_baseline_execution(spec_dir, baseline, files, metadata):
    """Install a baseline snapshot when the pending plan delegates tasks to it."""
    identifier = _digest(files)
    for record in execution_bindings(metadata).values():
        if record.get("origin") == "pre-modification" and (
            record.get("storage") == "execution" and record.get("snapshot") == identifier
        ):
            freeze_execution_snapshot(
                spec_dir, baseline, record["commit_oid"], origin="pre-modification",
            )
            break


def freeze_execution_snapshot(spec_dir, source, commit_oid, *, origin="execution"):
    """Install and verify an immutable snapshot before returning its binding record."""
    from modify_publish import copy_managed_files

    if not (origin == "pre-modification" and commit_oid is None) and (
        not isinstance(commit_oid, str) or not _OID.fullmatch(commit_oid)
    ):
        raise ValueError(f"{spec_dir}: expected a full Git commit OID, got {commit_oid!r}")
    files = fingerprint(source, bundle_files(source))
    identifier = _digest(files)
    target = _location(spec_dir, identifier)
    if not target.exists():
        target.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=".execution-") as temporary:
            staging = Path(temporary)
            copy_managed_files(source, staging, files, expected=files)
            _verify(staging, identifier)
            staging.rename(target)
    _verify(target, identifier)
    return {"snapshot": identifier, "commit_oid": commit_oid, "origin": origin}


def bind_execution_snapshot(spec_dir, task_id, commit_oid):
    """Persist a new task binding durably under the apply write guard."""
    metadata = read_bundle_metadata(spec_dir)
    bindings = execution_bindings(metadata)
    key = str(task_id)
    if key not in bindings:
        binding = freeze_execution_snapshot(spec_dir, spec_dir, commit_oid)
        atomic_write_json(spec_dir / META_FILE, {**metadata, BINDINGS: {**bindings, key: binding}})
    return resolve_execution_snapshot(spec_dir, task_id, read_bundle_metadata(spec_dir))
