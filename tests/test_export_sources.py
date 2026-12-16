"""Validate source selection and external candidate normalization."""

import json
from pathlib import PurePosixPath

import pytest
from artifact_markdown import markdown_sections
from common import load_meta
from export_sources import (
    EXPORT_MARKER,
    EXPORT_PREFIX,
    EXTERNAL_TASKS,
    _check_collisions,
    is_internal_export_path,
    open_native_candidate,
    prepare_external,
)
from spec_artifacts import ArtifactError
from spec_lock import acquire
from spec_session import SessionError, start_session


@pytest.fixture
def source(tmp_path, monkeypatch, export_context):
    monkeypatch.setattr("export_sources.tempfile.tempdir", str(tmp_path))
    root = tmp_path / "source"
    (root / "docs").mkdir(parents=True)
    (root / "docs/spec.md").write_text(
        "# Spec\n\n[plan][plan]\n\n![map](../media/map%20one.png?size=2)\n\n"
        "[plan]: plan.md#steps \"Plan\"\n\n`[code](missing.md)`\n",
        encoding="utf-8",
    )
    (root / "docs/plan.md").write_text(
        '<a id="steps"></a>\n## Steps\n\n[Spec](spec.md)\n', encoding="utf-8",
    )
    (root / "media/nested").mkdir(parents=True)
    (root / "media/map one.png").write_bytes(b"first")
    (root / "media/nested/map one.png").write_bytes(b"second")
    (root / "tasks.json").write_text('{"done":true}', encoding="utf-8")
    return root


def prepare(root, **options):
    options.setdefault("task_mode", "software")
    return prepare_external(root, name="demo-spec", spec="docs/spec.md", **options)


def test_prepares_portable_candidate(source, export_context):
    candidate = prepare(
        source, documents=["docs/plan.md"], assets=["media"],
        task="tasks.json", fields=['example={"active":true}'], task_mode="general",
    )
    assert candidate.name == "demo-spec"
    assert candidate.parent.name.startswith(EXPORT_PREFIX)
    marker = json.loads((candidate / EXPORT_MARKER).read_text(encoding="utf-8"))
    assert marker["task_status"] == "invalid"
    assert (candidate / EXTERNAL_TASKS).read_bytes() == (source / "tasks.json").read_bytes()
    assert not (candidate / "todo.json").exists()
    main = (candidate / "spec.md").read_text(encoding="utf-8")
    assert 'design/plan.md#steps "Plan"' in main
    assert "assets/media/map%20one.png?size=2" in main
    assert "`[code](missing.md)`" in main
    assert "(../spec.md)" in (candidate / "design/plan.md").read_text(encoding="utf-8")
    assert (candidate / "assets/media/map one.png").read_bytes() == b"first"
    assert (candidate / "assets/media/nested/map one.png").read_bytes() == b"second"
    meta = load_meta(candidate)
    assert meta.task_mode == "general"
    assert meta.extras == {"example": {"active": True}, "task": "todo.json"}
    assert not (meta.workdir or meta.main_worktree or meta.remote_url)
    assert meta.branch == export_context.branch


@pytest.mark.parametrize("state", ["locked", "pending", "staged"])
@pytest.mark.parametrize("from_parent", [False, True])
def test_prepare_rejects_protected_sources(source, export_metadata, state, from_parent):
    directory = source / ("native" if state != "staged" else ".modify-abc/candidate")
    directory.mkdir(parents=True)
    (directory / "spec.md").write_text("# Protected")
    if state == "locked":
        acquire(directory, "review-plan")
    elif state == "pending":
        (directory / "meta.json").write_text(json.dumps(export_metadata))
        (directory / "todo.json").write_text('[{"pending_action":{"kind":"hook"}}]')
    root = source if from_parent else directory
    with pytest.raises(ArtifactError, match="native specification|unpublished modify"):
        prepare_external(
            root, name="copy", spec=str((directory / "spec.md").relative_to(root)),
            task_mode="software",
        )


@pytest.mark.parametrize("options", [
    {"documents": ["nested/.modify-abc/candidate/spec.md"]},
    {"assets": ["nested"]},
    {"task": "nested/.modify-abc/candidate/todo.json"},
])
def test_external_preparation_rejects_staged_supplements(source, options):
    directory = source / "nested/.modify-abc/candidate"
    directory.mkdir(parents=True)
    (directory / "spec.md").write_text("# Draft")
    (directory / "todo.json").write_text("[]")
    with pytest.raises(ArtifactError, match="unpublished modify"):
        prepare(source, **options)


def test_rejects_unresolved_links_and_cleans_up(source):
    with pytest.raises(ArtifactError, match="unresolved local link"):
        prepare(source)
    assert not list(source.parent.glob(f"{EXPORT_PREFIX}*"))


def test_rewrites_only_resolvable_prose_document_references(source):
    (source / "docs/proposal.md").write_text('<a id="scope"></a>\n# Scope\n')
    (source / "proposal.md").write_text("# Other proposal\n")
    nested = source / "docs/nested"
    nested.mkdir()
    (nested / "design.md").write_text(
        "# Design\n\n"
        "See ../proposal.md, ../../proposal.md and proposal.md.\n\n"
        '[Proposal](../proposal.md#scope "Read ../proposal.md")\n\n'
        '`../proposal.md` <code>../proposal.md</code> <!-- ../proposal.md -->\n\n'
        "https://example.org/proposal.md\n\n"
        "└── ../proposal.md\n\n"
        "```text\n../proposal.md\n```\n",
    )
    candidate = prepare_external(
        source, name="demo-spec", spec="docs/proposal.md", task_mode="software",
        documents=["proposal.md", "docs/nested/design.md"],
    )
    design = (candidate / "design/nested/design.md").read_text()
    assert "See [spec.md](../../spec.md), [proposal.md](../proposal.md) and proposal.md." in design
    assert '[Proposal](../../spec.md#scope "Read ../proposal.md")' in design
    assert '`../proposal.md` <code>../proposal.md</code> <!-- ../proposal.md -->' in design
    assert "https://example.org/proposal.md" in design
    assert "└── ../proposal.md" in design
    assert "```text\n../proposal.md\n```" in design


