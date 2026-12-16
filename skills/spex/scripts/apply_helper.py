"""Helper utilities for applying specs."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

from acceptance import validate_acceptance_evidence
from apply_session import guard_apply, mark_step_completed, verify_task
from cli import ArgumentParser, nonempty_spec_name
from common import (
    DEFAULT_SPEX_BRANCH_PREFIX,
    SpecMeta,
    logger,
    strip_date_prefix,
)
from task_mode import GENERAL

# ---------------------------------------------------------------------------
# Dirty detection (apply.md Phase 4 six-step algorithm)
# ---------------------------------------------------------------------------


def strip_porcelain_quotes(path: str) -> str:
    """Strip surrounding double quotes from a porcelain path token."""
    if len(path) >= 2 and path.startswith('"') and path.endswith('"'):
        return path[1:-1]
    return path


def parse_porcelain_paths(line: str) -> list[str]:
    """Extract path(s) from one ``git status --porcelain`` line.

    Status is the first two characters; paths follow the separating space.
    Renames/copies yield both sides of `` -> ``. Surrounding quotes are
    stripped from each path.
    """
    if not line:
        return []
    # Porcelain: XY + space + path info (XY may include spaces rarely;
    # standard format is always two status chars then a space).
    if len(line) < 4 or line[2] != " ":
        # Malformed / unexpected — treat remainder after optional status.
        rest = line[3:] if len(line) > 3 else line
    else:
        rest = line[3:]
    if " -> " in rest:
        left, right = rest.split(" -> ", 1)
        return [strip_porcelain_quotes(left), strip_porcelain_quotes(right)]
    return [strip_porcelain_quotes(rest)]


def resolve_repo_path(path: str, toplevel: str) -> str:
    """Resolve a porcelain path to absolute using the git toplevel."""
    p = Path(path)
    if p.is_absolute():
        return str(p)
    return str(Path(toplevel) / path)


def is_under_spex_root(abs_path: str, spex_root: str) -> bool:
    """True iff ``abs_path`` equals ``spex_root`` or is under it as a directory.

    Uses a directory boundary (``spex_root + '/'``), never a bare string
    prefix — so ``.spex.toml`` is not treated as under ``.spex``.
    """
    return abs_path == spex_root or abs_path.startswith(spex_root + "/")


def compute_dirty_from_porcelain(
    porcelain_text: str,
    spex_root: str,
    toplevel: str,
) -> tuple[bool, list[str]]:
    """Apply Phase 4 dirty algorithm to porcelain output.

    Steps:
      1–2. Parse each line; rename → both path sides; strip quotes
      3. Resolve each path to absolute via ``toplevel``
      4–5. Drop a line only if every path is under ``spex_root``
      6. dirty iff any line remains

    Returns ``(dirty, paths)`` where ``paths`` are absolute paths from
    remaining lines that are **not** under ``spex_root`` (excl. spex_root).
    """
    dirty_paths: list[str] = []
    for raw in porcelain_text.splitlines():
        if not raw:
            continue
        rel_paths = parse_porcelain_paths(raw)
        if not rel_paths:
            continue
        abs_paths = [resolve_repo_path(p, toplevel) for p in rel_paths]
        if all(is_under_spex_root(p, spex_root) for p in abs_paths):
            continue
        for p in abs_paths:
            if not is_under_spex_root(p, spex_root):
                dirty_paths.append(p)
    return (bool(dirty_paths), dirty_paths)


def collect_dirty(
    spex_root: str,
    cwd: str | Path | None = None,
) -> tuple[bool, list[str], str]:
    """Run git status and compute dirty state.

    Returns ``(dirty, paths, spex_root)``. Raises
    ``subprocess.CalledProcessError`` on git failure.
    """
    spex_root_abs = str(Path(spex_root))
    if not Path(spex_root_abs).is_absolute():
        spex_root_abs = str(Path(spex_root_abs).resolve())

    toplevel = subprocess.check_output(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=cwd,
        text=True,
        stderr=subprocess.PIPE,
    ).strip()
    porcelain = subprocess.check_output(
        ["git", "status", "--porcelain"],
        cwd=cwd,
        text=True,
        stderr=subprocess.PIPE,
    )
    dirty, paths = compute_dirty_from_porcelain(
        porcelain, spex_root_abs, toplevel,
    )
    return dirty, paths, spex_root_abs


def _extract_spec_name_for_branch(spec_dir: Path, meta) -> str:
    """Get the spec name to use for branch naming."""
    return meta.name or spec_dir.name


def resolve_apply_git_cwd(
    meta: SpecMeta | None,
    fallback: str | Path | None,
    *,
    active=None,
) -> str | Path | None:
    """Resolve the published binding or the checkout saved by a legacy session."""
    from apply_binding import WORKSPACE_BOUND

    if meta and meta.spex_worktree:
        return meta.spex_worktree
    if active and not (meta and meta.extras.get(WORKSPACE_BOUND)):
        checkout = (active.get("git") or {}).get("worktree")
        if checkout:
            return checkout
    if meta and meta.workdir:
        return meta.workdir
    return fallback


def _branch_candidates(spec_dir: Path, meta: SpecMeta) -> list[str]:
    """Return spex branch name candidates (short name, then full)."""
    spec_name = _extract_spec_name_for_branch(spec_dir, meta)
    short_name = strip_date_prefix(spec_name)
    return [
        f"{DEFAULT_SPEX_BRANCH_PREFIX}{short_name}",
        f"{DEFAULT_SPEX_BRANCH_PREFIX}{spec_name}",
    ]


def _resolve_branch_base(meta: SpecMeta, cwd: str | Path | None) -> str | None:
    """Resolve create-from base branch; None means current HEAD."""
    from branch import branch_exists

    base = meta.branch or "main"
    if not branch_exists(base, cwd):
        logger.warning(
            "Base branch '%s' does not exist; creating from current HEAD.",
            base,
        )
        return None
    return base


def _persist_spex_branch_meta(
    spec_dir: Path,
    meta: SpecMeta,
    spex_branch: str,
    *,
    spex_worktree: str | None = None,
) -> None:
    """Write spex_branch (and optional spex_worktree) to meta.json."""
    import common

    meta.spex_branch = spex_branch
    if spex_worktree is not None:
        meta.spex_worktree = spex_worktree
    common.atomic_write_json(spec_dir / "meta.json", meta.to_dict())


def _set_spex_branch_description(
    branch: str,
    spec_dir: Path,
    cwd: str | Path | None,
) -> None:
    """Best-effort set git branch description from the spec."""
    import common
    from branch import set_branch_description

    description = common.get_spec_description(spec_dir)
    if not description:
        return
    try:
        set_branch_description(branch, description, cwd)
    except subprocess.CalledProcessError:
        pass


def _ensure_on_branch(branch: str, cwd: str | Path | None) -> None:
    """Switch ``cwd`` to ``branch`` if not already there (handles detached)."""
    from branch import branch_exists, get_current_branch, switch_branch

    try:
        current = get_current_branch(cwd)
    except RuntimeError:
        # Detached HEAD (e.g. review agent ran `git checkout <sha>`).
        current = None
    if current == branch:
        return
    if not branch_exists(branch, cwd):
        logger.error(
            f"Error: spex_branch '{branch}' defined in meta.json "
            f"does not exist.",
        )
        sys.exit(1)
    try:
        switch_branch(branch, cwd)
    except subprocess.CalledProcessError as e:
        logger.error(
            f"Error: failed to switch to '{branch}': "
            f"{e.stderr.strip() or e}",
        )
        sys.exit(1)
    if current is None:
        logger.info(f"Re-attached detached HEAD to branch '{branch}'.")
    else:
        logger.info(f"Switched to branch '{branch}'.")


def _prepare_worktree_path(
    path: Path,
    main: str | Path,
    entries: list[dict[str, str]],
) -> bool:
    """Prepare the target path and report whether removal was attempted."""
    import shutil

    from worktree import is_registered_worktree, list_worktrees, remove_worktree

    # An existing path may have been registered since planning began.
    exists = path.exists()
    if exists:
        entries = list_worktrees(cwd=main)
    registered = is_registered_worktree(path, entries=entries)
    if registered:
        try:
            remove_worktree(path, force=True, cwd=main, entries=entries)
        except subprocess.CalledProcessError as e:
            logger.error("Error: failed to remove worktree '%s': %s", path,
                         (e.stderr or str(e)).strip())
            sys.exit(1)
    elif exists:
        shutil.rmtree(path)
    return registered


def _validate_apply_worktree(
    spec_dir: Path,
    meta: SpecMeta,
    cwd: str | Path | None,
) -> None:
    """Create or reuse a linked worktree; never in-place switch on main."""
    from branch import branch_exists
    from worktree import (
        add_worktree,
        find_worktree_for_branch,
        is_registered_worktree,
        list_worktrees,
        resolve_spex_worktree_path,
    )

    main = meta.main_worktree or cwd
    if not main:
        logger.error(
            "Error: cannot resolve main worktree for spex worktree mode.",
        )
        sys.exit(1)
    main = Path(main)
    entries = list_worktrees(cwd=main)

    spex_branch = meta.spex_branch
    if spex_branch and meta.spex_worktree:
        if is_registered_worktree(meta.spex_worktree, entries=entries):
            _ensure_on_branch(spex_branch, meta.spex_worktree)
            logger.info(
                "Reusing spex worktree '%s' for branch '%s'.",
                meta.spex_worktree,
                spex_branch,
            )
            return

    if spex_branch:
        found = find_worktree_for_branch(spex_branch, entries=entries)
        if found is not None:
            path_str = str(found.resolve())
            _persist_spex_branch_meta(
                spec_dir, meta, spex_branch, spex_worktree=path_str,
            )
            _ensure_on_branch(spex_branch, path_str)
            logger.info(
                "Reusing existing worktree '%s' for branch '%s'.",
                path_str,
                spex_branch,
            )
            return
        if not branch_exists(spex_branch, cwd=main):
            logger.error(
                f"Error: spex_branch '{spex_branch}' defined in meta.json "
                f"does not exist.",
            )
            sys.exit(1)
        target = resolve_spex_worktree_path(main, spec_dir.name)
        if meta.spex_worktree:
            stale = Path(meta.spex_worktree)
            if stale.resolve() != target.resolve():
                target = stale
        _prepare_worktree_path(target, main, entries)
        try:
            add_worktree(target, spex_branch, cwd=main)
        except subprocess.CalledProcessError as e:
            logger.error(
                "Error: failed to add worktree for '%s': %s",
                spex_branch,
                (e.stderr or str(e)).strip(),
            )
            sys.exit(1)
        path_str = str(target.resolve())
        _persist_spex_branch_meta(
            spec_dir, meta, spex_branch, spex_worktree=path_str,
        )
        logger.info(
            "Created worktree '%s' for branch '%s'.",
            path_str,
            spex_branch,
        )
        return

    base = _resolve_branch_base(meta, main)
    candidates = _branch_candidates(spec_dir, meta)
    created_branch = None
    target = resolve_spex_worktree_path(main, spec_dir.name)
    if _prepare_worktree_path(target, main, entries):
        entries = list_worktrees(cwd=main)

    for candidate in candidates:
        if branch_exists(candidate, cwd=main):
            found = find_worktree_for_branch(candidate, entries=entries)
            if found is not None:
                path_str = str(found.resolve())
                _persist_spex_branch_meta(
                    spec_dir, meta, candidate, spex_worktree=path_str,
                )
                _ensure_on_branch(candidate, path_str)
                logger.info(
                    "Reusing worktree '%s' for existing branch '%s'.",
                    path_str,
                    candidate,
                )
                return
            try:
                add_worktree(target, candidate, cwd=main)
            except subprocess.CalledProcessError:
                entries = list_worktrees(cwd=main)
                continue
            created_branch = candidate
            break
        try:
            add_worktree(target, candidate, base=base, cwd=main)
            created_branch = candidate
            break
        except subprocess.CalledProcessError:
            entries = list_worktrees(cwd=main)
            continue

    if created_branch is None:
        logger.error(
            f"Error: failed to create worktree/branch. "
            f"Tried: {', '.join(candidates)}",
        )
        sys.exit(1)

    path_str = str(target.resolve())
    _set_spex_branch_description(created_branch, spec_dir, main)
    _persist_spex_branch_meta(
        spec_dir, meta, created_branch, spex_worktree=path_str,
    )
    logger.info(
        "Created worktree '%s' and branch '%s'.",
        path_str,
        created_branch,
    )


def _validate_apply_inplace(
    spec_dir: Path,
    meta: SpecMeta,
    cwd: str | Path | None,
) -> None:
    """In-place switch/create on ``cwd`` (legacy path; never sets spex_worktree)."""
    from branch import branch_exists, create_and_switch_branch

    spex_branch = meta.spex_branch
    if spex_branch:
        _ensure_on_branch(spex_branch, cwd)
        return

    base = _resolve_branch_base(meta, cwd)
    candidates = _branch_candidates(spec_dir, meta)

    created_branch = None
    for candidate in candidates:
        if branch_exists(candidate, cwd):
            created_branch = candidate
            break
        try:
            create_and_switch_branch(candidate, cwd, base=base)
            created_branch = candidate
            break
        except subprocess.CalledProcessError:
            continue

    if created_branch is None:
        logger.error(
            f"Error: failed to create branch. Tried: {', '.join(candidates)}",
        )
        sys.exit(1)

    # create_and_switch_branch already switches; no separate switch needed.
    _set_spex_branch_description(created_branch, spec_dir, cwd)
    _persist_spex_branch_meta(spec_dir, meta, created_branch)
    logger.info(f"Created and switched to branch '{created_branch}'.")


def validate_apply_branch(
    config: dict, spec_dir: Path, cwd: str | Path | None = None,
) -> None:
    """Perform branch setup for applying a spec.

    Steps:
    1. If all spec tasks are completed, error and exit.
    2. For a published binding, enforce its recorded branch in its workspace.
    3. For a legacy spec, skip branch setup if config disables it.
    4. If meta.use_git_worktree: create/reuse linked worktree; persist
       spex_branch + spex_worktree; do not in-place switch on main.
    5. Otherwise, if meta has spex_branch, ensure current branch
       matches; otherwise create spex/* branch and switch in-place.
       Never fill spex_worktree.
    """
    import common
    from apply_binding import WORKSPACE_BOUND

    if common.is_spec_completed(spec_dir):
        status = common.format_spec(spec_dir, verbose=2)
        logger.error(f"Error: spec is already completed.\n{status}")
        sys.exit(1)

    meta = common.load_meta(spec_dir) or SpecMeta()
    if meta.extras.get(WORKSPACE_BOUND):
        if meta.spex_branch:
            _ensure_on_branch(meta.spex_branch, meta.spex_worktree or meta.workdir)
        return
    if not bool(config["branch_management"]):
        return

    if meta.use_git_worktree:
        _validate_apply_worktree(spec_dir, meta, cwd)
        return
    _validate_apply_inplace(spec_dir, meta, cwd)


def _do_precheck(args):
    """Perform branch setup for applying a spec."""
    import common
    import config as cfg

    ctx = cfg.get_project_context()
    spec_dir = common.resolve_spec_dir(args.name)
    with guard_apply(spec_dir, write=True) as active:
        if active:
            if active.get("phase") not in ("selected", "precheck-validating"):
                sys.exit(f"{spec_dir}: branch setup cannot start in phase {active.get('phase')}")
        _precheck(spec_dir, ctx, args, active=active)


def has_execution_evidence(spec_dir, meta):
    """Recognize executed legacy specs independently of their creation paths."""
    from apply_binding import WORKSPACE_BOUND
    from common import load_todo, task_phase

    return bool(meta.extras.get(WORKSPACE_BOUND) or meta.spex_branch or meta.spex_worktree or any(
        task_phase(item) != "implement"
        for item in load_todo(spec_dir) or []
        if isinstance(item, dict)
    ))


def _display_remote(url):
    from config import remote_identity

    identity = remote_identity(url)
    return "/".join(identity) if identity else ("<local or unparsed>" if url else "<none>")


def _confirm_project_identity(spec_dir, meta, ctx, *, confirmed):
    from config import project_remote_urls, remote_matches

    if has_execution_evidence(spec_dir, meta):
        return
    names_differ = bool(meta.project_name and meta.project_name != ctx.project_name)
    legacy_path_differs = (
        not meta.project_name and not meta.remote_url and meta.workdir
        and not ctx.is_related_to(meta)
    )
    inspect_remotes = meta.remote_url or names_differ or legacy_path_differs
    urls = project_remote_urls(ctx) if inspect_remotes else []
    remotes_differ = bool(meta.remote_url and not any(
        remote_matches(meta.remote_url, candidate) for candidate in urls
    ))
    if not (names_differ or remotes_differ or legacy_path_differs):
        return
    logger.warning(
        "Project identity mismatch for %s. Expected project %r and remote %s; "
        "current workspace %s has project %r and remotes %s.",
        spec_dir.name, meta.project_name, _display_remote(meta.remote_url),
        ctx.top_workdir or ctx.cwd, ctx.project_name,
        ", ".join(_display_remote(url) for url in urls) or "<none>",
    )
    if confirmed:
        return
    if sys.stdin.isatty():
        logger.warning("Continue in this workspace? [y/N]")
        if sys.stdin.readline().strip().lower() in {"y", "yes"}:
            return
    sys.exit("Apply stopped before Git setup: project identity was not confirmed.")


def _prepare_workspace(spec_dir, meta, ctx, args):
    from apply_binding import (
        PENDING_BINDING,
        BindingError,
        finish_workspace,
        plan_workspace,
        require_workspace,
    )
    from common import atomic_write_json, is_spec_completed

    if is_spec_completed(spec_dir):
        raise BindingError(f"Spec {spec_dir.name} is already completed.")
    if has_execution_evidence(spec_dir, meta):
        if args.worktree and not meta.spex_worktree:
            raise BindingError("--worktree conflicts with the existing in-place apply.")
        require_workspace(meta.workdir, meta.main_worktree, meta.spex_worktree)
        cwd = meta.workdir or meta.main_worktree or ctx.top_workdir
        validate_apply_branch(ctx.config, spec_dir, cwd=cwd)
        return

    intent = meta.extras.get(PENDING_BINDING)
    if intent is None:
        _confirm_project_identity(spec_dir, meta, ctx, confirmed=args.confirm_project_mismatch)
        intent = plan_workspace(ctx, spec_dir, _branch_candidates(spec_dir, meta),
                                meta.branch or ctx.branch,
                                use_worktree=args.worktree or args.worktree_if_unbound)
        meta.extras[PENDING_BINDING] = intent
        atomic_write_json(spec_dir / "meta.json", meta.to_dict())
    finish_workspace(intent, meta, use_worktree=args.worktree)
    if meta.spex_branch:
        _set_spex_branch_description(meta.spex_branch, spec_dir, meta.workdir)
    atomic_write_json(spec_dir / "meta.json", meta.to_dict())


def _precheck(spec_dir, ctx, args, *, active=None):
    import common
    import config as cfg
    import hooks
    from apply_binding import BindingError
    from modify_session import guard_modify
    from published_revision import guard_create
    from spec_session import update_session

    try:
        guard_create(spec_dir)
        guard_modify(spec_dir)
    except ValueError as exc:
        sys.exit(str(exc))

    meta = common.load_meta(spec_dir) or SpecMeta()
    if active:
        update_session(spec_dir, active["owner"], phase="precheck-validating")

    try:
        _prepare_workspace(spec_dir, meta, ctx, args)
    except (BindingError, OSError) as exc:
        sys.exit(str(exc))

    meta = common.load_meta(spec_dir) or SpecMeta()
    git_cwd = resolve_apply_git_cwd(meta, ctx.top_workdir or ctx.cwd, active=active)
    if active:
        update_session(spec_dir, active["owner"], phase="precheck-hook-running")
    hooks.run_pre_action(
        "apply",
        {
            "source_branch": meta.spex_branch or "",
            "target_branch": meta.branch or "main",
        },
        workdir=git_cwd,
        spec_name=spec_dir.name,
    )
    coding_path = str(Path(git_cwd).resolve())
    spex_worktree = coding_path if meta.spex_worktree else ""
    if args.json or active:
        # Match a fresh config process in the caller's checkout after branch setup and hooks.
        cfg.clear_config_cache()
        spex_root = cfg.get_project_context(ctx.cwd).spex_root
        if active:
            update_session(spec_dir, active["owner"], phase="prechecked", spex_root=spex_root)
    if spex_worktree:
        logger.info("Coding path (spex worktree): %s", coding_path)
    if args.json or spex_worktree:
        result = {
            "spex_worktree": spex_worktree,
            "spex_branch": meta.spex_branch or "",
            "coding_path": coding_path,
        }
        if args.json:
            result["spex_root"] = spex_root
        print(json.dumps(result))


def cli_precheck(argv=None):
    """CLI: perform branch setup for applying a spec."""

    args = _build_parser().parse(["precheck"] + (argv or []))
    _do_precheck(args)


def _do_ensure_branch(args):
    """Re-attach to spex_branch without running apply hooks.

    Used after review/fix sub-agents that may have left detached HEAD
    via ``git checkout <sha>``.

    Before switching, refuse re-attach when detached HEAD is not an
    ancestor of ``spex_branch`` (would silently discard an amend).
    """
    import common
    import config as cfg
    ctx = cfg.get_project_context()
    spec_dir = common.resolve_spec_dir(args.name)
    with guard_apply(spec_dir, write=True) as active:
        _ensure_branch(spec_dir, ctx, active=active)


def _ensure_branch(spec_dir, ctx, *, active=None):
    import common
    from apply_binding import WORKSPACE_BOUND
    from branch import branch_exists, get_current_branch

    meta = common.load_meta(spec_dir) or SpecMeta()
    bound = meta.extras.get(WORKSPACE_BOUND)
    if bound and not meta.spex_branch:
        return
    cwd = resolve_apply_git_cwd(meta, ctx.top_workdir, active=active)
    # Worktree create/reuse still needs the main repo as fallback cwd.
    validate_cwd = ctx.top_workdir
    if meta.use_git_worktree:
        validate_cwd = ctx.top_workdir or meta.main_worktree or cwd
    else:
        validate_cwd = cwd

    # Guard only for ensure-branch (not precheck): refuse discarding
    # detached commits that are not ancestors of spex_branch.
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        cwd=cwd,
    )
    if head.returncode == 0:
        pre = head.stdout.strip()
        try:
            get_current_branch(cwd)
            detached = False
        except RuntimeError:
            detached = True
        if detached:
            spex_branch = meta.spex_branch
            if spex_branch and branch_exists(spex_branch, cwd):
                ancestor = subprocess.run(
                    [
                        "git",
                        "merge-base",
                        "--is-ancestor",
                        pre,
                        spex_branch,
                    ],
                    capture_output=True,
                    text=True,
                    cwd=cwd,
                )
                if ancestor.returncode != 0:
                    logger.error(
                        "Detached HEAD %s is not an ancestor of '%s'; "
                        "re-attaching would discard it. Recover with: "
                        "git branch -f %s %s",
                        pre,
                        spex_branch,
                        spex_branch,
                        pre,
                    )
                    sys.exit(1)

    validate_apply_branch(ctx.config, spec_dir, cwd=validate_cwd)


def cli_ensure_branch(argv=None):
    """CLI: ensure HEAD is on the spec's spex_branch."""

    args = _build_parser().parse(["ensure-branch"] + (argv or []))
    _do_ensure_branch(args)


def _do_post_action(args):
    from common import resolve_spec_dir

    spec_dir = resolve_spec_dir(args.name)
    with guard_apply(spec_dir, write=True) as active:
        if active:
            _recover_post_action(spec_dir, active, args)
        elif getattr(args, "confirm_succeeded", False) or getattr(args, "retry", False):
            sys.exit("Post-action recovery flags require an owned apply session")
        else:
            _run_post_action(spec_dir)


def _recover_post_action(spec_dir, active, args):
    from apply_recovery import verify_completed_step
    from apply_session import finish
    from apply_tail import execute_post_action, explain_post_action, finish_post_action
    from spec_artifacts import TODO_LOCK

    backup = spec_dir / TODO_LOCK
    if backup.exists() or backup.is_symlink():
        sys.exit(f"{spec_dir}: unfinished todo transaction at {backup}")
    try:
        _, remaining, _ = verify_completed_step(spec_dir, active)
    except (OSError, ValueError) as exc:
        sys.exit(f"{spec_dir}: {exc}")
    if remaining or active.get("phase") != "finalizing":
        sys.exit(f"{spec_dir}: post-action recovery requires completed todo and pending tail")
    state = active.get("post_action")
    if state in ("started", "failed") and args.confirm_succeeded:
        finish_post_action(spec_dir, active, "succeeded")
    elif state == "pending" and not (args.confirm_succeeded or args.retry):
        execute_post_action(spec_dir, active, _run_post_action)
    elif state in ("started", "failed") and args.retry:
        execute_post_action(spec_dir, active, _run_post_action, retry=True)
    else:
        explain_post_action(spec_dir, state)
        sys.exit(5)
    finish(spec_dir)


def _post_action_target(spec_dir):
    import common
    import config as cfg

    meta = common.load_meta(spec_dir)
    if meta is None or not meta.spex_branch:
        return "", "", None
    ctx = cfg.get_project_context()
    return meta.spex_branch, meta.branch or "main", resolve_apply_git_cwd(meta, ctx.top_workdir)


def has_apply_post_action(spec_dir):
    from hooks import has_post_action

    branch, _, workdir = _post_action_target(spec_dir)
    return bool(branch) and has_post_action(workdir)


def _run_post_action(spec_dir, *, before_execute=None, require_success=False):
    """Run post-action hook, and show hint."""
    import hooks
    from debug_log import emit_apply_anchor

    spex_branch, target, workdir = _post_action_target(spec_dir)
    if not spex_branch:
        return
    options = {}
    if before_execute is not None:
        options = {"before_execute": before_execute, "require_success": require_success}
    hook_found = hooks.run_post_action(
        "apply",
        {
            "source_branch": spex_branch,
            "target_branch": target,
        },
        workdir,
        spec_dir.name,
        **options,
    )

    emit_apply_anchor(spec_dir, "===== APPLY post-action ok =====")

    if not hook_found:
        logger.info(
            f"Development completed on spec branch {spex_branch}.\n"
            f"After local code review, run /spex merge to merge into\n"
            f"branch {target}, or create a pull request."
        )


def cli_post_action(argv=None):
    """CLI: run post-action hook, and show hint."""

    args = _build_parser().parse(["post-action"] + (argv or []))
    _do_post_action(args)


def _do_dirty(args):
    """Compute working-tree dirtiness excluding spex_root (Phase 4)."""
    import common
    import config as cfg

    ctx = cfg.get_project_context()
    if getattr(args, "spex_root", None):
        spex_root = str(Path(args.spex_root).expanduser().resolve())
    else:
        spex_root = ctx.spex_root
        if not spex_root:
            logger.error("Error: spex_root is not configured.")
            sys.exit(1)
        # Paths section is already absolute; normalize anyway.
        spex_root = str(Path(spex_root).expanduser().resolve())

    cwd = ctx.top_workdir or ctx.cwd
    name = getattr(args, "name", None)
    if name:
        spec_dir = common.resolve_spec_dir(name)
        with guard_apply(spec_dir) as active:
            meta = common.load_meta(spec_dir)
            cwd = resolve_apply_git_cwd(meta, cwd, active=active)
            if active and active.get("spex_root") and not getattr(args, "spex_root", None):
                spex_root = active["spex_root"]

    try:
        dirty, paths, spex_root_abs = collect_dirty(spex_root, cwd=cwd)
    except subprocess.CalledProcessError as e:
        err = (e.stderr or "").strip() if isinstance(e.stderr, str) else ""
        logger.error(
            "Error: git failed while checking dirty status%s",
            f": {err}" if err else "",
        )
        sys.exit(e.returncode or 1)

    payload = {
        "dirty": dirty,
        "paths": paths,
        "spex_root": spex_root_abs,
    }
    # Machine-default JSON (always). --json kept for SOP / discoverability.
    print(json.dumps(payload))


def cli_dirty(argv=None):
    """CLI: report dirty working tree excluding spex_root."""

    args = _build_parser().parse(["dirty"] + (argv or []))
    _do_dirty(args)


def _do_record_implementation(args):
    from common import resolve_spec_dir
    from spec_session import guard_spec_command

    spec_dir = resolve_spec_dir(args.name)
    with guard_spec_command(spec_dir, write=True, commands=("apply", "apply-one-step")) as lock:
        if not lock:
            sys.exit(f"{spec_dir}: an apply lock is required")
        try:
            result = _record_implementation(spec_dir, args)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            sys.exit(f"{spec_dir}: cannot record implementation: {exc}")
    print(json.dumps(result))


def _record_implementation(spec_dir, args):
    """Recheck the commit decision under the owner's write lock before staging."""
    from branch import get_current_branch
    from common import atomic_write_json, load_meta, local_iso_timestamp, task_phase
    from config import get_project_context
    from todo_helper import normalize_skip_commit, validate_todo

    backup = spec_dir / "todo.json.lock"
    if backup.exists() or backup.is_symlink():
        raise ValueError(f"unfinished todo transaction at {backup}")
    path = spec_dir / "todo.json"
    todo = validate_todo(path)
    if any("pending_action" in item for item in todo):
        raise ValueError("resolve pending_action first")
    task = next((item for item in todo if not item["completed_at"]), None)
    if not task or task["id"] != args.id or task_phase(task) == "review":
        raise ValueError("expected the first unfinished step without a commit")
    meta = load_meta(spec_dir)
    if not meta:
        raise ValueError("missing or invalid meta.json")
    if meta.task_mode == GENERAL:
        validate_acceptance_evidence(json.load(sys.stdin))
    ctx = get_project_context()
    if not ctx.spex_root:
        raise ValueError("spex_root is not configured")
    cwd = resolve_apply_git_cwd(meta, ctx.top_workdir or ctx.cwd)
    if meta.spex_branch and get_current_branch(cwd) != meta.spex_branch:
        raise ValueError("checkout is no longer on the spec branch")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=cwd, text=True).strip()
    if head != args.head:
        raise ValueError("HEAD changed during implementation")
    dirty, _, _ = collect_dirty(ctx.spex_root, cwd=cwd)
    skip = normalize_skip_commit(task.get("skip_commit"))
    if not dirty and (skip == "false" or task.get("implemented_at")):
        raise ValueError("commit required but the working tree is clean")
    if dirty and skip == "true":
        raise ValueError("skip_commit=true requires a clean working tree")
    if dirty and not task.get("implemented_at"):
        task["implemented_at"] = local_iso_timestamp()
        atomic_write_json(path, todo)
    return {
        "task_id": args.id, "skip_commit": not dirty,
        "implemented_at": task.get("implemented_at", ""),
    }


def _do_verify_handoff(args):
    """Validate evidence and the expected checkout for a general task."""
    from common import resolve_spec_dir

    spec_dir = resolve_spec_dir(args.name)
    with guard_apply(spec_dir) as active:
        verify_task(spec_dir, active, args.id)
        _verify_handoff(spec_dir, args, active=active)


def _verify_handoff(spec_dir, args, *, active=None):
    from branch import get_current_branch
    from common import load_meta, sha_from_commit_title
    from config import get_project_context
    from review_helper import review_completion_head, review_filename, sha_matches
    from todo_helper import normalize_skip_commit, validate_todo

    try:
        meta = load_meta(spec_dir)
        if meta is None or meta.task_mode != GENERAL:
            raise ValueError("verify-handoff requires a general-mode spec")
        todo = validate_todo(spec_dir / "todo.json")
        task = next((item for item in todo if not item["completed_at"]), None)
        if task is None or task["id"] != args.id:
            raise ValueError("handoff task is not the first unfinished step")
        skip_commit = normalize_skip_commit(task.get("skip_commit"))
        ctx = get_project_context()
        cwd = resolve_apply_git_cwd(meta, ctx.top_workdir or ctx.cwd, active=active)
        spex_root = (active or {}).get("spex_root") or ctx.spex_root
        if not spex_root:
            raise ValueError("spex_root is not configured")
        if meta.spex_branch and get_current_branch(cwd) != meta.spex_branch:
            raise ValueError("checkout is no longer on the spec branch")
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=cwd, text=True).strip()
        commit_title = ""
        if task["commit_title"]:
            if skip_commit == "true":
                raise ValueError("this general task cannot complete through the committed path")
            recorded = sha_from_commit_title(task["commit_title"])
            expected = review_completion_head(
                spec_dir / review_filename(args.id), recorded or "",
                review_enabled=ctx.config.get("step_review") is not False, general=True,
            )
            if not sha_matches(head, expected):
                raise ValueError("HEAD does not match the step's recorded commit")
            commit_title = subprocess.check_output(
                ["git", "log", "-1", "--format=%h: %s", head], cwd=cwd, text=True,
            ).strip()
        elif skip_commit == "false":
            raise ValueError("the general task requires a recorded commit")
        if head != args.head:
            raise ValueError("HEAD changed during general task execution")
        dirty, paths, _ = collect_dirty(spex_root, cwd=cwd)
        if dirty:
            raise ValueError(f"working tree changed outside spex_root: {', '.join(paths)}")
        evidence = validate_acceptance_evidence(json.load(sys.stdin))
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        logger.error("Error: invalid general task handoff: %s", exc)
        sys.exit(1)

    print(json.dumps({
        "task_id": args.id, "acceptance_evidence": evidence, "commit_title": commit_title,
    }))


def _complete_step_transaction(spec_dir, args, *, allow_implemented):
    """Commit one completion and return the snapshot captured under the lock."""
    from todo_helper import StaleBackupError, cmd_complete, cmd_transaction

    todo_path = spec_dir / "todo.json"
    backup = spec_dir / "todo.json.lock"
    name = shlex.quote(spec_dir.name)
    try:
        cmd_transaction(todo_path, "start")
    except StaleBackupError:
        logger.error("Recovery command: spex todo-helper transaction commit %s", name)
        raise
    except SystemExit:
        if backup.exists() or backup.is_symlink():
            logger.error("Existing backup: %s. Leave it for its transaction owner.", backup)
            for action in ("commit", "rollback"):
                logger.error("Recovery command: spex todo-helper transaction %s %s", action, name)
        raise

    try:
        data, changed = cmd_complete(
            todo_path, args, emit_done=False, allow_implemented=allow_implemented,
        )
        remaining = sum(not task["completed_at"] for task in data)
    except (SystemExit, OSError, ValueError) as exc:
        logger.error("Could not record step completion: %s", exc)
        _finish_step_transaction(todo_path, backup, name, "rollback", 4)
        sys.exit(1)

    # Replays leave the original todo byte-for-byte intact.
    action, exit_code = ("commit", 3) if changed else ("rollback", 4)
    _finish_step_transaction(
        todo_path, backup, name, action, exit_code,
        completion_id=args.id if allow_implemented and changed else None,
    )
    return changed, remaining


def _finish_step_transaction(todo_path, backup, name, action, exit_code, *, completion_id=None):
    from todo_helper import cmd_transaction

    try:
        cmd_transaction(todo_path, action, completion_id=completion_id)
    except (SystemExit, OSError, ValueError) as exc:
        logger.error("Todo transaction %s failed: %s", action, exc)
        logger.error("Todo transaction backup: %s", backup)
        logger.error("Recovery command: spex todo-helper transaction %s %s", action, name)
        if action == "commit":
            logger.error("Recovery alternative: spex todo-helper transaction rollback %s", name)
        sys.exit(exit_code)


def _do_complete_step(args):
    """Persist completion and report whether this invocation reached the tail."""
    from common import resolve_spec_dir
    spec_dir = resolve_spec_dir(args.name)
    with guard_apply(spec_dir, write=True) as active:
        verify_task(spec_dir, active, args.id)
        _complete_step(spec_dir, args, active)


def _do_commit_task(args):
    from apply_commit import commit_task
    from common import resolve_spec_dir

    spec_dir = resolve_spec_dir(args.name)
    with guard_apply(spec_dir, write=True) as active:
        verify_task(spec_dir, active, args.id)
        try:
            result = commit_task(spec_dir, active, args.id, sys.stdin.read())
        except (OSError, ValueError) as exc:
            sys.exit(f"{spec_dir}: {exc}")
        print(json.dumps(result))


def _do_recover_session(args):
    from apply_recovery import recover
    from common import resolve_spec_dir

    spec_dir = resolve_spec_dir(args.name)
    try:
        result = recover(
            spec_dir, abandon=args.subcmd == "abandon", confirm_stopped=args.confirm_stopped,
            owner_pid=getattr(args, "owner_pid", None),
        )
    except (OSError, ValueError, OverflowError) as exc:
        sys.exit(f"{spec_dir}: {exc}")
    print(json.dumps(result))


def _complete_step(spec_dir, args, active):
    from apply_session import verify_completion_tip
    from apply_tail import execute_post_action, explain_post_action
    from debug_log import emit_apply_task
    from spec_session import update_session

    if active:
        try:
            verify_completion_tip(spec_dir, active, args.id, args.commit_title)
        except (OSError, ValueError) as exc:
            sys.exit(f"{spec_dir}: {exc}")
        update_session(spec_dir, active["owner"], phase="completing", post_action=None)
    changed, remaining = _complete_step_transaction(spec_dir, args, allow_implemented=bool(active))
    finalization = "not_needed"
    if active and changed and remaining == 0:
        active = update_session(
            spec_dir, active["owner"], phase="finalizing", post_action="pending",
        )
        try:
            emit_apply_task(spec_dir, "done", id=args.id)
        except (OSError, KeyboardInterrupt):
            explain_post_action(spec_dir, "pending")
            sys.exit(5)
        execute_post_action(spec_dir, active, _run_post_action)
        finalization = "succeeded"
    elif remaining == 0:
        finalization = _finalize_completed_spec(spec_dir, args.id, changed)
    elif changed:
        emit_apply_task(spec_dir, "done", id=args.id)
        mark_step_completed(spec_dir, active)
    print(json.dumps({
        "completion": "completed" if changed else "already_completed",
        "remaining": remaining,
        "finalization": finalization,
    }))


def _finalize_completed_spec(spec_dir, step_id, changed):
    from debug_log import emit_apply_task

    if changed:
        try:
            emit_apply_task(spec_dir, "done", id=step_id)
            _run_post_action(spec_dir)
        except (Exception, KeyboardInterrupt) as exc:
            logger.error("Post-action failed for %s: %s", spec_dir.name, exc)
        else:
            return "succeeded"

    logger.warning("Todo completion for %s is saved. Post-action outcome is unknown.",
                   spec_dir.name)
    logger.warning("Recovery command: spex apply-helper post-action --name %s",
                   shlex.quote(spec_dir.name))
    if changed:
        sys.exit(5)
    return "unknown"


def _build_parser():
    """Build the top-level parser with subcommand sub-parsers."""
    parser = ArgumentParser(
        prog="spex apply-helper",
        description="Helper utilities for applying specs.",
    )
    subs = parser.add_subparsers(dest="subcmd", title="Subcommands")

    for action, help_text in (
        ("start-session", "Acquire ownership before applying a specification"),
        ("finish-session", "Release ownership after verified step completion"),
    ):
        command = subs.add_parser(action, help=help_text)
        command.add_argument("--name", required=True)
        if action == "start-session":
            command.add_argument("--owner-pid", type=int, help="Long-lived executor PID")

    for action, help_text in (
        ("resume", "Verify an interrupted apply and take over"),
        ("abandon", "Release a verified uncommitted apply"),
    ):
        command = subs.add_parser(action, help=help_text)
        command.add_argument("name", type=nonempty_spec_name, metavar="<spec-name>")
        command.add_argument(
            "--confirm-stopped", action="store_true",
            help="Confirm the prior executor stopped when it did not record a PID",
        )
        if action == "resume":
            command.add_argument("--owner-pid", type=int, help="New long-lived executor PID")

    p_precheck = subs.add_parser(
        "precheck",
        description=(
            "Validate branch setup for applying a spec."
        ),
        help="Validate branch setup for applying a spec",
    )
    p_precheck.add_argument(
        "--name", required=True, help="Spec name",
    )
    p_precheck.add_argument("--json", action="store_true", help="Report apply paths as JSON")
    workspace = p_precheck.add_mutually_exclusive_group()
    workspace.add_argument("--worktree", action="store_true", help="Bind a dedicated Git worktree")
    workspace.add_argument(
        "--worktree-if-unbound", action="store_true",
        help="Bind a dedicated Git worktree only when no execution or binding is recorded",
    )
    p_precheck.add_argument(
        "--confirm-project-mismatch", action="store_true",
        help="Continue after explicitly confirming the project identity mismatch",
    )

    p_ensure = subs.add_parser(
        "ensure-branch",
        description=(
            "Ensure HEAD is on the spec's spex_branch "
            "(re-attach if detached). Does not run apply hooks."
        ),
        help="Re-attach to spex_branch if detached",
    )
    p_ensure.add_argument(
        "--name", required=True, help="Spec name",
    )

    p_post = subs.add_parser(
        "post-action",
        description="Run post-action hook and show hint.",
        help="Run post-action hook and show hint",
    )
    p_post.add_argument(
        "--name", required=True, help="Spec name",
    )
    recovery = p_post.add_mutually_exclusive_group()
    recovery.add_argument("--confirm-succeeded", action="store_true")
    recovery.add_argument("--retry", action="store_true")

    p_dirty = subs.add_parser(
        "dirty",
        description=(
            "Report whether the working tree is dirty outside spex_root "
            "(apply.md Phase 4 algorithm)."
        ),
        help="Check dirty tree excluding spex_root",
    )
    p_dirty.add_argument(
        "--json",
        action="store_true",
        dest="json_mode",
        help="Output JSON (machine default; always emitted)",
    )
    p_dirty.add_argument(
        "--spex-root",
        dest="spex_root",
        default=None,
        help="Absolute or relative spex_root override",
    )
    p_dirty.add_argument(
        "--name",
        default=None,
        help="Spec name (prefer meta.spex_worktree as git cwd when set)",
    )

    p_record = subs.add_parser(
        "record-implementation", help="Check commit eligibility and record implementation",
        description="Run before staging. Supply general task evidence on stdin.",
    )
    p_record.add_argument("--name", required=True, help="Spec name")
    p_record.add_argument("--id", required=True, type=int, help="Current task ID")
    p_record.add_argument("--head", required=True, help="Full pre-implementation SHA")

    p_handoff = subs.add_parser("verify-handoff", help="Validate general task evidence from stdin")
    p_handoff.add_argument("--name", required=True, help="Spec name")
    p_handoff.add_argument("--id", required=True, type=int, help="Current task ID")
    p_handoff.add_argument("--head", required=True, help="Full SHA of the accepted checkout")

    p_commit = subs.add_parser("commit-task", help="Record intent and commit the owned task")
    p_commit.add_argument("--name", required=True, help="Spec name")
    p_commit.add_argument("--id", required=True, type=int, help="Current task ID")

    p_complete = subs.add_parser(
        "complete-step", help="Commit step completion and report remaining work",
    )
    p_complete.add_argument("--name", required=True, help="Spec name")
    p_complete.add_argument("--id", required=True, type=int, help="Current task ID")
    p_complete.add_argument("--commit-title", help="Title of the completed step's commit")
    p_complete.add_argument("--acceptance-evidence-stdin", action="store_true")

    return parser


def main(argv=None):
    """Parse args, route to subcommand."""

    parser = _build_parser()
    args = parser.parse(argv)

    if not args.subcmd:
        parser.print_help(sys.stderr)
        sys.exit(2)

    if args.subcmd == "precheck":
        _do_precheck(args)
    elif args.subcmd == "ensure-branch":
        _do_ensure_branch(args)
    elif args.subcmd == "post-action":
        _do_post_action(args)
    elif args.subcmd == "dirty":
        _do_dirty(args)
    elif args.subcmd == "record-implementation":
        _do_record_implementation(args)
    elif args.subcmd == "verify-handoff":
        _do_verify_handoff(args)
    elif args.subcmd == "complete-step":
        _do_complete_step(args)
    elif args.subcmd == "commit-task":
        _do_commit_task(args)
    elif args.subcmd in ("resume", "abandon"):
        _do_recover_session(args)
    elif args.subcmd in ("start-session", "finish-session"):
        import apply_session
        from common import resolve_spec_dir

        spec_dir = resolve_spec_dir(args.name)
        if args.subcmd == "start-session":
            try:
                print(json.dumps(apply_session.start(spec_dir, args.owner_pid)))
            except (OSError, ValueError, OverflowError) as exc:
                sys.exit(f"{spec_dir}: {exc}")
        else:
            apply_session.finish(spec_dir)
