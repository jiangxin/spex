"""Prepare Git resources for a first apply without adopting unrelated branches."""

from __future__ import annotations

import subprocess
from pathlib import Path
from uuid import uuid4

from branch import branch_exists, switch_branch
from common import same_path
from worktree import add_worktree, find_worktree_for_branch

PENDING_BINDING = "pending_workspace_binding"
WORKSPACE_BOUND = "workspace_bound"


class BindingError(ValueError):
    """The requested binding could not be prepared safely."""


def plan_workspace(ctx, spec_dir, candidates, base, *, use_worktree):
    from worktree import resolve_spex_worktree_path

    workdir = ctx.top_workdir or ctx.cwd
    main = ctx.main_worktree
    manage_branch = bool(main and ctx.config["branch_management"])
    if use_worktree and not manage_branch:
        raise BindingError("--worktree requires a Git repository with branch management enabled.")
    branch, commit = plan_branch(candidates, base, workdir) if manage_branch else ("", "")
    target = resolve_spex_worktree_path(main, spec_dir.name) if use_worktree else ""
    return {
        "workdir": str(workdir), "main_worktree": str(main or ""),
        "directory": _directory_identity(workdir),
        "git_directory": _git_directory(workdir) if main else None,
        "branch": branch, "commit": commit, "spex_worktree": str(target),
        "token": uuid4().hex,
    }


def finish_workspace(intent, meta, *, use_worktree):
    workdir = Path(intent["workdir"])
    target = intent["spex_worktree"]
    if use_worktree and not target:
        raise BindingError("--worktree conflicts with the pending in-place apply.")
    if _directory_identity(workdir) != intent["directory"] or (
        intent["main_worktree"] and _git_directory(workdir) != intent["git_directory"]
    ):
        raise BindingError(f"Pending workspace {workdir} changed; inspect it before retrying.")
    require_workspace(intent["main_worktree"])
    if intent["branch"]:
        prepare_branch(workdir, intent["branch"], intent["commit"], intent["token"],
                       Path(target) if target else None)
    meta.workdir = str(workdir)
    meta.main_worktree = intent["main_worktree"]
    meta.spex_branch = intent["branch"]
    meta.spex_worktree = target
    meta.use_git_worktree = bool(target)
    del meta.extras[PENDING_BINDING]
    meta.extras[WORKSPACE_BOUND] = True


def require_workspace(*paths):
    for value in paths:
        if value and not Path(value).is_dir():
            raise BindingError(f"Apply workspace {value} is unavailable; restore it before retry.")


def _directory_identity(path):
    require_workspace(path)
    stat = path.stat()
    return [stat.st_dev, stat.st_ino]


def _git_directory(path):
    try:
        git_dir = Path(_git(path, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        return _directory_identity(git_dir)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise BindingError(f"Cannot verify the Git repository at {path}.") from exc


def plan_branch(candidates: list[str], base: str, cwd: Path) -> tuple[str, str]:
    """Choose an unused branch name and pin its starting commit."""
    branch = next((name for name in candidates if not branch_exists(name, cwd)), "")
    if not branch:
        raise BindingError(f"All Spex branch candidates already exist: {', '.join(candidates)}")
    target = f"refs/heads/{base}" if base else "HEAD"
    try:
        commit = _git(cwd, "rev-parse", "--verify", f"{target}^{{commit}}")
    except subprocess.CalledProcessError as exc:
        raise BindingError(f"Cannot resolve apply base {base or 'HEAD'!r} in {cwd}.") from exc
    return branch, commit


def prepare_branch(cwd: Path, branch: str, commit: str, token: str, worktree: Path | None) -> None:
    """Prepare or resume the branch identified by a persisted binding intent."""
    ref = f"refs/heads/{branch}"
    marker = f"spex apply binding {token}"
    try:
        if not branch_exists(branch, cwd):
            _git(cwd, "update-ref", "--create-reflog", "-m", marker, ref, commit, "0" * len(commit))
        latest = _git(cwd, "reflog", "show", "-1", "--format=%H %gs", ref)
        if latest != f"{commit} {marker}" or _git(cwd, "rev-parse", "--verify", ref) != commit:
            raise BindingError(f"Branch {branch!r} in {cwd} does not belong to this apply.")
        if worktree is None:
            switch_branch(branch, cwd)
        else:
            _prepare_worktree(cwd, branch, commit, worktree)
    except subprocess.CalledProcessError as exc:
        details = (exc.stderr or str(exc)).strip()
        raise BindingError(f"Cannot prepare branch {branch!r} in {cwd}: {details}") from exc


def _prepare_worktree(cwd: Path, branch: str, commit: str, target: Path) -> None:
    existing = find_worktree_for_branch(branch, cwd=cwd)
    if existing is not None:
        if target.is_dir() and not target.is_symlink() and same_path(str(existing), str(target)):
            actual = _git(target, "rev-parse", "--show-toplevel")
            target_git = _git(target, "rev-parse", "--path-format=absolute", "--git-common-dir")
            source_git = _git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
            if same_path(actual, str(target)) and same_path(target_git, source_git):
                _verify_recovered_checkout(target, commit)
                return
        raise BindingError(f"Branch {branch!r} is registered at {existing}, expected {target}.")
    if target.exists() or target.is_symlink():
        raise BindingError(f"Cannot create apply worktree: {target} already exists.")
    add_worktree(target, branch, cwd=cwd)


def _verify_recovered_checkout(target: Path, commit: str) -> None:
    staged = _git(target, "diff", "--cached", "--name-only", commit, "--")
    unstaged = _git(target, "diff", "--name-only", "--")
    if staged or unstaged:
        raise BindingError(
            f"Apply worktree {target} does not match the planned commit {commit}. "
            "Inspect the index and tracked files before retrying."
        )


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True,
    ).stdout.strip()
