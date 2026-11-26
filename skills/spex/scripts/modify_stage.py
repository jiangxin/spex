"""Materialize an isolated baseline and candidate for an owned modification."""

from __future__ import annotations

import hashlib
import json
import re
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
    is_reserved_bundle_path,
    locate_bundle_file,
    resolve_artifacts,
)
from spec_session import SessionError


def stage_root(spec_dir: Path, active: dict) -> Path:
    session_id = active.get("session_id")
    if not isinstance(session_id, str) or not re.fullmatch(r"[0-9a-f]{32}", session_id):
        raise ValueError("invalid modification session identifier")
    root = spec_dir / f"{MODIFY_STAGE_PREFIX}{session_id}"
    if root.is_symlink():
        raise ValueError(f"staged modify root is a symbolic link: {root}")
    return root


def _asset_names(spec_dir):
    assets = spec_dir / ASSETS_DIR
    if not (assets.exists() or assets.is_symlink()):
        return ()
    if assets.is_symlink() or not assets.is_dir():
        raise ValueError(f"expected a regular assets directory: {assets}")
    result = []
    for path in sorted(assets.rglob("*")):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError(f"invalid asset file: {path}")
        if path.is_file():
            name = path.relative_to(spec_dir).as_posix()
            name.encode("utf-8")
            if is_reserved_bundle_path(PurePosixPath(name), allow_assets=True):
                raise ValueError(f"reserved asset path: {path}")
            result.append(name)
    return tuple(result)


def bundle_files(spec_dir: Path) -> tuple[str, ...]:
    """List managed regular files after checking document and asset paths."""
    meta = read_bundle_metadata(spec_dir)
    artifacts = resolve_artifacts(spec_dir, meta.get("artifacts", []))
    locate_bundle_file(spec_dir, PurePosixPath(TODO_FILE))
    return META_FILE, TODO_FILE, *(item.path for item in artifacts), *_asset_names(spec_dir)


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
        if re.fullmatch(f"{re.escape(MODIFY_STAGE_PREFIX)}[0-9a-f]{{32}}", directory.name):
            return directory.parent
    return None


def editing_directory(spec_dir: Path, active, *, write: bool = False) -> Path:
    """Resolve an authorized modification's candidate under the live guard."""
    if not active or not active.get("staged"):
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
    meta["artifacts"] = [asdict(item) for item in artifacts]
    atomic_write_json(candidate / META_FILE, meta)


def verify_baseline(spec_dir: Path, active: dict) -> tuple[Path, Path]:
    """Return verified baseline and candidate paths for the owning session."""
    baseline, candidate = _stage_directories(stage_root(spec_dir, active))
    expected = active.get("baseline_files")
    if expected is None or fingerprint(baseline, bundle_files(baseline)) != expected:
        raise ValueError(f"staged modify baseline no longer matches: {baseline}")
    return baseline, candidate


def stage_copy_path(root: Path) -> Path:
    """Return the scratch directory reserved for this session's stage copy."""
    return root.with_name(f"{root.name}-copy")


def discard_stage_copy(root: Path) -> None:
    scratch = stage_copy_path(root)
    if scratch.is_symlink() or (scratch.exists() and not scratch.is_dir()):
        raise ValueError(f"invalid staged copy directory: {scratch}")
    if scratch.exists():
        shutil.rmtree(scratch)


def _assemble_stage(spec_dir, root, names, proposed_meta):
    scratch = stage_copy_path(root)
    scratch.mkdir()
    baseline = scratch / "baseline"
    for name in names:
        source, _ = locate_bundle_file(spec_dir, PurePosixPath(name))
        target = baseline / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    candidate = scratch / "candidate"
    shutil.copytree(baseline, candidate)
    atomic_write_json(candidate / META_FILE, proposed_meta)
    scratch.rename(root)


def materialize(spec_dir: Path, active: dict) -> tuple[Path, dict[str, str]]:
    """Install a complete isolated stage, or verify one left by an interruption."""
    pending = spec_dir / MODIFY_PENDING
    if pending.exists() or pending.is_symlink():
        raise ValueError(f"unfinished legacy modify snapshot at {pending}")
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
        _assemble_stage(spec_dir, root, names, proposed)
    baseline, candidate = verify_baseline(spec_dir, {**active, "baseline_files": expected})
    expected_documents = {name: value for name, value in expected.items() if name != META_FILE}
    actual = fingerprint(candidate, [name for name in bundle_files(candidate) if name != META_FILE])
    staged_meta = json.loads((candidate / META_FILE).read_text(encoding="utf-8"))
    if actual != expected_documents or staged_meta != proposed:
        raise ValueError(f"unverified staged modify candidate at {candidate}")
    return candidate, expected
