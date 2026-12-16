"""Persist only non-replayable apply actions in the published task list."""

import json
from contextlib import contextmanager

from common import atomic_write_json, first_unfinished, pending_steps, task_phase
from spec_session import guard_spec
from todo_helper import (
    load_todo_json,
    normalize_skip_commit,
    prepare_completion,
    validate_todo_fields,
)

_GIT_FIELDS = {"worktree", "branch", "base_head", "tree", "head_history", "reflog_action"}


@contextmanager
def _tasks(spec_dir, *, write=True):
    with guard_spec(spec_dir, write=write, commands=("apply", "apply-one-step")) as lock:
        if not lock:
            raise ValueError("an apply lock is required")
        backup = spec_dir / "todo.json.lock"
        if backup.exists() or backup.is_symlink():
            raise ValueError(f"unfinished todo transaction at {backup}")
        path = spec_dir / "todo.json"
        if path.is_symlink():
            raise ValueError(f"invalid todo path: {path}")
        tasks = load_todo_json(path)
        validate_todo_fields(tasks, on_error=ValueError, allow_pending=True)
        yield tasks
        if write:
            atomic_write_json(path, tasks)


def _validate(task, action, tasks):
    if not isinstance(action, dict):
        raise ValueError("invalid pending_action")
    kind = action.get("kind")
    if kind == "post-action":
        if task is not tasks[-1] or not all(t["completed_at"] for t in tasks):
            raise ValueError("post-action requires final completion")
    elif task is not next((t for t in tasks if not t["completed_at"]), None):
        raise ValueError("expected the first unfinished task")
    if kind == "commit":
        if (task_phase(task) != "commit" or normalize_skip_commit(task.get("skip_commit")) == "true"
                or set(action) - {"kind", "retry_count"} != _GIT_FIELDS
                or not all(isinstance(action[k], str) and action[k] for k in _GIT_FIELDS)):
            raise ValueError("invalid commit intent")
    elif (kind not in ("pre-action", "post-action") or set(action) != {"kind", "started"}
          or type(action["started"]) is not bool):
        raise ValueError("invalid hook intent")


def _pending(tasks):
    found = pending_steps(tasks)
    if len(found) != 1:
        raise ValueError("expected exactly one pending_action")
    task = found[0]
    _validate(task, task["pending_action"], tasks)
    return task


def inspect_action(spec_dir):
    """Keep verification available even with a missing or corrupt retry count."""
    with _tasks(spec_dir, write=False) as tasks:
        if pending_steps(tasks):
            task = _pending(tasks)
            return task["id"], task["pending_action"]
        return None


def begin_action(spec_dir, step, *, git=None):
    """Reserve a pre-hook or the first commit. Never replace a pending intent."""
    with _tasks(spec_dir) as tasks:
        task = first_unfinished(tasks)
        if not task or task["id"] != step:
            raise ValueError("expected the first unfinished task")
        if git is None:
            action = {"kind": "pre-action", "started": False}
        else:
            if set(git) != _GIT_FIELDS:
                raise ValueError("invalid commit evidence")
            action = {"kind": "commit", **git, "retry_count": 0}
        _validate(task, action, tasks)
        task["pending_action"] = action
        return action


def complete_step(spec_dir, args, *, verified_title=None):
    """Complete one task and reserve any final hook without an intervening write."""
    from apply_helper import has_apply_post_action

    with _tasks(spec_dir) as tasks:
        task = first_unfinished(tasks)
        if not task or task["id"] != args.id:
            raise ValueError("expected the first unfinished task")
        if (args.commit_title is not None and args.commit_title != task["commit_title"]
                and args.commit_title != verified_title):
            raise ValueError("cannot replace the commit title at completion")
        prepare_completion(spec_dir / "todo.json", tasks, task, args, allow_implemented=True)
        remaining = sum(not item["completed_at"] for item in tasks)
        if not remaining and has_apply_post_action(spec_dir):
            tasks[-1]["pending_action"] = {"kind": "post-action", "started": False}
        return remaining


def _match(tasks, step, expected):
    task = _pending(tasks)
    # JSON distinguishes booleans and integers, unlike Python equality.
    if task["id"] != step or json.dumps(task["pending_action"], sort_keys=True) != json.dumps(
        expected, sort_keys=True,
    ):
        raise ValueError("pending_action changed")
    return task


def authorize_attempt(spec_dir, step, expected, *, retry=False):
    """After caller verification, charge a retry or mark a hook started before invocation."""
    with _tasks(spec_dir) as tasks:
        action = _match(tasks, step, expected)["pending_action"]
        if action["kind"] == "commit":
            count = action.get("retry_count")
            if not retry or type(count) is not int or count != 0:
                raise ValueError("commit retry_count missing, invalid or exhausted")
            action["retry_count"] += 1
        else:
            if action["started"] != retry:
                raise ValueError("hook start state conflicts with retry authorization")
            action["started"] = True
        return action


def resolve_action(spec_dir, step, expected, *, commit_title=None):
    """Persist a verified result. Hook success is represented by removing its marker."""
    with _tasks(spec_dir) as tasks:
        task = _match(tasks, step, expected)
        action = task["pending_action"]
        if action["kind"] == "commit":
            if not isinstance(commit_title, str) or not commit_title.strip():
                raise ValueError("verified commit title required")
            task["commit_title"] = commit_title
        elif not action["started"] or commit_title is not None:
            raise ValueError("expected a started hook")
        del task["pending_action"]
