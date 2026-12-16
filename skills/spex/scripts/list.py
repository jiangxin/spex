#!/usr/bin/env python3
"""List specs with progress and prompt summary."""

from __future__ import annotations

import fnmatch
import json
import re
import sys
from pathlib import Path

from cli import ArgumentParser
from common import (
    Spec,
    display_ljust,
    display_truncate,
    display_width,
    format_spec,
    gather_specs,
    repo_label,
)

PROMPT_LOG = "prompt.log"
MAX_SPEC_WIDTH = 38
MAX_LINE_WIDTH = 80
# Below this width the name column carries no useful text, so drop it
# entirely and give the remaining columns the space.
MIN_NAME_WIDTH = 3


def parse_prompt_log(log_path: Path) -> tuple:
    """Parse prompt.log, return (timestamp, prompt_text) of first entry."""
    if not log_path.is_file():
        return ("", "")
    content = log_path.read_text(encoding="utf-8")

    ts_match = re.search(r"\*\*\[(.+?)\]\*\*", content)
    timestamp = ts_match.group(1) if ts_match else ""

    block_match = re.search(r"```prompt\n(.*?)```", content, re.DOTALL)
    if not block_match:
        return (timestamp, "")

    lines = block_match.group(1).splitlines()
    stripped = [line[4:] if len(line) > 4 else line.strip() for line in lines]
    prompt_text = " ".join(part for part in stripped if part)
    return (timestamp, prompt_text)


def collect_specs(dirs: list, archive_dirs: list | None = None) -> list[Spec]:
    """Collect spec info from given directories."""
    archive_dirs = set(archive_dirs or [])
    specs: list[Spec] = []
    for d in dirs:
        if not d.is_dir():
            continue
        archived = d in archive_dirs
        for sub in d.iterdir():
            if not sub.is_dir():
                continue
            spec = Spec.from_dir(sub, archived=archived)
            if spec is not None:
                specs.append(spec)
    return specs


def format_output(
    specs: list, max_width: int = MAX_LINE_WIDTH, show_repo: bool = False
) -> str:
    """Format specs into aligned columns."""
    if not specs:
        return ""

    specs.sort(key=lambda t: t.created_at, reverse=True)

    progress_strs = [f"{t.done}/{t.total}" for t in specs]
    progress_width = max(len(s) for s in progress_strs)

    if show_repo:
        from common import MAX_REPO_WIDTH
        repo_col_width = MAX_REPO_WIDTH + 3 + 1  # [label] + space
    else:
        repo_col_width = 0

    icon_width = 3
    mode_width = max(display_width(f"[{spec.meta.task_mode}]") for spec in specs)
    prefix_width = icon_width + repo_col_width + progress_width + 4 + mode_width
    name_width = min(MAX_SPEC_WIDTH, max(0, max_width - prefix_width))
    # The layout places exactly two spaces between the name and the prompt.
    prompt_width = max_width - prefix_width - name_width - 2

    lines = []
    for spec, prog_str in zip(specs, progress_strs):
        icon = spec.icon
        if name_width >= MIN_NAME_WIDTH:
            name = display_truncate(spec.name, name_width)
            name_col = display_ljust(name, name_width)
        else:
            name_col = ""
        prog_col = f"({prog_str})".rjust(progress_width + 2)
        mode_col = display_ljust(f"[{spec.meta.task_mode}]", mode_width)
        desc = spec.display_text
        prompt_col = display_truncate(desc, prompt_width) if prompt_width > 3 else ""

        if show_repo:
            label = repo_label(spec.workdir)
            repo_col = display_ljust(f"[{label}]", repo_col_width - 1) + " "
        else:
            repo_col = ""
        line = f"{icon} {repo_col}{prog_col} {mode_col} {name_col}  {prompt_col}".rstrip()
        lines.append(display_truncate(line, max_width))

    return "\n".join(lines)


def _wrap_text(text: str, width: int = 80, indent: int = 4) -> str:
    """Wrap text at word boundaries with indentation.

    Returns multi-line string where each line (including the first) is
    prefixed with `indent` spaces and does not exceed `width` characters.
    """
    prefix = " " * indent
    max_content = width - indent
    if max_content <= 0:
        return prefix + text

    words = text.split()
    lines = []
    current = ""
    for word in words:
        if not current:
            current = word
        elif display_width(current) + 1 + display_width(word) <= max_content:
            current += " " + word
        else:
            lines.append(prefix + current)
            current = word
    if current:
        lines.append(prefix + current)
    return "\n".join(lines) if lines else prefix


def format_verbose_output(
    specs: list, verbosity: int = 1, show_repo: bool = False, *, metadata: bool = False
) -> str:
    """Format specs with expanded detail based on verbosity level."""
    if not specs:
        return ""

    if verbosity >= 3:
        return "Use 'spex show <spec>' for detailed view."

    specs.sort(key=lambda t: t.created_at, reverse=True)

    blocks = [
        format_spec(spec, verbose=verbosity, show_repo=show_repo, metadata=metadata)
        for spec in specs
    ]

    return "\n\n".join(blocks)


def format_json_output(specs: list, *, details: bool = False) -> str:
    """Format specs as a JSON array."""
    specs.sort(key=lambda t: t.created_at, reverse=True)
    if details:
        payload = [t.summary(t.todo_data or []) for t in specs]
    else:
        payload = [_spec_entry(spec) for spec in specs]
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _spec_entry(spec: Spec) -> dict:
    return {"spec_name": spec.name, "spec_path": str(spec.path)}


