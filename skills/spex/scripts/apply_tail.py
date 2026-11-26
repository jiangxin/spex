"""Persist and recover apply post-action state independently of todo."""

from __future__ import annotations

import shlex

from common import logger
from spec_session import read_session, update_session

SUCCESS = frozenset({"succeeded", "not_needed"})


def finish_post_action(spec_dir, active, status):
    return update_session(
        spec_dir, active["owner"], phase="step-completed",
        post_action=status, post_action_error=None,
    )


def explain_post_action(spec_dir, status):
    logger.warning("Todo completion for %s is saved. Post-action is %s.", spec_dir.name, status)
    command = f"spex apply-helper post-action --name {shlex.quote(spec_dir.name)}"
    if status == "pending":
        logger.warning("Manual recovery under the session owner: %s", command)
    else:
        logger.warning(
            "Verify the external result, then use %s --confirm-succeeded "
            "or explicitly choose %s --retry", command, command,
        )


def execute_post_action(spec_dir, active, run_post_action, *, retry=False):
    """Run one authorized hook attempt and leave durable diagnostic state."""
    from apply_recovery import verify_completed_step

    owner = active["owner"]
    started = False

    def before_execute():
        nonlocal started
        verify_completed_step(spec_dir, active)
        update_session(spec_dir, owner, post_action="started", post_action_error=None)
        started = True

    try:
        verify_completed_step(spec_dir, active)
        run_post_action(spec_dir, before_execute=before_execute, require_success=True)
    except KeyboardInterrupt:
        explain_post_action(spec_dir, read_session(spec_dir)["post_action"])
        raise SystemExit(5)
    except (Exception, SystemExit) as exc:
        state = read_session(spec_dir)["post_action"]
        if started:
            state = "failed"
            update_session(spec_dir, owner, post_action=state, post_action_error=type(exc).__name__)
        logger.error("Post-action failed for %s: %s", spec_dir.name, exc)
        explain_post_action(spec_dir, state)
        raise SystemExit(5)
    if retry and not started:
        logger.error("%s: no executable apply post-action to retry", spec_dir.name)
        explain_post_action(spec_dir, active["post_action"])
        raise SystemExit(5)
    finish_post_action(spec_dir, active, "succeeded" if started else "not_needed")
