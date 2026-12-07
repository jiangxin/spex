"""Validate reachable documents, images, and anchors in a specification."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit

from artifact_markdown import MarkdownLink, markdown_links, markdown_sections
from repo_artifacts import decode_uri_component, resolve_repo_reference
from spec_artifacts import (
    ASSETS_DIR,
    Artifact,
    ArtifactError,
    is_reserved_bundle_path,
    locate_bundle_file,
    read_artifact,
)

_URI_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def local_reference(
    reference: str, *, source: str = "", spec_dir: Path | None = None,
) -> tuple[PurePosixPath, str]:
    """Normalize a local destination against its source document or the bundle root."""
    raw_path, _, raw_fragment = reference.partition("#")
    if raw_path.startswith("/") or "?" in raw_path or _URI_SCHEME.match(raw_path):
        raise ValueError("expected a bundle-relative path without a query")
    fragment = decode_uri_component(raw_fragment)
    if not raw_path and source:
        return PurePosixPath(source), fragment
    parts = list(PurePosixPath(source).parent.parts) if source else []
    for raw in raw_path.split("/"):
        part = decode_uri_component(raw)
        if (not part or PureWindowsPath(part).drive or re.search(r"[/\\\x00-\x1f\x7f]", part)
                or (part in (".", "..") and raw != part)):
            raise ValueError("ambiguous path component")
        if part == "..":
            if not parts:
                raise ValueError("path escapes the specification bundle")
            parts.pop()
        elif part != ".":
            parts.append(part)
            if spec_dir is not None and spec_dir.joinpath(*parts).is_symlink():
                raise ValueError(f"symbolic link component {PurePosixPath(*parts)}")
    if not parts:
        raise ValueError("expected a bundle-relative file")
    return PurePosixPath(*parts), fragment


def _require_anchor(fragment: str, sections: dict) -> None:
    if fragment and fragment not in sections:
        raise ValueError(f"missing explicit anchor #{fragment}")


def _validate_local(spec_dir, source, link, sections):
    path_with_query, separator, fragment_text = link.destination.partition("#")
    reference = path_with_query.partition("?")[0] + separator + fragment_text
    path, fragment = local_reference(reference, source=source, spec_dir=spec_dir)
    if is_reserved_bundle_path(path, allow_assets=True):
        raise ValueError(f"reserved target path {path}")
    locate_bundle_file(spec_dir, path)
    if path.as_posix() not in sections:
        if not link.image and path.suffix.casefold() == ".md":
            raise ValueError(f"target document is not registered: {path}")
        if path.parts[0] != ASSETS_DIR:
            raise ValueError(f"local attachment must be under {ASSETS_DIR}/: {path}")
    if not link.image:
        _require_anchor(fragment, sections.get(path.as_posix(), {}))


def is_external_reference(reference: str) -> bool:
    """Identify external URLs separately from files and Spex repository references."""
    scheme = _URI_SCHEME.match(reference)
    if scheme:
        return len(scheme[0]) != 2 and scheme[0].lower() not in ("file:", "spex-repo:")
    if reference.startswith("//"):
        network_path = urlsplit(reference)
        if (network_path.hostname and not re.search(r"[\\\s\x00-\x1f\x7f]", network_path.netloc)):
            _ = network_path.port  # Validate an optional port before skipping the URL.
            return True
    return False


def _validate_link(spec_dir, source, link: MarkdownLink, sections, worktree, commit_oid):
    reference = link.destination
    if reference.lower().startswith("spex-repo:"):
        target = resolve_repo_reference(reference, worktree, commit_oid=commit_oid)
        if not link.image and target.fragment:
            if PurePosixPath(target.path).suffix.casefold() != ".md":
                raise ValueError(f"anchor requires a Markdown target: {target.path}")
            anchors = markdown_sections(target.content.decode("utf-8"), target.path)
            _require_anchor(target.fragment, anchors)
        return target.commit_oid
    if not is_external_reference(reference):
        _validate_local(spec_dir, source, link, sections)
    return commit_oid


def validate_document_links(
    spec_dir: Path, artifacts: tuple[Artifact, ...], *,
    worktree: Path | str | None = None, commit_oid: str | None = None,
) -> str | None:
    """Validate links from resolved artifacts, using one Git commit for all Git targets."""
    contents = {item.path: read_artifact(spec_dir, item) for item in artifacts}
    sections = {path: markdown_sections(content, path) for path, content in contents.items()}
    for source, content in contents.items():
        for link in markdown_links(content):
            try:
                commit_oid = _validate_link(spec_dir, source, link, sections, worktree, commit_oid)
            except (OSError, ValueError) as exc:
                raise ArtifactError(f"{source}: {link.destination!r}: {exc}") from exc
    return commit_oid
