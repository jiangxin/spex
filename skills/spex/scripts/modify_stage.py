"""Materialize an isolated baseline and candidate for an owned modification."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import shutil
from pathlib import Path, PurePosixPath

from common import SpecMeta, atomic_write_json
from spec_artifacts import (
    ASSETS_DIR,
    META_FILE,
    MODIFY_PENDING,
    MODIFY_STAGE_PREFIX,
    TODO_FILE,
    TODO_LOCK,
    bundle_directory_files,
    is_reserved_bundle_path,
    locate_bundle_file,
    resolve_artifacts,
    validate_artifact_layout,
)
from spec_session import SessionError

STAGE_RECORD = "transaction.json"
STAGE_NAME = re.compile(rf"{re.escape(MODIFY_STAGE_PREFIX)}([0-9a-f]{{32}})(-copy|-retired)?")


def _unique_stage_id(spec_dir):
    stages = []
    for path in spec_dir.iterdir():
        match = STAGE_NAME.fullmatch(path.name)
        if match:
            if path.is_symlink() or not path.is_dir():
                raise ValueError(f"invalid staged modify directory: {path}")
            stages.append(match[1])
    if len(stages) > 1:
        raise ValueError(f"{spec_dir}: multiple pending modify candidates")
    return stages[0] if stages else None


def guard_no_stage(spec_dir):
    """Prevent unrelated operations from entering an interrupted modification."""
    try:
        pending = _unique_stage_id(spec_dir)
    except (ValueError, OSError) as exc:
        raise SessionError(str(exc)) from exc
    if pending is not None:
        raise SessionError(f"{spec_dir}: pending modification; resume-modify or rollback-modify")


def stage_root(spec_dir: Path, active: dict) -> Path:
    stage_id = active.get("stage_id")
    if not isinstance(stage_id, str) or not re.fullmatch(r"[0-9a-f]{32}", stage_id):
        raise ValueError("invalid modification stage identifier")
    if _unique_stage_id(spec_dir) not in (None, stage_id):
        raise ValueError(f"{spec_dir}: another pending modify candidate")
    root = spec_dir / f"{MODIFY_STAGE_PREFIX}{stage_id}"
    retired = root.with_name(root.name + "-retired")
    return retired if retired.exists() else root


def _check_pending(directory, *names):
    for name in names:
        path = directory / name
        if path.is_symlink() or path.exists():
            raise ValueError(f"unfinished modify transaction at {path}")


def read_stage(spec_dir):
    """Discover the unique transaction under the caller's modify guard."""
    _check_pending(spec_dir, MODIFY_PENDING, TODO_LOCK)
    stage_id = _unique_stage_id(spec_dir)
    if stage_id is None:
        return None
    active = {"kind": "modify", "staged": True, "stage_id": stage_id}
    root = stage_root(spec_dir, active)
    if not root.exists():
        return {**active, "phase": "stage-copy"}
    retired = root.name.endswith("-retired")
    if retired and not any(root.iterdir()):
        # The final unlink succeeded. Only an empty directory may be removed.
        return {**active, "phase": "retired"}
    path, _ = locate_bundle_file(root, PurePosixPath(STAGE_RECORD))
    record = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(record, dict) or not isinstance(record.get("phase"), str)
            or "owner" in record
            or retired and record["phase"] not in ("published", "rolled-back")):
        raise ValueError(f"invalid modify transaction at {path}")
    return {**record, **active}


def update_stage(spec_dir, active, **changes):
    """Persist only modification evidence, independent of the current lock."""
    root = stage_root(spec_dir, active)
    record = {key: value for key, value in active.items() if key in (
        "phase", "baseline_files", "request_digest", "pre_action", "post_action",
        "baseline_version", "publish_files", "branch_description", "repository_worktree",
        "repository_oid", "save_spec_versions", "created_directories", "created_versions",
    )}
    record.update(changes)
    atomic_write_json(root / STAGE_RECORD, record)
    return {**active, **changes}


