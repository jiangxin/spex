#!/usr/bin/env python3
"""Shared utilities for the Spex skill."""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import shutil
import string
import sys
from dataclasses import dataclass, field, fields
from datetime import datetime
from pathlib import Path

import step_timing
from config import (
    clear_config_cache,
    generate_default_toml,
    get_project_storage,
    safe_update_toml,
)
from spec_artifacts import META_FILE as META_FILE
from spec_artifacts import TODO_FILE as TODO_FILE
from spec_artifacts import ArtifactError, read_main_artifact
from task_mode import SOFTWARE, TaskModeError, validate_task_mode

logger = logging.getLogger("spex")


def validate_implemented_at(stamp):
    """Accept an empty marker or a timezone-aware ISO timestamp on Python 3.9+."""
    if stamp == "":
        return
    if not isinstance(stamp, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:[0-5]\d)", stamp,
    ):
        raise ValueError("implemented_at requires an ISO timestamp with timezone")
    try:
        datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("invalid implemented_at date or time") from exc


def first_unfinished(todo):
    return next((item for item in todo or [] if not item.get("completed_at")), None)


def task_phase(item):
    """Resolve progress in durable order, including legacy todo entries."""
    validate_implemented_at(item.get("implemented_at", ""))
    if item.get("completed_at"):
        return "completed"
    if (item.get("commit_title") or "").strip():
        return "review"
    return "commit" if item.get("implemented_at") else "implement"


def setup_logging(verbose=False):
    """Configure logging to stderr with message-only format."""
    level = logging.DEBUG if verbose else logging.INFO
    handler = logging.StreamHandler()  # defaults to stderr
    handler.setFormatter(logging.Formatter("%(message)s"))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)
    return handler


DEFAULT_SPEX_BRANCH_PREFIX = "spex/"
TEMPLATE_DIR = "templates"
EXAMPLES_TEMPLATE_DIR = "examples"

ICON_COMPLETED = "✅"
ICON_IN_PROGRESS = "\U0001f527"
ICON_ARCHIVED = "\U0001f4e6"

# Field names for SpecMeta serialization order.
_SPEC_META_FIELD_ORDER = [
    "name", "project_name", "workdir", "main_worktree", "remote_url", "branch",
    "user_name", "user_email", "created_at", "prompts", "description",
    "spex_branch", "use_git_worktree", "spex_worktree", "task_mode", "version", "artifacts",
    "multi_spec", "format",
]


@dataclass
class SpecMeta:
    """Typed representation of a spec's meta.json."""

    name: str = ""
    workdir: str = ""
    main_worktree: str = ""
    remote_url: str = ""
    branch: str = ""
    user_name: str = ""
    user_email: str = ""
    created_at: str = ""
    prompts: list = field(default_factory=list)
    description: str = ""
    spex_branch: str = ""
    use_git_worktree: bool | None = None
    spex_worktree: str = ""
    extras: dict = field(default_factory=dict)
    task_mode: str = SOFTWARE
    version: int = 1
    artifacts: list = field(default_factory=list)
    multi_spec: bool | None = None
    format: int | None = None
    project_name: str = ""

    def __post_init__(self):
        validate_task_mode(self.task_mode)

    @classmethod
    def from_dict(cls, data: dict) -> SpecMeta:
        """Create a SpecMeta from a dict, capturing unknown keys in extras.

        Accepts legacy "topic" key as an alias for "name".
        """
        known = {f.name for f in fields(cls)} - {"extras"}
        mapped = {}
        extras = {}
        for k, v in data.items():
            if k == "topic":
                mapped["name"] = v
            elif k in known:
                mapped[k] = v
            else:
                extras[k] = v
        if (mapped.get("workdir") or mapped.get("main_worktree")) and not extras.get(
            "workspace_bound"
        ):
            mapped.setdefault("use_git_worktree", False)
        return cls(**mapped, extras=extras)

    def to_dict(self) -> dict:
        """Serialize to dict in fixed order, omitting empty optional fields."""
        result: dict = {}
        for key in _SPEC_META_FIELD_ORDER:
            value = getattr(self, key)
            if key in (
                "description", "project_name", "workdir", "main_worktree", "spex_branch",
                "spex_worktree",
            ) and not value:
                continue
            if key == "artifacts" and value == []:
                continue
            if key in ("multi_spec", "format", "use_git_worktree") and value is None:
                continue
            result[key] = value
        result.update(self.extras)
        return result


def normalize_prompt_entry(entry):
    """Normalize a prompt entry to a structured dict.

    If *entry* is a plain string (old format), returns ``{"text": entry}``.
    Otherwise returns *entry* as-is (already structured).
    """
    if isinstance(entry, str):
        return {"text": entry}
    return entry


