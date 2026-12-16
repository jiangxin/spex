"""Protect planning and publication of prepared export candidates."""

from __future__ import annotations

import hashlib
import json
import os
import re
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from artifact_context import validate_task_references
from artifact_links import validate_document_links
from common import atomic_write_json
from export_sources import (
    EXPORT_MARKER,
    EXPORT_PREFIX,
    TASK_CONTRACT_VERSION,
    is_internal_export_path,
    load_export_metadata,
    open_native_candidate,
)
from spec_artifacts import (
    TODO_FILE,
    TODO_LOCK,
    ArtifactError,
    locate_bundle_file,
    resolve_artifacts,
    validate_artifact_layout,
)
from spec_session import guard_spec, require_settled

_COMMIT_POLICIES = {"required": "false", "if-changed": "auto", "none": "true"}


def read_marker(directory):
    path, _ = locate_bundle_file(directory, PurePosixPath(EXPORT_MARKER))
    try:
        marker = json.loads(path.read_text(encoding="utf-8"))
        if (isinstance(marker, dict) and marker.get("spec_name") == directory.name
                and marker.get("task_contract", TASK_CONTRACT_VERSION) == TASK_CONTRACT_VERSION):
            if (marker.get("task_status") in (None, "valid")
                    and isinstance(marker.get("task"), str)):
                return marker
            digest = marker["todo_digest"]
            if digest is None or isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest):
                if "task" not in marker or (
                    marker["task"] == TODO_FILE
                    and marker.get("task_status") in ("missing", "invalid")
                ):
                    return marker
    except (KeyError, ValueError):
        pass
    raise ArtifactError(f"{path}: invalid export preparation marker")


def todo_digest(directory):
    todo, _ = locate_bundle_file(directory, PurePosixPath(TODO_FILE))
    return hashlib.sha256(todo.read_bytes()).hexdigest()


def save_digest(directory, digest):
    marker = read_marker(directory)
    marker["todo_digest"] = digest
    atomic_write_json(directory / EXPORT_MARKER, marker)


@contextmanager
def open_planning_candidate(path, *, write=False):
    directory = Path(path).absolute()
    with guard_spec(directory, write=write, require_idle=True):
        directory = directory.resolve()
        if "todo_digest" not in read_marker(directory):
            raise ArtifactError(f"{directory}: publish this candidate directly with spex export")
        yield directory


def validate_external_todo(directory, meta):
    from todo_helper import normalize_skip_commit, validate_todo

    path, _ = locate_bundle_file(directory, PurePosixPath(TODO_FILE))
    tasks = validate_todo(path, allow_empty=False)
    if any(task["completed_at"] != "" or task.get("commit_title", "") != ""
           or task.get("implemented_at") for task in tasks):
        raise ArtifactError(f"{path}: external export tasks must be unfinished")
    if any(not isinstance(task["name"], str) or not task["name"].strip() for task in tasks):
        raise ArtifactError(f"{path}: task names must be nonempty text")
    validate_task_references(directory, meta.artifacts, tasks, require_anchors=True)
    if "task_contract" not in read_marker(directory):
        return
    for index, task in enumerate(tasks, 1):
        step = f"{path}: step-{index}/{len(tasks)} ({task['name']})"
        policies = re.findall(r"^Commit policy:[ \t]*(.*)$", task.get("details") or "", re.M)
        policy = policies[0].strip() if len(policies) == 1 else ""
        if policy not in _COMMIT_POLICIES:
            raise ArtifactError(
                f"{step}: expected one Commit policy line (required, if-changed, or none); "
                f"found {policies!r}"
            )
        expected = _COMMIT_POLICIES[policy]
        actual = normalize_skip_commit(task.get("skip_commit"), on_error=ArtifactError)
        if actual != expected:
            raise ArtifactError(
                f"{step}: Commit policy {policy!r} expects skip_commit={expected}; found {actual}"
            )


def external_meta(directory):
    return load_export_metadata(directory)


def has_pending_todo(marker):
    return "todo_digest" in marker and marker["todo_digest"] is None


@contextmanager
def open_export_candidate(path, *, preview=False):
    """Hold a shared guard while validating and reading the export source."""
    directory = Path(path).absolute()
    parent = directory.parent.resolve().name
    prepared = parent.startswith(EXPORT_PREFIX) and parent != EXPORT_PREFIX
    with guard_spec(directory, require_idle=True):
        directory = directory.resolve()
        if not prepared and not os.path.lexists(directory / EXPORT_MARKER):
            if preview:
                raise ArtifactError(
                    f"{directory}: --preview requires a prepared external candidate"
                )
            with open_native_candidate(directory):
                yield directory
            return
        marker = read_marker(directory)
        generated = "todo_digest" in marker
        pending = has_pending_todo(marker)
        if os.path.lexists(directory / TODO_LOCK) or (
            (pending and not preview)
            or (generated and not pending and marker["todo_digest"] != todo_digest(directory))
        ):
            raise ArtifactError(f"{directory}: export TODO must be committed before publication")
        require_settled(directory)
        meta = external_meta(directory)
        artifacts = resolve_artifacts(directory, meta.artifacts)
        validate_artifact_layout(directory, artifacts, meta.format)
        validate_document_links(directory, artifacts)
        if generated and not pending:
            validate_external_todo(directory, meta)
        if "task" in marker:
            task = marker["task"]
            if meta.extras.get("task") != task:
                raise ArtifactError(
                    f"{directory}: meta.json task differs from the prepared task path"
                )
            if not task:
                raise ArtifactError(f"{directory}: missing task. Run spex export --prepare again.")
            path = PurePosixPath(task)
            if path != PurePosixPath(TODO_FILE) and (
                len(path.parts) != 2 or path.parts[0] != "tasks" or path.name == ".."
            ):
                raise ArtifactError(f"{directory}: invalid prepared task path {task!r}")
            if is_internal_export_path(path):
                raise ArtifactError(f"{directory}: task path is excluded from export: {task!r}")
            if not generated:
                from todo_helper import validate_supplied_todo

                task_file, _ = locate_bundle_file(directory, path)
                try:
                    validate_supplied_todo(task_file.read_bytes())
                except ArtifactError as exc:
                    raise ArtifactError(
                        f"{task_file}: {exc} Run spex export --prepare again."
                    ) from exc
        yield directory
