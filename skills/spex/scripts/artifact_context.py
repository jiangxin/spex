"""Build reference-scoped artifact context for Spex prompts."""

from __future__ import annotations

from dataclasses import dataclass
from html import escape
from pathlib import Path
from urllib.parse import quote

from artifact_links import is_external_reference, local_reference
from artifact_markdown import markdown_links, markdown_sections
from common import escape_xml_text
from repo_artifacts import resolve_repo_reference
from spec_artifacts import (
    DEFAULT_MAIN,
    Artifact,
    ArtifactError,
    manifest_entries,
    read_artifact,
    read_main_artifact,
)

DEFAULT_ARTIFACT_CONTEXT_BYTES = 12_288
TASK_ARTIFACT_CONTEXT_BYTES = 4_096


@dataclass(frozen=True)
class ArtifactContext:
    artifact_index: str
    artifact_context: str
    omitted: tuple[str, ...]
    scoped: bool = False
    binary: tuple[str, ...] = ()


def task_artifact_references(
    spec_dir: Path, artifacts: tuple[Artifact, ...], details: str, *, source: str = "task details",
) -> tuple[tuple[str, str, str], ...]:
    """Resolve task Markdown destinations relative to the bundle, in deterministic order."""
    paths = {item.path for item in artifacts}
    references = {}
    for link in markdown_links(details):
        reference = link.destination
        if link.image or not reference:
            continue
        try:
            if is_external_reference(reference):
                continue
            origin = artifacts[0].path if reference.startswith("#") else ""
            path, fragment = local_reference(reference, source=origin, spec_dir=spec_dir)
            if path.as_posix() not in paths:
                raise ValueError(f"target document is not registered: {path}")
            references.setdefault((path.as_posix(), fragment), reference)
        except (OSError, ValueError) as exc:
            raise ArtifactError(f"{source}: {reference!r}: {exc}") from exc
    return tuple(
        (path, fragment, reference) for (path, fragment), reference in sorted(references.items())
    )


def _reference_content(spec_dir, artifacts, references, source):
    docs = {item.path: item for item in artifacts}
    contents = {}
    sections = {}
    for path, fragment, reference in references:
        encoded_path = quote(path)
        label = f"{encoded_path}#{fragment}" if fragment else encoded_path
        try:
            if path not in contents:
                contents[path] = read_artifact(spec_dir, docs[path])
            if fragment:
                if path not in sections:
                    sections[path] = markdown_sections(contents[path], path)
                if fragment not in sections[path]:
                    raise ArtifactError(f"missing explicit anchor #{fragment}")
                yield label, sections[path][fragment]
            else:
                yield label, contents[path]
        except ArtifactError as exc:
            raise ArtifactError(f"{source}: {reference!r}: {exc}") from exc


def task_design_sections(spec_dir, artifacts, details, *, source):
    """Return the original paths and bodies in the task's reference scope."""
    references = task_artifact_references(spec_dir, artifacts, details, source=source)
    if not references:
        return tuple((item.path, "", read_artifact(spec_dir, item)) for item in artifacts)
    return tuple(
        (path, fragment, body)
        for (path, fragment, _), (_, body) in zip(
            references, _reference_content(spec_dir, artifacts, references, source),
        )
    )


def validate_task_references(
    spec_dir: Path, manifest: list, tasks: list[dict], *, current_only: bool = False,
) -> None:
    """Verify every referenced section before a task plan is persisted."""
    artifacts = manifest_entries(manifest)
    for index, task in enumerate(tasks, 1):
        if current_only and (task.get("completed_at") or task.get("commit_title")):
            continue
        source = f"step-{index}/{len(tasks)}"
        validate_task_reference(spec_dir, artifacts, task, source=source)


def validate_task_reference(spec_dir, artifacts, task, *, source):
    """Verify one task against the artifacts selected for its execution."""
    details = task.get("details") or ""
    if not isinstance(details, str):
        raise ArtifactError(f"{source}: details must be Markdown text")
    references = task_artifact_references(spec_dir, artifacts, details, source=source)
    for _ in _reference_content(spec_dir, artifacts, references, source):
        pass


def append_missing_artifact_context(
    rendered: str, metadata: dict, *, include_main: bool = False,
) -> str:
    """Preserve artifact data when a template omits its context variables."""
    fields = {
        "artifact_index": "artifact-index", "artifact_context": "artifact-context",
        "artifact_recovery": "artifact-recovery",
    }
    if include_main:
        fields = {"spec_content": "specification", **fields}
    for field, tag in fields.items():
        content = metadata.get(field) or ""
        if content and content.rstrip() not in rendered:
            rendered = f"{rendered.rstrip()}\n\n<{tag}>\n{content.rstrip()}\n</{tag}>"
    return rendered


def _fit_context(blocks, budget, source):
    included, omitted = [], []
    remaining = budget - sum(min(kept[0], dropped[0]) for _, kept, dropped in blocks)
    if remaining < 0:
        labels = ", ".join(label for label, _, _ in blocks)
        raise ArtifactError(f"{source}: artifact paths exceed prompt budget: {labels}")
    for label, kept, dropped in blocks:
        extra = max(0, kept[0] - dropped[0])
        if extra <= remaining:
            remaining -= extra
            included.append(kept[1])
        else:
            omitted.append(label)
            included.append(dropped[1])
    return "".join(included), tuple(omitted)


