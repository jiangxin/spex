"""Authorize apply helpers across branch setup, execution, and completion."""

from __future__ import annotations

from contextlib import contextmanager
from subprocess import CalledProcessError

from common import first_unfinished, is_spec_completed, load_todo, require_no_pending, task_phase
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
            require_no_pending(load_todo(spec_dir))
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


def verify_uncommitted_phase(spec_dir, active, task, cwd):
    """Route to verification of existing work before allowing any new implementation."""
    from apply_helper import collect_dirty
    from todo_helper import normalize_skip_commit

    phase = task_phase(task)
    root = active.get("spex_root") or spec_dir.parent.parent.resolve()
    try:
        dirty, paths, _ = collect_dirty(root, cwd=cwd)
    except CalledProcessError as exc:
        raise ValueError(f"cannot inspect changes at {cwd}") from exc
    step = f"step {task['id']} in {cwd}"
    if phase == "implement" and (dirty or active.get("commit_intent")):
        raise ValueError(f"inspect existing changes or commit intent for {step}: {paths}")
    if phase == "commit" and (
        not dirty or normalize_skip_commit(task.get("skip_commit")) == "true"
    ):
        raise ValueError(f"cannot verify implemented changes for {step}: {paths}")
    return phase


def bind_task(spec_dir, active, task_id, resume_phase):
    if active and task_id:
        from apply_commit import git_checkout, verify_checkout, verify_review_checkout

        phase = active.get("phase")
        if phase not in ("selected", "prechecked", "running", "step-completed"):
            raise SystemExit(f"{spec_dir}: cannot select a task during apply phase {phase}")
        try:
            task = first_unfinished(load_todo(spec_dir))
            if not task or task["id"] != task_id or task_phase(task) != resume_phase:
                raise ValueError("task or progress changed before binding")
            if phase == "running":
                if active.get("task_id") != task_id:
                    raise ValueError(f"apply still owns step {active.get('task_id')}")
                cwd, head = verify_checkout(spec_dir, active)
                if resume_phase != "review" and head != active["git"]["base_head"]:
                    raise ValueError(f"HEAD moved to {head}; recover the apply session")
                if resume_phase == "review":
                    verify_review_checkout(spec_dir, active, task_id, cwd, head)
                else:
                    verify_uncommitted_phase(spec_dir, active, task, cwd)
                return active["git"]
            checkout = git_checkout(spec_dir, active=active)
            if resume_phase == "review":
                verify_review_checkout(
                    spec_dir, {}, task_id, checkout["worktree"], checkout["base_head"],
                )
            else:
                verify_uncommitted_phase(spec_dir, {**active, "commit_intent": None},
                                         task, checkout["worktree"])
            update_session(
                spec_dir, active["owner"], phase="running", task_id=task_id,
                git=checkout, commit_intent=None,
            )
            return checkout
        except (OSError, ValueError) as exc:
            raise SystemExit(f"{spec_dir}: {exc}") from exc


def verify_task(spec_dir, active, task_id):
    try:
        require_no_pending(load_todo(spec_dir))
    except ValueError as exc:
        raise SystemExit(f"{spec_dir}: {exc}") from exc
    if active and (active.get("phase") != "running" or active.get("task_id") != task_id):
        raise SystemExit(f"{spec_dir}: apply does not own running step {task_id}")


def verify_completion_tip(spec_dir, active, task_id, commit_title):
    """Check the bound task tip before saving completion."""
    from apply_commit import resolve_task_commit, verify_checkout, verify_review_checkout

    cwd, head = verify_checkout(spec_dir, active)
    task = next((item for item in load_todo(spec_dir) or [] if item["id"] == task_id), None)
    if task is None:
        raise ValueError(f"step {task_id} is missing from the todo")
    recorded_title = task.get("commit_title")
    if recorded_title:
        verify_review_checkout(spec_dir, active, task_id, cwd, head, allow_pending=False)
        final_title = recorded_title if commit_title is None else commit_title
        expected = resolve_task_commit(cwd, final_title)
    else:
        if commit_title or active.get("commit_intent"):
            raise ValueError(f"step {task_id} has no recorded Git commit")
        expected = active["git"]["base_head"]
    if head != expected:
        raise ValueError(f"HEAD {head} differs from step {task_id} completion tip {expected}")


def mark_step_completed(spec_dir, active):
    if active:
        update_session(spec_dir, active["owner"], phase="step-completed")


def finish(spec_dir):
    from apply_recovery import verify_completed_step

    with guard_apply(spec_dir, write=True) as active:
        if not active or active.get("phase") != "step-completed":
            raise SystemExit(f"{spec_dir}: apply has no verified completed step to release")
        backup = spec_dir / TODO_LOCK
        if backup.exists() or backup.is_symlink():
            raise SystemExit(f"{spec_dir}: unfinished todo transaction at {backup}")
        try:
            verify_completed_step(spec_dir, active)
        except (OSError, ValueError) as exc:
            raise SystemExit(f"{spec_dir}: {exc}") from exc
        finish_session(spec_dir, active["owner"])
