"""Reconcile execution bindings while planning a specification publication."""

from pathlib import PurePosixPath

from artifact_context import task_design_sections
from artifact_links import is_external_reference, local_reference
from artifact_markdown import markdown_links, markdown_sections
from execution_snapshot import (
    baseline_execution_binding,
    execution_bindings,
    resolve_execution_snapshot,
)
from modify_stage import read_bundle_metadata
from repo_artifacts import resolve_repo_reference
from spec_artifacts import (
    ASSETS_DIR,
    ArtifactError,
    locate_bundle_file,
    manifest_entries,
    read_artifact,
)


class PendingReviewDesignError(ArtifactError):
    """A committed task must finish review before its design can change."""


def _linked_design(directory, source, links, worktree, oid, documents, pending):
    for link in links:
        destination = link.destination
        if destination.lower().startswith("spex-repo:"):
            target = resolve_repo_reference(destination, worktree, commit_oid=oid)
            contents = target.content
            if not link.image and target.fragment:
                sections = markdown_sections(contents.decode("utf-8"), target.path)
                if target.fragment not in sections:
                    raise ArtifactError(
                        f"{destination}: missing explicit anchor #{target.fragment}",
                    )
                contents = sections[target.fragment]
            yield destination, contents
        elif destination and not is_external_reference(destination):
            path, fragment = local_reference(destination, source=source, spec_dir=directory)
            if not link.image and path.as_posix() in documents:
                pending.append((path.as_posix(), fragment, None))
            elif path.parts[0] == ASSETS_DIR:
                asset, _ = locate_bundle_file(directory, PurePosixPath(path))
                yield destination, asset.read_bytes()


def _design(directory, manifest, task, worktree, oid):
    label = f"step-{task['id']}"
    entries = manifest_entries(manifest)
    documents = {item.path: item for item in entries}
    pending = list(
        task_design_sections(directory, entries, task.get("details") or "", source=label),
    )
    visited = set()
    contents = {}
    design = []
    for path, fragment, body in pending:
        key = (path, fragment)
        if key in visited:
            continue
        visited.add(key)
        if path not in contents:
            contents[path] = (
                body if body is not None and not fragment
                else read_artifact(directory, documents[path])
            )
        if body is None:
            body = contents[path]
            if fragment:
                sections = markdown_sections(body, path)
                if fragment not in sections:
                    raise ArtifactError(f"{path}: missing explicit anchor #{fragment}")
                body = sections[fragment]
        links = markdown_links(body, definition_source=contents[path] if fragment else None)
        dependencies = tuple(
            _linked_design(directory, path, links, worktree, oid, documents, pending),
        )
        design.append((path, fragment, body, dependencies))
    return tuple(design)


def _task_content(task):
    return {key: value for key, value in task.items() if key != "id"}


def _retained_task_position(task, baseline, candidate):
    content = _task_content(task)
    matches = [
        index for index, proposed in enumerate(candidate, 1)
        if _task_content(proposed) == content
    ]
    if len(matches) == 1 and sum(_task_content(item) == content for item in baseline) == 1:
        return matches[0]
    return None


def publication_bindings(
    spec_dir, baseline, candidate, baseline_tasks, candidate_tasks, *,
    baseline_files, version, baseline_oid, candidate_oid, worktree, candidate_manifest,
):
    """Return the new task binding map without changing the frozen or live bundle."""
    metadata = read_bundle_metadata(baseline)
    bindings = execution_bindings(metadata)
    result = {}
    for position, task in enumerate(baseline_tasks, 1):
        key = str(task["id"])
        record = bindings.get(key)
        completed = task.get("completed_at")
        pending = task.get("commit_title") and not completed
        if not (completed or pending or key in bindings):
            continue
        snapshot = resolve_execution_snapshot(spec_dir, task["id"], metadata)
        if snapshot.directory == spec_dir:
            directory, oid = baseline, baseline_oid
        else:
            directory, oid = snapshot.directory, snapshot.commit_oid
        if completed:
            result[str(position)] = record if key in bindings else baseline_execution_binding(
                baseline_files, version, baseline_oid,
            )
            continue

        target = position if pending else _retained_task_position(
            task, baseline_tasks, candidate_tasks,
        )
        if target is None:
            continue
        old_manifest = read_bundle_metadata(directory).get("artifacts", [])
        old_design = _design(directory, old_manifest, task, worktree, oid)
        try:
            new_design = _design(candidate, candidate_manifest, task, worktree, candidate_oid)
        except (OSError, ValueError) as exc:
            if pending:
                raise _pending_review(spec_dir, position, str(exc)) from exc
            continue
        if old_design != new_design:
            if pending:
                raise _pending_review(spec_dir, position, "referenced design changed")
            continue
        result[str(target)] = record if key in bindings else baseline_execution_binding(
            baseline_files, version, baseline_oid,
        )
    return result


def _pending_review(spec_dir, position, detail):
    return PendingReviewDesignError(
        f"{spec_dir.name}: step-{position} is pending review and its design is affected: "
        f"{detail}. The baseline is unchanged. Resume with "
        f"/spex apply-one-step {spec_dir.name}, then modify again.",
    )
