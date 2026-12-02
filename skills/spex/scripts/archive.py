#!/usr/bin/env python3
"""Archive completed specs.

Moves spec directories whose todo.json items are all completed
into the archives directory.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

import branch
from cli import ArgumentParser, nonempty_spec_name
from common import (
    find_completed_specs,
    find_matching_specs,
    get_archives_dir,
    get_specs_dir,
    has_active_branch,
    is_spec_completed,
    load_meta,
    logger,
    resolve_spec_dir,
    same_path,
)
from config import get_project_context
from debug_log import DEBUG_LOG_NAME, spec_debug_log_path, spec_logs_only
from spec_artifacts import TODO_LOCK
from spec_session import SessionError, guard_spec, guard_spec_command


@dataclass(frozen=True)
class ArchiveItem:
    """One archive/restore outcome for JSON and human logging."""

    action: str
    spec_name: str
    spec_path: Path | None = None
    detail: str = ""
    spex_worktree: str = ""
    worktree_remove_cwd: str = ""
    worktree_remove_cmd: str = ""
    would_remove_worktree: bool = False

    def to_dict(self) -> dict:
        item = {
            "action": self.action,
            "spec_name": self.spec_name,
            "spec_path": str(self.spec_path) if self.spec_path else "",
        }
        if self.detail:
            item["detail"] = self.detail
        if self.spex_worktree or self.would_remove_worktree:
            item["spex_worktree"] = self.spex_worktree
            item["worktree_remove_cwd"] = self.worktree_remove_cwd
            item["worktree_remove_cmd"] = self.worktree_remove_cmd
            item["would_remove_worktree"] = self.would_remove_worktree
        return item


def worktree_remove_plan(
    spec_dir: Path,
    *,
    force: bool = False,
    preserve_worktree: Path | None = None,
) -> tuple[str, str, str, bool]:
    """Return dry-run plan for removing a linked spex worktree.

    Returns ``(spex_worktree, cwd, cmd, would_remove)``. The command is empty
    when the binding is absent or points to the preserved worktree.
    """
    meta = load_meta(spec_dir)
    if not meta or not meta.spex_worktree:
        return "", "", "", False
    path = meta.spex_worktree
    cwd = meta.main_worktree or ""
    if preserve_worktree is not None and same_path(path, str(preserve_worktree)):
        return path, cwd, "", False
    cmd_parts = ["git", "worktree", "remove"]
    if force:
        cmd_parts.append("--force")
    cmd_parts.append(path)
    return path, cwd, " ".join(cmd_parts), True


def _log_worktree_remove_dry_run(
    spex_wt: str, cwd: str, cmd: str,
) -> None:
    """Log the git worktree remove command that archive would run."""
    logger.info("Would remove worktree: %s", spex_wt)
    logger.info("Would run: %s", cmd)
    logger.info("  (cwd: %s)", cwd or "(default)")


def _emit_json(dry_run: bool, results: list[ArchiveItem]) -> None:
    """Print machine-readable archive results to stdout."""
    print(json.dumps({
        "dry_run": dry_run,
        "results": [r.to_dict() for r in results],
    }))


def is_debug_orphan_stub(spec_dir: Path) -> bool:
    """Return True if ``spec_dir`` only contains debug tee artifacts.

    Require a debug log in either layout and allow only recognized log files.
    """
    if spec_dir.is_symlink() or not spec_dir.is_dir():
        return False
    return spec_logs_only(list(spec_dir.iterdir())) and (
        (spec_dir / DEBUG_LOG_NAME).is_file() or spec_debug_log_path(spec_dir).is_file()
    )


def remove_debug_orphan_stub(
    spec_dir: Path,
    archives_dir: Path,
    *,
    dry_run: bool = False,
) -> bool:
    """Remove a debug-only stub when archives already has the same name.

    Returns True if the stub was removed, or would be removed in dry-run.
    Returns False when ``spec_dir`` is not a stub or no archives sibling
    exists (stub is left untouched).
    """
    if not is_debug_orphan_stub(spec_dir):
        return False
    with guard_spec_command(spec_dir, write=not dry_run):
        if not is_debug_orphan_stub(spec_dir) or not (archives_dir / spec_dir.name).is_dir():
            return False
        if dry_run:
            logger.info("Would remove orphan stub: %s", spec_dir.name)
            return True
        shutil.rmtree(spec_dir)
        logger.info("Removed orphan stub: %s", spec_dir.name)
        return True


def move_spec_with_conflict(source_dir: Path, dest_dir: Path) -> Path:
    """Move source_dir into dest_dir, appending suffix on conflict.

    Returns the final destination path.
    """
    dest = dest_dir / source_dir.name
    if not dest.exists():
        shutil.move(str(source_dir), str(dest))
        return dest

    counter = 2
    while True:
        candidate = dest_dir / f"{source_dir.name}-{counter}"
        if not candidate.exists():
            shutil.move(str(source_dir), str(candidate))
            return candidate
        counter += 1


def move_spec(spec_dir: Path, archives_dir: Path) -> Path:
    """Move spec_dir into archives_dir, appending suffix on conflict.

    Thin wrapper around move_spec_with_conflict for backward compatibility.
    Returns the final destination path.
    """
    return move_spec_with_conflict(spec_dir, archives_dir)


def _remove_spex_worktree(
    spec_dir: Path,
    *,
    force: bool = False,
    preserve_worktree: Path | None = None,
) -> None:
    """Remove linked spex worktree when ``meta.spex_worktree`` is set.

    Runs even if ``use_git_worktree`` is false, so leftover paths are cleaned.
    ``force`` maps to ``git worktree remove --force`` (archive ``-f``).
    """
    path, cwd, _, would_remove = worktree_remove_plan(
        spec_dir, force=force, preserve_worktree=preserve_worktree,
    )
    if not would_remove:
        return
    from worktree import remove_worktree

    remove_worktree(path, force=force, cwd=cwd or None)


def _partition_active_branches(
    completed: list[Path],
) -> tuple[list[Path], list[tuple[Path, str]]]:
    candidates = []
    for spec_dir in completed:
        meta = load_meta(spec_dir)
        candidates.append((spec_dir, meta.spex_branch if meta else ""))

    refs = branch.list_local_branch_refs() if any(name for _, name in candidates) else None
    normalized_refs = {branch.normalize_ref_alias(ref) for ref in refs or ()}
    archivable = []
    skipped = []
    for spec_dir, name in candidates:
        if name and branch.branch_exists(name, local_refs=refs, normalized_refs=normalized_refs):
            skipped.append((spec_dir, name))
        else:
            archivable.append(spec_dir)
    return archivable, skipped


def _archive_one(
    spec_name: str,
    specs_dir: Path,
    archives_dir: Path,
    force: bool = False,
    dry_run: bool = False,
    *,
    preserve_worktree: Path | None = None,
    preview_branch_checked: bool = False,
) -> ArchiveItem:
    """Archive a single spec; return a structured outcome."""
    spec_dir = resolve_spec_dir(spec_name, specs_dir)
    try:
        with guard_spec(spec_dir, write=not dry_run) as active:
            if active:
                raise SessionError(
                    f"{spec_dir}: cannot archive during {active['kind']} session {active['owner']}",
                )
            backup = spec_dir / TODO_LOCK
            if backup.exists() or backup.is_symlink():
                raise SessionError(f"{spec_dir}: open todo transaction at {backup}")
            return _archive_path(
                spec_dir, archives_dir, force, dry_run, preserve_worktree,
                check_branch=not (dry_run and preview_branch_checked),
            )
    except SessionError as exc:
        logger.warning("Skipping: %s", exc)
        return ArchiveItem("skipped", spec_dir.name, spec_dir, detail=str(exc))


def _archive_path(spec_dir, archives_dir, force, dry_run, preserve_worktree, *, check_branch):
    if remove_debug_orphan_stub(spec_dir, archives_dir, dry_run=dry_run):
        dest = archives_dir / spec_dir.name
        if dry_run:
            return ArchiveItem(
                "would_archive",
                spec_dir.name,
                dest,
                detail="remove orphan stub",
            )
        return ArchiveItem(
            "archived",
            spec_dir.name,
            dest,
            detail="removed orphan stub",
        )
    if not force and not is_spec_completed(spec_dir):
        logger.info(
            "Skipping: spec is not completed (use --force to archive)"
        )
        return ArchiveItem(
            "skipped",
            spec_dir.name,
            spec_dir,
            detail="not completed",
        )
    if not force and check_branch and has_active_branch(spec_dir):
        meta = load_meta(spec_dir)
        spex_branch = meta.spex_branch if meta else ""
        logger.info(
            "Skipping: spex branch '%s' still exists"
            " (use --force to archive)", spex_branch
        )
        return ArchiveItem(
            "skipped",
            spec_dir.name,
            spec_dir,
            detail=f"active branch '{spex_branch}'",
        )
    if dry_run:
        logger.info("Would archive: %s", spec_dir.name)
        spex_wt, wt_cwd, wt_cmd, would_remove = worktree_remove_plan(
            spec_dir, force=force, preserve_worktree=preserve_worktree,
        )
        if would_remove:
            _log_worktree_remove_dry_run(spex_wt, wt_cwd, wt_cmd)
        return ArchiveItem(
            "would_archive",
            spec_dir.name,
            archives_dir / spec_dir.name,
            spex_worktree=spex_wt,
            worktree_remove_cwd=wt_cwd,
            worktree_remove_cmd=wt_cmd,
            would_remove_worktree=would_remove,
        )
    archives_dir.mkdir(parents=True, exist_ok=True)
    _remove_spex_worktree(
        spec_dir, force=force, preserve_worktree=preserve_worktree,
    )
    dest = move_spec(spec_dir, archives_dir)
    logger.info("Archived: %s -> %s", spec_dir.name, dest)
    return ArchiveItem("archived", spec_dir.name, dest)


def archive_single_spec(
    spec_name: str,
    specs_dir: Path,
    archives_dir: Path,
    force: bool = False,
    dry_run: bool = False,
    *,
    preserve_worktree: Path | None = None,
) -> Path | None:
    """Archive a single spec by name. Supports partial name matching.

    Returns the destination path, or None if skipped due to active branch.
    If the bound linked worktree matches ``preserve_worktree``, leave it in place.
    When a debug-only stub is cleaned because archives already has the
    same name, returns the existing archives path (success, no ``-2``).
    """
    item = _archive_one(
        spec_name, specs_dir, archives_dir, force=force, dry_run=dry_run,
        preserve_worktree=preserve_worktree,
    )
    if item.action in ("archived", "would_archive"):
        return item.spec_path
    return None


def _restore_one(
    spec_name: str,
    specs_dir: Path,
    archives_dir: Path,
    dry_run: bool = False,
) -> ArchiveItem:
    """Restore a single spec from archives; return a structured outcome."""
    if not archives_dir.is_dir():
        logger.error(
            "Error: archives directory does not exist: %s", archives_dir
        )
        sys.exit(1)

    matches = find_matching_specs(spec_name, archives_dir)
    if not matches:
        logger.error(
            "Error: no spec matching '%s' found in archives.", spec_name
        )
        sys.exit(1)
    if len(matches) > 1:
        names = "\n  ".join(m.name for m in matches)
        logger.error(
            "Error: multiple specs match '%s' in archives:\n  %s",
            spec_name, names
        )
        sys.exit(1)

    src = matches[0]
    with guard_spec_command(src, write=not dry_run) as active:
        if active:
            sys.exit(f"{src}: cannot restore during {active['kind']} session {active['owner']}")
        return _restore_path(src, specs_dir, dry_run)


def _restore_path(src, specs_dir, dry_run):
    if dry_run:
        logger.info("Would restore: %s", src.name)
        return ArchiveItem(
            "would_restore",
            src.name,
            specs_dir / src.name,
        )
    specs_dir.mkdir(parents=True, exist_ok=True)
    dest = move_spec_with_conflict(src, specs_dir)
    logger.info("Restored: %s -> %s", src.name, dest)
    return ArchiveItem("restored", src.name, dest)


def restore_single_spec(
    spec_name: str,
    specs_dir: Path,
    archives_dir: Path,
    dry_run: bool = False,
) -> Path | None:
    """Restore a single spec from archives back to specs.

    Uses fuzzy substring matching against archives_dir. Exits with error
    if no match or multiple matches.

    Returns the destination path in specs_dir, or None on error.
    """
    item = _restore_one(spec_name, specs_dir, archives_dir, dry_run=dry_run)
    return item.spec_path


def _build_parser() -> ArgumentParser:
    """Build the argument parser for ``spex archive``."""
    parser = ArgumentParser(
        prog="spex archive",
        description="Archive completed specs.",
    )
    parser.add_argument("name", nargs="?", type=nonempty_spec_name, metavar="<spec-name>",
                        help="Archive a single spec by name")
    parser.add_argument("-n", "--dry-run", action="store_true",
                        help="Preview without moving")
    parser.add_argument("-f", "--force", action="store_true",
                        help="Bypass spex_branch existence check")
    parser.add_argument("--restore", action="store_true",
                        help="Restore a spec from archives back to specs")
    parser.add_argument("--not", action="store_true", dest="restore",
                        help=argparse.SUPPRESS)
    parser.add_argument("--all-projects", action="store_true",
                        help="Archive specs from all projects")
    parser.add_argument(
        "--json", action="store_true", dest="json_mode",
        help="Emit machine-readable JSON on stdout",
    )
    return parser


def _parse_args(argv=None):
    """Validate the selector before accessing spec storage."""
    parser = _build_parser()
    args = parser.parse(argv)
    if args.restore and not args.name:
        parser.exit(1, "Error: --restore requires <spec-name> to specify what to restore.\n")
    return args


def main(argv=None):
    args = _parse_args(argv)

    specs_dir = get_specs_dir()
    archives_dir = get_archives_dir()
    results: list[ArchiveItem] = []

    if args.restore:
        item = _restore_one(
            args.name, specs_dir, archives_dir, dry_run=args.dry_run,
        )
        results.append(item)
        if args.json_mode:
            _emit_json(args.dry_run, results)
        return

    if args.name:
        item = _archive_one(
            args.name, specs_dir, archives_dir, args.force,
            dry_run=args.dry_run,
        )
        results.append(item)
        if args.json_mode:
            _emit_json(args.dry_run, results)
        return

    ctx = get_project_context()

    if not ctx.in_git_workdir() and not args.all_projects:
        logger.info(
            "Not in a git workdir. Use --all-projects to archive"
            " specs from all projects."
        )
        results.append(ArchiveItem(
            "noop",
            "",
            detail="Not in a git workdir; use --all-projects",
        ))
        if args.json_mode:
            _emit_json(args.dry_run, results)
        return

    completed = find_completed_specs(
        specs_dir, ctx, force=True, all_projects=args.all_projects,
    )
    skipped = []
    if not args.force:
        completed, skipped = _partition_active_branches(completed)

    def _cleanup_orphan_stubs(*, dry_run: bool) -> list[ArchiveItem]:
        cleaned: list[ArchiveItem] = []
        if not specs_dir.is_dir():
            return cleaned
        for entry in sorted(specs_dir.iterdir()):
            if entry.is_dir() and remove_debug_orphan_stub(
                entry, archives_dir, dry_run=dry_run
            ):
                dest = archives_dir / entry.name
                if dry_run:
                    cleaned.append(ArchiveItem(
                        "would_archive",
                        entry.name,
                        dest,
                        detail="remove orphan stub",
                    ))
                else:
                    cleaned.append(ArchiveItem(
                        "archived",
                        entry.name,
                        dest,
                        detail="removed orphan stub",
                    ))
        return cleaned

    if args.dry_run:
        if completed:
            logger.info("Would archive %d spec(s):", len(completed))
            for spec_dir in completed:
                logger.info("  %s", spec_dir.name)
                results.append(_archive_one(
                    spec_dir.name, specs_dir, archives_dir, args.force, dry_run=True,
                    preview_branch_checked=True,
                ))
        else:
            logger.info("No completed specs to archive.")
        if skipped:
            logger.info(
                "Would skip %d spec(s) (active spex_branch):", len(skipped)
            )
            for spec_dir, branch_name in skipped:
                logger.info("  %s (%s)", spec_dir.name, branch_name)
                results.append(ArchiveItem(
                    "skipped",
                    spec_dir.name,
                    spec_dir,
                    detail=f"active branch '{branch_name}'",
                ))
        results.extend(_cleanup_orphan_stubs(dry_run=True))
        if not results:
            results.append(ArchiveItem(
                "noop",
                "",
                detail="No completed specs to archive.",
            ))
        if args.json_mode:
            _emit_json(True, results)
        return

    results.extend(_cleanup_orphan_stubs(dry_run=False))
    if not completed:
        if not results:
            logger.info("No completed specs to archive.")
            results.append(ArchiveItem(
                "noop",
                "",
                detail="No completed specs to archive.",
            ))
        if args.json_mode:
            _emit_json(False, results)
        return

    for spec_dir in completed:
        results.append(_archive_one(spec_dir.name, specs_dir, archives_dir, args.force))

    if args.json_mode:
        _emit_json(False, results)


if __name__ == "__main__":
    from common import setup_logging
    setup_logging()
    main()