def _format_completion_lookup(matches: list[Spec], probe: str) -> str:
    """Format completed matches or report unfinished progress from the same scan."""
    matches.sort(key=lambda spec: spec.created_at, reverse=True)
    completed = [_spec_entry(spec) for spec in matches if spec.is_completed]
    if completed:
        result = {"status": "completed", "specs": completed}
    elif probe and matches:
        progress = [
            {**_spec_entry(spec), "done": spec.done, "total": spec.total}
            for spec in matches
        ]
        result = {"status": "unfinished", "specs": progress}
    else:
        result = {"status": "no_match", "specs": []}
    return json.dumps(result, ensure_ascii=False, indent=2)


def filter_specs(specs: list, patterns: list) -> list:
    """Filter specs by name patterns (substring, glob, or regex)."""
    if not patterns:
        return specs

    def matches(name: str, pattern: str) -> bool:
        if pattern.startswith("^"):
            try:
                return re.search(pattern, name) is not None
            except re.error:
                return False
        if "*" in pattern or "?" in pattern:
            return fnmatch.fnmatch(name, pattern)
        return pattern in name

    return [t for t in specs if any(matches(t.name, p) for p in patterns)]


def _build_parser() -> ArgumentParser:
    """Build the argument parser for ``spex list``."""
    parser = ArgumentParser(
        prog="spex list",
        description="List specs with progress.",
    )
    parser.add_argument(
        "--archives",
        action="store_true",
        help="Include archived specs",
    )
    parser.add_argument(
        "--all-projects",
        action="store_true",
        help="Show specs from all projects (disables project filter)",
    )
    parser.add_argument(
        "--prefer-exact",
        action="store_true",
        help="Try an exact spec name across projects before matching within this project",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output as JSON array",
    )
    parser.add_argument(
        "--include-unfinished-on-miss",
        action="store_true",
        help="Return a status object with unfinished progress on a named miss "
        "(requires --json, --must-done, and one pattern)",
    )
    parser.add_argument(
        "--details",
        action="store_true",
        help="Include spec metadata in --json output",
    )
    parser.add_argument(
        "--read-only",
        action="store_true",
        help="List existing specs without writing configuration or trace files",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Increase verbosity (-v, -vv)",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--must-done",
        action="store_true",
        help="Only show completed specs",
    )
    group.add_argument(
        "--must-undone",
        action="store_true",
        help="Only show unfinished specs, including those with pending final hooks",
    )
    group.add_argument(
        "--must-undone-or-locked",
        action="store_true",
        help="Show unfinished specs (including pending final hooks), open todo transactions, "
        "and specs with apply locks",
    )
    parser.add_argument(
        "patterns",
        nargs="*",
        default=[],
        metavar="pattern",
        help="Filter specs by name pattern",
    )
    return parser


def main(argv=None):
    parser = _build_parser()
    args = parser.parse(argv)

    if args.details and not args.json:
        parser.error("--details requires --json")
    if args.prefer_exact and (len(args.patterns) != 1 or args.all_projects or args.archives):
        parser.error("--prefer-exact requires one probe and excludes --all-projects and --archives")
    if args.include_unfinished_on_miss and (
        not args.json or not args.must_done or len(args.patterns) != 1 or args.details
    ):
        parser.error(
            "--include-unfinished-on-miss requires --json, --must-done, "
            "and exactly one pattern, and cannot be used with --details"
        )

    specs = []
    show_repo = True
    if args.prefer_exact and args.patterns[0]:
        candidates, _ = gather_specs(all_projects=True, read_only=args.read_only)
        specs = [spec for spec in candidates if spec.name == args.patterns[0]]
    if not specs:
        specs, show_repo = gather_specs(
            include_archives=args.archives,
            all_projects=args.all_projects,
            read_only=args.read_only,
        )
        specs = filter_specs(specs, args.patterns)
    if args.include_unfinished_on_miss:
        print(_format_completion_lookup(specs, args.patterns[0]))
        return

    if args.must_done:
        specs = [t for t in specs if t.is_completed]
    elif args.must_undone:
        specs = [t for t in specs if not t.is_completed]
    elif args.must_undone_or_locked:
        from spec_lock import status
        from spec_session import SessionError

        def needs_recovery(spec_dir):
            try:
                lock = status(spec_dir)
            except SessionError:
                return True
            return lock.get("command") in ("apply", "apply-one-step")

        specs = [
            t for t in specs
            if not t.is_completed or (t.path / "todo.json.lock").exists()
            or (t.path / "todo.json.lock").is_symlink() or needs_recovery(t.path)
        ]

    if args.json:
        # Empty match is a valid result for callers parsing --json
        # (e.g. resolve-spec-list); do not treat as a script error.
        print(format_json_output(specs, details=args.details))
        return

    if not specs:
        print("No specs found.", file=sys.stderr)
        sys.exit(1)

    verbosity = args.verbose
    if verbosity > 0:
        print(format_verbose_output(specs, verbosity=verbosity, show_repo=show_repo, metadata=True))
    else:
        print(format_output(specs, show_repo=show_repo))


if __name__ == "__main__":
    main()
