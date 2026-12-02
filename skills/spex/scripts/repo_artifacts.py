"""Resolve portable specification references into a bound Git tree."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from spec_artifacts import ArtifactError

REPO_REFERENCE_PREFIX = "spex-repo:/"
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


@dataclass(frozen=True)
class RepositoryArtifact:
    path: str
    fragment: str
    commit_oid: str
    content: bytes


def decode_uri_component(value: str) -> str:
    """Decode a URI component with strict percent and UTF-8 validation."""
    if re.search(r"%(?![0-9a-fA-F]{2})", value):
        raise ValueError("invalid percent escape")
    return unquote(value, errors="strict")


def parse_repo_reference(reference: str) -> tuple[str, str]:
    """Decode a repository URI without treating encoded separators as path structure."""
    try:
        if not reference.startswith(REPO_REFERENCE_PREFIX):
            raise ValueError("expected spex-repo:/")
        raw_path, _, raw_fragment = reference[len(REPO_REFERENCE_PREFIX):].partition("#")
        if "?" in raw_path:
            raise ValueError("query parameters are unsupported")
        parts = [decode_uri_component(segment) for segment in raw_path.split("/")]
        for part in parts:
            if part in ("", ".", "..") or re.search(r"[/\\\x00-\x1f\x7f]", part):
                raise ValueError("expected unambiguous repository-relative path components")
        return "/".join(parts), decode_uri_component(raw_fragment)
    except ValueError as exc:
        raise ArtifactError(f"{reference}: {exc}") from exc


def bound_git_environment() -> dict[str, str]:
    """Remove repository-local overrides while keeping user Git configuration."""
    overrides = {
        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CEILING_DIRECTORIES",
        "GIT_COMMON_DIR", "GIT_CONFIG", "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS",
        "GIT_DIR", "GIT_DISCOVERY_ACROSS_FILESYSTEM", "GIT_GRAFT_FILE",
        "GIT_IMPLICIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_NAMESPACE",
        "GIT_NO_REPLACE_OBJECTS", "GIT_OBJECT_DIRECTORY", "GIT_PREFIX",
        "GIT_REPLACE_REF_BASE", "GIT_SHALLOW_FILE", "GIT_WORK_TREE",
    }
    return {name: value for name, value in os.environ.items() if name not in overrides}


def bound_repository_worktree(meta: dict, project, spec_dir: Path | None = None) -> Path | None:
    """Select the recorded checkout or the invoking checkout for an unbound spec."""
    location = meta.get("spex_worktree") or meta.get("workdir")
    if not project.is_related_to(meta):
        return None
    if not location and not meta.get("workspace_bound") and meta.get("project_name"):
        return project.top_workdir
    if not location:
        if any(meta.get(key) for key in (
            "main_worktree", "remote_url", "workspace_bound", "pending_workspace_binding",
        )):
            return None
        if spec_dir is not None and project.top_workdir is not None:
            root = project.top_workdir.resolve()
            if spec_dir.resolve().is_relative_to(root):
                return root
        return None
    if not isinstance(location, str):
        return None
    path = Path(location)
    return path.resolve() if path.is_absolute() else None


def _git(worktree: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "--no-replace-objects", "--literal-pathspecs", *args],
        cwd=worktree, env=bound_git_environment(), check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ).stdout


def pin_repository_head(worktree: Path) -> str:
    """Pin the full commit OID of the bound worktree's current HEAD."""
    try:
        actual_root = Path(os.fsdecode(_git(worktree, "rev-parse", "--show-toplevel").strip()))
        if worktree.resolve() != actual_root.resolve():
            raise ValueError("bound checkout is not a Git worktree root")
        return _git(worktree, "rev-parse", "--verify", "HEAD^{commit}").strip().decode("ascii")
    except (OSError, subprocess.CalledProcessError, ValueError) as exc:
        raise ArtifactError(f"{worktree}: cannot pin repository HEAD: {exc}") from exc


def _tree_entry(worktree: Path, oid: str, path: str) -> bytes:
    raw = _git(worktree, "ls-tree", "-z", oid, "--", path)
    fields, sep, name = raw.rstrip(b"\0").partition(b"\t")
    if not sep or name != os.fsencode(path):
        raise ValueError(f"target is missing from commit {oid}")
    mode, kind, blob_oid = fields.split()
    if mode not in (b"100644", b"100755") or kind != b"blob":
        raise ValueError(f"target in commit {oid} is not a regular file")
    return _git(worktree, "cat-file", "blob", blob_oid.decode("ascii"))


def resolve_repo_reference(
    reference: str, worktree: Path | str | None, *, commit_oid: str | None = None,
) -> RepositoryArtifact:
    """Read the regular Git blob selected by a repository URI at HEAD or a pinned OID."""
    path, fragment = parse_repo_reference(reference)
    revision = commit_oid if commit_oid is not None else "HEAD"
    if not worktree:
        raise ArtifactError(
            f"{reference}: no bound Git checkout. For a legacy spec in shared or external "
            "storage without project identity, verify its repository and add project_name "
            "to meta.json. Include remote_url if available."
        )
    if commit_oid is not None and not _OID.fullmatch(commit_oid):
        raise ArtifactError(f"{reference}: expected a full Git commit OID, got {commit_oid!r}")
    try:
        root = Path(worktree).resolve()
        actual_root = Path(os.fsdecode(_git(root, "rev-parse", "--show-toplevel").rstrip(b"\n")))
        if root != actual_root.resolve():
            raise ValueError(f"bound checkout is not a Git worktree root: {root}")
        oid = _git(root, "rev-parse", "--verify", f"{revision}^{{commit}}").strip().decode("ascii")
        if commit_oid is not None and oid != commit_oid:
            raise ValueError(f"{commit_oid} does not name a commit")
        return RepositoryArtifact(path, fragment, oid, _tree_entry(root, oid, path))
    except subprocess.CalledProcessError as exc:
        diagnostic = os.fsdecode(exc.stderr).strip()
        raise ArtifactError(f"{reference}: cannot resolve {revision}: {diagnostic}") from exc
    except (OSError, ValueError) as exc:
        raise ArtifactError(f"{reference}: {exc}") from exc