@dataclass
class Spec:
    """In-memory representation of a spec for display."""

    name: str
    path: Path
    meta: SpecMeta
    done: int = 0
    total: int = 0
    archived: bool = False

    @classmethod
    def from_dir(cls, spec_dir: Path, *, archived: bool = False) -> Spec | None:
        """Create a Spec from a spec directory.

        Returns None if meta.json is missing or invalid.
        """
        try:
            meta = load_meta(spec_dir)
        except TaskModeError as exc:
            logger.warning("%s", exc)
            return None
        if meta is None:
            return None
        todo = load_todo(spec_dir)
        done, total = _todo_counts(todo)
        return cls(
            name=spec_dir.name,
            path=spec_dir,
            meta=meta,
            done=done,
            total=total,
            archived=archived,
        )

    @property
    def workdir(self) -> str:
        """Delegate to meta.workdir."""
        return self.meta.workdir

    @property
    def main_worktree(self) -> str:
        return self.meta.main_worktree

    @property
    def remote_url(self) -> str:
        return self.meta.remote_url

    @property
    def branch(self) -> str:
        return self.meta.branch

    @property
    def user_name(self) -> str:
        return self.meta.user_name

    @property
    def user_email(self) -> str:
        return self.meta.user_email

    @property
    def spex_branch(self) -> str:
        return self.meta.spex_branch

    @property
    def description(self) -> str:
        """Return meta description, falling back to main document front matter."""
        if self.meta.description:
            return self.meta.description
        return parse_front_matter_description(self.spec_content or "")

    @property
    def created_at(self) -> str:
        """Delegate to meta.created_at."""
        return self.meta.created_at

    @property
    def prompt(self) -> str:
        """Return first prompt text from meta, or empty string."""
        if self.meta.prompts:
            entry = normalize_prompt_entry(self.meta.prompts[0])
            return entry["text"]
        return ""

    @property
    def spec_content(self) -> str | None:
        """Read the main document, allowing prepared stubs without a body."""
        try:
            return read_main_artifact(self.path, self.meta.artifacts)
        except ArtifactError as exc:
            if self.meta.multi_spec is not None and isinstance(exc.__cause__, FileNotFoundError):
                from create_helper import is_incomplete_spec_stub

                if is_incomplete_spec_stub(self.path):
                    return None
            raise

    @property
    def todo_data(self):
        """Delegate to load_todo(self.path)."""
        return load_todo(self.path)

    @property
    def todo_progress(self) -> tuple:
        """Return (done, total) counts."""
        return (self.done, self.total)

    @staticmethod
    def step_summary(item: dict) -> dict:
        """Return a whitelisted status view of one todo item.

        Keep timestamps intact for JSON consumers.
        """
        completed_at = item.get("completed_at") or None
        commit_title = item.get("commit_title") or None
        status = {
            "completed": "completed", "review": "review_pending",
            "commit": "commit_pending", "implement": "pending",
        }[task_phase(item)]
        return {
            "id": item.get("id", ""),
            "name": item.get("name", ""),
            "status": status,
            **({"implemented_at": item["implemented_at"]} if item.get("implemented_at") else {}),
            "commit_title": commit_title,
            "completed_at": completed_at,
        }

    def summary(self, todo: list, *, description=None) -> dict:
        """Return the whitelisted metadata payload for this spec.

        Only the keys listed below are exposed; ``user_email``, ``prompts``,
        and ``remote_url`` are deliberately omitted so machine-readable
        output carries no identity or authoring data.

        Args:
            todo: Already-loaded todo list. Non-dict entries are ignored for
                status derivation but still counted in ``total_steps``,
                matching ``get_todo_progress()``.
            description: Pre-resolved description, when the caller already
                computed it, to avoid reading ``spec.md`` twice.
        """
        items = [item for item in todo if isinstance(item, dict)]
        next_item = next((item for item in items if not item.get("completed_at")), None)
        next_step = None
        if next_item is not None:
            step = self.step_summary(next_item)
            next_step = {key: step[key] for key in ("id", "name", "status")}
        return {
            "spec_name": self.name,
            "spec_path": str(self.path),
            "description": (self.description if description is None else description) or None,
            "task_mode": self.meta.task_mode,
            "created_at": self.created_at or None,
            "archived": self.archived,
            "workdir": self.workdir or None,
            "branch": self.branch or None,
            "spex_branch": self.spex_branch or None,
            "use_git_worktree": bool(
                self.meta.spex_worktree if self.meta.extras.get("workspace_bound")
                else self.meta.use_git_worktree
            ),
            "spex_worktree": self.meta.spex_worktree or None,
            "completed_steps": sum(bool(item.get("completed_at")) for item in items),
            "total_steps": len(todo),
            "next_step": next_step,
        }

    @property
    def is_completed(self) -> bool:
        return self.total > 0 and self.done == self.total

    @property
    def icon(self) -> str:
        if self.archived:
            return ICON_ARCHIVED
        return ICON_COMPLETED if self.is_completed else ICON_IN_PROGRESS

    @property
    def display_text(self) -> str:
        return self.description or self.prompt


def _ensure_cli_installed():
    """Best-effort install of the spex CLI symlink on first auto-init.

    Runs only when ~/.spex.toml is created for the first time, so the
    one-off cost never affects normal command latency. Delegates the
    symlink work to ``init._install_cli`` (creates ~/.local/bin when
    missing) and warns when ``spex`` is still not found on PATH.
    """
    import shutil

    try:
        # Lazy import avoids a circular dependency (init imports common).
        from init import _install_cli

        _install_cli(replace_existing=False)
    except Exception as e:  # never block first-run initialization
        logger.warning("Warning: could not install spex CLI: %s", e)
        return

    if shutil.which("spex") is None:
        logger.warning(
            "Warning: 'spex' CLI installed to ~/.local/bin but not found "
            'on PATH. Add it, e.g. export PATH="$HOME/.local/bin:$PATH" '
            "(new login shells pick it up via ~/.profile)."
        )


def _create_default_toml():
    """Create or upgrade ~/.spex.toml with the latest config schema.

    If the file is missing, write the default template. If it already
    exists, run ``safe_update_toml`` so new schema keys are added without
    wiping user values (including unknown keys).

    Returns:
        ``"created"``, ``"updated"``, or ``"unchanged"``.
    """
    target = Path.home() / ".spex.toml"
    if target.is_file():
        if safe_update_toml(target):
            return "updated"
        return "unchanged"
    target.write_text(generate_default_toml(), encoding="utf-8")
    _ensure_cli_installed()
    return "created"



