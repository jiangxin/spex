#!/usr/bin/env python3
"""Hooks system for spex CLI — find and execute hook scripts."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Callable

from common import _resolve_hook_roots, logger
from config import get_project_context
from spec_session import hook_lock_options


def find_hook(hook_name: str, workdir=None) -> Path | None:
    """Find the first executable hook file in priority order.

    Args:
        hook_name: Hook filename (e.g. "post-action").
        workdir: Working directory for spex_root resolution.

    Returns:
        Path to the first executable hook found, or None.
    """
    for root in _resolve_hook_roots(workdir):
        candidate = root / hook_name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def _build_event_data(event_type: str, payload: dict, workdir=None) -> dict:
    """Build the JSON event envelope from ProjectContext and payload.

    Args:
        event_type: The spex command that triggered this hook.
        payload: Command-specific audit information.
        workdir: Working directory for context resolution.

    Returns:
        Dict with user, email, workdir, event_type, and payload fields.
    """
    ctx = get_project_context(workdir)
    effective_workdir = workdir or (
        str(ctx.top_workdir) if ctx.in_git_workdir() else str(Path.cwd())
    )

    return {
        "user": ctx.user_name,
        "email": ctx.user_email,
        "workdir": str(effective_workdir),
        "event_type": event_type,
        "time": datetime.now().astimezone().isoformat(),
        "payload": payload,
    }


def _matching_hook_root(hook_path: Path, hook_name: str, workdir=None) -> Path | None:
    """Return the configured hook root that produced ``hook_path``, if any."""
    for root in _resolve_hook_roots(workdir):
        if Path(os.path.normpath(hook_path)) == Path(
            os.path.normpath(root / hook_name)
        ):
            return root
    return None


def _is_within_root(path: Path, root: Path) -> bool:
    """Return True if ``path``'s realpath is inside ``root``'s realpath."""
    real_path = os.path.realpath(path)
    real_root = os.path.realpath(root)
    try:
        return os.path.commonpath([real_path, real_root]) == real_root
    except ValueError:
        return False


def _is_safe_to_execute(hook_path: Path, hook_name: str, workdir=None) -> bool:
    """Return True if the hook is confined to its hook root and not world-writable.

    Unsafe hooks are skipped (treated as missing): log a warning and do not
    execute. Pre-action must not ``sys.exit(1)`` for these cases.
    """
    matching_root = _matching_hook_root(hook_path, hook_name, workdir)
    if matching_root is None or not _is_within_root(hook_path, matching_root):
        logger.warning(
            "Skipping hook '%s': resolved path is outside hook root",
            hook_name,
        )
        return False

    try:
        mode = os.stat(hook_path).st_mode
    except OSError as exc:
        logger.warning("Skipping hook '%s': cannot stat file: %s", hook_name, exc)
        return False
    if mode & stat.S_IWOTH:
        logger.warning(
            "Skipping hook '%s': file is world-writable",
            hook_name,
        )
        return False
    return True


def run_hook(
    hook_name: str, event_data: dict | Callable[[], dict], workdir=None, *,
    before_execute=None,
) -> subprocess.CompletedProcess | None:
    """Find and execute a hook, piping JSON event data to stdin.

    If no hook is found, returns None.
    If the hook path escapes its hook root or is world-writable, logs a
    warning and returns None (same as a missing hook).
    If the hook fails (non-zero exit), logs error to stderr.

    Args:
        hook_name: Hook filename to search for.
        event_data: JSON-serializable event envelope, or a factory called
            only after an executable hook passes the safety checks.
        workdir: Working directory for hook execution.

    Returns:
        CompletedProcess when a hook was executed, None when no hook found.
    """
    hook_path = find_hook(hook_name, workdir)
    if hook_path is None:
        return None
    if before_execute is None:
        return _run_found_hook(hook_name, hook_path, event_data, workdir)
    return _run_found_hook(hook_name, hook_path, event_data, workdir, before_execute=before_execute)


def _run_found_hook(hook_name, hook_path, event_data, workdir, *, before_execute=None):
    if not _is_safe_to_execute(hook_path, hook_name, workdir):
        return None

    payload = json.dumps(event_data() if callable(event_data) else event_data)
    with hook_lock_options() as lock_options:
        if before_execute is not None:
            before_execute()
        result = subprocess.run(
            [str(hook_path)],
            input=payload,
            capture_output=True,
            text=True,
            cwd=workdir,
            **lock_options,
        )
    if result.returncode != 0:
        logger.warning(
            "Hook '%s' exited with code %d:\nstderr: %s",
            hook_name, result.returncode, result.stderr.strip(),
        )
    return result


class PostActionFailed(RuntimeError):
    """A completed post-action reported a nonzero exit status."""


def run_post_action(event_type: str, payload: dict, workdir=None,
                    spec_name: str | None = None, *, before_execute=None,
                    require_success: bool = False) -> bool:
    """Run post-action and report whether a hook was found.

    Args:
        event_type: The spex command that triggered this hook.
        payload: Command-specific audit information.
        workdir: Working directory for hook execution.
        spec_name: Optional spec name added to the payload.
    """
    hook_name = "post-action"
    hook_path = find_hook(hook_name, workdir)
    if hook_path is None:
        return False

    if spec_name:
        payload = {**payload, "spec_name": spec_name}
    data = partial(_build_event_data, event_type, payload, workdir)
    if before_execute is None:
        result = _run_found_hook(hook_name, hook_path, data, workdir)
    else:
        result = _run_found_hook(hook_name, hook_path, data, workdir, before_execute=before_execute)
    if require_success and result is not None and result.returncode:
        raise PostActionFailed(f"post-action exited with status {result.returncode}")
    return True


def has_post_action(workdir=None) -> bool:
    """Report whether the configured post-action can execute."""
    path = find_hook("post-action", workdir)
    return path is not None and _is_safe_to_execute(path, "post-action", workdir)


def run_pre_action(event_type: str, payload: dict, workdir=None,
                   spec_name: str | None = None, *, before_execute=None) -> bool:
    """Convenience wrapper to run the pre-action hook.

    If the hook exits with a non-zero return code, terminates the process
    via ``sys.exit(1)``.

    Args:
        event_type: The spex command that triggered this hook.
        payload: Command-specific audit information.
        workdir: Working directory for hook execution.
        spec_name: Optional spec name added to the payload.
    """
    if spec_name:
        payload = {**payload, "spec_name": spec_name}
    data = partial(_build_event_data, event_type, payload, workdir)
    options = {} if before_execute is None else {"before_execute": before_execute}
    result = run_hook("pre-action", data, workdir, **options)
    if result is not None and result.returncode != 0:
        sys.exit(1)
    return result is not None
