"""Bind apply commits to an owned task, checkout, and staged tree."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from common import load_meta, load_todo, sha_from_commit_title
from config import get_project_context
from repo_artifacts import bound_git_environment
from spec_session import guard_spec
from todo_helper import normalize_skip_commit, record_activity


def _git(cwd, *args, message=None):
    command = ["git", "--no-replace-objects"]
    env = bound_git_environment()
    result = subprocess.run(
        [*command, *args], cwd=cwd, env=env,
        input=message, text=True, capture_output=True,
    )
    if result.returncode:
        raise ValueError(result.stderr.strip() or result.stdout.strip() or f"Git failed: {args[0]}")
    return result.stdout.strip()


class BranchMismatch(ValueError):
    """An attached checkout is on a different branch from the spec."""

    def __init__(self, cwd, branch, expected):
        super().__init__(f"checkout branch {branch!r} does not match {expected!r}")
        self.cwd = cwd


def git_checkout(spec_dir):
    """Inspect the spec's bound worktree, requiring an attached Git branch."""
    from apply_helper import resolve_apply_git_cwd

    meta = load_meta(spec_dir)
    ctx = get_project_context()
    worktree = resolve_apply_git_cwd(meta, ctx.top_workdir or ctx.cwd)
    cwd = Path(worktree).resolve()
    if Path(_git(cwd, "rev-parse", "--show-toplevel")).resolve() != cwd:
        raise ValueError(f"bound checkout is not a Git worktree root: {cwd}")
    ref = _git(cwd, "symbolic-ref", "--quiet", "HEAD")
    if not ref.startswith("refs/heads/"):
        raise ValueError(f"HEAD does not name a local branch: {ref}")
    branch = ref.removeprefix("refs/heads/")
    if meta and meta.spex_branch and branch != meta.spex_branch.removeprefix("refs/heads/"):
        raise BranchMismatch(cwd, branch, meta.spex_branch)
    head = _git(cwd, "rev-parse", "--verify", "HEAD")
    return {"worktree": str(cwd), "branch": branch, "base_head": head}


def resolve_task_commit(cwd, commit_title):
    """Resolve a stored task title to the full Git commit identity."""
    short = sha_from_commit_title(commit_title)
    if not short:
        raise ValueError("the task has no recorded Git commit")
    return _git(cwd, "rev-parse", "--verify", f"{short}^{{commit}}")


def task_source_checkout(spec_dir, task, checkout=None):
    """Pin repository sources to the implementation base across review amendments."""
    checkout = checkout or git_checkout(spec_dir)
    if not task.get("commit_title"):
        return checkout
    cwd = checkout["worktree"]
    original = resolve_task_commit(cwd, task["commit_title"])
    return {**checkout, "base_head": _git(cwd, "rev-parse", "--verify", f"{original}^")}


def verify_review_checkout(spec_dir, task_id, cwd, head, *, allow_pending=True):
    """Require the recorded task commit or a verified amendment at the current tip."""
    from review_helper import (
        matches_review_amendment,
        review_completion_head,
        review_filename,
        sha_matches,
    )
    from task_mode import GENERAL

    task = next((item for item in load_todo(spec_dir) or [] if item["id"] == task_id), {})
    original = resolve_task_commit(cwd, task.get("commit_title", ""))
    review_path = spec_dir / review_filename(task_id)
    if not allow_pending:
        meta = load_meta(spec_dir)
        review_enabled = get_project_context().config.get("step_review") is not False
        expected = review_completion_head(
            review_path, original, review_enabled=review_enabled,
            general=meta is not None and meta.task_mode == GENERAL,
        )
        if sha_matches(head, expected):
            return
    elif head == original or matches_review_amendment(review_path, original, head, cwd):
        return
    raise ValueError(f"HEAD moved to {head}; recover step {task_id} review for {original}")


def _run_commit(spec_dir, cwd, message):
    meta = load_meta(spec_dir)
    identity = []
    if meta and meta.user_name and meta.user_email:
        identity = ["-c", f"user.name={meta.user_name}", "-c", f"user.email={meta.user_email}"]
    output = _git(
        cwd, *identity, "commit", "-F-", message=f"{message.rstrip()}\n",
    )
    if output:
        print(output, file=sys.stderr)


def commit_step(spec_dir, task_id, message, *, base_head):
    """Commit staged work, or record an agent-verified HEAD when message is None."""
    from apply_recovery import apply_tasks
    from common import atomic_write_json, first_unfinished, local_iso_timestamp, task_phase
    from debug_log import emit_apply_task

    with guard_spec(spec_dir, write=True, commands=("apply", "apply-one-step")) as lock:
        if not lock:
            raise ValueError("an apply lock is required")
        tasks = apply_tasks(spec_dir)
        task = first_unfinished(tasks)
        if (not task or task["id"] != task_id or task_phase(task) != "commit"
                or normalize_skip_commit(task.get("skip_commit")) == "true"):
            raise ValueError("expected the first implemented task without a commit")
        checkout = git_checkout(spec_dir)
        cwd, head = checkout["worktree"], checkout["base_head"]
        if head != base_head:
            raise ValueError(f"HEAD changed for step {task_id} in {cwd}")
        if message is not None:
            if not message.strip():
                raise ValueError("provide a commit message")
            tree = _git(cwd, "write-tree")
            if tree == _git(cwd, "rev-parse", f"{head}^{{tree}}"):
                raise ValueError("expected staged changes")
            _run_commit(spec_dir, cwd, message)
            head = _git(cwd, "rev-parse", "HEAD")
            if _git(cwd, "show", "-s", "--format=%P %T", head) != f"{base_head} {tree}":
                raise ValueError("inspect Git history and staged changes before resuming")
        title = _git(cwd, "show", "-s", "--format=%h: %s", head)
        if git_checkout(spec_dir) != {**checkout, "base_head": head}:
            raise ValueError("checkout changed before recording commit")
        task["commit_title"] = title
        record_activity(task, lock, local_iso_timestamp())
        atomic_write_json(spec_dir / "todo.json", tasks)
        sha = sha_from_commit_title(title)
        emit_apply_task(spec_dir, "committed", id=task_id, sha=sha)
        return {"commit_title": title, "commit_sha": sha, "commit_oid": head}