def clear_spex_root_cache():
    """Clear the spex_root configuration cache. Useful for testing."""
    clear_config_cache()


def _sync_all_templates(spex_root_path: Path, verbose=False, dry_run=False):
    """Sync all built-in templates to spex_root/templates/examples/.

    Iterates every .md file in the skill's templates/ directory and calls
    _sync_builtin_template to copy (if missing) or overwrite (if outdated).
    """
    skill_path = _get_skill_path()
    source_dir = skill_path / TEMPLATE_DIR
    if not source_dir.is_dir():
        return
    examples_dir = spex_root_path / TEMPLATE_DIR / EXAMPLES_TEMPLATE_DIR
    for src in source_dir.iterdir():
        if src.is_file() and src.suffix == ".md":
            if dry_run:
                logger.info("  Would sync template: %s -> %s/",
                            src.name, examples_dir)
            else:
                _sync_builtin_template(
                    src.name, spex_root=spex_root_path, verbose=verbose,
                )


_CREATE_LOG_GITIGNORE_ENTRY = "/tmp/log-*/"
_SPEX_ROOT_GITIGNORE = f"/specs/\n/archives/\n/sessions/\n{_CREATE_LOG_GITIGNORE_ENTRY}\n"


def _write_internal_gitignore(spex_root_path: Path, verbose=False,
                              dry_run=False, quiet=False):
    """Create .gitignore files inside spex_root to ignore generated content.

    Ignore allocated create logs even when an older ignore file already exists.
    """
    root_gi = spex_root_path / ".gitignore"
    if not root_gi.exists():
        if dry_run:
            logger.info("  Would create: %s", root_gi)
        else:
            root_gi.write_text(_SPEX_ROOT_GITIGNORE)
            if not quiet:
                logger.info("  Created: %s", root_gi)
    elif not dry_run:
        content = root_gi.read_text()
        lines = content.splitlines()
        if _CREATE_LOG_GITIGNORE_ENTRY not in lines:
            separator = "" if not content or content.endswith("\n") else "\n"
            root_gi.write_text(
                f"{content}{separator}{_CREATE_LOG_GITIGNORE_ENTRY}\n"
            )
            if not quiet:
                logger.info("  Updated: %s (added %s)", root_gi,
                            _CREATE_LOG_GITIGNORE_ENTRY)
    tpl_dir = spex_root_path / TEMPLATE_DIR
    tpl_gi = tpl_dir / ".gitignore"
    if not dry_run:
        tpl_dir.mkdir(parents=True, exist_ok=True)
    if not tpl_gi.exists():
        if dry_run:
            logger.info("  Would create: %s", tpl_gi)
        else:
            tpl_gi.write_text("/examples/\n")
            if not quiet:
                logger.info("  Created: %s", tpl_gi)


def _resolve_hook_roots(workdir=None):
    """Return the hook directory under the selected storage root."""
    ctx = get_project_storage(workdir)
    return [Path(ctx.spex_root) / "hooks"] if ctx.spex_root else []


def ensure_initialized(spex_root, verbose=False, dry_run=False, quiet=False):
    """Ensure spex_root directory structure is initialized.

    Args:
        spex_root: Path to the spex root directory.
        verbose: If True, print extra debug info (e.g. "Initializing:").
        dry_run: If True, preview without executing.
        quiet: If True, suppress all output. Used by internal callers
            like get_spex_root() where printing would pollute stdout.
    """
    spex_root_path = Path(spex_root)
    if (spex_root_path / "specs").is_dir():
        if not quiet:
            logger.info("Already initialized: %s", spex_root_path)
        # Update the ignore file for temporary create logs.
        _write_internal_gitignore(spex_root_path, verbose=verbose,
                                  dry_run=dry_run, quiet=quiet)
        return
    if dry_run:
        logger.info("Would initialize: %s", spex_root_path)
        logger.info("  Would create: %s/", spex_root_path)
        for subdir in ("specs", "archives", "hooks"):
            logger.info("  Would create: %s/", spex_root_path / subdir)
        _write_internal_gitignore(spex_root_path, verbose=verbose,
                                  dry_run=True)
        return
    if verbose:
        logger.info("Initializing: %s", spex_root_path)
    spex_root_path.mkdir(parents=True, exist_ok=True)
    if not quiet:
        logger.info("  Created: %s/", spex_root_path)
    for subdir in ("specs", "archives", "hooks"):
        (spex_root_path / subdir).mkdir(exist_ok=True)
        if not quiet:
            logger.info("  Created: %s/", spex_root_path / subdir)
    _write_internal_gitignore(spex_root_path, verbose=verbose, quiet=quiet)


def get_spex_root(workdir=None, require_git=False, auto_init=True):
    """Return the spex root directory path.

    Storage lookup is delegated to config.get_project_storage and is
    independent of the inherit_config setting.

    Args:
        workdir: The working directory for git lookup. Defaults to cwd.
        require_git: If True, raise when not inside a git worktree even if
            spex_root was resolved via env/config. Used by commands that
            need a git context (apply, create, modify).
        auto_init: If True (default), auto-initialize the directory structure.

    Returns:
        Absolute path to the spex root directory.
    """
    ctx = get_project_storage(workdir)

    if auto_init and not ctx.spex_tomls:
        _create_default_toml()
        clear_config_cache()
        ctx = get_project_storage(workdir)

    if not ctx.spex_root:
        raise RuntimeError(
            "Cannot determine spex_root. "
            "Configure .spex.toml with spex_root."
        )

    if require_git and ctx.main_worktree is None:
        raise RuntimeError("Not inside a git repository")
    if auto_init:
        ensure_initialized(ctx.spex_root, quiet=True)
    return ctx.spex_root


