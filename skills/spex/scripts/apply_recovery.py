"""Take over interrupted apply tasks only after verifying their evidence."""

from __future__ import annotations

import os
from pathlib import Path

from apply_commit import (
    git_checkout,
    head_history,
    resolve_task_commit,
    verify_checkout,
    verify_committed_intent,
    verify_review_checkout,
)
from apply_session import verify_uncommitted_phase
from common import (
    atomic_write_json,
    first_unfinished,
    load_meta,
    load_todo,
    require_no_pending,
    task_phase,
)
from spec_artifacts import TODO_FILE, TODO_LOCK
from spec_session import (
    SESSION_ENV,
    finish_session,
    guard_spec,
    read_session,
    rotate_owner,
    update_session,
)
from todo_helper import validate_todo


def _process_exists(pid):
    if type(pid) is not int or pid <= 0:
        raise ValueError(f"invalid executor PID: {pid!r}")
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def require_live_pid(pid):
    if pid is not None and not _process_exists(pid):
        raise ValueError(f"executor PID {pid} is not running")


def _verify_inactive(active, confirm_stopped):
    pid = active.get("owner_pid")
    if pid is not None:
        if _process_exists(pid):
            session_id = active.get("session_id")
            raise ValueError(f"apply session {session_id} executor PID {pid} is active")
    elif not confirm_stopped:
        raise ValueError(
            f"cannot verify that apply session {active.get('session_id')} stopped; "
            "verify the original executor exited before using --confirm-stopped",
        )


def verify_completed_step(spec_dir, active):
    """Verify durable completion against its todo entry and the bound Git tip."""
    todo = validate_todo(spec_dir / TODO_FILE)
    require_no_pending(todo)
    task_id = active.get("task_id")
    task = next((item for item in todo if item["id"] == task_id), None)
    if not task or not task.get("completed_at"):
        raise ValueError("apply step completion is missing")
    cwd, head = verify_checkout(spec_dir, active)
    title = task.get("commit_title")
    expected = resolve_task_commit(cwd, title) if title else active["git"]["base_head"]
    if head != expected:
        raise ValueError(f"HEAD {head} differs from completed step {task_id} tip {expected}")
    return todo, sum(not item.get("completed_at") for item in todo), cwd


def _recover_completed(spec_dir, active, *, abandon):
    from apply_helper import has_apply_post_action
    from apply_tail import SUCCESS, explain_post_action

    if abandon:
        raise ValueError("cannot abandon a completed apply step; resume its recovery")
    todo, remaining, cwd = verify_completed_step(spec_dir, active)
    owner = active["owner"]
    if remaining:
        task = next(item for item in todo if not item.get("completed_at"))
        if active["phase"] == "finalizing" or task["id"] <= active["task_id"]:
            raise ValueError("cannot verify the next unfinished apply step")
        update_session(spec_dir, owner, phase="step-completed")
        return {"resume_phase": "select-task", "task_id": task["id"],
                **_recovery_paths(spec_dir, active, cwd)}

    state = active.get("post_action")
    if state in SUCCESS or (state in (None, "pending") and not has_apply_post_action(spec_dir)):
        finish_session(spec_dir, owner)
        return {"resume_phase": "finished", "finalization": "succeeded"}
    if state is None:
        state = "started" if active["phase"] == "step-completed" else "pending"
    if state not in ("pending", "started", "failed"):
        raise ValueError(f"invalid post-action recovery state: {state}")
    update_session(spec_dir, owner, phase="finalizing", post_action=state)
    explain_post_action(spec_dir, state)
    return {"resume_phase": "post-action", "post_action": state}


