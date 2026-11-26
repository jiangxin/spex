"""Validate staged modification inputs before any publication writes."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

from artifact_context import validate_task_references
from artifact_links import validate_document_links
from common import SpecMeta, parse_front_matter_description, wrap_text
from config import get_project_context
from modify_stage import (
    bundle_files,
    fingerprint,
    read_bundle_metadata,
    staged_todo_path,
    verify_baseline,
)
from repo_artifacts import bound_repository_worktree
from spec_artifacts import TODO_LOCK, read_artifact, resolve_artifacts
from todo_helper import validate_todo

_BOUND_METADATA = (
    "name", "workdir", "main_worktree", "remote_url", "branch", "spex_branch",
    "spex_worktree", "task_mode", "multi_spec", "use_git_worktree", "created_at",
    "execution_bindings",
)


@dataclass(frozen=True)
class PublicationPlan:
    baseline: Path
    candidate: Path
    version: int
    candidate_files: dict[str, str]
    metadata: dict
    todo: list[dict]
    repository_worktree: Path | None
    repository_oid: str | None


def _verify_todo_progress(baseline, candidate):
    for position in range(max(len(baseline), len(candidate))):
        previous = baseline[position] if position < len(baseline) else {}
        proposed = candidate[position] if position < len(candidate) else {}
        protected = any(
            task.get("completed_at") or task.get("commit_title") for task in (previous, proposed)
        )
        if protected and previous != proposed:
            raise ValueError(f"step-{position + 1}: protected todo entry changed or moved")


def _verify_new_paths(spec_dir, added):
    for name in sorted(added):
        parts = PurePosixPath(name).parts
        path = spec_dir
        for index, part in enumerate(parts):
            path /= part
            if path.is_symlink() or (
                path.exists() and (index == len(parts) - 1 or not path.is_dir())
            ):
                raise ValueError(f"{name}: new artifact conflicts with live path {path}")


def _publication_metadata(baseline, candidate):
    previous = read_bundle_metadata(baseline)
    proposed = read_bundle_metadata(candidate)
    version = previous.get("version", 1)
    new_version = proposed.get("version")
    if (type(version) is not int or version < 1 or type(new_version) is not int
            or new_version != version + 1):
        raise ValueError("candidate version does not follow the frozen baseline")
    old = SpecMeta.from_dict(previous)
    new = SpecMeta.from_dict(proposed)
    for key in _BOUND_METADATA:
        if getattr(old, key, previous.get(key)) != getattr(new, key, proposed.get(key)):
            raise ValueError(f"candidate changes protected metadata field {key!r}")
    return version, proposed


def prepare_publication(spec_dir: Path, active: dict) -> PublicationPlan:
    """Return a verified plan without mutating the live or candidate bundle."""
    if not active.get("staged") or active.get("phase") != "editing":
        raise ValueError("publication requires an owned candidate in the editing phase")
    if active.get("pre_action") not in ("succeeded", "not_needed"):
        raise ValueError("publication requires a verified pre-action result")
    backup = spec_dir / TODO_LOCK
    if backup.exists() or backup.is_symlink():
        raise ValueError(f"unfinished live todo transaction at {backup}")
    baseline, candidate = verify_baseline(spec_dir, active)
    live_files = fingerprint(spec_dir, bundle_files(spec_dir))
    if live_files != active["baseline_files"]:
        raise ValueError(f"live specification changed since its frozen baseline: {spec_dir}")
    files = fingerprint(candidate, bundle_files(candidate))
    _verify_new_paths(spec_dir, files.keys() - live_files.keys())
    version, proposed = _publication_metadata(baseline, candidate)
    artifacts = resolve_artifacts(candidate, proposed.get("artifacts", []))
    worktree = bound_repository_worktree(proposed, get_project_context())
    oid = validate_document_links(candidate, artifacts, worktree=worktree)
    todo = validate_todo(staged_todo_path(candidate), allow_empty=False)
    previous = validate_todo(staged_todo_path(baseline))
    _verify_todo_progress(previous, todo)
    manifest = [asdict(item) for item in artifacts]
    validate_task_references(candidate, manifest, todo, current_only=True)
    proposed["artifacts"] = manifest
    description = parse_front_matter_description(read_artifact(candidate, artifacts[0]))
    if description:
        proposed["description"] = wrap_text(description)
    return PublicationPlan(baseline, candidate, version, files, proposed, todo, worktree, oid)