def test_main_links_to_selected_unreferenced_plan(source):
    (source / "docs/spec.md").write_text("# Spec\n", encoding="utf-8")
    (source / "checks.md").write_text(
        "```md\n# Example\n```\n\n# Acceptance [checks] #\n", encoding="utf-8",
    )
    candidate = prepare(source, documents=["docs/plan.md", "checks.md"])
    assert load_meta(candidate).extras["task"] == "todo.json"
    main = (candidate / "spec.md").read_text(encoding="utf-8")
    assert "[docs/plan.md](design/plan.md)" in main
    assert r"[Acceptance \[checks\]](design/checks.md)" in main
    sections = markdown_sections(main, "spec.md")
    assert "source" in sections
    assert sections["spex-export-files"].startswith("## Exported files")
    assert "Task file → `todo.json`" in sections["spex-export-files"]


def test_rejects_overflowing_metadata_number(source):
    with pytest.raises(ArtifactError, match="JSON number out of range: 1e1000"):
        prepare(source, fields=["scale=1e1000"])


def test_documents_relocated_output_paths(source):
    candidate = prepare(
        source, documents=["docs/plan.md"], assets=["media"],
        fields=['output_path_overrides={"legacy/notes.md":"docs/validation/demo-spec.md"}'],
    )
    main = (candidate / "spec.md").read_text(encoding="utf-8")
    assert "## Implementation output paths" in main
    assert "`legacy/notes.md` → `docs/validation/demo-spec.md`" in main
    assert "target workspace root" in main


@pytest.mark.parametrize("field", ["workdir=\"/tmp/x\"", "artifacts=[]", "task_mode=1"])
def test_rejects_reserved_fields(source, field):
    with pytest.raises(ArtifactError, match="reserved metadata"):
        prepare(source, fields=[field])


def test_rejects_links_and_escaped_sources(source):
    (source / "link").symlink_to(source / "docs", target_is_directory=True)
    with pytest.raises(ArtifactError, match="symbolic link"):
        prepare(source, assets=["link"])
    with pytest.raises(ArtifactError, match="source-relative"):
        prepare(source, assets=["../outside"])


@pytest.mark.parametrize("first,second", [
    ("media/foo", "Media/bar"),
    ("caf\u00e9/foo", "cafe\u0301/bar"),
    ("media", "media/bar"),
])
def test_rejects_conflicting_asset_paths(first, second):
    with pytest.raises(ArtifactError, match="Conflicting export paths"):
        _check_collisions({
            PurePosixPath("source/foo"): PurePosixPath("assets") / first,
            PurePosixPath("source/bar"): PurePosixPath("assets") / second,
        })


def test_rejects_document_collision_after_relocation(source):
    (source / "plan.md").write_text("# Other plan\n", encoding="utf-8")
    with pytest.raises(ArtifactError, match=r"docs/plan.md -> design/plan.md and plan.md"):
        prepare(source, documents=["plan.md", "docs/plan.md"], assets=["media"])
    assert not list(source.parent.glob(f"{EXPORT_PREFIX}*"))


@pytest.mark.parametrize(("field", "hint"), [
    ("user_name", "git config user.name"),
    ("user_email", "git config user.email"),
    ("project_name", "git config project.name"),
])
def test_preparation_reports_missing_workspace_metadata(source, export_context, field, hint):
    setattr(export_context, field, " ")
    with pytest.raises(ArtifactError, match=rf"{field}.*{hint}"):
        prepare(source, documents=["docs/plan.md"], assets=["media"])


@pytest.mark.parametrize("field", [
    "user_name", "user_email", "project_name", "task_mode", "branch",
])
def test_rejects_missing_native_metadata(tmp_path, export_metadata, field):
    del export_metadata[field]
    (tmp_path / "meta.json").write_text(json.dumps(export_metadata), encoding="utf-8")
    with pytest.raises(ArtifactError, match=rf"meta.json:.*{field}.*Correct"):
        with open_native_candidate(tmp_path):
            pytest.fail("Incomplete metadata was accepted")


def test_loads_native_candidate_without_changes(tmp_path, export_metadata):
    original = json.dumps({"topic": "Legacy", **export_metadata}).encode()
    (tmp_path / "meta.json").write_bytes(original)
    (tmp_path / "spec.md").write_text("# Spec", encoding="utf-8")
    with open_native_candidate(tmp_path) as meta:
        assert meta.name == "Legacy"
    assert (tmp_path / "meta.json").read_bytes() == original
    start_session(tmp_path, "modify")
    with pytest.raises(SessionError, match="occupied"):
        with open_native_candidate(tmp_path):
            pytest.fail("Session was not enforced")


@pytest.mark.parametrize("name", [
    "versions/1/spec.md", "logs/debug.log", EXPORT_MARKER, EXTERNAL_TASKS,
    "todo.json.lock", ".executions/run", ".modify-state/candidate/spec.md",
])
def test_filters_internal_paths(name):
    assert is_internal_export_path(PurePosixPath(name))