def begin_stage(spec_dir):
    """Reserve a fresh candidate identity under the directory write guard."""
    if read_stage(spec_dir) is not None:
        raise ValueError(f"{spec_dir}: another pending modify candidate")
    return {"kind": "modify", "staged": True, "stage_id": secrets.token_hex(16),
            "phase": "stage-copy"}


def _asset_names(spec_dir, *, allow_reserved):
    for path in sorted(bundle_directory_files(spec_dir / ASSETS_DIR)):
        name = path.relative_to(spec_dir).as_posix()
        name.encode("utf-8")
        if not allow_reserved and is_reserved_bundle_path(PurePosixPath(name), allow_assets=True):
            raise ValueError(f"reserved asset path: {path}")
        yield name


def bundle_files(spec_dir: Path, *, allow_legacy_reserved_assets=False) -> tuple[str, ...]:
    """List managed regular files after checking document and asset paths."""
    meta = read_bundle_metadata(spec_dir)
    artifacts = resolve_artifacts(spec_dir, meta.get("artifacts", []))
    format_version = meta.get("format")
    validate_artifact_layout(spec_dir, artifacts, format_version)
    locate_bundle_file(spec_dir, PurePosixPath(TODO_FILE))
    assets = _asset_names(
        spec_dir, allow_reserved=allow_legacy_reserved_assets and format_version is None,
    )
    return META_FILE, TODO_FILE, *(item.path for item in artifacts), *assets


def read_bundle_metadata(spec_dir):
    """Read raw bundle metadata without filling defaults or following symlinks."""
    path, _ = locate_bundle_file(spec_dir, PurePosixPath(META_FILE))
    meta = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(meta, dict):
        raise ValueError(f"{path}: expected a metadata object")
    return meta


def read_staged_meta(spec_dir: Path) -> SpecMeta:
    """Read staged metadata after checking its local file type."""
    try:
        return SpecMeta.from_dict(read_bundle_metadata(spec_dir))
    except (OSError, ValueError) as exc:
        raise SessionError(str(exc)) from exc