def get_spex_roots(workdir=None) -> list[str]:
    """Return the selected storage root as a singleton list."""
    return get_project_storage(workdir).spex_roots


def get_spex_tomls(workdir=None) -> list[str]:
    """Return discovered .spex.toml config paths as strings."""
    return [str(p) for p in get_project_storage(workdir).spex_tomls]


def get_specs_dir(workdir=None) -> Path:
    """Return the specs directory: <spex_root>/specs/."""
    return Path(get_spex_root(workdir)) / "specs"


def get_archives_dir(workdir=None) -> Path:
    """Return the archives directory: <spex_root>/archives/."""
    return Path(get_spex_root(workdir)) / "archives"


def same_path(a: str, b: str) -> bool:
    """Return True if two path strings refer to the same filesystem location."""
    return Path(a).resolve() == Path(b).resolve()


def load_meta(spec_dir: Path) -> SpecMeta | None:
    """Load meta.json from a spec directory.

    Returns a SpecMeta instance, or None if missing/invalid.
    """
    meta_path = spec_dir / META_FILE
    if not meta_path.is_file():
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        return SpecMeta.from_dict(data)
    except TaskModeError as exc:
        raise TaskModeError(f"{meta_path}: {exc}") from exc


def get_spec_workdir(spec_dir: Path) -> str:
    """Read workdir from meta.json in a spec directory.

    Returns the workdir string, or empty string if not found.
    """
    meta = load_meta(spec_dir)
    if meta is None:
        return ""
    return meta.workdir


def load_todo(spec_dir: Path):
    """Load todo.json from a spec directory.

    Returns the parsed list, or None if missing/invalid/empty.
    """
    todo_path = spec_dir / TODO_FILE
    if not todo_path.is_file():
        return None
    try:
        data = json.loads(todo_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, list) or len(data) == 0:
        return None
    return number_todo_items(data)


def number_todo_items(data):
    """Assign todo IDs from list order, starting at one."""
    for number, item in enumerate(data, 1):
        if isinstance(item, dict):
            item["id"] = number
    return data


def todo_step_label(step_id, count):
    """Format a todo position for human-readable output."""
    return f"step-{step_id}/{count}"


def sha_from_commit_title(commit_title):
    """Extract the abbreviated SHA from a stored Git commit title."""
    prefix = str(commit_title).split(":", 1)[0].strip()
    if 4 <= len(prefix) <= 40 and all(c in string.hexdigits for c in prefix):
        return prefix
    return ""


def load_and_validate_todo_json(path, allow_empty=False):
    """Load a JSON file, validate it is a list, return data.

    Args:
        path: Path to the JSON file.
        allow_empty: If False (default), exit on empty list.

    Returns:
        Parsed list data.

    Exits with code 1 on: file not found, invalid JSON, non-list data,
    or empty list (when allow_empty is False).
    """
    path = Path(path)
    if not path.is_file():
        logger.error("Error: file not found: %s", path)
        sys.exit(1)

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        logger.error("Error: invalid JSON: %s", e)
        sys.exit(1)

    if not isinstance(data, list):
        logger.error("Error: top-level value must be an array.")
        sys.exit(1)

    if not allow_empty and not data:
        logger.error("Error: empty array, nothing to process.")
        sys.exit(1)

    return data


def validate_unique_ids(data, *, allow_missing=False, on_error=None):
    """Check all items have unique non-empty 'id' fields.

    Args:
        data: List of dicts, each expected to have an 'id' key.

    Exits with code 1 if any item is not a dict, or if any id is
    empty or duplicated.
    """
    def fail(message, *args):
        if on_error is not None:
            raise on_error(message % args)
        logger.error(message, *args)
        sys.exit(1)

    seen_ids = {}
    for i, item in enumerate(data):
        if not isinstance(item, dict):
            fail("Error: item[%d] is not an object.", i)
        if allow_missing and "id" not in item:
            continue
        step_id = item.get("id")
        if not (
            (isinstance(step_id, str) and step_id)
            or (type(step_id) is int and step_id > 0)
        ):
            fail(
                "Error: item[%d]: 'id' must be a positive integer"
                " or a nonempty legacy string.", i,
            )
        if step_id in seen_ids:
            fail(
                "Error: item[%d]: duplicate id '%s'"
                " (first seen at item[%d]).",
                i, step_id, seen_ids[step_id],
            )
        seen_ids[step_id] = i


def is_spec_completed(spec_dir: Path) -> bool:
    """Require completed tasks."""
    data = load_todo(spec_dir)
    if data is None:
        return False
    return all(
        isinstance(item, dict) and item.get("completed_at")
        for item in data
    )


def has_undone_tasks(spec_dir: Path) -> bool:
    """Return True if the spec's todo.json has incomplete items."""
    data = load_todo(spec_dir)
    if data is None:
        return False
    return any(
        isinstance(item, dict) and not item.get("completed_at")
        for item in data
    )


def get_todo_progress(spec_dir: Path) -> tuple:
    """Return (completed_count, total_count) from todo.json."""
    return _todo_counts(load_todo(spec_dir))


def _todo_counts(data):
    if data is None:
        return (0, 0)
    total = len(data)
    done = sum(
        1 for item in data
        if isinstance(item, dict) and item.get("completed_at")
    )
    return (done, total)


