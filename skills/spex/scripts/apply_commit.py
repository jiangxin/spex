"""Bind apply commits to an owned task, checkout, and staged tree."""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

from common import load_meta, load_todo, sha_from_commit_title
from config import get_project_context
from repo_artifacts import bound_git_environment
from spec_session import update_session

TRAILER = "Spex-Apply-Task: "
REFLOG_ACTION = "spex apply "


def _git(cwd, *args, message=None, reflog_action=None):
    command = ["git", "--no-replace-objects"]
    env = bound_git_environment()
    if reflog_action is not None:
        command.extend(["-c", "core.logAllRefUpdates=true"])
        env["GIT_REFLOG_ACTION"] = reflog_action
    result = subprocess.run(
        [*command, *args], cwd=cwd, env=env,
        input=message, text=True, capture_output=True,
    )
    if result.returncode:
        raise ValueError(result.stderr.strip() or result.stdout.strip() or f"Git failed: {args[0]}")
    return result.stdout.strip()


def git_checkout(spec_dir, *, active=None):
    """Inspect the spec's bound worktree, requiring an attached Git branch."""
    from apply_helper import resolve_apply_git_cwd

    meta = load_meta(spec_dir)
    ctx = get_project_context()
    worktree = resolve_apply_git_cwd(meta, ctx.top_workdir or ctx.cwd, active=active)
    cwd = Path(worktree).resolve()
    if Path(_git(cwd, "rev-parse", "--show-toplevel")).resolve() != cwd:
        raise ValueError(f"bound checkout is not a Git worktree root: {cwd}")
    ref = _git(cwd, "symbolic-ref", "--quiet", "HEAD")
    if not ref.startswith("refs/heads/"):
        raise ValueError(f"HEAD does not name a local branch: {ref}")
    branch = ref.removeprefix("refs/heads/")
    if meta and meta.spex_branch and branch != meta.spex_branch.removeprefix("refs/heads/"):
        raise ValueError(f"checkout branch {branch!r} does not match {meta.spex_branch!r}")
    head = _git(cwd, "rev-parse", "--verify", "HEAD")
    return {"worktree": str(cwd), "branch": branch, "base_head": head}


def verify_checkout(spec_dir, active):
    expected = active.get("git") or {}
    current = git_checkout(spec_dir, active=active)
    for field in ("worktree", "branch"):
        if current[field] != expected.get(field):
            raise ValueError(f"apply {field} drift: expected {expected.get(field)!r}, "
                             f"got {current[field]!r}")
    return current["worktree"], current["base_head"]


def head_history(cwd):
    """Fingerprint recorded HEAD transitions without storing their messages."""
    reflog = _git(cwd, "reflog", "show", "--format=%H", "HEAD")
    return hashlib.sha256(reflog.encode("ascii")).hexdigest() if reflog else None


def resolve_task_commit(cwd, commit_title):
    """Resolve a stored task title to the full Git commit identity."""
    short = sha_from_commit_title(commit_title)
    if not short:
        raise ValueError("the task has no recorded Git commit")
    return _git(cwd, "rev-parse", "--verify", f"{short}^{{commit}}")


def verify_review_checkout(spec_dir, active, task_id, cwd, head, *, allow_pending=True):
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
    intent_head = (active.get("commit_intent") or {}).get("committed_head")
    if intent_head and intent_head != original:
        raise ValueError(f"step {task_id} commit differs from durable apply intent")
    if active.get("commit_intent"):
        verify_committed_intent(cwd, active, original)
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


def verify_committed_intent(cwd, active, head):
    """Return the title only when one observed commit matches all intent evidence."""
    intent = active.get("commit_intent") or {}
    parts = _git(cwd, "show", "-s", "--format=%H%x00%P%x00%T%x00%h: %s%x00%B", head).split("\0")
    oid, parents, tree, title, message = parts
    if (oid != (intent.get("committed_head") or head) or parents != active["git"]["base_head"]
            or tree != intent.get("tree") or not _matches_commit_record(cwd, active, oid, message)):
        raise ValueError(f"cannot verify apply commit {head} against durable intent")
    return title


def _matches_commit_record(cwd, active, oid, message):
    intent = active["commit_intent"]
    task = f"{active['session_id']}/{active['task_id']}"
    if "marker" in intent:
        marker = f"{TRAILER}{task}"
        return intent["marker"] == marker and message.splitlines().count(marker) == 1
    action = f"{REFLOG_ACTION}{task}"
    if intent.get("reflog_action") != action:
        return False
    if intent.get("committed_head") == oid:
        return True
    reflog = _git(cwd, "reflog", "show", "--format=%H%x09%gs", "HEAD")
    return any(line.startswith(f"{oid}\t{action}: ") for line in reflog.splitlines())


def commit_task(spec_dir, active, task_id, message):
    """Save Git intent before running a single commit under the specification guard."""
    if not active:
        raise ValueError("commit-task requires an owned apply session")
    if not message.strip() or any(line.startswith(TRAILER) for line in message.splitlines()):
        raise ValueError("provide a commit message without a Spex task trailer")
    task = next((item for item in load_todo(spec_dir) or [] if not item["completed_at"]), None)
    if not task or task["id"] != task_id or task.get("commit_title"):
        raise ValueError(f"step {task_id} is not the first uncommitted pending task")
    cwd, head = verify_checkout(spec_dir, active)
    if head != active["git"]["base_head"]:
        raise ValueError(f"HEAD changed before commit: {head}; recover the apply session")
    previous = active.get("commit_intent") or {}
    if previous.get("committed_head"):
        raise ValueError("the session already recorded a successful Git commit")
    history = head_history(cwd)
    if previous and (not history or previous.get("head_history") != history):
        raise ValueError("HEAD history cannot verify a safe commit retry")
    session_id = active.get("session_id")
    if not session_id:
        raise ValueError("apply session lacks a public commit identifier")
    action = f"{REFLOG_ACTION}{session_id}/{task_id}"
    intent = {"reflog_action": action, "tree": _git(cwd, "write-tree"), "head_history": history}
    active = update_session(spec_dir, active["owner"], commit_intent=intent)
    meta = load_meta(spec_dir)
    identity = []
    if meta and meta.user_name and meta.user_email:
        identity = ["-c", f"user.name={meta.user_name}", "-c", f"user.email={meta.user_email}"]
    output = _git(
        cwd, *identity, "commit", "-F-", message=f"{message.rstrip()}\n", reflog_action=action,
    )
    if output:
        print(output, file=sys.stderr)
    _, head = verify_checkout(spec_dir, active)
    title = verify_committed_intent(cwd, active, head)
    update_session(spec_dir, active["owner"], commit_intent={**intent, "committed_head": head})
    return {"commit_title": title, "commit_sha": sha_from_commit_title(title), "commit_oid": head}
