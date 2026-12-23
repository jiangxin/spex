#!/usr/bin/env python3
"""Render a Spex template with metadata and output the result."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Optional

from apply_recovery import bind_task, guard_apply
from artifact_context import (
    TASK_ARTIFACT_CONTEXT_BYTES,
    append_missing_artifact_context,
    build_artifact_context,
    read_artifact_source,
)
from cli import ArgumentParser, nonempty_spec_name
from common import (
    find_template_path,
    first_unfinished,
    get_spec_description,
    get_spex_root,
    get_template,
    load_meta,
    load_todo,
    local_iso_timestamp,
    logger,
    resolve_spec_dir,
    sha_from_commit_title,
    strip_front_matter,
    task_phase,
    todo_step_label,
)
from config import get_project_context
from plan_review import build_plan_review_context
from repo_artifacts import bound_repository_worktree
from spec_artifacts import DEFAULT_MAIN, ArtifactError, manifest_entries, read_main_artifact
from spec_session import SESSION_ENV, guard_spec_command
from task_mode import GENERAL, SOFTWARE, template_filename
from template import TemplateError
from template import render as render_template
from todo_helper import normalize_skip_commit

# Review/fix prompt context (Phase 6 compact payloads).
VALID_REVIEW_MODES = ("full", "delta")
_TASK_DESIGN_PROMPTS = ("apply-one-task", "apply-review", "apply-fix")
DEFAULT_REVIEW_PROMPT_MAX_BYTES = 16_384
# Keep at least this many leading bytes when truncating a diff.
_CRITICAL_DIFF_HEAD_BYTES = 4_096
# Truncate lowest-priority fields first when enforcing the size cap.
# Shrink commit_diff before current_task_description so a large diff cannot
# wipe the task body before the critical-head floor applies.
_REVIEW_CONTEXT_TRUNCATE_ORDER = (
    "spec_content_concise",
    "commit_diff",
    "current_task_description",
)
_REVIEW_CONTEXT_PROTECTED = frozenset({
    "open_findings",
    "acceptance_criteria",
    # Task body is required for review/fix prompts; shrink only after
    # non-protected fields (including commit_diff) are exhausted.
    "current_task_description",
})
_ACCEPTANCE_RE = re.compile(
    r"\*\*Acceptance criteria\*\*\s*:\s*(.*?)(?=\n\*\*[A-Z]|\n##\s|\Z)",
    re.DOTALL | re.IGNORECASE,
)


def validate_required_meta(content, metadata):
    """Check that all keys listed in front-matter 'required' are present in metadata."""
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n", content, re.DOTALL)
    if not match:
        return

    front_matter = match.group(1)
    required = []
    in_required = False
    for line in front_matter.splitlines():
        if re.match(r"required:\s*$", line):
            in_required = True
            continue
        if in_required:
            # Match YAML list item format: "  - item_name"
            m = re.match(r"\s+-\s+(.+)", line)
            if m:
                required.append(m.group(1).strip().strip("\"'"))
            else:
                break

    missing = [key for key in required if key not in metadata]
    if missing:
        logger.error(
            "Error: missing required metadata: %s", ", ".join(missing)
        )
        sys.exit(1)


def _format_item_verbose(item, count):
    """Format a single todo item in verbose markdown style."""
    name = item.get("name", "")
    details = item.get("details", "")
    lines = [f"- **{todo_step_label(item['id'], count)}**: {name}"]
    if details:
        for line in details.splitlines():
            lines.append(f"  {line}" if line else "")
    return "\n".join(lines)


def _format_item_brief(item, count):
    """Format a single todo item as a brief one-liner."""
    label = todo_step_label(item["id"], count)
    return f"- {label}: {item.get('name', '')} *(details omitted)*"


def _format_item_concise(item, count):
    """Format a single todo item as a concise one-liner (id + name only)."""
    return f"- **{todo_step_label(item['id'], count)}**: {item.get('name', '')}"


def _trim_spec_content(spec_content, description=None):
    """Trim spec content for commit context using include/exclude strategy.

    Include (primary): if requirement or user-clarification sections exist,
    keep only those. Exclude (fallback): otherwise drop detailed-design,
    test-plan, constraints and keep the rest.
    """
    if not spec_content:
        return ""

    from common import parse_front_matter_description, strip_front_matter

    if description is None:
        description = parse_front_matter_description(spec_content)

    include_sections = {"requirement", "user-clarification"}
    exclude_sections = {"detailed-design", "test-plan", "constraints"}
    marker_pattern = re.compile(r"<!--\s*spex:begin:([a-z-]+)\s*-->")

    markers = list(marker_pattern.finditer(spec_content))
    if markers:
        parsed = []
        for i, m in enumerate(markers):
            name = m.group(1)
            start = m.end()
            end = markers[i + 1].start() if i + 1 < len(markers) else len(
                spec_content
            )
            parsed.append((name, spec_content[start:end].strip()))

        found_include = any(n in include_sections for n, _ in parsed)
        if found_include:
            seen = set()
            kept = []
            for name, content in parsed:
                if name in include_sections and name not in seen:
                    seen.add(name)
                    kept.append(content)
        else:
            kept = [c for n, c in parsed if n not in exclude_sections]
    else:
        body = strip_front_matter(spec_content)
        heading_pattern = re.compile(r"^(# .+)", re.MULTILINE)
        splits = heading_pattern.split(body)

        include_headings = {"# Requirement", "# User Clarification"}
        exclude_headings = {"# Detailed Design", "# Test Plan",
                            "# Constraints"}

        all_sections = []
        i = 1
        while i < len(splits):
            heading = splits[i].strip()
            content = splits[i + 1] if i + 1 < len(splits) else ""
            all_sections.append((heading, heading + content.rstrip()))
            i += 2

        found_include = any(h in include_headings for h, _ in all_sections)
        if found_include:
            seen = set()
            kept = []
            for h, s in all_sections:
                if h in include_headings and h not in seen:
                    seen.add(h)
                    kept.append(s)
        else:
            kept = [s for h, s in all_sections if h not in exclude_headings]

    parts = []
    if description:
        parts.append(description)
    if kept:
        parts.append("\n\n".join(kept))
    return "\n\n".join(parts)


def normalize_review_mode(mode) -> str:
    """Return a valid review mode (`full` or `delta`); default `full`."""
    value = (mode or "").strip().lower()
    if value in VALID_REVIEW_MODES:
        return value
    return "full"


def measure_prompt_bytes(text: str) -> int:
    """Return UTF-8 byte length of a prompt string."""
    if not text:
        return 0
    return len(str(text).encode("utf-8"))


def extract_acceptance_criteria(task_text: str) -> str:
    """Extract acceptance criteria from a task description/details block."""
    if not task_text:
        return ""
    match = _ACCEPTANCE_RE.search(task_text)
    if match:
        return match.group(1).strip()
    # Fallback: last non-empty paragraph mentioning "acceptance".
    for block in reversed(re.split(r"\n{2,}", task_text)):
        if re.search(r"acceptance\s+criteria", block, re.IGNORECASE):
            return block.strip()
    return ""


def should_render_delta_prompt(review_data: Optional[dict]) -> bool:
    """True only when a delta review is warranted (batch/open has major).

    Minor-only batches must not render or launch a delta review prompt.
    After ``complete-batch`` clears pending flags, ``awaiting_delta`` is the
    durable signal that a major batch still requires delta.
    """
    if not isinstance(review_data, dict):
        return False
    import review_helper

    data = review_helper.normalize_review_state(dict(review_data))
    if bool(data.get("awaiting_delta")):
        return True
    pending = list(data.get("pending_findings") or [])
    if pending:
        return bool(data.get("pending_has_major"))
    return any(
        item.get("severity") == "major"
        for item in review_helper.get_open_findings(data)
    )


def is_check_evidence_reusable(
    evidence,
    head_sha: str,
    required_commands=None,
    *,
    tree_clean: Optional[bool] = None,
    spex_root=None,
    cwd=None,
    general=False,
) -> bool:
    """True when lint/test evidence may be reused for the current HEAD.

    Evidence is reusable only when all of the following hold:
    - evidence normalizes and every check exited 0
    - evidence ``commit_sha`` matches ``head_sha``
    - project tree is clean outside spex_root
    - optional ``required_commands`` are all present in the evidence
    """
    import review_helper

    if not head_sha or not str(head_sha).strip():
        return False
    normalized = review_helper.normalize_check_evidence(evidence, general=general)
    if not normalized:
        return False
    if not review_helper.evidence_is_successful(normalized, head_sha):
        return False
    if general and not review_helper.sha_matches(head_sha, review_helper.get_head_sha(cwd)):
        return False
    if tree_clean is None:
        tree_clean, _ = review_helper.is_project_tree_clean(
            spex_root=spex_root, cwd=cwd,
        )
    if not tree_clean:
        return False
    if required_commands:
        have = {
            str(item.get("command", ""))
            for item in (normalized.get("checks") or normalized.get("acceptance_evidence") or [])
            if isinstance(item, dict)
        }
        for command in required_commands:
            if command not in have:
                return False
    return True


def _truncate_utf8(text: str, max_bytes: int, suffix: str = "\n…[truncated]") -> str:
    """Truncate ``text`` to at most ``max_bytes`` UTF-8 bytes."""
    if max_bytes <= 0:
        return ""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    suffix_bytes = suffix.encode("utf-8")
    keep = max_bytes - len(suffix_bytes)
    if keep <= 0:
        return ""
    clipped = raw[:keep]
    while clipped:
        try:
            return clipped.decode("utf-8") + suffix
        except UnicodeDecodeError:
            clipped = clipped[:-1]
    return ""


def apply_prompt_size_cap(
    fields: dict,
    max_bytes: int,
    *,
    protected=None,
    truncate_order=None,
) -> dict:
    """Return a copy of string fields truncated to fit ``max_bytes`` total.

    Protected keys (findings, acceptance criteria) are truncated only after
    all lower-priority fields are exhausted. Diff keeps a critical head when
    the budget still allows it.
    """
    if max_bytes <= 0:
        return {k: "" if isinstance(v, str) else v for k, v in fields.items()}

    out = dict(fields)
    protected_keys = set(protected or _REVIEW_CONTEXT_PROTECTED)
    order = list(truncate_order or _REVIEW_CONTEXT_TRUNCATE_ORDER)

    def _total() -> int:
        return sum(
            measure_prompt_bytes(v) for v in out.values() if isinstance(v, str)
        )

    def _shrink(key: str) -> None:
        if key not in out or not isinstance(out.get(key), str):
            return
        current = out[key]
        current_size = measure_prompt_bytes(current)
        if current_size == 0:
            return
        overflow = _total() - max_bytes
        if overflow <= 0:
            return
        target = max(0, current_size - overflow)
        if key == "commit_diff":
            others = _total() - current_size
            room = max_bytes - others
            if room >= _CRITICAL_DIFF_HEAD_BYTES:
                target = max(
                    target,
                    min(_CRITICAL_DIFF_HEAD_BYTES, current_size),
                )
            else:
                target = max(0, min(target, max(room, 0)))
        out[key] = _truncate_utf8(current, target)

    # First pass: truncate non-protected fields in priority order.
    for key in order:
        if _total() <= max_bytes:
            break
        if key in protected_keys:
            continue
        _shrink(key)

    # Second pass: shrink protected fields only if still over budget.
    if _total() > max_bytes:
        for key in list(dict.fromkeys(
            [k for k in order if k in protected_keys]
            + list(protected_keys)
        )):
            if _total() <= max_bytes:
                break
            _shrink(key)

    # Final force: shrink remaining strings in truncate order first so
    # commit_diff is reduced before current_task_description.
    if _total() > max_bytes:
        force_keys = list(order) + [
            k for k in out
            if k not in order and isinstance(out.get(k), str)
        ]
        for key in force_keys:
            if _total() <= max_bytes:
                break
            if isinstance(out.get(key), str) and out[key]:
                _shrink(key)
    return out


def _git_text(args: list, cwd: Optional[str] = None) -> str:
    """Run a git command and return stdout text, or empty on failure."""
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return ""
    if result.returncode != 0:
        return ""
    return (result.stdout or "").strip()


def fetch_review_diff(
    commit_sha: str,
    *,
    mode: str = "full",
    base_sha: str = "",
    fixed_sha: str = "",
    cwd: Optional[str] = None,
    max_bytes: Optional[int] = None,
) -> str:
    """Return the commit or fix-range diff for review/fix context."""
    mode = normalize_review_mode(mode)
    text = ""
    if mode == "delta" and base_sha and (fixed_sha or commit_sha):
        end = fixed_sha or commit_sha
        text = _git_text(
            ["diff", f"{base_sha}..{end}", "--"], cwd=cwd,
        )
        if not text:
            text = _git_text(
                ["diff", base_sha, end, "--"], cwd=cwd,
            )
    elif commit_sha:
        text = _git_text(["show", "--format=", "--patch", commit_sha], cwd=cwd)
        if not text:
            text = _git_text(["diff", f"{commit_sha}^!", "--"], cwd=cwd)
    if not text:
        return ""
    limit = max_bytes if max_bytes is not None else DEFAULT_REVIEW_PROMPT_MAX_BYTES
    if measure_prompt_bytes(text) > limit:
        return _truncate_utf8(text, limit)
    return text


def _format_current_task_compact(task_description: str) -> str:
    """Keep id/name/details but drop future/completed noise (already excluded)."""
    return (task_description or "").strip()


def build_compact_review_context(
    metadata: dict,
    *,
    mode: str = "full",
    review_data: Optional[dict] = None,
    finding_id: str = "",
    commit_sha: str = "",
    max_bytes: int = DEFAULT_REVIEW_PROMPT_MAX_BYTES,
    cwd: Optional[str] = None,
    include_diff: bool = True,
) -> dict:
    """Build compact metadata fields for apply-review / apply-fix prompts.

    Includes current task, acceptance criteria, relevant spec summary, open
    finding batch, and required diff. Excludes completed/future task bodies,
    completed finding details, and full long spec sections.
    """
    import review_helper

    mode = normalize_review_mode(mode)
    data = None
    if isinstance(review_data, dict):
        data = review_helper.normalize_review_state(dict(review_data))

    sha = (
        commit_sha
        or (data.get("commit_sha") if data else "")
        or metadata.get("commit_sha")
        or ""
    )
    base_sha = (data.get("fix_base_commit_sha") if data else "") or ""
    fixed_sha = (data.get("fixed_commit_sha") if data else "") or sha

    # Spec summary only (never the full long document).
    spec_summary = metadata.get("spec_content_concise") or ""
    if not spec_summary:
        spec_summary = _trim_spec_content(
            metadata.get("spec_content") or "", metadata.get("description") or None,
        )

    task_desc = _format_current_task_compact(
        metadata.get("current_task_description") or "",
    )
    acceptance = extract_acceptance_criteria(task_desc)
    if not acceptance:
        acceptance = extract_acceptance_criteria(
            metadata.get("current_task_details") or "",
        )

    open_findings = "(no open findings)"
    has_major = False
    finding_ids: list = []
    open_items: list = []
    if finding_id and data is not None:
        item = review_helper.get_finding_by_id(data, finding_id)
        if item is not None and not item.get("completed_at"):
            open_items = [item]
            open_findings = review_helper._format_finding_markdown(item)
            has_major = item.get("severity") == "major"
            finding_ids = [finding_id]
        elif item is not None and item.get("completed_at"):
            open_findings = "(requested finding is already completed)"
    elif data is not None:
        open_items = review_helper.get_open_findings(data)
        # Prefer pending batch when set (fix/delta context).
        pending = list(data.get("pending_findings") or [])
        if pending:
            by_id = {item.get("id"): item for item in open_items}
            batch = [by_id[i] for i in pending if i in by_id]
            open_items = batch or open_items
        has_major = any(i.get("severity") == "major" for i in open_items)
        if pending:
            has_major = bool(data.get("pending_has_major")) or has_major
        finding_ids = [
            i.get("id", "") for i in open_items if i.get("id")
        ]
        open_findings = (
            review_helper._format_open_findings_markdown(open_items)
            if open_items
            else "(no open findings)"
        )

    # Reserve headroom for template boilerplate (~6–8 KiB).
    content_budget = max(1024, max_bytes - 8_192)

    commit_diff = ""
    if include_diff and sha:
        # Cap the initial fetch so the diff cannot monopolize the content
        # budget (leave room for task description + protected fields).
        diff_budget = max(
            _CRITICAL_DIFF_HEAD_BYTES,
            min(max_bytes // 2, content_budget // 2),
        )
        commit_diff = fetch_review_diff(
            sha,
            mode=mode,
            base_sha=base_sha,
            fixed_sha=fixed_sha,
            cwd=cwd,
            max_bytes=diff_budget,
        )

    fields = {
        "spec_content_concise": spec_summary,
        "current_task_description": task_desc,
        "acceptance_criteria": acceptance,
        "open_findings": open_findings,
        "commit_diff": commit_diff,
    }
    capped = apply_prompt_size_cap(fields, content_budget)

    evidence = data.get("check_evidence") if data else None
    bind_sha = sha or head_sha_fallback(cwd)
    reusable = False
    if evidence and bind_sha:
        reusable = is_check_evidence_reusable(
            evidence, bind_sha, tree_clean=None, cwd=cwd,
            general=metadata.get("task_mode") == GENERAL,
        )

    pending_has_major = False
    if data is not None:
        pending_has_major = bool(data.get("pending_has_major")) or has_major

    return {
        "review_mode": mode,
        "mode": mode,
        "spec_content": "",  # drop full long sections from review/fix context
        "spec_content_concise": capped["spec_content_concise"],
        "completed_tasks": "",
        "completed_tasks_concise": "",
        "future_tasks": "",
        "future_tasks_concise": "",
        "current_task_description": capped["current_task_description"],
        "acceptance_criteria": capped["acceptance_criteria"],
        "open_findings": capped["open_findings"],
        "commit_diff": capped["commit_diff"],
        "fix_base_commit_sha": base_sha,
        "fixed_commit_sha": fixed_sha if mode == "delta" else "",
        "has_major": has_major,
        "pending_has_major": pending_has_major,
        "finding_ids": ", ".join(finding_ids),
        "finding_id_list": finding_ids,
        "check_evidence_reusable": reusable,
        "prompt_max_bytes": max_bytes,
    }


def head_sha_fallback(cwd: Optional[str] = None) -> str:
    """Best-effort HEAD SHA for evidence binding (empty when unavailable)."""
    import review_helper

    return review_helper.get_head_sha(cwd=cwd)


def _task_hint(details, label):
    """Read an explicitly labeled line from the current task details."""
    match = re.search(
        rf"^[ \t]*(?:{label})[ \t]*[:：][ \t]*([^\r\n]+)",
        details, re.IGNORECASE | re.MULTILINE,
    )
    return match[1].strip() if match else ""


def _comment_continues(line, in_comment):
    """Track HTML comments while ignoring delimiters in inline code."""
    while line:
        if in_comment:
            _, closed, line = line.partition("-->")
            if not closed:
                return True
            in_comment = False
            continue
        token = re.search(r"<!--|`+", line)
        if not token:
            break
        if token[0] == "<!--":
            in_comment = True
            line = line[token.end():]
            continue
        span = re.match(r"(`+)(?!`).*?(?<!`)\1(?!`)", line[token.start():])
        line = line[token.start() + span.end():] if span else line[token.end():]
    return in_comment


def _spec_headings(lines):
    """Yield line offsets, levels, and titles of top-level ATX headings."""
    fence = ""
    in_comment = False
    for index, line in enumerate(lines):
        if not in_comment:
            marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
            if fence:
                if marker and marker[1].startswith(fence) and not marker[2].strip():
                    fence = ""
                continue
            if marker and (marker[1][0] == "~" or "`" not in marker[2]):
                fence = marker[1]
                continue
            if line.expandtabs(4).startswith("    "):
                continue
            heading = re.match(r"^ {0,3}(#{1,6})(?:[ \t]+(.*))?$", line)
            if heading:
                title = re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", heading[2] or "").strip()
                yield index, len(heading[1]), title
        in_comment = _comment_continues(line, in_comment)


def _spec_excerpt(content, references):
    """Return explicitly selected sections if every reference is unambiguous."""
    if not references:
        return ""
    lines = content.splitlines()
    headings = list(_spec_headings(lines))
    names = dict.fromkeys(name.strip() for name in re.split(r"[,;，；]", references))
    sections = []
    for name in names:
        if not name:
            return ""
        matches = [(index, level) for index, level, title in headings if title == name]
        if len(matches) != 1:
            return ""
        start, level = matches[0]
        end = next(
            (index for index, depth, _ in headings if index > start and depth <= level),
            len(lines),
        )
        sections.append("\n".join(lines[start:end]).rstrip())
    return "\n\n".join(sections)


def _build_task_context(
    spec_dir, verbose_items=20, *, include_scope=False, manifest=None, require_main=False,
):
    """Extract task context from a spec directory.

    Reads spec.md and todo.json, computes completed/current/future task info.

    Args:
        spec_dir: Path to the spec directory.
        verbose_items: Max number of items to show with full details.
            Items beyond this limit are shown in brief format.
        include_scope: Add the current task's hints and specification excerpt.

    Returns:
        Dict with keys: spec_content, completed_tasks, current_task_id,
        current_task_description, current_commit_title, resume_phase,
        skip_commit, future_tasks.
    """
    spec_path = spec_dir / DEFAULT_MAIN.path
    if manifest is not None:
        spec_path = spec_dir / manifest_entries(manifest)[0].path
        spec_content = read_main_artifact(spec_dir, manifest)
        if spec_content is None and require_main:
            raise FileNotFoundError(f"{spec_path} not found")
        spec_content = spec_content or ""
    elif spec_path.exists():
        spec_content = spec_path.read_text(encoding="utf-8")
    else:
        spec_content = ""
    spec_content_concise = _trim_spec_content(spec_content, get_spec_description(spec_dir))

    todo = load_todo(spec_dir)
    count = len(todo or [])
    current_details = ""
    if todo:
        done = [item for item in todo if item.get("completed_at")]
        if len(done) <= verbose_items:
            completed_tasks = "\n\n".join(
                _format_item_verbose(item, count) for item in done
            )
        else:
            brief_items = done[:-verbose_items]
            verbose_part = done[-verbose_items:]
            parts = [_format_item_brief(item, count) for item in brief_items]
            parts.extend(_format_item_verbose(item, count) for item in verbose_part)
            completed_tasks = "\n\n".join(parts)
        completed_tasks_concise = "\n".join(
            _format_item_concise(item, count) for item in done
        )

        undone = [item for item in todo if not item.get("completed_at")]
        if undone:
            current = undone[0]
            current_details = current.get("details") or ""
            task_id = current.get("id", "")
            current_task_id = task_id
            current_task_description = _format_item_verbose(current, count)
            current_commit_title = current.get("commit_title") or ""
            resume_phase = task_phase(current)
            skip_commit = normalize_skip_commit(current.get("skip_commit"))

            future = undone[1:]
            if future:
                if len(future) <= verbose_items:
                    future_tasks = "\n\n".join(
                        _format_item_verbose(item, count) for item in future
                    )
                else:
                    verbose_part = future[:verbose_items]
                    brief_items = future[verbose_items:]
                    parts = [
                        _format_item_verbose(item, count) for item in verbose_part
                    ]
                    parts.extend(
                        _format_item_brief(item, count) for item in brief_items
                    )
                    future_tasks = "\n\n".join(parts)
                future_tasks_concise = "\n".join(
                    _format_item_concise(item, count) for item in future
                )
            else:
                future_tasks = ""
                future_tasks_concise = ""
        else:
            current_task_id = ""
            current_task_description = ""
            current_commit_title = ""
            resume_phase = "implement"
            skip_commit = normalize_skip_commit(None)
            future_tasks = ""
            future_tasks_concise = ""
    else:
        completed_tasks = ""
        completed_tasks_concise = ""
        current_task_id = ""
        current_task_description = ""
        current_commit_title = ""
        resume_phase = "implement"
        skip_commit = normalize_skip_commit(None)
        future_tasks = ""
        future_tasks_concise = ""

    context = {
        "spec_content": spec_content,
        "spec_content_concise": spec_content_concise,
        "completed_tasks": completed_tasks,
        "completed_tasks_concise": completed_tasks_concise,
        "current_task_id": current_task_id,
        "current_task_label": (
            todo_step_label(current_task_id, count) if current_task_id else ""
        ),
        "current_task_description": current_task_description,
        "current_commit_title": current_commit_title,
        "resume_phase": resume_phase,
        "skip_commit": skip_commit,
        "future_tasks": future_tasks,
        "future_tasks_concise": future_tasks_concise,
    }
    if include_scope and current_task_id:
        references = _task_hint(current_details, "Spec sections|规格章节")
        context.update(
            implementation_spec_path=str(spec_path.resolve()),
            implementation_spec_excerpt=_spec_excerpt(spec_content, references),
            acceptance_commands=_task_hint(current_details, "Acceptance commands|验收命令"),
            known_files=_task_hint(current_details, "Known files|已知文件"),
            dependencies=_task_hint(current_details, "Dependencies|依赖"),
        )
    return context



def _current_task(spec_dir):
    return first_unfinished(load_todo(spec_dir)) or {}


def _task_worktree(meta, checkout, spec_dir):
    if checkout.get("worktree"):
        return Path(checkout["worktree"])
    if meta:
        return bound_repository_worktree(meta.to_dict(), get_project_context(), spec_dir)
    return None


def _build_metadata(template_name, spec_name=None):
    """Build the metadata dict for template rendering.

    Different template names may produce different metadata.
    """
    if template_name in ("modify-spec", "modify-todo") and spec_name:
        from modify_stage import editing_directory, staged_todo_path

        spec_dir = resolve_spec_dir(spec_name)
        with guard_spec_command(spec_dir) as active:
            candidate = editing_directory(spec_dir, active)
            staged = candidate != spec_dir
            if staged:
                staged_todo_path(candidate)
            metadata = _build_spec_metadata(template_name, spec_dir.name, candidate, staged=staged)
            metadata["spec_name"] = spec_dir.name
            return metadata
    if template_name.startswith("apply-") and spec_name:
        spec_dir = resolve_spec_dir(spec_name)
        select_task = template_name == "apply-one-task"
        with guard_apply(spec_dir, write=select_task) as active:
            try:
                task = None
                checkout = {}
                if template_name in _TASK_DESIGN_PROMPTS:
                    task = _current_task(spec_dir)
                    if active and task.get("id"):
                        from apply_commit import task_source_checkout

                        bound = bind_task(spec_dir, task) if select_task else None
                        checkout = task_source_checkout(spec_dir, task, bound)
                return _build_spec_metadata(
                    template_name, spec_name, spec_dir, task=task,
                    checkout=checkout, require_main=bool(active and task),
                )
            except (OSError, ValueError) as exc:
                raise SystemExit(f"{spec_dir}: {exc}") from exc
    return _build_spec_metadata(template_name, spec_name)


def _build_spec_metadata(
    template_name, spec_name, spec_dir=None, *,
    staged=False, task=None, checkout=None, require_main=False,
):
    if template_name == "create-todo" and not spec_name:
        raise TemplateError("create-todo.md requires a spec name")
    metadata = {}
    if spec_name:
        spec_dir = spec_dir if spec_dir is not None else resolve_spec_dir(spec_name)
        metadata["spec_name"] = spec_dir.name
        if staged:
            from modify_stage import read_staged_meta

            meta = read_staged_meta(spec_dir)
        else:
            meta = load_meta(spec_dir)
        if meta:
            metadata.update(meta.to_dict())
    if not metadata:
        ctx = get_project_context()
        metadata["workdir"] = str(ctx.top_workdir) if ctx.in_git_workdir() else ""
        metadata["remote_url"] = ctx.remote_url
        metadata["branch"] = ctx.branch
        metadata["user_name"] = ctx.user_name
        metadata["user_email"] = ctx.user_email
        if ctx.main_worktree:
            metadata["main_worktree"] = ctx.main_worktree
        metadata["created_at"] = local_iso_timestamp()
        metadata["name"] = ""

    if template_name in ("apply-commit", "apply-review", "apply-fix"):
        metadata["spex_root"] = ""
        workdir = metadata.get("workdir", "")
        if workdir:
            try:
                spex_root = get_spex_root()
                rel = os.path.relpath(spex_root, workdir)
                if not rel.startswith(".."):
                    metadata["spex_root"] = rel
            except (ValueError, RuntimeError):
                pass
        ctx = get_project_context()
        if (metadata.get("user_name") == ctx.user_name
                and metadata.get("user_email") == ctx.user_email):
            metadata["user_name"] = ""
            metadata["user_email"] = ""
    if template_name == "create-todo" and spec_name:
        metadata["spec_name"] = spec_dir.name
        manifest = meta.artifacts if meta else []
        metadata["spec_content"] = read_main_artifact(spec_dir, manifest)
        if metadata["spec_content"] is None:
            raise FileNotFoundError(f"{spec_dir / DEFAULT_MAIN.path} not found")
        context = build_artifact_context(spec_dir, manifest, source=spec_dir.name)
        metadata.update(
            artifact_index=context.artifact_index, artifact_context=context.artifact_context,
        )
    elif template_name != "spec-template" and spec_name:
        modify = template_name in ("modify-spec", "modify-todo")
        manifest = meta.artifacts if meta else []
        metadata.update(_build_task_context(
            spec_dir, include_scope=template_name == "apply-one-task", manifest=manifest,
            require_main=require_main,
        ))
        if modify:
            context = build_artifact_context(spec_dir, manifest, source=spec_name)
            metadata.update(
                artifact_index=context.artifact_index, artifact_context=context.artifact_context,
            )
        elif task and template_name in _TASK_DESIGN_PROMPTS:
            checkout = checkout or {}
            worktree = _task_worktree(meta, checkout, spec_dir)
            details = task.get("details") or ""
            context = build_artifact_context(
                spec_dir, manifest, details=details,
                source=f"step-{task['id']}", max_bytes=TASK_ARTIFACT_CONTEXT_BYTES,
                repository=(worktree, checkout.get("base_head")),
            )
            metadata.update(
                artifact_index=context.artifact_index, artifact_context=context.artifact_context,
                artifact_scoped=context.scoped,
            )
            if context.scoped:
                metadata["spec_content_concise"] = _truncate_utf8(
                    metadata["spec_content_concise"], 768,
                )
            if context.omitted or context.artifact_index or context.binary:
                name = shlex.quote(spec_dir.name)
                metadata["artifact_recovery"] = (
                    "Read each omitted source before acting. Use the exact reference with "
                    f"`spex prompt task-source {name} --ref '<reference>'` "
                    "under the current apply lock."
                )
                if context.binary:
                    metadata["artifact_recovery"] += (
                        " For binary repository files, add `--raw` and direct stdout to a file."
                    )

    metadata["spex_skill_dir"] = str(Path(__file__).resolve().parent.parent)
    return metadata


def _enrich_review_metadata(
    metadata, spec_name, commit_sha=None, finding_id=None, mode=None,
):
    """Add review-loop fields from review-step-N.json and CLI args.

    Builds a compact full/delta context: current task, acceptance criteria,
    relevant spec summary, open finding batch, and required diff. Excludes
    completed/future task bodies and completed finding details.
    """
    import review_helper

    metadata["spex_skill_dir"] = str(Path(__file__).resolve().parent.parent)
    step_id = metadata.get("current_task_id") or ""
    metadata["step_id"] = step_id
    metadata["finding_id"] = finding_id or ""
    review_mode = normalize_review_mode(mode)
    metadata["skip_delta"] = False

    review_data = None
    path = None
    if step_id and spec_name:
        path = review_helper.resolve_review_path(spec_name, step_id)
        metadata["review_file"] = str(path)
        if path.is_file():
            review_data = review_helper.load_review(path)
            expected_sha = sha_from_commit_title(metadata.get("current_commit_title"))
            review_helper.validate_review_commit(path, review_data, expected_sha)
            review_helper.validate_review_commit(path, review_data, commit_sha)
            # Prefer explicit CLI mode; else file mode; else full.
            if mode is None:
                review_mode = normalize_review_mode(review_data.get("mode"))
            metadata["review_round"] = int(review_data.get("round", 1))
            metadata["commit_sha"] = (
                commit_sha or review_data.get("commit_sha") or ""
            )
            if finding_id:
                item = review_helper.get_finding_by_id(review_data, finding_id)
                if item is None:
                    logger.error(
                        "Error: finding id '%s' not found in %s",
                        finding_id, path.name,
                    )
                    sys.exit(1)
                if item.get("completed_at"):
                    logger.error(
                        "Error: finding id '%s' is already completed",
                        finding_id,
                    )
                    sys.exit(1)
                metadata["finding_id"] = finding_id
        else:
            metadata["review_round"] = 1
            metadata["commit_sha"] = commit_sha or ""
    else:
        metadata.setdefault("commit_sha", commit_sha or "")
        metadata.setdefault("review_round", 1)
        metadata.setdefault("review_file", "")

    if commit_sha:
        metadata["commit_sha"] = commit_sha

    metadata["review_mode"] = review_mode
    metadata["mode"] = review_mode

    if review_mode == "delta" and not should_render_delta_prompt(review_data):
        metadata["skip_delta"] = True
        metadata["open_findings"] = "(delta review skipped: minor-only batch)"
        metadata["has_major"] = False
        metadata["check_evidence_reusable"] = False
        metadata["commit_diff"] = ""
        metadata["acceptance_criteria"] = extract_acceptance_criteria(
            metadata.get("current_task_description") or "",
        )
        # Still drop bulky context so callers never see full payloads.
        metadata["spec_content"] = ""
        metadata["completed_tasks"] = ""
        metadata["completed_tasks_concise"] = ""
        metadata["future_tasks"] = ""
        metadata["future_tasks_concise"] = ""
        return metadata

    # Consuming a warranted delta: persist mode=delta and clear the
    # durable awaiting_delta marker so Phase 7 / hard-cap paths do not
    # re-enter 6e after this prompt launches.
    if (
        review_mode == "delta"
        and isinstance(review_data, dict)
        and path is not None
        and path.is_file()
    ):
        review_data = review_helper.normalize_review_state(review_data)
        review_data["mode"] = "delta"
        review_data["awaiting_delta"] = False
        review_helper.save_review(path, review_data)

    compact = build_compact_review_context(
        metadata,
        mode=review_mode,
        review_data=review_data,
        finding_id=finding_id or "",
        commit_sha=metadata.get("commit_sha") or "",
        cwd=metadata.get("spex_worktree") or metadata.get("workdir") or None,
    )
    metadata.update(compact)
    return metadata


def render_prompt(name, spec_name=None, extra_vars=None, metadata=None):
    """Render a template by name and return the result string.

    Args:
        name: Template name without .md extension (e.g. "spec-template").
        spec_name: Optional spec name for spec-specific metadata.
        extra_vars: Optional dict of additional variables to merge into metadata.
        metadata: Optional pre-built metadata dict. Skips _build_metadata when provided.

    Returns:
        Rendered template content with front-matter stripped.
    """
    if metadata is None:
        metadata = _build_metadata(name, spec_name)
        if extra_vars:
            metadata.update((key, value) for key, value in extra_vars.items() if key != "task_mode")
    content = get_template(template_filename(name, metadata.get("task_mode", SOFTWARE)))

    if name == "create-todo":
        spec_content = metadata.get("spec_content")
        if not isinstance(spec_content, str) or not spec_content.strip():
            raise TemplateError("create-todo.md requires a non-empty main document")

    # All-done detection for task-based templates.
    # apply-one-task / apply-commit: empty description means no current task.
    # apply-review / apply-fix: do NOT reuse the empty-description gate after
    # compact enrichment / size capping (description may be truncated). Gate
    # on pre-enrich task id instead.
    if name in ("apply-one-task", "apply-commit") and not metadata.get(
        "current_task_description",
    ):
        return ""
    if name in ("apply-review", "apply-fix") and not (
        metadata.get("current_task_id") or metadata.get("step_id")
    ):
        return ""

    validate_required_meta(content, metadata)
    if name == "create-todo":
        # Preserve the specification's own front matter in custom prompts.
        rendered = render_template(strip_front_matter(content), metadata)
        if not rendered.strip():
            raise TemplateError("create-todo.md rendered an empty prompt")
        return append_missing_artifact_context(rendered, metadata, include_main=True)
    if name in ("modify-spec", "modify-todo"):
        rendered = render_template(strip_front_matter(content), metadata)
        return append_missing_artifact_context(rendered, metadata, include_main=True)
    rendered = strip_front_matter(render_template(content, metadata))
    if name in _TASK_DESIGN_PROMPTS:
        return append_missing_artifact_context(rendered, metadata)
    return rendered


def _output_rendered(rendered, output_path):
    """Write rendered content to file or stdout."""
    if output_path:
        out_path = Path(output_path)
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(rendered, encoding="utf-8")
        except OSError as exc:
            logger.error("Error writing output '%s': %s", out_path, exc)
            sys.exit(1)
    else:
        print(rendered)


def _absolute_spec_path(value):
    path = Path(value)
    if not path.is_absolute():
        raise argparse.ArgumentTypeError("review-plan requires an absolute spec path")
    return path


def _build_parser():
    """Build the top-level parser with subcommand sub-parsers."""
    parser = ArgumentParser(
        prog="spex prompt",
        description="Render Spex templates with metadata.",
    )
    subs = parser.add_subparsers(dest="subcmd", title="Subcommands")

    p = subs.add_parser("review-plan", help="Render a read-only plan review prompt")
    p.add_argument(
        "spec_path", type=_absolute_spec_path, help="Absolute spec path selected by spex list",
    )
    p.add_argument(
        "--stdin", action="store_true", dest="stdin_flag",
        help="Read the redacted review focus from stdin",
    )

    # apply-one-task
    p = subs.add_parser(
        "apply-one-task",
        description="Render apply-one-task template with spec metadata.",
        help="Render prompt for the next undone task",
    )
    p.add_argument(
        "name", type=nonempty_spec_name, metavar="<spec-name>", help="Spec name (required)",
    )
    p.add_argument(
        "--json", action="store_true", dest="json_mode",
        help="Output JSON with task_id and prompt",
    )
    p.add_argument(
        "-o", "--output", help="Output file path (default: stdout)",
    )

    # apply-commit
    p = subs.add_parser(
        "apply-commit",
        description="Render apply-commit template with spec metadata.",
        help="Render commit instructions for the current task",
    )
    p.add_argument("name", nargs="?", type=nonempty_spec_name,
                   metavar="<spec-name>", help="Spec name")
    p.add_argument(
        "--stdin", action="store_true", dest="stdin_flag",
        help="Read raw text from stdin as prompt_context",
    )
    p.add_argument(
        "-o", "--output", help="Output file path (default: stdout)",
    )

    p.add_argument("--json", action="store_true", dest="json_mode")

    # apply-review
    p = subs.add_parser(
        "apply-review",
        description="Render apply-review template with spec metadata.",
        help="Render review instructions for the current task commit",
    )
    p.add_argument("name", type=nonempty_spec_name, metavar="<spec-name>",
                   help="Spec name (required)")
    p.add_argument(
        "--commit", dest="commit_sha", default=None,
        help="Commit SHA under review (default: from review file)",
    )
    p.add_argument(
        "--mode", dest="mode", default=None, choices=list(VALID_REVIEW_MODES),
        help="Review mode: full (default) or delta (post-fix majors only)",
    )
    p.add_argument(
        "--json", action="store_true", dest="json_mode",
        help="Output JSON with prompt and review metadata",
    )
    p.add_argument(
        "-o", "--output", help="Output file path (default: stdout)",
    )

    # apply-fix
    p = subs.add_parser(
        "apply-fix",
        description=(
            "Render apply-fix template for one open finding batch "
            "(all pending/open findings for the current review round)."
        ),
        help="Render batch fix instructions for open findings",
    )
    p.add_argument("name", type=nonempty_spec_name, metavar="<spec-name>",
                   help="Spec name (required)")
    p.add_argument(
        "--finding-id", default=None, dest="finding_id",
        help=(
            "Optional legacy single finding id; when omitted the full "
            "pending/open batch is rendered"
        ),
    )
    p.add_argument(
        "--commit", dest="commit_sha", default=None,
        help="Commit SHA under fix (default: from review file)",
    )
    p.add_argument(
        "--json", action="store_true", dest="json_mode",
        help="Output JSON with prompt and review metadata",
    )
    p.add_argument(
        "-o", "--output", help="Output file path (default: stdout)",
    )

    source = subs.add_parser("task-source", help="Read a source bound to the current task")
    source.add_argument("name", type=nonempty_spec_name, metavar="<spec-name>")
    source.add_argument("--ref", required=True, help="Exact document or repository reference")
    source.add_argument("--raw", action="store_true", help="Write exact unanchored Git file bytes")

    # modify-spec
    p = subs.add_parser(
        "modify-spec",
        description="Render modify-spec template with spec metadata.",
        help="Render prompt for modifying a spec",
    )
    p.add_argument(
        "name", type=nonempty_spec_name, metavar="<spec-name>", help="Spec name (required)",
    )
    p.add_argument(
        "--stdin", action="store_true", dest="stdin_flag",
        help="Read raw text from stdin as prompt_context",
    )
    p.add_argument(
        "--json", action="store_true", dest="json_mode",
        help="Output JSON with rendered prompt",
    )
    p.add_argument(
        "-o", "--output", help="Output file path (default: stdout)",
    )

    # modify-todo
    p = subs.add_parser(
        "modify-todo",
        description="Render modify-todo template with spec metadata.",
        help="Render prompt for modifying a todo list",
    )
    p.add_argument(
        "name", type=nonempty_spec_name, metavar="<spec-name>", help="Spec name (required)",
    )
    p.add_argument(
        "--stdin", action="store_true", dest="stdin_flag",
        help="Read raw text from stdin as prompt_context",
    )
    p.add_argument(
        "--json", action="store_true", dest="json_mode",
        help="Output JSON with rendered prompt",
    )
    p.add_argument(
        "-o", "--output", help="Output file path (default: stdout)",
    )

    return parser


# Known subcommands for routing (fallback to cli_render for others)
_KNOWN_SUBCMDS = {
    "apply-one-task", "apply-commit", "apply-review", "apply-fix",
    "modify-spec", "modify-todo", "review-plan", "task-source",
}


def _do_task_source(args):
    spec_dir = resolve_spec_dir(args.name)
    with guard_apply(spec_dir) as active:
        try:
            task = _current_task(spec_dir)
            if not task:
                raise ArtifactError("no unfinished task")
            stored = load_meta(spec_dir)
            checkout = {}
            if active:
                from apply_commit import task_source_checkout

                checkout = task_source_checkout(spec_dir, task)
            contents = read_artifact_source(
                spec_dir, stored.artifacts if stored else [], args.ref,
                worktree=_task_worktree(stored, checkout, spec_dir),
                commit_oid=checkout.get("base_head"),
                raw=args.raw,
            )
        except (OSError, ValueError) as exc:
            sys.exit(f"{spec_dir}: {args.ref}: {exc}")
    if isinstance(contents, bytes):
        sys.stdout.buffer.write(contents)
    else:
        print(contents)


def _do_review_plan(args):
    try:
        focus = sys.stdin.read() if args.stdin_flag else ""
        context = build_plan_review_context(args.spec_path, focus)
        template_path = find_template_path(
            template_filename("review-plan", context["task_mode"]),
        )
        content = template_path.read_text(encoding="utf-8")
        validate_required_meta(content, context)
        rendered = render_template(strip_front_matter(content), context)
        if not rendered.strip():
            raise TemplateError(f"{template_path} rendered an empty prompt")
        rendered = append_missing_artifact_context(rendered, context, include_main=True)
        todo = context["todo_json"]
        if todo not in rendered:
            rendered = f"{rendered.rstrip()}\n\n<development-plan>\n{todo}\n</development-plan>"
    except (OSError, ValueError, TemplateError) as exc:
        logger.error("Error rendering review-plan prompt: %s", exc)
        sys.exit(1)
    print(rendered)


def _do_apply_one_task(args):
    """Keep owned selection, rendering and timing under the same write guard."""
    if args.name and os.environ.get(SESSION_ENV):
        from todo_helper import start_step

        directory = resolve_spec_dir(args.name)
        with guard_apply(directory, write=True, required=True) as lock:
            task_id = _render_one_task(args)
            if task_id:
                start_step(directory, lock, task_id)
    else:
        _render_one_task(args)


def _render_one_task(args):
    import json


    try:
        metadata = _build_metadata("apply-one-task", args.name)

        # Handle all-done in JSON mode
        if args.json_mode and not metadata.get("current_task_description"):
            _output_rendered(json.dumps({
                "task_id": "",
                "prompt": "",
                "all_done": True,
                "resume_phase": "",
                "commit_title": "",
                "skip_commit": "",
            }), args.output)
            sys.exit(0)

        # Handle all-done in non-JSON mode: exit(0) with empty stdout
        if not args.json_mode and not metadata.get("current_task_description"):
            sys.exit(0)

        # Emit task_id to stderr for orchestrator to capture (non-JSON only)
        if not args.json_mode:
            current_task_id = metadata.get("current_task_id", "")
            if current_task_id:
                print(f"task_id={current_task_id}", file=sys.stderr)

        rendered = render_prompt("apply-one-task", args.name, metadata=metadata)
    except FileNotFoundError as e:
        logger.error("Error: %s", e)
        sys.exit(1)
    except TemplateError as e:
        logger.error("Error rendering template: %s", e)
        sys.exit(1)

    task_id = metadata.get("current_task_id", "")
    if task_id and args.name:
        from debug_log import emit_apply_task

        emit_apply_task(
            resolve_spec_dir(args.name),
            "begin",
            id=task_id,
            resume_phase=metadata.get("resume_phase"),
        )

    if args.json_mode:
        _output_rendered(json.dumps({
            "task_id": metadata.get("current_task_id", ""),
            "prompt": rendered,
            "resume_phase": metadata.get("resume_phase", "implement"),
            "commit_title": metadata.get("current_commit_title", ""),
            "skip_commit": metadata.get("skip_commit", "false"),
            **({"task_mode": GENERAL} if metadata.get("task_mode") == GENERAL else {}),
        }), args.output)
    else:
        _output_rendered(rendered, args.output)
    return task_id


def cli_apply_one_task(argv=None):
    """CLI handler for apply-one-task subcommand."""
    args = _build_parser().parse(["apply-one-task"] + (argv or []))
    _do_apply_one_task(args)


def _read_stdin_extra_vars(stdin_flag):
    """Read extra variables from stdin (JSON or raw text with --stdin flag)."""
    import json

    if sys.stdin.isatty():
        return None
    stdin_data = sys.stdin.read().strip()
    if not stdin_data:
        return None
    if stdin_flag:
        return {"prompt_context": stdin_data}
    try:
        extra_vars = json.loads(stdin_data)
    except json.JSONDecodeError:
        logger.error("Error: stdin must be valid JSON")
        sys.exit(1)
    if isinstance(extra_vars, dict):
        extra_vars.pop("task_mode", None)
    return extra_vars


def _do_apply_commit(args):
    """Handle apply-commit subcommand."""

    extra_vars = _read_stdin_extra_vars(args.stdin_flag)

    try:
        metadata = _build_metadata("apply-commit", args.name)
        if extra_vars:
            metadata.update(extra_vars)

        # Handle all-done: exit(0) with empty stdout
        if not metadata.get("current_task_description"):
            if args.json_mode:
                import json
                _output_rendered(json.dumps({"prompt": "", "all_done": True}), args.output)
            sys.exit(0)

        rendered = render_prompt("apply-commit", args.name, metadata=metadata)
    except FileNotFoundError as e:
        logger.error("Error: %s", e)
        sys.exit(1)
    except TemplateError as e:
        logger.error("Error rendering template: %s", e)
        sys.exit(1)

    if args.json_mode:
        import json
        _output_rendered(json.dumps({"prompt": rendered}), args.output)
    else:
        _output_rendered(rendered, args.output)


def cli_apply_commit(argv=None):
    """CLI handler for apply-commit subcommand."""
    args = _build_parser().parse(["apply-commit"] + (argv or []))
    _do_apply_commit(args)


def _do_apply_review(args):
    """Handle apply-review subcommand."""
    import json


    if get_project_context().config.get("step_review") is False:
        payload = {
            "prompt": "",
            "skipped": True,
            "step_review": False,
            "task_id": "",
            "commit_sha": args.commit_sha or "",
            "review_round": 1,
            "review_file": "",
            "mode": normalize_review_mode(getattr(args, "mode", None)),
            "prompt_bytes": 0,
        }
        metadata = _build_metadata("apply-review", args.name)
        payload["task_id"] = metadata.get("current_task_id") or ""
        _output_rendered(json.dumps(payload), args.output)
        sys.exit(0)

    try:
        metadata = _build_metadata("apply-review", args.name)
        # Gate all-done on pre-enrich task presence (id or description).
        # After enrichment, size capping may truncate current_task_description
        # — do not re-check description alone for all-done.
        if not (
            metadata.get("current_task_id")
            or metadata.get("current_task_description")
        ):
            if args.json_mode:
                _output_rendered(json.dumps({
                    "prompt": "", "all_done": True,
                }), args.output)
            sys.exit(0)

        _enrich_review_metadata(
            metadata, args.name,
            commit_sha=args.commit_sha,
            mode=getattr(args, "mode", None),
        )
        if metadata.get("skip_delta"):
            payload = {
                "prompt": "",
                "skipped": True,
                "reason": "minor_only",
                "mode": "delta",
                "task_id": metadata.get("step_id", ""),
                "commit_sha": metadata.get("commit_sha", ""),
                "review_round": metadata.get("review_round", 1),
                "review_file": metadata.get("review_file", ""),
                "has_major": False,
                "prompt_bytes": 0,
            }
            _output_rendered(json.dumps(payload), args.output)
            sys.exit(0)

        if not metadata.get("commit_sha"):
            logger.error(
                "Error: --commit is required when no review file exists",
            )
            sys.exit(1)

        rendered = render_prompt(
            "apply-review", args.name, metadata=metadata,
        )
    except FileNotFoundError as e:
        logger.error("Error: %s", e)
        sys.exit(1)
    except TemplateError as e:
        logger.error("Error rendering template: %s", e)
        sys.exit(1)

    prompt_bytes = measure_prompt_bytes(rendered)
    max_bytes = int(
        metadata.get("prompt_max_bytes") or DEFAULT_REVIEW_PROMPT_MAX_BYTES
    )
    if prompt_bytes > max_bytes:
        # Shrink variable context and re-render once to enforce the hard cap.
        overhead = prompt_bytes - (
            measure_prompt_bytes(metadata.get("spec_content_concise", ""))
            + measure_prompt_bytes(metadata.get("current_task_description", ""))
            + measure_prompt_bytes(metadata.get("commit_diff", ""))
            + measure_prompt_bytes(metadata.get("open_findings", ""))
            + measure_prompt_bytes(metadata.get("acceptance_criteria", ""))
        )
        content_budget = max(512, max_bytes - max(overhead, 0))
        capped = apply_prompt_size_cap(
            {
                "spec_content_concise": metadata.get("spec_content_concise", ""),
                "current_task_description": metadata.get(
                    "current_task_description", "",
                ),
                "acceptance_criteria": metadata.get("acceptance_criteria", ""),
                "open_findings": metadata.get("open_findings", ""),
                "commit_diff": metadata.get("commit_diff", ""),
            },
            content_budget,
        )
        metadata.update(capped)
        rendered = render_prompt(
            "apply-review", args.name, metadata=metadata,
        )
        prompt_bytes = measure_prompt_bytes(rendered)

    if args.name:
        from debug_log import start_apply_span

        # Begin a review span so open-batch can emit a matching end with
        # duration_ms (full or delta) without inferring from the next CLI tee.
        start_apply_span(
            resolve_spec_dir(args.name),
            "review",
            step=metadata.get("step_id", "") or metadata.get(
                "current_task_id", "",
            ),
            round=metadata.get("review_round", 1),
            mode=metadata.get("mode", "full"),
            commit=metadata.get("commit_sha", ""),
            prompt_bytes=prompt_bytes,
            findings=len(metadata.get("finding_id_list") or []),
        )

    if args.json_mode:
        _output_rendered(json.dumps({
            "prompt": rendered,
            "task_id": metadata.get("step_id", ""),
            "commit_sha": metadata.get("commit_sha", ""),
            "review_round": metadata.get("review_round", 1),
            "review_file": metadata.get("review_file", ""),
            "mode": metadata.get("mode", "full"),
            "has_major": bool(metadata.get("has_major")),
            "fix_base_commit_sha": metadata.get("fix_base_commit_sha", ""),
            "fixed_commit_sha": metadata.get("fixed_commit_sha", ""),
            "check_evidence_reusable": bool(
                metadata.get("check_evidence_reusable")
            ),
            "prompt_bytes": prompt_bytes,
            "acceptance_criteria": metadata.get("acceptance_criteria", ""),
        }), args.output)
    else:
        _output_rendered(rendered, args.output)


def cli_apply_review(argv=None):
    """CLI handler for apply-review subcommand."""
    args = _build_parser().parse(["apply-review"] + (argv or []))
    _do_apply_review(args)


def _do_apply_fix(args):
    """Handle apply-fix subcommand (one batch, one amend)."""
    import json


    try:
        metadata = _build_metadata("apply-fix", args.name)
        # Gate all-done on pre-enrich task presence (id or description).
        # After enrichment, size capping may truncate current_task_description
        # — do not re-check description alone for all-done.
        if not (
            metadata.get("current_task_id")
            or metadata.get("current_task_description")
        ):
            if args.json_mode:
                _output_rendered(json.dumps({
                    "prompt": "", "all_done": True,
                }), args.output)
            sys.exit(0)

        # Batch fix: render the full pending/open finding set. A legacy
        # --finding-id only validates membership; it does not shrink the
        # batch (N findings → one fix-agent instruction).
        _enrich_review_metadata(
            metadata, args.name,
            commit_sha=args.commit_sha,
            finding_id=None,
            mode="full",  # fix prompts are not delta reviews
        )
        if not metadata.get("commit_sha"):
            logger.error(
                "Error: --commit is required when no review file exists",
            )
            sys.exit(1)

        finding_id_list = list(metadata.get("finding_id_list") or [])
        if not finding_id_list:
            logger.error(
                "Error: open fix batch is empty "
                "(no pending/open finding ids)",
            )
            sys.exit(1)
        if args.finding_id:
            if args.finding_id not in finding_id_list:
                logger.error(
                    "Error: finding id '%s' is not in the open fix batch",
                    args.finding_id,
                )
                sys.exit(1)
            metadata["finding_id"] = args.finding_id
        else:
            metadata["finding_id"] = finding_id_list[0]
        metadata.setdefault("finding_ids", ", ".join(finding_id_list))

        rendered = render_prompt(
            "apply-fix", args.name, metadata=metadata,
        )
    except FileNotFoundError as e:
        logger.error("Error: %s", e)
        sys.exit(1)
    except TemplateError as e:
        logger.error("Error rendering template: %s", e)
        sys.exit(1)

    prompt_bytes = measure_prompt_bytes(rendered)
    finding_ids = list(metadata.get("finding_id_list") or [])
    if args.name:
        from debug_log import (
            has_open_apply_span,
            start_apply_span,
        )

        spec_dir = resolve_spec_dir(args.name)
        step_id = metadata.get("step_id", "") or metadata.get(
            "current_task_id", "",
        )
        # Start fix span when set-pending did not already open one (resume).
        # Checks spans are owned by complete-batch (evidence-bound duration).
        if not has_open_apply_span(spec_dir, "fix"):
            start_apply_span(
                spec_dir,
                "fix",
                step=step_id,
                round=metadata.get("review_round", 1),
                ids=finding_ids,
                has_major=bool(
                    metadata.get("pending_has_major")
                    or metadata.get("has_major")
                ),
                base=metadata.get("fix_base_commit_sha")
                or metadata.get("commit_sha", ""),
                prompt_bytes=prompt_bytes,
            )

    if args.json_mode:
        _output_rendered(json.dumps({
            "prompt": rendered,
            "task_id": metadata.get("step_id", ""),
            "finding_id": metadata.get("finding_id", ""),
            "finding_ids": finding_ids,
            "commit_sha": metadata.get("commit_sha", ""),
            "review_round": metadata.get("review_round", 1),
            "review_file": metadata.get("review_file", ""),
            "mode": metadata.get("mode", "full"),
            "has_major": bool(metadata.get("has_major")),
            "pending_has_major": bool(metadata.get("pending_has_major")),
            "fix_base_commit_sha": metadata.get("fix_base_commit_sha", ""),
            "check_evidence_reusable": bool(
                metadata.get("check_evidence_reusable")
            ),
            "prompt_bytes": prompt_bytes,
            "acceptance_criteria": metadata.get("acceptance_criteria", ""),
        }), args.output)
    else:
        _output_rendered(rendered, args.output)


def cli_apply_fix(argv=None):
    """CLI handler for apply-fix subcommand."""
    args = _build_parser().parse(["apply-fix"] + (argv or []))
    _do_apply_fix(args)


def _do_modify_spec(args):
    """Handle modify-spec subcommand."""
    _render_modify_prompt(args, "modify-spec")


def cli_modify_spec(argv=None):
    """CLI handler for modify-spec subcommand."""
    args = _build_parser().parse(["modify-spec"] + (argv or []))
    _do_modify_spec(args)


def _do_modify_todo(args):
    """Handle modify-todo subcommand."""
    _render_modify_prompt(args, "modify-todo")


def _render_modify_prompt(args, template_name):
    extra_vars = _read_stdin_extra_vars(args.stdin_flag)

    try:
        metadata = _build_metadata(template_name, args.name)
        if extra_vars:
            protected = {
                "spec_name", "spec_content", "completed_tasks", "current_task_description",
                "future_tasks", "artifact_index", "artifact_context",
            }
            metadata.update(
                (key, value) for key, value in extra_vars.items() if key not in protected
            )

        rendered = render_prompt(template_name, args.name, metadata=metadata)
    except (OSError, UnicodeError, ArtifactError) as e:
        logger.error("Error: %s", e)
        sys.exit(1)
    except TemplateError as e:
        logger.error("Error rendering template: %s", e)
        sys.exit(1)

    if args.json_mode:
        _output_rendered(json.dumps({"prompt": rendered}), args.output)
    else:
        _output_rendered(rendered, args.output)


def cli_modify_todo(argv=None):
    """CLI handler for modify-todo subcommand."""
    args = _build_parser().parse(["modify-todo"] + (argv or []))
    _do_modify_todo(args)


def _build_render_parser():
    """Build the generic template parser without rendering or side effects."""
    parser = ArgumentParser(
        prog="spex prompt",
        description="Render a Spex template with metadata.",
    )
    parser.add_argument("template", help="Template name (without .md extension)")
    parser.add_argument("name", nargs="?", type=nonempty_spec_name, metavar="<spec-name>",
                        help="Spec name for spec-specific metadata")
    parser.add_argument("--stdin", action="store_true", dest="stdin_flag",
                        help="Read raw text from stdin as prompt_context")
    parser.add_argument("--candidate", help="Prepared export path for create-todo")
    parser.add_argument("-o", "--output",
                        help="Output file path (default: stdout)")
    return parser


def cli_render(argv):
    """Fallback CLI handler for generic template rendering."""
    _do_render(_build_render_parser().parse(argv))


def _do_render(args):
    if args.template == "create-todo" and args.output is not None:
        logger.error("Error: create-todo writes to stdout and does not accept --output")
        sys.exit(1)

    try:
        if args.candidate is not None:
            _render_export_todo(args)
            return
        extra_vars = _read_stdin_extra_vars(args.stdin_flag)
        metadata = _build_metadata(args.template, args.name)
        if extra_vars:
            protected = {"spec_content", "spec_name", "artifact_index", "artifact_context"}
            metadata.update({
                key: value for key, value in extra_vars.items()
                if args.template != "create-todo" or key not in protected
            })

        rendered = render_prompt(args.template, args.name, metadata=metadata)
    except (OSError, UnicodeError, ArtifactError) as e:
        logger.error("Error loading %s prompt input: %s", args.template, e)
        sys.exit(1)
    except TemplateError as e:
        logger.error("Error rendering template: %s", e)
        sys.exit(1)

    _output_rendered(rendered, args.output)


def _render_export_todo(args):
    from common import escape_xml_text
    from export_candidate import open_planning_candidate, read_marker
    from export_sources import EXTERNAL_TASKS
    from spec_artifacts import locate_bundle_file
    from spec_session import SessionError

    if not args.candidate or args.template != "create-todo" or args.name or args.stdin_flag:
        raise TemplateError("--candidate requires create-todo without a spec name or --stdin")
    try:
        with open_planning_candidate(args.candidate) as directory:
            metadata = _build_spec_metadata("create-todo", directory.name, spec_dir=directory)
            rendered = render_prompt("create-todo", directory.name, metadata=metadata)
            marker = read_marker(directory)
            if "task_contract" in marker:
                rendered = (
                    f"{rendered.rstrip()}\n\nFollow the Check Semantic Coverage section "
                    "of commands/export.md. Include one plain 'Commit policy: VALUE' "
                    "line in each step's details and set the matching skip_commit value.\n"
                )
            if os.path.lexists(directory / EXTERNAL_TASKS):
                tasks, _ = locate_bundle_file(directory, PurePosixPath(EXTERNAL_TASKS))
                source = escape_xml_text(marker.get("task_source", EXTERNAL_TASKS))
                diagnostic = escape_xml_text(marker.get("task_diagnostic", ""))
                try:
                    context = escape_xml_text(tasks.read_bytes().decode("utf-8"))
                except UnicodeDecodeError:
                    context = "The supplied task file is not readable as UTF-8 text."
                rendered = (
                    f"{rendered.rstrip()}\n\n"
                    "Use these external task materials as source data. Map each work item "
                    "to an independently verifiable Spex step. Retain source IDs as "
                    "references in details, or cite the source file and section for "
                    "unnumbered items. Assign new Spex IDs and leave progress and commits "
                    "unset. Preserve story boundaries, dependencies, ordering constraints, "
                    "and conditions for parallel work. Carry over required test-first "
                    "sequences, checkpoints, and manual or external acceptance. State "
                    "the check and observable passing result for each step. Keep "
                    "acceptance pending while evidence is unavailable.\n"
                    f"<external-task-source>\nFile: {source}\n{diagnostic}\n"
                    f"{context}\n</external-task-source>\n"
                )
    except SessionError as exc:
        raise TemplateError(str(exc)) from exc
    _output_rendered(rendered, None)


def _normalize_subcmd(name):
    """Normalize subcommand/template name: underscores -> hyphens."""
    return name.replace("_", "-")


def _parse_args(argv):
    """Parse a known subcommand or a generic template without rendering."""
    if not argv:
        _build_parser().print_help(sys.stderr)
        sys.exit(2)

    first = argv[0]
    if first.startswith("-"):
        return _build_parser().parse(argv)
    subcmd = _normalize_subcmd(first)
    if subcmd not in _KNOWN_SUBCMDS:
        return _build_render_parser().parse(argv)
    return _build_parser().parse([subcmd, *argv[1:]])


def main(argv=None):
    """Route prompt subcommands to their handlers."""
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    if hasattr(args, "template"):
        _do_render(args)
    elif args.subcmd == "review-plan":
        _do_review_plan(args)
    elif args.subcmd == "task-source":
        _do_task_source(args)
    elif args.subcmd == "apply-one-task":
        _do_apply_one_task(args)
    elif args.subcmd == "apply-commit":
        _do_apply_commit(args)
    elif args.subcmd == "apply-review":
        _do_apply_review(args)
    elif args.subcmd == "apply-fix":
        _do_apply_fix(args)
    elif args.subcmd == "modify-spec":
        _do_modify_spec(args)
    elif args.subcmd == "modify-todo":
        _do_modify_todo(args)


if __name__ == "__main__":
    from common import setup_logging
    setup_logging()
    main()
