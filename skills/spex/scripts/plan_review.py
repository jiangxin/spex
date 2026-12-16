"""Capture and verify the reviewable plan under a shared specification lock."""

from __future__ import annotations

import json
from html import escape
from pathlib import PurePosixPath

from artifact_context import validate_task_references
from artifact_links import validate_document_links
from common import (
    SpecMeta,
    escape_xml_text,
    load_and_validate_todo_json,
    validate_unique_ids,
)
from config import get_project_context
from modify_stage import guard_no_stage, read_bundle_metadata
from repo_artifacts import bound_repository_worktree
from spec_artifacts import (
    DEFAULT_MAIN,
    META_FILE,
    TODO_FILE,
    TODO_LOCK,
    locate_bundle_file,
    read_artifact,
    resolve_artifacts,
)
from spec_session import guard_spec_command, require_settled
from template import TemplateError
from todo_helper import validate_todo_fields


def _validate_plan_references(spec_dir, metadata, artifacts, todos):
    worktree = bound_repository_worktree(metadata, get_project_context(), spec_dir)
    validate_document_links(spec_dir, artifacts, worktree=worktree)
    validate_task_references(spec_dir, metadata.get("artifacts", []), todos, skip_completed=True)


def _artifact_context(spec_dir, artifacts):
    if artifacts == (DEFAULT_MAIN,):
        return "", ""
    index = "".join(
        f'<artifact path="{escape(item.path)}" role="{item.role}" kind="{escape(item.kind)}" />\n'
        for item in artifacts
    )
    supporting = "".join(
        f'<artifact ref="{escape(item.path)}">\n'
        f'{escape_xml_text(read_artifact(spec_dir, item))}\n</artifact>\n'
        for item in artifacts[1:]
    )
    return index, supporting


def build_plan_review_context(spec_path, focus):
    """Resolve current review inputs without mutating the bundle."""
    with guard_spec_command(spec_path, commands=("review-plan",)):
        guard_no_stage(spec_path)
        lock = spec_path / TODO_LOCK
        if lock.exists() or lock.is_symlink():
            raise TemplateError(f"Unfinished todo transaction: {lock}")
        require_settled(spec_path)
        metadata_path = spec_path / META_FILE
        metadata = read_bundle_metadata(spec_path) if (
            metadata_path.exists() or metadata_path.is_symlink()
        ) else {}
        meta = SpecMeta.from_dict(metadata)
        artifacts = resolve_artifacts(spec_path, meta.artifacts)
        todo, _ = locate_bundle_file(spec_path, PurePosixPath(TODO_FILE))
        todos = load_and_validate_todo_json(todo, allow_empty=True)
        validate_unique_ids(todos)
        validate_todo_fields(todos)
        _validate_plan_references(spec_path, metadata, artifacts, todos)
        index, supporting = _artifact_context(spec_path, artifacts)
        return {
            "spec_name": spec_path.name,
            "task_mode": meta.task_mode,
            "spec_content": read_artifact(spec_path, artifacts[0]),
            "artifact_index": index,
            "artifact_context": supporting,
            "todo_json": json.dumps(todos, ensure_ascii=False, indent=2),
            "prompt_context": focus,
        }
