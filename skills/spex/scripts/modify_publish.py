"""Validate and publish staged specification revisions."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

from artifact_context import task_design, validate_task_references
from artifact_links import validate_document_links
from common import (
    SpecMeta,
    atomic_json_text,
    atomic_write_json,
    logger,
    number_todo_items,
    parse_front_matter_description,
    task_phase,
    wrap_text,
)
from config import get_project_context, load_config
from modify_stage import (
    bundle_files,
    discard_stage_copy,
    fingerprint,
    read_bundle_metadata,
    stage_root,
    staged_todo_path,
    verify_baseline,
)
from published_revision import finish_publication
from repo_artifacts import bound_repository_worktree, pin_repository_head
from spec_artifacts import (
    META_FILE,
    TODO_FILE,
    TODO_LOCK,
    VERSIONS_DIR,
    read_artifact,
    resolve_artifacts,
)
from spec_session import finish_session, read_session, update_session
from todo_helper import validate_todo

_BOUND_METADATA = (
    "name", "project_name", "workdir", "main_worktree", "remote_url", "branch", "spex_branch",
    "spex_worktree", "task_mode", "multi_spec", "use_git_worktree", "created_at",
    "format", "pending_workspace_binding", "workspace_bound",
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
    frontmatter_description: str


def _verify_todo_progress(baseline, candidate):
    for position in range(max(len(baseline), len(candidate))):
        previous = baseline[position] if position < len(baseline) else {}
        proposed = candidate[position] if position < len(candidate) else {}
        protected = any(task_phase(task) != "implement" for task in (previous, proposed))
        if protected and previous != proposed:
            raise ValueError(f"step-{position + 1}: protected todo entry changed or moved")


def _verify_new_paths(spec_dir, added):
    for name in sorted(added):
        parts = PurePosixPath(name).parts
        path = spec_dir
        for index, part in enumerate(parts):
            path /= part
            if path.is_symlink():
                raise ValueError(f"{name}: new artifact conflicts with live path {path}")
            if path.exists() and (
                index == len(parts) - 1 or not path.is_dir()
                or not any(entry.name == part for entry in path.parent.iterdir())
            ):
                raise ValueError(
                    f"{name}: new artifact conflicts with live path {path}; "
                    "use a distinct destination spelling",
                )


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
    worktree = bound_repository_worktree(proposed, get_project_context(), spec_dir)
    oid = pin_repository_head(worktree) if worktree else None
    todo = validate_todo(staged_todo_path(candidate), allow_empty=False)
    previous = validate_todo(staged_todo_path(baseline))
    _verify_todo_progress(previous, todo)
    manifest = [asdict(item) for item in artifacts]
    proposed.pop("execution_bindings", None)
    validate_document_links(candidate, artifacts, worktree=worktree, commit_oid=oid)
    validate_task_references(candidate, manifest, todo, skip_completed=True)
    pending = [task for task in todo if task_phase(task) == "commit"]
    if pending:
        original = resolve_artifacts(baseline, read_bundle_metadata(baseline).get("artifacts", []))
        for task in pending:
            if task_design(baseline, original, task) != task_design(candidate, artifacts, task):
                raise ValueError(f"step-{task['id']}: protected implementation design changed")
    if (candidate / TODO_LOCK).exists():
        number_todo_items(todo)
    proposed["artifacts"] = manifest
    description = parse_front_matter_description(read_artifact(candidate, artifacts[0]))
    if description:
        proposed["description"] = wrap_text(description)
    return PublicationPlan(
        baseline, candidate, version, files, proposed, todo, worktree, oid, description,
    )


def checked_target(spec_dir, name, *, create_parents=False):
    """Resolve a managed file path, refusing aliases and non-directory parents."""
    relative = PurePosixPath(name)
    if not relative.parts or relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"unsafe publication path: {name!r}")
    target = spec_dir
    for index, part in enumerate(relative.parts):
        target /= part
        leaf = index == len(relative.parts) - 1
        if target.is_symlink() or (
            target.exists() and not (target.is_file() if leaf else target.is_dir())
        ):
            raise ValueError(f"publication path has an unexpected file type: {target}")
        if create_parents and not leaf:
            target.mkdir(exist_ok=True)
    return target


def verify_live_overlay(spec_dir, baseline_files, proposed_files):
    """Check that interrupted publication paths contain only expected bytes."""
    for name in baseline_files.keys() | proposed_files.keys():
        target = checked_target(spec_dir, name)
        digest = hashlib.sha256(target.read_bytes()).hexdigest() if target.exists() else None
        if digest not in (baseline_files.get(name), proposed_files.get(name)):
            raise ValueError(f"live publication path changed unexpectedly: {target}")


def copy_managed_files(source, destination, names, *, expected=None, scratch=None):
    for name in names:
        source_path = checked_target(source, name)
        target = checked_target(destination, name, create_parents=True)
        with tempfile.NamedTemporaryFile(
            dir=scratch or target.parent, suffix=".tmp", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            try:
                with source_path.open("rb") as content:
                    shutil.copyfileobj(content, stream)
                stream.close()
                if expected is not None:
                    digest = hashlib.sha256(temporary.read_bytes()).hexdigest()
                    if digest != expected[name]:
                        raise ValueError(f"publication source changed while copying: {source_path}")
                shutil.copymode(source_path, temporary, follow_symlinks=False)
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)


def history_path(spec_dir, version):
    versions = spec_dir / VERSIONS_DIR
    if versions.is_symlink() or (versions.exists() and not versions.is_dir()):
        raise ValueError(f"invalid specification versions directory: {versions}")
    if type(version) is not int or version < 1:
        raise ValueError("invalid publication baseline version")
    path = versions / str(version)
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise ValueError(f"invalid specification revision directory: {path}")
    return path


def verify_published_contents(spec_dir, active):
    expected = active["publish_files"]
    if fingerprint(spec_dir, bundle_files(spec_dir)) != expected:
        raise ValueError(f"cannot verify published specification at {spec_dir}")
    if active["save_spec_versions"]:
        history = history_path(spec_dir, active["baseline_version"] + 1)
        if fingerprint(history, bundle_files(history)) != expected:
            raise ValueError(f"cannot verify published revision at {history}")


def cleanup_published(spec_dir, active):
    """Release an installed, verified publication, even if cleanup was interrupted."""
    if active.get("phase") != "published":
        raise ValueError(f"{spec_dir}: cannot verify the publication completion marker")
    verify_published_contents(spec_dir, active)
    stage = stage_root(spec_dir, active)
    if stage.exists():
        shutil.rmtree(stage)
    finish_session(spec_dir, active["owner"])


def rollback(spec_dir, active, *, restore_branch):
    """Restore the frozen baseline before releasing its publication guard."""
    phase = active["phase"]
    owner = active["owner"]
    if phase == "selected":
        from modify_stage import read_stage

        if read_stage(spec_dir) is not None:
            raise ValueError(f"{spec_dir}: another pending modify candidate")
        finish_session(spec_dir, owner)
        return
    stage = stage_root(spec_dir, active)
    before = active.get("baseline_files")
    after = active.get("publish_files")
    if phase in ("publishing", "publish-hook", "publish-commit", "rolling-back"):
        baseline, _ = verify_baseline(spec_dir, active)
        verify_live_overlay(spec_dir, before, after)
        history = (
            history_path(spec_dir, active["baseline_version"] + 1)
            if active["save_spec_versions"] else None
        )
        if history is not None and history.exists():
            raise ValueError(f"{history}: revision is already installed; use resume-modify")
        update_session(spec_dir, owner, phase="rolling-back")
        copy_managed_files(baseline, spec_dir, before, expected=before, scratch=stage)
        for name in sorted(after.keys() - before.keys()):
            checked_target(spec_dir, name).unlink(missing_ok=True)
        restore_branch(spec_dir, active.get("branch_description"))
        if history is not None:
            staged_revision = history.with_name(f".publish-{history.name}")
            if staged_revision.exists() or staged_revision.is_symlink():
                shutil.rmtree(staged_revision)
            if active["created_versions"] and history.parent.is_dir() and not any(
                history.parent.iterdir()
            ):
                history.parent.rmdir()
        for name in active.get("created_directories", []):
            directory = checked_target(spec_dir, f"{name}/unused").parent
            if directory.is_symlink():
                raise ValueError(f"publication directory was replaced: {directory}")
            if directory.is_dir() and not any(directory.iterdir()):
                directory.rmdir()
    elif phase not in (
        "stage-copy", "stage-ready", "stage-request-running",
        "stage-request-saving", "editing", "rolled-back",
    ):
        raise ValueError(f"{spec_dir}: cannot roll back during phase {phase}; use resume-modify")
    if before is not None and fingerprint(spec_dir, bundle_files(spec_dir)) != before:
        raise ValueError(f"cannot verify restored specification at {spec_dir}")
    if phase != "rolled-back":
        update_session(spec_dir, owner, phase="rolled-back")
    discard_stage_copy(stage)
    if stage.exists():
        shutil.rmtree(stage)
    finish_session(spec_dir, owner)


def _start_publication(spec_dir, active, capture_branch):
    plan = prepare_publication(spec_dir, active)
    save_versions = load_config()["save_spec_versions"]
    if type(save_versions) is not bool:
        raise ValueError("save_spec_versions must be a boolean")
    created_versions = False
    if save_versions:
        history = history_path(spec_dir, plan.version + 1)
        if history.exists():
            raise ValueError(f"specification revision already exists: {history}")
        created_versions = not history.parent.exists()
    branch_state = capture_branch(plan)
    files = fingerprint(plan.candidate, bundle_files(plan.candidate))
    if files != plan.candidate_files:
        raise ValueError(f"staged candidate changed after validation: {plan.candidate}")
    files = {**plan.candidate_files}
    for name, payload in ((META_FILE, plan.metadata), (TODO_FILE, plan.todo)):
        files[name] = hashlib.sha256(atomic_json_text(payload).encode("utf-8")).hexdigest()
    created_directories = {
        str(parent) for name in files for parent in PurePosixPath(name).parents
        if not (spec_dir / parent).exists()
    }
    return update_session(
        spec_dir, active["owner"], phase="publishing", baseline_version=plan.version,
        publish_files=files, post_action="pending", branch_description=branch_state,
        repository_worktree=str(plan.repository_worktree) if plan.repository_worktree else None,
        repository_oid=plan.repository_oid,
        save_spec_versions=save_versions,
        created_directories=sorted(created_directories, key=lambda name: (-name.count("/"), name)),
        created_versions=created_versions,
        candidate_files=plan.candidate_files,
        candidate_normalization={META_FILE: plan.metadata, TODO_FILE: plan.todo},
    )


def _normalize_publication_candidate(candidate, active):
    # The durable intent permits either byte sequence after an interrupted write.
    normalization = active.get("candidate_normalization")
    if normalization is None:
        return
    before = active["candidate_files"]
    after = active["publish_files"]
    actual = fingerprint(candidate, bundle_files(candidate))
    if actual.keys() != before.keys() or any(
        digest not in (before[name], after[name]) for name, digest in actual.items()
    ):
        raise ValueError(f"staged candidate changed after publication intent: {candidate}")
    for name, payload in normalization.items():
        if actual[name] != after[name]:
            atomic_write_json(candidate / name, payload)


def _install_publication(spec_dir, active, candidate):
    before = active["baseline_files"]
    after = active["publish_files"]
    verify_live_overlay(spec_dir, before, after)
    names = sorted(after, key=lambda name: (name in (META_FILE, TODO_FILE), name))
    copy_managed_files(
        candidate, spec_dir, names, expected=after, scratch=stage_root(spec_dir, active),
    )
    for name in sorted(before.keys() - after.keys()):
        checked_target(spec_dir, name).unlink(missing_ok=True)
    if fingerprint(spec_dir, bundle_files(spec_dir)) != after:
        raise ValueError(f"installed files do not match publication intent: {spec_dir}")
    return update_session(spec_dir, active["owner"], phase="publish-hook")


def _run_publication_hook(spec_dir, active, run_post_action, *, fresh):
    owner = active["owner"]
    if not fresh or active["post_action"] != "pending":
        return update_session(spec_dir, owner, phase="publish-commit", post_action="skipped")

    def before_execute():
        update_session(spec_dir, owner, post_action="started")

    try:
        run_post_action(active, before_execute)
    except (Exception, SystemExit) as exc:
        logger.warning("Could not send modify post-action notification: %s", exc)
        return update_session(spec_dir, owner, phase="publish-commit", post_action="failed")
    started = read_session(spec_dir).get("post_action") == "started"
    return update_session(
        spec_dir, owner, phase="publish-commit",
        post_action="succeeded" if started else "not_needed",
    )


def publish(spec_dir, active, *, capture_branch, sync_branch, run_post_action, commit_todo):
    """Publish and finalize an authorized staged candidate."""
    fresh = active["phase"] == "editing"
    if fresh:
        active = _start_publication(spec_dir, active, capture_branch)
    if active["phase"] == "published":
        cleanup_published(spec_dir, active)
        return
    if active["phase"] not in ("publishing", "publish-hook", "publish-commit"):
        raise ValueError(f"{spec_dir}: cannot publish during modify phase {active['phase']}")
    _, candidate = verify_baseline(spec_dir, active)
    if active["phase"] == "publishing":
        _normalize_publication_candidate(candidate, active)
    if fingerprint(candidate, bundle_files(candidate)) != active["publish_files"]:
        raise ValueError(f"staged candidate changed after publication intent: {candidate}")
    if not fresh:
        meta = read_bundle_metadata(candidate)
        artifacts = resolve_artifacts(candidate, meta.get("artifacts", []))
        validate_document_links(
            candidate, artifacts, worktree=active.get("repository_worktree"),
            commit_oid=active.get("repository_oid"),
        )
    if active["phase"] == "publishing":
        active = _install_publication(spec_dir, active, candidate)
    if fingerprint(spec_dir, bundle_files(spec_dir)) != active["publish_files"]:
        raise ValueError(f"live specification changed after installation: {spec_dir}")
    if active["phase"] == "publish-hook":
        sync_branch(spec_dir, active.get("branch_description"))
        active = _run_publication_hook(spec_dir, active, run_post_action, fresh=fresh)
    todo_path = staged_todo_path(candidate)
    if fingerprint(candidate, (TODO_FILE,))[TODO_FILE] != active["publish_files"][TODO_FILE]:
        raise ValueError(f"candidate todo changed after publication intent: {todo_path}")
    if (candidate / TODO_LOCK).exists():
        commit_todo(todo_path, candidate / TODO_LOCK, active)
    finish_publication(
        spec_dir, active["baseline_version"] + 1, active["publish_files"], active,
    )
    verify_published_contents(spec_dir, active)
    active = update_session(spec_dir, active["owner"], phase="published")
    cleanup_published(spec_dir, active)
