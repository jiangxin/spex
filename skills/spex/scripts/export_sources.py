"""Select native Spex contents and normalize external inputs for export."""

from __future__ import annotations

import json
import math
import os
import posixpath
import re
import shutil
import stat
import tempfile
import unicodedata
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import quote

from artifact_links import is_external_reference, local_reference, validate_document_links
from artifact_markdown import (
    anchor_imported_sections,
    ensure_markdown_anchor,
    first_markdown_title,
    markdown_sections,
    rewrite_markdown_destinations,
)
from common import SpecMeta, atomic_write_json, local_iso_timestamp
from config import get_project_context
from spec_artifacts import (
    ASSETS_DIR,
    CREATE_PENDING,
    DEFAULT_MAIN,
    DESIGN_DIR,
    DESIGN_FORMAT,
    EXECUTIONS_DIR,
    META_FILE,
    MODIFY_PENDING,
    MODIFY_STAGE_PREFIX,
    TODO_FILE,
    TODO_LOCK,
    VERSIONS_DIR,
    Artifact,
    ArtifactError,
    locate_bundle_file,
    resolve_artifacts,
    validate_artifact_layout,
)
from spec_lock import LOCK_FILE
from spec_session import guard_spec, require_settled
from task_mode import TASK_MODES

EXPORT_PREFIX = "spex-export-"
EXPORT_MARKER = ".spex-export.json"
EXTERNAL_TASKS = ".spex-export-tasks"
TASK_CONTRACT_VERSION = 1
_INTERNAL_ROOTS = frozenset({
    CREATE_PENDING, EXECUTIONS_DIR, MODIFY_PENDING, TODO_LOCK, VERSIONS_DIR,
    EXPORT_MARKER, EXTERNAL_TASKS, "logs", "debug.log", "prompt.log",
})
_RESERVED_FIELDS = frozenset({
    "name", "topic", "description", "task_mode", "version", "artifacts", "multi_spec", "format",
    "workdir", "main_worktree", "spex_worktree", "workspace_bound", "use_git_worktree",
    "branch", "spex_branch", "remote_url", "project_name", "user_name", "user_email",
    "execution_bindings",
    "task",
})

_REQUIRED_METADATA = {
    "user_name": 'Set Git identity with git config user.name "Your Name".',
    "user_email": 'Set Git identity with git config user.email "you@example.com".',
    "project_name": 'Run from the intended Git workspace and set git config project.name "name" '
                    'if the repository name cannot be resolved.',
    "branch": "Switch to a branch or pass --branch <baseline-branch> when preparing the export.",
}


def _validate_export_metadata(data, *, source, correction):
    errors = [
        f"{key} must be a non-empty string. {hint}"
        for key, hint in _REQUIRED_METADATA.items()
        if not isinstance(data.get(key), str) or not data[key].strip()
    ]
    if data.get("task_mode") not in TASK_MODES:
        errors.append("task_mode must be explicitly set to software or general.")
    if errors:
        raise ArtifactError(f"{source}: {' '.join(errors)} {correction}")