def _recover_task(spec_dir, active, *, abandon):
    require_no_pending(load_todo(spec_dir))
    phase = active.get("phase")
    if phase in ("selected", "precheck-validating"):
        return {"resume_phase": "precheck"}
    if phase in ("precheck-running", "precheck-hook-running"):
        raise ValueError("apply pre-action outcome is unverified; inspect the hook before recovery")
    if phase == "prechecked":
        checkout = git_checkout(spec_dir, active=active)
        return {
            "resume_phase": "select-task",
            **_recovery_paths(spec_dir, active, checkout["worktree"]),
        }
    if phase in ("step-completed", "finalizing"):
        return _recover_completed(spec_dir, active, abandon=abandon)
    if phase == "completing":
        todo = validate_todo(spec_dir / TODO_FILE)
        task = next((item for item in todo if item["id"] == active.get("task_id")), None)
        if task and task.get("completed_at"):
            return _recover_completed(spec_dir, active, abandon=abandon)
        result = _recover_task(spec_dir, {**active, "phase": "running"}, abandon=abandon)
        update_session(spec_dir, active["owner"], phase="running")
        return result
    if phase != "running":
        raise ValueError(f"cannot recover an apply session in phase {phase}")
    todo_path = spec_dir / TODO_FILE
    todo = validate_todo(todo_path)
    task = first_unfinished(todo)
    if not task or task["id"] != active.get("task_id"):
        raise ValueError("apply task is not the first unfinished todo step")
    cwd, head = verify_checkout(spec_dir, active)
    paths = _recovery_paths(spec_dir, active, cwd)
    if task_phase(task) == "review":
        if abandon:
            raise ValueError("cannot abandon a task with a recorded commit; resume its review")
        verify_review_checkout(spec_dir, active, task["id"], cwd, head)
        return {"resume_phase": "review", "task_id": task["id"], **paths}
    intent = active.get("commit_intent") or {}
    if head == active["git"]["base_head"]:
        if intent and (
            intent.get("committed_head") or not intent.get("head_history")
            or intent["head_history"] != head_history(cwd)
        ):
            raise ValueError("HEAD history changed after commit intent; inspect the Git state")
        resume = verify_uncommitted_phase(spec_dir, active, task, cwd)
        return {"resume_phase": resume, "task_id": task["id"], **paths}
    if abandon:
        raise ValueError("cannot abandon while HEAD differs from the task baseline")
    title = verify_committed_intent(cwd, active, head)
    task["commit_title"] = title
    atomic_write_json(todo_path, todo)
    update_session(spec_dir, active["owner"], commit_intent={**intent, "committed_head": head})
    return {"resume_phase": "review", "task_id": task["id"],
            "commit_title": title, "commit_oid": head, **paths}


def _recovery_paths(spec_dir, active, cwd):
    root = Path(active.get("spex_root") or spec_dir.parent.parent.resolve())
    if not root.is_absolute():
        raise ValueError(f"apply session has a non-absolute spec root: {root}")
    meta = load_meta(spec_dir)
    return {
        "spex_root": str(root),
        "coding_path": str(cwd),
        "spex_worktree": str(cwd) if meta and meta.spex_worktree else "",
    }


def recover(spec_dir, *, abandon=False, confirm_stopped=False, owner_pid=None):
    """Verify the interrupted execution before rotating or releasing ownership."""
    record = read_session(spec_dir)
    if not record or record["kind"] != "apply":
        raise ValueError("no apply session to recover")
    owner = record["owner"]
    with guard_spec(spec_dir, write=True, owner=owner) as active:
        if not (abandon and os.environ.get(SESSION_ENV) == owner):
            _verify_inactive(active, confirm_stopped)
        backup = spec_dir / TODO_LOCK
        if backup.exists() or backup.is_symlink():
            raise ValueError(f"resolve the unfinished todo transaction at {backup} first")
        require_live_pid(owner_pid)
        result = _recover_task(spec_dir, active, abandon=abandon)
        if abandon:
            finish_session(spec_dir, owner)
            return {"abandoned": True}
        if result["resume_phase"] == "finished":
            return result
        record = rotate_owner(spec_dir, owner, owner_pid)
        return {**result, "owner": record["owner"]}
