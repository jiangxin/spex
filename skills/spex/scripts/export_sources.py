"""Select native Spex contents and normalize external inputs for export."""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from common import SpecMeta
from spec_artifacts import (
    CREATE_PENDING,
    EXECUTIONS_DIR,
    META_FILE,
    MODIFY_PENDING,
    MODIFY_STAGE_PREFIX,
    SESSION_FILE,
    TODO_LOCK,
    VERSIONS_DIR,
    ArtifactError,
    locate_bundle_file,
    resolve_artifacts,
    validate_artifact_layout,
)
from spec_session import guard_spec
from task_mode import TASK_MODES

EXPORT_PREFIX = "spex-export-"
EXPORT_MARKER = ".spex-export.json"
EXTERNAL_TASKS = ".spex-export-tasks"
_INTERNAL_ROOTS = frozenset({
    CREATE_PENDING, EXECUTIONS_DIR, MODIFY_PENDING, SESSION_FILE, TODO_LOCK, VERSIONS_DIR,
    EXPORT_MARKER, EXTERNAL_TASKS, "logs", "debug.log", "prompt.log",
})

_REQUIRED_METADATA = {
    "user_name": 'Set Git identity with git config user.name "Your Name".',
    "user_email": 'Set Git identity with git config user.email "you@example.com".',
    "project_name": 'Run from the intended Git workspace and set git config project.name "name" '
                    'if the repository name cannot be resolved.',
    "branch": "Switch to a branch or pass --branch <baseline-branch> when preparing the export.",
}


def _validate_export_metadata(data, *, source, correction):
    errors = [
        f"{key} must be a non-empty string. {hint}"
        for key, hint in _REQUIRED_METADATA.items()
        if not isinstance(data.get(key), str) or not data[key].strip()
    ]
    if data.get("task_mode") not in TASK_MODES:
        errors.append("task_mode must be explicitly set to software or general.")
    if errors:
        raise ArtifactError(f"{source}: {' '.join(errors)} {correction}")


def load_export_metadata(directory):
    path, _ = locate_bundle_file(directory, PurePosixPath(META_FILE))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ArtifactError(f"{path}: correct the metadata to valid UTF-8 JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ArtifactError(f"{path}: expected a JSON object")
    _validate_export_metadata(
        data, source=path,
        correction="Correct these fields in the source meta.json before publishing, "
                   "or re-prepare an external candidate with --task-mode.",
    )
    return SpecMeta.from_dict(data)


def is_internal_export_path(path: PurePosixPath) -> bool:
    root = path.parts[0].casefold()
    return (
        root in _INTERNAL_ROOTS
        or root.startswith((MODIFY_STAGE_PREFIX, "review-step-", f".{TODO_LOCK}."))
        or any(part.casefold() == ".git" or part.casefold().endswith((".tmp", ".lock"))
               for part in path.parts)
    )


@contextmanager
def open_native_candidate(directory: Path):
    """Read a Spex directory while its published inputs are protected by a shared lock."""
    with guard_spec(directory, require_idle=True):
        meta = load_export_metadata(directory)
        if os.path.lexists(directory / TODO_LOCK):
            raise ArtifactError(f"{directory / TODO_LOCK}: unfinished TODO transaction")
        artifacts = resolve_artifacts(directory, meta.artifacts)
        validate_artifact_layout(directory, artifacts, meta.format)
        yield meta