def fingerprint(spec_dir: Path, names) -> dict[str, str]:
    """Fingerprint managed files without following symbolic links."""
    result = {}
    for name in names:
        path, _ = locate_bundle_file(spec_dir, PurePosixPath(name))
        result[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def _stage_directories(root):
    paths = (root / "baseline", root / "candidate")
    for directory in paths:
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError(f"invalid staged modify directory: {directory}")
    return paths


def staged_spec_directory(path: Path) -> Path | None:
    """Find the guarded live spec for an explicit staging-directory path."""
    for directory in (path, *path.parents):
        if STAGE_NAME.fullmatch(directory.name):
            return directory.parent
    return None


def editing_directory(spec_dir: Path, active, *, write: bool = False) -> Path:
    """Resolve an authorized modification's candidate under the live guard."""
    if not active or not active.get("staged"):
        if write and active and active.get("kind") == "modify":
            raise SessionError(f"{spec_dir}: modify writes require a prepared candidate")
        return spec_dir
    allowed = ("editing",) if write else (
        "editing", "stage-ready", "stage-request-running", "publish-hook", "publish-commit",
    )
    phase = active.get("phase")
    if active.get("kind") != "modify" or phase not in allowed:
        raise SessionError(f"{spec_dir}: candidate unavailable during modify phase {phase}")
    try:
        return _stage_directories(stage_root(spec_dir, active))[1]
    except ValueError as exc:
        raise SessionError(str(exc)) from exc


def staged_todo_path(candidate: Path) -> Path:
    """Check the candidate todo and transaction backup before use."""
    try:
        path, _ = locate_bundle_file(candidate, PurePosixPath(TODO_FILE))
        backup = candidate / TODO_LOCK
        if backup.exists() or backup.is_symlink():
            locate_bundle_file(candidate, PurePosixPath(TODO_LOCK))
    except ValueError as exc:
        raise SessionError(str(exc)) from exc
    return path


def replace_manifest(candidate: Path, manifest: list) -> None:
    """Persist normalized artifact entries after checking candidate documents."""
    from dataclasses import asdict

    artifacts = resolve_artifacts(candidate, manifest)
    meta = read_bundle_metadata(candidate)
    validate_artifact_layout(candidate, artifacts, meta.get("format"))
    meta["artifacts"] = [asdict(item) for item in artifacts]
    atomic_write_json(candidate / META_FILE, meta)


def verify_baseline(spec_dir: Path, active: dict) -> tuple[Path, Path]:
    """Return verified baseline and candidate paths for the current modification."""
    baseline, candidate = _stage_directories(stage_root(spec_dir, active))
    expected = active.get("baseline_files")
    if expected is None or fingerprint(baseline, bundle_files(baseline)) != expected:
        raise ValueError(f"staged modify baseline no longer matches: {baseline}")
    return baseline, candidate


def verify_editing(spec_dir, active):
    """Reject pending backups and drift before resuming an interrupted edit."""
    _check_pending(spec_dir, MODIFY_PENDING, TODO_LOCK)
    baseline, candidate = verify_baseline(spec_dir, active)
    _check_pending(candidate, TODO_LOCK)
    if fingerprint(spec_dir, bundle_files(spec_dir)) != active["baseline_files"]:
        raise ValueError(f"live specification changed since its frozen baseline: {spec_dir}")
    return baseline, candidate


def stage_copy_path(root: Path) -> Path:
    """Return the scratch directory reserved for this modification's stage copy."""
    return root.with_name(f"{root.name}-copy")


def discard_stage_copy(root: Path) -> None:
    scratch = stage_copy_path(root)
    if scratch.is_symlink() or (scratch.exists() and not scratch.is_dir()):
        raise ValueError(f"invalid staged copy directory: {scratch}")
    if scratch.exists():
        shutil.rmtree(scratch)


def _assemble_stage(spec_dir, root, expected, proposed_meta, request_digest):
    scratch = stage_copy_path(root)
    scratch.mkdir()
    baseline = scratch / "baseline"
    for name in expected:
        source, _ = locate_bundle_file(spec_dir, PurePosixPath(name))
        target = baseline / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    candidate = scratch / "candidate"
    shutil.copytree(baseline, candidate)
    atomic_write_json(candidate / META_FILE, proposed_meta)
    atomic_write_json(scratch / STAGE_RECORD, {
        "phase": "stage-copy", "baseline_files": expected, "request_digest": request_digest,
    })
    scratch.rename(root)


def materialize(spec_dir: Path, active: dict) -> tuple[Path, dict[str, str]]:
    """Install a complete isolated stage, or verify one left by an interruption."""
    _check_pending(spec_dir, MODIFY_PENDING, TODO_LOCK)
    root = stage_root(spec_dir, active)
    names = bundle_files(spec_dir)
    expected = fingerprint(spec_dir, names)
    meta = json.loads((spec_dir / META_FILE).read_text(encoding="utf-8"))
    version = meta.get("version", 1)
    if type(version) is not int or version < 1:
        raise ValueError(f"{spec_dir / META_FILE}: invalid baseline version")
    proposed = {**meta, "version": version + 1}
    discard_stage_copy(root)
    if not root.exists():
        _assemble_stage(spec_dir, root, expected, proposed, active.get("request_digest"))
    installed = read_stage(spec_dir)
    if installed.get("request_digest", "") != active.get("request_digest"):
        raise ValueError("retry with the original staged request")
    baseline, candidate = verify_editing(spec_dir, installed)
    expected_documents = {name: value for name, value in expected.items() if name != META_FILE}
    actual = fingerprint(candidate, [name for name in bundle_files(candidate) if name != META_FILE])
    staged_meta = json.loads((candidate / META_FILE).read_text(encoding="utf-8"))
    if actual != expected_documents or staged_meta != proposed:
        raise ValueError(f"unverified staged modify candidate at {candidate}")
    return candidate, expected