def _context_blocks(content):
    for label, body in content:
        reference = escape(label, quote=True)
        if body is None:
            full = f'<artifact ref="{reference}">Binary repository file.</artifact>\n'
            size = len(full.encode("utf-8"))
            yield label, (size, full), (size, full)
            continue
        full = f'<artifact ref="{reference}">\n{escape_xml_text(body)}\n</artifact>\n'
        omission = f'<omitted ref="{reference}">Read this source before proceeding.</omitted>\n'
        yield label, (len(full.encode("utf-8")), full), (len(omission.encode("utf-8")), omission)


def _repository_target(reference, worktree, oid, require_pin):
    if require_pin and not oid:
        raise ArtifactError(f"{reference}: historical snapshot has no pinned Git commit")
    return resolve_repo_reference(reference, worktree, commit_oid=oid)


def _repository_text(target, reference):
    try:
        text = target.content.decode("utf-8")
    except UnicodeError as exc:
        if not target.fragment:
            return None
        raise ArtifactError(f"{reference}: {exc}") from exc
    if not target.fragment:
        return None if "\0" in text else text
    sections = markdown_sections(text, target.path)
    if target.fragment not in sections:
        raise ArtifactError(f"{reference}: missing explicit anchor #{target.fragment}")
    return sections[target.fragment]


def read_artifact_source(
    spec_dir, manifest, reference, *, worktree=None, commit_oid=None, require_pin=False, raw=False,
):
    """Read an exact registered document section or a file from the bound Git tree."""
    if reference.lower().startswith("spex-repo:"):
        target = _repository_target(reference, worktree, commit_oid, require_pin)
        if raw and not target.fragment:
            return target.content
        if not raw:
            text = _repository_text(target, reference)
            if text is not None:
                return text
            raise ArtifactError(f"{reference}: binary repository file; read with --raw")
    if raw:
        raise ArtifactError("--raw requires a repository file reference without an anchor")
    path, fragment = local_reference(reference, spec_dir=spec_dir)
    artifacts = manifest_entries(manifest)
    if str(path) not in {item.path for item in artifacts}:
        raise ArtifactError(f"{reference}: target document is not registered")
    return next(_reference_content(
        spec_dir, artifacts, [(str(path), fragment, reference)], "task source",
    ))[1]


def _repository_context(sections, worktree, oid, require_pin):
    references = sorted({
        link.destination
        for body, definitions in sections
        for link in markdown_links(body, definition_source=definitions)
        if not link.image and link.destination.lower().startswith("spex-repo:")
    })
    for reference in references:
        target = _repository_target(reference, worktree, oid, require_pin)
        oid = target.commit_oid
        yield reference, _repository_text(target, reference)


def _selected_sections(spec_dir, manifest, artifacts, references, content):
    if not content:
        yield read_main_artifact(spec_dir, manifest) or "", None
        return
    by_path = {item.path: item for item in artifacts}
    definitions = {}
    for (path, fragment, _), (_, body) in zip(references, content):
        if fragment and path not in definitions:
            definitions[path] = read_artifact(spec_dir, by_path[path])
        yield body, definitions.get(path)


def build_artifact_context(
    spec_dir: Path, manifest: list, *, details: str | None = None,
    source: str = "task details", max_bytes: int = DEFAULT_ARTIFACT_CONTEXT_BYTES,
    repository: tuple[Path | None, str | None] | None = None,
    require_repository_pin: bool = False,
) -> ArtifactContext:
    """Render index and bounded design excerpts, or supporting documents during planning."""
    artifacts = manifest_entries(manifest)
    supporting = sorted(artifacts[1:], key=lambda item: item.path)
    index = "".join(
        f'<artifact path="{escape(item.path)}" role="{item.role}" kind="{escape(item.kind)}" />\n'
        for item in (artifacts[0], *supporting)
    ) if supporting or artifacts[0].path != DEFAULT_MAIN.path else ""
    references = (
        tuple((item.path, "", item.path) for item in supporting) if details is None
        else task_artifact_references(spec_dir, artifacts, details, source=source)
    )
    budget = max_bytes - len(index.encode("utf-8"))
    if budget < 0:
        paths = ", ".join(item.path for item in (artifacts[0], *supporting))
        raise ArtifactError(f"{source}: artifact index exceeds prompt budget: {paths}")
    content = list(_reference_content(spec_dir, artifacts, references, source))
    if repository is not None:
        selected = _selected_sections(spec_dir, manifest, artifacts, references, content)
        content.extend(_repository_context(selected, *repository, require_repository_pin))
    blocks = list(_context_blocks(content))
    context, omitted = _fit_context(blocks, budget, source)
    binary = tuple(label for label, body in content if body is None)
    scoped = details is not None and bool(references)
    return ArtifactContext(index, context, omitted, scoped, binary)