def load_export_metadata(directory):
    path, _ = locate_bundle_file(directory, PurePosixPath(META_FILE))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ArtifactError(f"{path}: correct the metadata to valid UTF-8 JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ArtifactError(f"{path}: expected a JSON object")
    _validate_export_metadata(
        data, source=path,
        correction="Correct these fields in the source meta.json before publishing, "
                   "or re-prepare an external candidate with --task-mode.",
    )
    return SpecMeta.from_dict(data)


def is_internal_export_path(path: PurePosixPath) -> bool:
    root = path.parts[0].casefold()
    return (
        root in _INTERNAL_ROOTS
        or root.startswith((MODIFY_STAGE_PREFIX, "review-step-", f".{TODO_LOCK}."))
        or any(part.casefold() == ".git" or part.casefold().endswith((".tmp", ".lock"))
               for part in path.parts)
    )


@contextmanager
def open_native_candidate(directory: Path):
    """Read a Spex directory while its published inputs are protected by a shared lock."""
    with guard_spec(directory, require_idle=True):
        meta = load_export_metadata(directory)
        if os.path.lexists(directory / TODO_LOCK):
            raise ArtifactError(f"{directory / TODO_LOCK}: unfinished TODO transaction")
        require_settled(directory)
        artifacts = resolve_artifacts(directory, meta.artifacts)
        validate_artifact_layout(directory, artifacts, meta.format)
        yield meta


def _relative(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if (not path.parts or path.is_absolute() or PureWindowsPath(value).drive
            or ".." in path.parts or re.search(r"[\\\x00-\x1f\x7f]", value)):
        raise ArtifactError(f"{value!r}: expected a source-relative path")
    if path.parts[0].casefold() == META_FILE:
        raise ArtifactError(f"{value!r}: conflicts with generated {META_FILE}")
    return path


def _regular_files(root: Path, path: PurePosixPath):
    """Yield a selected file or recursively expand a selected directory."""
    item = root
    for part in path.parts:
        item /= part
        if item.is_symlink():
            raise ArtifactError(f"{item}: symbolic link is not supported")
    mode = item.lstat().st_mode
    if stat.S_ISREG(mode):
        yield path
    elif stat.S_ISDIR(mode):
        for child in sorted(item.iterdir()):
            yield from _regular_files(root, _relative((path / child.name).as_posix()))
    else:
        raise ArtifactError(f"{item}: expected a regular file or directory")


def _validate_external_sources(root, sources):
    """Reject native and staged inputs before normalization loses their provenance."""
    directories = {parent for source in sources for parent in (root / source).parents}
    for directory in directories:
        if directory.name.casefold().startswith(MODIFY_STAGE_PREFIX):
            raise ArtifactError(f"{directory}: unpublished modify candidate")
        if any(os.path.lexists(directory / marker) for marker in (META_FILE, LOCK_FILE)):
            raise ArtifactError(f"{directory}: export a native specification with --candidate")


def _read_text(root: Path, path: PurePosixPath, extensions: set[str]) -> str:
    if path.suffix not in extensions:
        raise ArtifactError(f"{path}: expected {', '.join(sorted(extensions))}")
    file, _ = locate_bundle_file(root, path)
    return file.read_text(encoding="utf-8")


def _parse_fields(fields: Iterable[str]) -> dict:
    extras = {}
    for entry in fields:
        key, separator, value = entry.partition("=")
        if not separator or not key or key in extras or key in _RESERVED_FIELDS:
            raise ArtifactError(f"{key!r}: invalid, duplicate, or reserved metadata field")
        extras[key] = _parse_json(value)
    return extras


def _parse_json(text: str):
    def invalid_constant(value):
        raise ArtifactError(f"Invalid JSON constant: {value}")

    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            raise ArtifactError(f"JSON number out of range: {value}")
        return number

    return json.loads(text, parse_constant=invalid_constant, parse_float=finite_float)


def _check_collisions(mapping: dict[PurePosixPath, PurePosixPath]) -> None:
    entries = {}
    for source, path in sorted(mapping.items()):
        # Python 3.9 does not support slicing path.parents directly.
        for part in (path, *tuple(path.parents)[:-1]):
            key = unicodedata.normalize("NFC", part.as_posix()).casefold()
            previous = entries.get(key)
            if previous is None:
                entries[key] = (part, source, path)
                continue
            original, other_source, other_path = previous
            if original != part or part == path or original == other_path:
                raise ArtifactError(
                    f"Conflicting export paths: {other_source} -> {other_path} "
                    f"and {source} -> {path}"
                )


def _bundle_path(source: PurePosixPath, spec_root: PurePosixPath, category: str) -> PurePosixPath:
    relative = source.relative_to(spec_root) if spec_root in source.parents else source
    return PurePosixPath(category) / relative


def _remap_destination(reference: str, source: PurePosixPath, target: PurePosixPath, mapping):
    if is_external_reference(reference):
        return None
    base, hashmark, fragment = reference.partition("#")
    path, question, query = base.partition("?")
    try:
        resolved, _ = local_reference(path, source=source.as_posix())
        mapped = mapping[resolved]
    except (KeyError, ValueError) as exc:
        raise ArtifactError(f"{source}: unresolved local link {reference!r}") from exc
    suffix = question + query + hashmark + fragment
    if not path:
        return suffix
    return quote(posixpath.relpath(mapped, target.parent), safe="/") + suffix


def _remap_prose_reference(reference, source, target, documents):
    try:
        resolved, _ = local_reference(reference, source=source.as_posix())
    except ValueError:
        return None
    if resolved not in documents or resolved == source:
        return None
    mapped = documents[resolved]
    destination = quote(posixpath.relpath(mapped, target.parent), safe="/")
    label = re.sub(r"([\\\[\]])", r"\\\1", mapped.name)
    return f"[{label}]({destination})"


def _normalize_bundle(root, directory, main, documents, assets, meta):
    overrides = meta.get("output_path_overrides", {})
    if not isinstance(overrides, dict) or any(
        not isinstance(path, str) or not path.strip() or re.search(r"[`\x00-\x1f\x7f]", path)
        for entry in overrides.items() for path in entry
    ):
        raise ArtifactError("output_path_overrides must map plain path strings to path strings")
    spec_root = main.parent
    mapping = {source: _bundle_path(source, spec_root, ASSETS_DIR) for source in sorted(assets)}
    manifest = [DEFAULT_MAIN]
    for source in sorted(set(documents) - {main}):
        target = _bundle_path(source, spec_root, DESIGN_DIR)
        mapping[source] = target
        manifest.append(Artifact(target.as_posix(), "supporting", "design", "markdown"))
    mapping[main] = PurePosixPath(DEFAULT_MAIN.path)
    document_mapping = {source: mapping[source] for source in {main, *documents}}
    _check_collisions(mapping)
    main_content = _read_text(root, main, {".md"})
    sections = markdown_sections(main_content, DEFAULT_MAIN.path)
    index_anchor = "spex-export-files"
    while index_anchor in sections:
        index_anchor += "-index"
    source_layout = "Paths and directory trees in the imported text describe the source layout."
    document_labels = {}
    for source, target in mapping.items():
        if is_internal_export_path(target):
            raise ArtifactError(f"{source}: maps to filtered export path {target}")
        file = directory / target
        file.parent.mkdir(parents=True, exist_ok=True)
        if target.parts[0] == ASSETS_DIR:
            shutil.copyfile(root / source, file)
        else:
            content = main_content if source == main else _read_text(root, source, {".md"})
            if source != main:
                label = first_markdown_title(content) or source.as_posix()
                document_labels[target.as_posix()] = re.sub(r"([\\\[\]])", r"\\\1", label)
            normalized = rewrite_markdown_destinations(
                content, lambda link: _remap_destination(link, source, target, mapping),
                prose_reference=lambda reference: _remap_prose_reference(
                    reference, source, target, document_mapping,
                ),
            )
            if source == main:
                normalized = ensure_markdown_anchor(normalized, target.as_posix())
                links = "\n".join(
                    f"- [{document_labels[item.path]}]({quote(item.path, safe='/')})"
                    f" → `{item.path}`"
                    for item in manifest[1:]
                )
                files = [f"- Main specification → `{target}`", f"- Task file → `{meta['task']}`"]
                if links:
                    files.append(links)
                files.extend(f"- Attachment → `{mapping[path]}`" for path in sorted(assets))
                normalized = (
                    normalized.rstrip() + f'\n\n<a id="{index_anchor}"></a>\n'
                    f"## Exported files\n\n{source_layout}\n\n" + "\n".join(files) + "\n"
                )
            else:
                index_link = posixpath.relpath(DEFAULT_MAIN.path, target.parent)
                normalized = (
                    normalized.rstrip() + f"\n\n> {source_layout} "
                    f"See [exported files]({index_link}#{index_anchor}) for bundle paths.\n"
                )
            if source == main and overrides:
                paths = "\n".join(f"- `{old}` → `{new}`" for old, new in overrides.items())
                normalized = (
                    normalized.rstrip()
                    + "\n\n## Implementation output paths\n\n"
                    "Use the replacement paths below for implementation. Resolve relative "
                    "paths from the target workspace root. Earlier sections may record "
                    "paths from the original project.\n\n"
                    + paths + "\n"
                )
            normalized = anchor_imported_sections(normalized, target.as_posix())
            file.write_text(normalized, encoding="utf-8")
    meta["artifacts"] = [asdict(item) for item in manifest]
    artifacts = resolve_artifacts(directory, meta["artifacts"])
    validate_artifact_layout(directory, artifacts, meta["format"])
    validate_document_links(directory, artifacts)
    atomic_write_json(directory / META_FILE, meta)


def prepare_external(
    source_dir: Path, *, name: str, spec: str, description: str = "", task: str | None = None,
    documents: Iterable[str] = (), assets: Iterable[str] = (),
    fields: Iterable[str] = (), task_mode: str, branch: str | None = None,
) -> Path:
    """Build a portable Spex directory ready for publication."""
    if not name or name in (".", "..") or re.search(r"[/\\:\x00-\x1f\x7f]", name):
        raise ArtifactError(f"{name!r}: expected a single specification directory name")
    root = Path(source_dir)
    if any(parent.is_symlink() for parent in (root, *root.parents)) or not root.is_dir():
        raise ArtifactError(f"{root}: expected a regular source directory without symbolic links")
    root = root.resolve()
    main = _relative(spec)
    supporting = [_relative(entry) for entry in documents]
    attachments = {file for entry in assets for file in _regular_files(root, _relative(entry))}
    relative_task = _relative(task) if task is not None else None
    sources = {main, *supporting, *attachments}
    if relative_task is not None:
        sources.add(relative_task)
    _validate_external_sources(root, sources)
    if attachments & {main, *supporting}:
        raise ArtifactError("A file cannot be selected as both a document and an attachment")
    task_bytes = None
    marker = {
        "spec_name": name, "task": TODO_FILE, "task_status": "missing", "task_source": "",
        "todo_digest": None, "task_contract": TASK_CONTRACT_VERSION,
    }
    if relative_task is not None:
        task_source, _ = locate_bundle_file(root, relative_task)
        task_bytes = task_source.read_bytes()
        marker["task_source"] = relative_task.as_posix()
        from todo_helper import validate_supplied_todo

        try:
            validate_supplied_todo(task_bytes)
        except ArtifactError as exc:
            marker.update(task_status="invalid", task_diagnostic=str(exc))
        else:
            target = (PurePosixPath(TODO_FILE) if relative_task.name == TODO_FILE
                      else PurePosixPath("tasks") / relative_task.name)
            if is_internal_export_path(target):
                raise ArtifactError(f"{task}: task file name conflicts with a filtered export path")
            marker.update(task_status="valid", task=target.as_posix())
            del marker["todo_digest"]
            del marker["task_contract"]
    ctx = get_project_context()
    if branch is None and not ctx.branch:
        reason = "detached HEAD" if ctx.top_workdir else "outside a Git worktree"
        raise ArtifactError(f"{ctx.cwd}: cannot resolve branch ({reason}). "
                            f"{_REQUIRED_METADATA['branch']}")
    project = {
        "user_name": ctx.user_name, "user_email": ctx.user_email,
        "project_name": ctx.project_name, "remote_url": ctx.remote_url,
        "branch": ctx.branch if branch is None else branch.strip(),
    }
    _validate_export_metadata(
        {**project, "task_mode": task_mode}, source=ctx.cwd,
        correction="Run export --prepare again with --task-mode software or general.",
    )
    meta = SpecMeta(
        name=name, description=description, task_mode=task_mode, multi_spec=True,
        format=DESIGN_FORMAT, created_at=local_iso_timestamp(), extras=_parse_fields(fields),
        **project,
    ).to_dict()
    meta["task"] = marker["task"]
    container = Path(tempfile.mkdtemp(prefix=EXPORT_PREFIX)).resolve()
    directory = container / name
    try:
        directory.mkdir()
        _normalize_bundle(root, directory, main, supporting, attachments, meta)
        if task_bytes is not None:
            target_file = directory / (
                marker["task"] if marker["task_status"] == "valid" else EXTERNAL_TASKS
            )
            target_file.parent.mkdir(parents=True, exist_ok=True)
            target_file.write_bytes(task_bytes)
        atomic_write_json(directory / EXPORT_MARKER, marker)
    except BaseException:
        shutil.rmtree(container)
        raise
    return directory
