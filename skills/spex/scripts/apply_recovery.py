"""Inspect task progress and the bound checkout under an apply lock."""

from contextlib import contextmanager
from subprocess import CalledProcessError

from apply_commit import BranchMismatch, git_checkout, verify_review_checkout
from common import first_unfinished, task_phase
from config import get_project_context
from spec_session import guard_spec_command
from todo_helper import normalize_skip_commit


@contextmanager
def guard_apply(spec_dir, *, write=False, required=False):
    with guard_spec_command(spec_dir, write=write, commands=("apply", "apply-one-step")) as lock:
        if required and not lock:
            raise SystemExit(f"{spec_dir}: an apply lock is required")
        try:
            yield lock
        except (OSError, ValueError, CalledProcessError) as exc:
            raise SystemExit(f"{spec_dir}: {exc}") from exc


def apply_tasks(spec_dir):
    """Read validated task progress outside any open todo transaction."""
    from todo_helper import validate_todo

    backup = spec_dir / "todo.json.lock"
    if backup.exists() or backup.is_symlink():
        raise ValueError(f"unfinished todo transaction at {backup}")
    path = spec_dir / "todo.json"
    if path.is_symlink():
        raise ValueError(f"invalid todo path: {path}")
    return validate_todo(path)


def bind_task(spec_dir, task, *, completing=False):
    """Verify the task route without writing an execution baseline."""
    from apply_helper import collect_dirty

    checkout = git_checkout(spec_dir)
    cwd, head = checkout["worktree"], checkout["base_head"]
    phase = task_phase(task)
    step = f"step {task['id']} in {cwd}"
    if phase == "review":
        verify_review_checkout(spec_dir, task["id"], cwd, head, allow_pending=not completing)
    dirty, paths, _ = collect_dirty(get_project_context().spex_root, cwd=cwd)
    if phase == "commit":
        if completing or not dirty or normalize_skip_commit(task.get("skip_commit")) == "true":
            raise ValueError(f"cannot verify implemented changes for {step}: {paths}")
    elif dirty:
        raise ValueError(f"inspect existing changes for {step}: {paths}")
    elif (completing and phase == "implement"
          and normalize_skip_commit(task.get("skip_commit")) == "false"):
        raise ValueError(f"commit required for {step}")
    return checkout


def recover(spec_dir, *, abandon=False):
    """Report the next phase without inferring commit ownership from Git."""
    from apply_helper import collect_dirty, has_execution_evidence
    from common import load_meta
    from modify_session import guard_modify
    from published_revision import guard_create

    guard_create(spec_dir)
    guard_modify(spec_dir)
    task = first_unfinished(apply_tasks(spec_dir))
    if not task:
        return {"all_done": True}
    meta = load_meta(spec_dir)
    if not meta:
        raise ValueError("missing meta.json")
    if not has_execution_evidence(spec_dir, meta):
        return {"resume_phase": "precheck"}
    phase = task_phase(task)
    try:
        checkout = git_checkout(spec_dir) if phase == "commit" else bind_task(spec_dir, task)
    except BranchMismatch as exc:
        if abandon or phase != "implement":
            raise
        dirty, paths, _ = collect_dirty(get_project_context().spex_root, cwd=exc.cwd)
        if dirty:
            raise ValueError(
                f"inspect existing changes for step {task['id']} in {exc.cwd}: {paths}"
            ) from exc
        return {"resume_phase": "precheck"}
    if abandon and phase != "implement":
        raise ValueError(f"cannot abandon step {task['id']} with recorded progress")
    return {"resume_phase": phase, "task_id": task["id"],
            "coding_path": checkout["worktree"], "base_head": checkout["base_head"],
            "spex_root": str(get_project_context().spex_root)}
