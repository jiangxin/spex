"""Run apply hooks under the spec lock, keeping unresolved attempts on the task."""

import hooks
import pending_action
from common import first_unfinished, load_meta, load_todo
from spec_session import guard_spec


def pre_action(spec_dir, meta, workdir):
    """Start a fresh precheck only for a nonempty, unfinished plan."""
    with guard_spec(spec_dir, write=True, commands=("apply", "apply-one-step")) as lock:
        if not lock:
            raise ValueError("an apply lock is required")
        task = first_unfinished(load_todo(spec_dir))
        if task:
            _execute(spec_dir, task["id"], "pre-action", None, meta=meta, workdir=workdir)


def recover_hook(spec_dir, kind, *, confirm_succeeded=False, retry=False, abandon=False):
    """Resume an unstarted hook. A started hook requires explicit operator evidence."""
    with guard_spec(spec_dir, write=True, commands=("apply", "apply-one-step")):
        pending = pending_action.inspect_action(spec_dir)
        if kind not in ("pre-action", "post-action") or not pending or pending[1]["kind"] != kind:
            raise ValueError(f"{spec_dir}: no matching pending hook for {kind}")
        step, action = pending
        context = f"{spec_dir}/todo.json step {step} {kind}"
        if abandon:
            raise ValueError(f"{context}: cannot abandon a pending hook")
        if action["started"]:
            if confirm_succeeded == retry:
                raise ValueError(
                    f"{context}: verify external effects before --confirm-succeeded "
                    "or authorize --retry only if the attempt had no effect"
                )
            if confirm_succeeded:
                pending_action.resolve_action(spec_dir, step, action)
                return
        elif confirm_succeeded or retry:
            raise ValueError(f"{context}: hook has not started")
        _execute(spec_dir, step, kind, action, retry=retry)


def _execute(spec_dir, step, kind, action, *, retry=False, meta=None, workdir=None):
    from apply_helper import _run_post_action, resolve_apply_git_cwd

    started = None

    def before_execute():
        nonlocal started
        expected = action or pending_action.begin_action(spec_dir, step)
        started = pending_action.authorize_attempt(spec_dir, step, expected, retry=retry)

    if kind == "post-action":
        _run_post_action(spec_dir, before_execute=before_execute, require_success=True)
    else:
        if meta is None:
            meta = load_meta(spec_dir)
            workdir = resolve_apply_git_cwd(meta, None)
            if not workdir:
                raise ValueError(f"{spec_dir}: missing apply workspace")
        hooks.run_pre_action(
            "apply",
            {"source_branch": meta.spex_branch or "", "target_branch": meta.branch or "main"},
            workdir=workdir, spec_name=spec_dir.name, before_execute=before_execute,
        )
    if started:
        pending_action.resolve_action(spec_dir, step, started)
    elif action:
        raise ValueError(f"{spec_dir}: restore the pending {kind} hook before continuing")