def has_active_branch(spec_dir: Path) -> bool:
    """Return True if meta.json has spex_branch and that git branch exists."""
    from branch import branch_exists

    meta = load_meta(spec_dir)
    if not meta:
        return False
    spex_branch = meta.spex_branch
    if not spex_branch:
        return False
    return branch_exists(spex_branch)


def find_completed_specs(
    specs_dir: Path, ctx, force: bool = False,
    all_projects: bool = False,
) -> list:
    """Return sorted list of spec paths where all tasks are completed.

    Specs are filtered by ctx.is_related_to() to only include specs
    matching the current workspace (or all specs when not in a git repo).

    If force is False, specs with an active spex_branch are excluded.
    """
    if not specs_dir.is_dir():
        return []
    results = []
    for d in specs_dir.iterdir():
        if not d.is_dir() or not is_spec_completed(d):
            continue
        if not force and has_active_branch(d):
            continue
        if not all_projects and not ctx.is_related_to(d):
            continue
        results.append(d)
    return sorted(results)


def atomic_json_text(data) -> str:
    """Serialize JSON using the on-disk format of atomic JSON writes."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def atomic_write_json(path: Path, data) -> None:
    """Atomically write JSON data to a file using tempfile + os.replace."""
    import tempfile

    content = atomic_json_text(data)
    tmp_fd = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=path.parent,
        suffix=".tmp",
        delete=False,
    )
    try:
        tmp_fd.write(content)
        tmp_fd.close()
        os.replace(tmp_fd.name, str(path))
    except BaseException:
        tmp_fd.close()
        if os.path.exists(tmp_fd.name):
            os.unlink(tmp_fd.name)
        raise


def local_iso_timestamp() -> str:
    """Return current local time as ISO 8601 with timezone offset."""
    now = datetime.now().astimezone()
    base = now.strftime("%Y-%m-%dT%H:%M:%S")
    offset = now.strftime("%z")
    return f"{base}{offset[:3]}:{offset[3:]}"


def strip_date_prefix(spec_name: str) -> str:
    """Remove the YYYY-MM-DD-HH-MM- datetime prefix from a spec name."""
    return re.sub(r"^\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-", "", spec_name)


def _get_skill_path() -> Path:
    """Return the skill root directory (parent of scripts/)."""
    return Path(__file__).resolve().parent.parent


def _extract_template_version(path: Path) -> str:
    """Extract version from YAML front-matter of a template file.

    Returns empty string if no front-matter or no version field found.
    """
    if not path.exists():
        return ""
    content = path.read_text(encoding="utf-8")
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n", content, re.DOTALL)
    if not match:
        return ""
    for line in match.group(1).splitlines():
        m = re.match(r'version:\s*["\']?([^"\']*)["\']?', line)
        if m:
            return m.group(1).strip()
    return ""


def strip_front_matter(content: str) -> str:
    """Remove YAML front-matter from template content."""
    stripped = re.sub(r"^---\s*\n.*?\n---\s*\n", "", content, count=1, flags=re.DOTALL)
    return stripped.lstrip("\n")


def parse_front_matter_description(content: str) -> str:
    """Extract description from YAML front-matter.

    Handles single-line, quoted, and block scalar (|, >) formats.
    Returns the description as a single line (multi-line joined with spaces),
    or empty string if not found.
    """
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n", content, re.DOTALL)
    if not match:
        return ""

    lines = match.group(1).splitlines()
    for i, line in enumerate(lines):
        m = re.match(r"description:\s*(.*)", line)
        if not m:
            continue
        value = m.group(1).strip()
        if not value or value in ("|", ">"):
            # Block scalar: collect indented continuation lines
            parts = []
            for cont_line in lines[i + 1:]:
                if cont_line and (cont_line[0] == " " or cont_line[0] == "\t"):
                    parts.append(cont_line.strip())
                else:
                    break
            return " ".join(parts)
        # Single-line value (strip surrounding quotes)
        return value.strip("\"'")
    return ""


def wrap_text(text: str, width: int = 68) -> str:
    """Wrap text to specified width at word boundaries.

    Joins all lines into a single line (collapsing whitespace), then
    wraps at word boundaries so no line exceeds `width` characters.
    """
    if not text or not text.strip():
        return ""
    import textwrap

    text = text.replace("\\n", "\n")
    single_line = " ".join(text.split())
    return textwrap.fill(single_line, width=width, break_long_words=False)


def get_spec_description(spec_dir: Path) -> str:
    """Return the spec's description.

    Reads from meta.json first (authoritative source). Falls back to
    the main document's front-matter description.
    """
    meta = load_meta(spec_dir)
    return Spec(spec_dir.name, spec_dir, meta or SpecMeta()).description


def _sync_builtin_template(
    template_name: str, workdir=None, spex_root=None, verbose=False,
):
    """Sync a built-in template to spex_root/templates/examples/ if version differs.

    If the target file does not exist, copy it directly.
    If it exists:
    - mtime+size differ → overwrite
    - mtime+size match → compare versions; same version skip, else overwrite
    """
    skill_path = _get_skill_path()
    source = skill_path / TEMPLATE_DIR / template_name
    if not source.exists():
        raise FileNotFoundError(
            f"Built-in template not found at {source}"
        )

    if spex_root is None:
        spex_root = Path(get_spex_root(workdir))
    else:
        spex_root = Path(spex_root)
    examples_dir = spex_root / TEMPLATE_DIR / EXAMPLES_TEMPLATE_DIR
    target = examples_dir / template_name

    if not target.exists():
        examples_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        logger.info("  Synced template: %s", template_name)
        return

    src_stat = source.stat()
    tgt_stat = target.stat()
    if (tgt_stat.st_mtime != src_stat.st_mtime
            or tgt_stat.st_size != src_stat.st_size):
        shutil.copy2(source, target)
        logger.info("  Updated template: %s", template_name)
        return

    source_version = _extract_template_version(source)
    target_version = _extract_template_version(target)
    if source_version and source_version == target_version:
        logger.info("  Template up-to-date: %s", template_name)
        return

    shutil.copy2(source, target)
    logger.info("  Updated template: %s", template_name)


def _resolve_template_roots(workdir=None):
    """Return template root paths in priority order (highest first).

    The selected storage root takes precedence over built-in templates.
    """
    ctx = get_project_storage(workdir)
    roots = [Path(ctx.spex_root) / TEMPLATE_DIR] if ctx.spex_root else []
    roots.append(_get_skill_path() / TEMPLATE_DIR)
    return roots


def find_template_path(template_name: str, workdir=None) -> Path:
    """Find the effective template without initializing or syncing storage."""
    for root in _resolve_template_roots(workdir):
        candidate = root / template_name
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        f"Template '{template_name}' not found in any template root"
    )


def get_template(template_name: str, workdir=None) -> str:
    """Return raw template content for the given template name.

    Workflow:
    1. Sync built-in template to <spex_root>/templates/examples/ if needed.
    2. Search template roots in priority order:
       a. <spex_root>/templates/ for the selected spex_root
       b. <skill_path>/templates/ (built-in fallback)
    3. Return content of the first matching file.

    The returned content includes YAML front-matter. Use strip_front_matter()
    to remove it after rendering.

    Args:
        template_name: Template filename (e.g. "spec-template.md").
        workdir: Working directory for git lookup.

    Returns:
        Template content as a string (with front-matter intact).

    Raises:
        FileNotFoundError: If the template is not found in any root.
    """
    _sync_builtin_template(template_name, workdir)
    return find_template_path(template_name, workdir).read_text(encoding="utf-8")



def find_matching_specs(spec_name, specs_dir):
    """Find spec directories matching a name or substring.

    Tries exact match first; if found, returns a single-element list.
    Otherwise returns all directories whose name contains spec_name
    as a substring, sorted alphabetically.

    Args:
        spec_name: Spec name or substring to match.
        specs_dir: Path to the specs directory.

    Returns:
        List of Path objects for matching spec directories.
    """
    specs_dir = Path(specs_dir)
    if not specs_dir.is_dir():
        return []

    direct = specs_dir / spec_name
    if direct.is_dir():
        return [direct]

    return sorted(
        d for d in specs_dir.iterdir() if d.is_dir() and spec_name in d.name
    )


def resolve_spec_dir(spec_name, specs_dir=None):
    """Resolve a spec name to its directory path.

    Tries exact match first, then fuzzy substring match against directory
    names in specs_dir. Exits with an error if no match or multiple matches.

    This function is a low-level name-to-path resolver and does NOT
    perform project-relatedness checks. Callers that need cross-project
    safety (e.g. merge, archive) should call ``ctx.is_related_to()``
    on the resolved directory themselves.

    Args:
        spec_name: Spec name or substring to match.
        specs_dir: Path to the specs directory. If None, computed via
            get_specs_dir().

    Returns:
        Path to the resolved spec directory.
    """
    if specs_dir is None:
        specs_dir = get_specs_dir()
    else:
        specs_dir = Path(specs_dir)

    if not specs_dir.is_dir():
        logger.error("Error: specs directory does not exist: %s", specs_dir)
        sys.exit(1)

    matches = find_matching_specs(spec_name, specs_dir)
    if not matches:
        logger.error("Error: no spec matching '%s' found.", spec_name)
        sys.exit(1)
    if len(matches) > 1:
        names = "\n  ".join(m.name for m in matches)
        logger.error(
            "Error: multiple specs match '%s':\n  %s",
            spec_name, names,
        )
        sys.exit(1)
    return matches[0]


MAX_REPO_WIDTH = 11


def display_width(text: str) -> int:
    """Return the display width of text, counting wide chars as 2."""
    import unicodedata
    w = 0
    for ch in text:
        w += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return w


def display_truncate(text: str, width: int) -> str:
    """Truncate text to fit within display width, appending ... if needed."""
    import unicodedata
    if display_width(text) <= width:
        return text
    w = 0
    for i, ch in enumerate(text):
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if w + cw > width - 3:
            return text[:i] + "..."
        w += cw
    return text


def display_ljust(text: str, width: int) -> str:
    """Left-justify text to display width with space padding."""
    return text + " " * (width - display_width(text))


def repo_label(workdir: str) -> str:
    """Return truncated basename of workdir for display."""
    name = Path(workdir).name if workdir else "?"
    if display_width(name) > MAX_REPO_WIDTH:
        return display_truncate(name, MAX_REPO_WIDTH)
    return name


STEP_STATUS_LABELS = {
    "pending": "Pending",
    "commit_pending": "Commit pending",
    "review_pending": "Review pending",
    "completed": "Completed",
}


def format_duration(seconds):
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    parts = []
    if hours:
        parts.append(f"{hours}h")
    if minutes or (hours and seconds):
        parts.append(f"{minutes:02d}m" if hours else f"{minutes}m")
    if seconds or not parts:
        parts.append(f"{seconds:02d}s" if parts else f"{seconds}s")
    return " ".join(parts)


def format_step_status(step: dict, *, task=None, now=None) -> str:
    """Render a human-readable phase and time without changing the JSON summary."""
    phase = step["status"]
    label = STEP_STATUS_LABELS[phase]
    data = step_timing.timing_of(task or {})
    duration = None
    if data and not (phase == "completed" and data["running_since"]):
        running = bool(data["running_since"])
        if phase == "pending":
            label = "In progress" if running else "Paused"
        elif phase != "completed" and not running:
            label += " | Paused"
        seconds = step_timing.elapsed_seconds(data, now or local_iso_timestamp())
        duration = ("~" if data["estimated"] else "") + format_duration(seconds)
    return " | ".join(filter(None, (label, step.get("commit_title"), duration)))


def format_spec_metadata(summary: dict, *, full=False, worktree=False, todo=None, now=None) -> list:
    """Render a ``Spec.summary()`` payload as unindented metadata lines.

    Args:
        summary: Payload returned by ``Spec.summary()``.
        full: Include description, spec path, lifecycle, and linked-worktree
            state. ``full`` implies ``worktree``.
        worktree: Include the spex worktree path only.
    """
    fields = []
    if full:
        fields += [("description", "Description"), ("spec_path", "Spec path")]
    fields += [
        ("created_at", "Created"),
        ("workdir", "Project"),
        ("branch", "Base branch"),
        ("spex_branch", "Spex branch"),
    ]
    if full or worktree:
        fields.append(("spex_worktree", "Spex worktree"))
    # Fields absent from the summary are None; skip them so display stays terse.
    lines = [f"{label}: {summary[key]}" for key, label in fields if summary[key]]
    if full:
        lifecycle = "Archived" if summary["archived"] else "Active"
        enabled = "Enabled" if summary["use_git_worktree"] else "Disabled"
        lines.extend([f"Lifecycle: {lifecycle}", f"Linked worktree: {enabled}"])
    step = summary["next_step"]
    if step:
        label = todo_step_label(step["id"], summary["total_steps"])
        task = todo[step["id"] - 1] if todo else None
        status = format_step_status(step, task=task, now=now)
        next_text = f'{label}: {step["name"]} [{status}]'
    else:
        next_text = "Completed" if summary["total_steps"] else "No tasks"
    lines.append(f"Next: {next_text}")
    return lines


def format_spec(
    spec, verbose: int = 0, show_repo: bool = False, *, metadata: bool = False, now=None,
) -> str:
    """Format a single spec with progress, description, and optional todo steps.

    Args:
        spec: A Spec instance or a Path to a spec directory.
        verbose: 0 = icon+progress+name, 1 = +description, 2 = +todo steps.
        show_repo: If True, prepend a ``[repo]`` label from the spec's workdir.
        now: Shared ISO timestamp for all steps in one refresh.
        metadata: If True, append the ``[task_mode]`` suffix to the header at
            every verbosity, add the metadata block (including ``Next:``) only
            at ``verbose >= 1``, and render per-step status only at
            ``verbose >= 2``.
    """
    if isinstance(spec, Path):
        t = Spec.from_dir(spec)
        if t is None:
            return f"(unable to load spec: {spec.name})"
    else:
        t = spec

    # Load todo.json once so header counts, metadata, and step statuses agree.
    todo = (t.todo_data or []) if verbose >= 2 or (metadata and verbose >= 1) else None
    description = t.description if verbose >= 1 else ""
    summary = t.summary(todo, description=description) if metadata and verbose >= 1 else None

    if summary is not None:
        done, total = summary["completed_steps"], summary["total_steps"]
    else:
        done, total = t.todo_progress
    progress = f"({done}/{total})"
    if show_repo:
        label = repo_label(t.workdir)
        repo_col = display_ljust(f"[{label}]", MAX_REPO_WIDTH + 3)
        header = f"{t.icon} {repo_col}{progress} {t.name}"
    else:
        header = f"{t.icon} {progress} {t.name}"

    lines = [header]
    if metadata:
        lines[0] += f" [{t.meta.task_mode}]"

    if verbose >= 1:
        display_text = description or t.prompt
        if display_text:
            lines.append(f"    {display_text}")

    if summary is not None:
        now = now or local_iso_timestamp()
        fields = format_spec_metadata(summary, worktree=verbose >= 2, todo=todo, now=now)
        lines.extend(f"    {line}" for line in fields)

    if verbose >= 2 and todo:
        lines.append("")
        for item in todo:
            if not isinstance(item, dict):
                continue
            step_label = todo_step_label(item["id"], len(todo))
            step_name = item.get("name", "")
            suffix = ""
            if metadata:
                status = format_step_status(t.step_summary(item), task=item, now=now)
                suffix = f" [{status}]"
            lines.append(f"    {step_label}: {step_name}{suffix}")

    return "\n".join(lines)


def gather_specs(
    include_archives: bool = False, all_projects: bool = False,
    *, read_only: bool = False,
) -> tuple[list, bool]:
    """Collect and filter specs from specs/archives directories.

    Returns (specs, show_repo) where show_repo indicates whether the
    caller should display repository labels.
    """
    if read_only:
        storage = get_project_storage()
        if not storage.spex_root:
            return [], all_projects or not storage.in_git_workdir()
        root = Path(storage.spex_root)
        specs_dir = root / "specs"
    else:
        specs_dir = get_specs_dir()
    dirs = [specs_dir]
    archive_dirs: list[Path] = []
    if include_archives:
        ad = root / "archives" if read_only else get_archives_dir()
        dirs.append(ad)
        archive_dirs.append(ad)

    archive_set = set(archive_dirs)
    specs: list[Spec] = []
    for d in dirs:
        if not d.is_dir():
            continue
        archived = d in archive_set
        for sub in d.iterdir():
            if not sub.is_dir():
                continue
            spec = Spec.from_dir(sub, archived=archived)
            if spec is not None:
                specs.append(spec)

    ctx = get_project_storage()
    if not all_projects:
        specs = [t for t in specs if ctx.is_related_to(t)]
        show_repo = not ctx.in_git_workdir()
    else:
        show_repo = True

    return specs, show_repo


def prompt_selection(specs, show_repo=False, allow_empty=False):
    """Show a numbered list of specs and prompt user to choose one.

    Args:
        specs: List of Spec objects or Path objects (must be non-empty).
        show_repo: If True, display repository labels.
        allow_empty: If True, empty input returns None instead of exiting.

    Returns:
        The selected item, or None if allow_empty and user enters nothing.
    """
    display = specs[:10]
    for i, spec in enumerate(display, 1):
        label = format_spec(spec, show_repo=show_repo)
        logger.info("  [%d] %s", i, label)
    if len(specs) > 10:
        logger.info("  ... (%d more)", len(specs) - 10)

    try:
        sys.stderr.write("Enter number to show: ")
        sys.stderr.flush()
        choice = sys.stdin.readline().strip()
    except (EOFError, KeyboardInterrupt):
        sys.exit(1)
    if not choice:
        if allow_empty:
            return None
        sys.exit(1)

    try:
        idx = int(choice) - 1
    except ValueError:
        logger.error("Error: invalid number '%s'", choice)
        sys.exit(1)
    if idx < 0 or idx >= len(display):
        logger.error("Error: number out of range (1-%d)", len(display))
        sys.exit(1)

    return display[idx]


def resolve_spec(name, include_archives=False):
    """Resolve a spec name to its directory, with optional archive search.

    Searches specs_dir first. When include_archives is True, also
    searches archives_dir and merges results (deduplicated).  When
    include_archives is False and no match is found, suggests retrying
    with --archives.

    Args:
        name: Spec name or substring to match.
        include_archives: If True, search both specs and archives.

    Returns:
        Path to the resolved spec directory.
    """
    specs_dir = get_specs_dir()

    matches = find_matching_specs(name, specs_dir)

    if include_archives:
        archives_dir = get_archives_dir()
        archive_matches = find_matching_specs(name, archives_dir)
        seen = {m.resolve() for m in matches}
        for m in archive_matches:
            if m.resolve() not in seen:
                matches.append(m)
                seen.add(m.resolve())

    if not matches:
        logger.error("Error: no spec matching '%s' found.", name)
        if not include_archives:
            logger.info("Hint: try --archives to search archived specs.")
        sys.exit(1)

    if len(matches) == 1:
        return matches[0]

    specs = sorted(
        [t for t in (Spec.from_dir(m) for m in matches) if t],
        key=lambda t: t.name, reverse=True,
    )
    if not specs:
        logger.error("Error: no loadable spec matching '%s'.", name)
        sys.exit(1)

    selected = prompt_selection(specs)
    return selected.path


def select_spec_interactive(
    include_archives=False, all_projects=False, allow_empty=False,
):
    """List specs and prompt user to select one.

    Args:
        include_archives: If True, include archived specs.
        all_projects: If True, skip is_related_to filtering.
        allow_empty: If True, return None when no specs found or user
            enters empty input, instead of exiting.
    """
    specs, show_repo = gather_specs(
        include_archives=include_archives,
        all_projects=all_projects,
    )

    specs.sort(key=lambda t: t.name, reverse=True)

    if not specs:
        if allow_empty:
            return None
        logger.error("Error: no specs found.")
        sys.exit(1)
    if len(specs) == 1:
        return specs[0].path

    selected = prompt_selection(specs, show_repo=show_repo,
                                allow_empty=allow_empty)
    if selected is None:
        return None
    return selected.path


def escape_xml_text(text: str) -> str:
    """Escape &, <, > unconditionally in text content."""
    text = text.replace("&", "&amp;")
    text = text.replace("<", "&lt;")
    text = text.replace(">", "&gt;")
    return text


def escape_xml_preserving_entities(text: str) -> str:
    """Escape unescaped XML special characters, preserving existing entities.

    Replaces &, <, > with their entity equivalents, but skips characters
    that are already part of a valid XML entity (e.g. &lt;, &amp;).
    Use this when preprocessing user-written XML that may already contain
    entity references.
    """
    parts = re.split(r"(&(?:lt|gt|amp|quot|apos);)", text)
    result = []
    for part in parts:
        if re.match(r"&(?:lt|gt|amp|quot|apos);", part):
            result.append(part)
        else:
            result.append(escape_xml_text(part))
    return "".join(result)


def filter_completed_todos(data):
    """Filter a list of todo dicts, returning only completed ones.

    Args:
        data: List of todo item dicts.

    Returns:
        List of only the completed items.
    """
    return [
        item for item in data
        if isinstance(item, dict) and item.get("completed_at")
    ]


def split_command(command: str) -> list[str]:
    """Split a command string into an argv list without invoking a shell.

    Uses POSIX ``shlex.split``. Callers must pass the result to
    ``subprocess`` with ``shell=False`` (the default). Does not execute
    a process.

    Args:
        command: Command string such as ``"ls -la"`` or ``"less -R"``.

    Returns:
        Non-empty argv list whose first element is a non-empty token.

    Exits with code 1 if the string is empty, unparseable, or yields
    no executable name.
    """
    try:
        argv = shlex.split(command, posix=True)
    except ValueError as exc:
        logger.error("Error: invalid command: %s", exc)
        sys.exit(1)

    if not argv or not argv[0]:
        logger.error("Error: empty command.")
        sys.exit(1)

    return argv


if __name__ == "__main__":
    print(get_spex_root())
