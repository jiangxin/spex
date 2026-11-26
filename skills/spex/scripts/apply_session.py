"""Authorize apply helpers across branch setup, execution, and completion."""

from __future__ import annotations

from contextlib import contextmanager

from common import is_spec_completed, load_todo
from spec_artifacts import TODO_LOCK
from spec_session import finish_session, guard_spec_command, start_session, update_session


@contextmanager
def guard_apply(spec_dir, *, write=False):
    """Allow legacy unowned commands and enforce ownership of active applies."""
    with guard_spec_command(spec_dir, write=write) as active:
        if active and active["kind"] != "apply":
            raise SystemExit(f"{spec_dir}: expected apply session, found {active['kind']}")
        yield active


def start(spec_dir, owner_pid=None):
    from apply_recovery import require_live_pid
    from modify_session import guard_modify
    from published_revision import guard_create

    with guard_apply(spec_dir, write=True) as active:
        if active:
            raise SystemExit(f"{spec_dir}: apply session {active['owner']} is already active")
        try:
            guard_create(spec_dir)
            guard_modify(spec_dir)
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        backup = spec_dir / TODO_LOCK
        if backup.exists() or backup.is_symlink():
            raise SystemExit(f"{spec_dir}: unfinished todo transaction at {backup}")
        if is_spec_completed(spec_dir):
            return {"all_done": True}
        require_live_pid(owner_pid)
        record = start_session(spec_dir, "apply", phase="selected", owner_pid=owner_pid)
        return {"owner": record["owner"]}


def bind_task(spec_dir, active, task_id, resume_phase):
    if active and task_id:
        from apply_commit import git_checkout, verify_checkout, verify_review_checkout

        phase = active.get("phase")
        if phase not in ("selected", "prechecked", "running", "step-completed"):
            raise SystemExit(f"{spec_dir}: cannot select a task during apply phase {phase}")
        try:
            if phase == "running":
                if active.get("task_id") != task_id:
                    raise ValueError(f"apply still owns step {active.get('task_id')}")
                cwd, head = verify_checkout(spec_dir, active)
                if resume_phase == "implement" and head != active["git"]["base_head"]:
                    raise ValueError(f"HEAD moved to {head}; recover the apply session")
                if resume_phase == "review":
                    verify_review_checkout(spec_dir, active, task_id, cwd, head)
                return
            checkout = git_checkout(spec_dir)
            if resume_phase == "review":
                verify_review_checkout(
                    spec_dir, {}, task_id, checkout["worktree"], checkout["base_head"],
                )
            update_session(
                spec_dir, active["owner"], phase="running", task_id=task_id,
                git=checkout, commit_intent=None,
            )
        except (OSError, ValueError) as exc:
            raise SystemExit(f"{spec_dir}: {exc}") from exc


def verify_task(spec_dir, active, task_id):
    if active and (active.get("phase") != "running" or active.get("task_id") != task_id):
        raise SystemExit(f"{spec_dir}: apply does not own running step {task_id}")


def mark_step_completed(spec_dir, active):
    if active:
        update_session(spec_dir, active["owner"], phase="step-completed")


def finish(spec_dir):
    with guard_apply(spec_dir, write=True) as active:
        if not active or active.get("phase") != "step-completed":
            raise SystemExit(f"{spec_dir}: apply has no verified completed step to release")
        backup = spec_dir / TODO_LOCK
        if backup.exists() or backup.is_symlink():
            raise SystemExit(f"{spec_dir}: unfinished todo transaction at {backup}")
        todo = load_todo(spec_dir) or []
        task = next((item for item in todo if item.get("id") == active.get("task_id")), None)
        if not task or not task.get("completed_at"):
            raise SystemExit(f"{spec_dir}: apply step completion is missing")
        finish_session(spec_dir, active["owner"])
