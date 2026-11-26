"""Resolve registered Markdown documents within a specification bundle."""

from __future__ import annotations

import stat
from dataclasses import dataclass
from os import stat_result
from pathlib import Path, PurePosixPath, PureWindowsPath

META_FILE = "meta.json"
CREATE_PENDING = "create-pending.json"
EXECUTIONS_DIR = ".executions"
ASSETS_DIR = "assets"
TODO_FILE = "todo.json"
TODO_LOCK = f"{TODO_FILE}.lock"
MODIFY_PENDING = "modify-pending.json"
VERSIONS_DIR = "versions"
MODIFY_STAGE_PREFIX = ".modify-"
SESSION_FILE = ".spex-session.json"
RESERVED_ROOT_NAMES = frozenset({
    META_FILE, TODO_FILE, TODO_LOCK, CREATE_PENDING, MODIFY_PENDING, VERSIONS_DIR,
    SESSION_FILE, EXECUTIONS_DIR, ASSETS_DIR, "logs",
})


class ArtifactError(ValueError):
    """An artifact manifest entry or its file is invalid."""


@dataclass(frozen=True)
class Artifact:
    """A normalized manifest entry."""

    path: str
    role: str
    kind: str
    format: str


DEFAULT_MAIN = Artifact("spec.md", "main", "specification", "markdown")


def is_reserved_bundle_path(path: PurePosixPath, *, allow_assets: bool = False) -> bool:
    root = path.parts[0].casefold()
    reserved_root = root in RESERVED_ROOT_NAMES and not (allow_assets and root == ASSETS_DIR)
    return reserved_root or root.startswith((
        MODIFY_STAGE_PREFIX, f".{TODO_LOCK}.", "review-step-",
    )) or any(part.casefold() == ".git" or part.casefold().endswith((".lock", ".tmp"))
              for part in path.parts)


def _artifact_path(value):
    if not isinstance(value, str) or not value or "\\" in value or "\0" in value:
        raise ArtifactError(f"Invalid artifact path: {value!r}")
    path = PurePosixPath(value)
    if path.is_absolute() or PureWindowsPath(value).drive or ".." in path.parts:
        raise ArtifactError(f"Expected a bundle-relative artifact path: {value!r}")
    if not path.parts or value.endswith("/") or path.suffix != ".md":
        raise ArtifactError(f"Expected a Markdown artifact path: {value!r}")
    if is_reserved_bundle_path(path):
        raise ArtifactError(f"Reserved artifact path: {value!r}")
    return path.as_posix()


def _parse_entry(entry):
    if not isinstance(entry, dict):
        raise ArtifactError(f"Invalid artifact entry: {entry!r}")
    path = _artifact_path(entry.get("path"))
    role = entry.get("role", "supporting")
    kind = entry.get("kind")
    legacy = role == "supporting" and ("role" not in entry or "format" not in entry)
    format_ = entry.get("format", "markdown" if legacy else None)
    if role not in ("main", "supporting"):
        raise ArtifactError(f"{path}: invalid artifact role {role!r}")
    if not isinstance(kind, str) or not kind.strip():
        raise ArtifactError(f"{path}: expected a nonempty artifact kind")
    if format_ != "markdown":
        raise ArtifactError(f"{path}: unsupported artifact format {format_!r}")
    return Artifact(path, role, kind, format_), legacy


def locate_bundle_file(spec_dir: Path, relative: PurePosixPath) -> tuple[Path, stat_result]:
    """Locate a regular file from an already-normalized bundle-relative path."""
    if not relative.parts or relative.is_absolute() or ".." in relative.parts:
        raise ArtifactError(f"{relative}: expected a bundle-relative file")
    path = spec_dir
    try:
        for part in relative.parts:
            path /= part
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise ArtifactError(f"{relative}: symbolic link component {path}")
        if not stat.S_ISREG(info.st_mode):
            raise ArtifactError(f"{relative}: expected a regular file")
        return path, info
    except OSError as exc:
        raise ArtifactError(f"{relative}: cannot read bundle file: {exc}") from exc


def _locate_artifact(spec_dir: Path, artifact: Artifact) -> tuple[Path, stat_result]:
    return locate_bundle_file(spec_dir, PurePosixPath(_artifact_path(artifact.path)))


def _read_document(path: Path, artifact: Artifact) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise ArtifactError(f"{artifact.path}: cannot read UTF-8 document: {exc}") from exc


def read_artifact(spec_dir: Path, artifact: Artifact) -> str:
    """Read a regular UTF-8 document without following symlink components."""
    path, _ = _locate_artifact(spec_dir, artifact)
    return _read_document(path, artifact)


def manifest_entries(manifest: list) -> tuple[Artifact, ...]:
    """Normalize entries in main-first order without opening documents."""
    if not isinstance(manifest, list):
        raise ArtifactError("meta.json: artifacts must be an array")
    parsed = [_parse_entry(entry) for entry in manifest]
    mains = [artifact for artifact, _ in parsed if artifact.role == "main"]
    if len(mains) > 1:
        paths = ", ".join(artifact.path for artifact in mains)
        raise ArtifactError(f"Multiple main artifacts: {paths}")
    if not mains and any(not legacy for _, legacy in parsed):
        raise ArtifactError("meta.json: artifacts must designate one main document")
    artifacts = tuple(mains or [DEFAULT_MAIN]) + tuple(
        artifact for artifact, _ in parsed if artifact.role == "supporting"
    )
    paths = set()
    for artifact in artifacts:
        if artifact.path in paths:
            raise ArtifactError(f"Duplicate artifact path: {artifact.path}")
        paths.add(artifact.path)
    return artifacts


def resolve_artifacts(spec_dir: Path, manifest: list) -> tuple[Artifact, ...]:
    """Resolve and validate all Markdown documents in the manifest."""
    artifacts = manifest_entries(manifest)
    files = {}
    for artifact in artifacts:
        path, info = _locate_artifact(spec_dir, artifact)
        identity = (info.st_dev, info.st_ino)
        if identity in files:
            raise ArtifactError(
                f"Duplicate artifact path: {artifact.path} refers to {files[identity]}"
            )
        files[identity] = artifact.path
        _read_document(path, artifact)
    return artifacts


def read_main_artifact(spec_dir: Path, manifest: list) -> str | None:
    """Read the main document, allowing a missing implicit document in legacy stubs."""
    main, *_ = manifest_entries(manifest)
    try:
        return read_artifact(spec_dir, main)
    except ArtifactError as exc:
        if manifest == [] and isinstance(exc.__cause__, FileNotFoundError):
            return None
        raise
