"""Validate source selection and external candidate normalization."""

import json
from pathlib import PurePosixPath

import pytest
from common import load_meta
from export_sources import (
    EXPORT_MARKER,
    EXPORT_PREFIX,
    EXTERNAL_TASKS,
    _check_collisions,
    _normalize_bundle,
    _parse_fields,
    _read_text,
    _regular_files,
    _relative,
    is_internal_export_path,
    open_native_candidate,
    prepare_external,
)
from spec_artifacts import ArtifactError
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
    assert 'design/docs/plan.md#steps "Plan"' in main
    assert "assets/media/map%20one.png?size=2" in main
    assert "`[code](missing.md)`" in main
    assert "(../../spec.md)" in (candidate / "design/docs/plan.md").read_text(encoding="utf-8")
    assert (candidate / "assets/media/map one.png").read_bytes() == b"first"
    assert (candidate / "assets/media/nested/map one.png").read_bytes() == b"second"
    meta = load_meta(candidate)
    assert meta.task_mode == "general"
    assert meta.extras == {"example": {"active": True}, "task": "todo.json"}
    assert not (meta.workdir or meta.main_worktree or meta.remote_url)
    assert meta.branch == export_context.branch


def test_rejects_unresolved_links_and_cleans_up(source):
    with pytest.raises(ArtifactError, match="unresolved local link"):
        prepare(source)
    assert not list(source.parent.glob(f"{EXPORT_PREFIX}*"))


def test_main_links_to_selected_unreferenced_plan(source):
    (source / "docs/spec.md").write_text("# Spec\n", encoding="utf-8")
    candidate = prepare(source, documents=["docs/plan.md"])
    assert load_meta(candidate).extras["task"] == "todo.json"
    main = (candidate / "spec.md").read_text(encoding="utf-8")
    assert "](design/docs/plan.md)" in main


def test_rejects_overflowing_metadata_number(source):
    with pytest.raises(ArtifactError, match="JSON number out of range: 1e1000"):
        prepare(source, fields=["scale=1e1000"])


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


@pytest.mark.parametrize(("field", "hint"), [
    ("user_name", "git config user.name"),
    ("user_email", "git config user.email"),
    ("project_name", "git config project.name"),
])
def test_preparation_reports_missing_workspace_metadata(source, export_context, field, hint):
    setattr(export_context, field, " ")
    with pytest.raises(ArtifactError, match=rf"{field}.*{hint}"):
        prepare(source, documents=["docs/plan.md"], assets=["media"])


def test_normalizes_document_links_and_preserves_assets(tmp_path):
    root = tmp_path / "input"
    target = tmp_path / "output"
    root.mkdir()
    target.mkdir()
    main, design, asset = map(PurePosixPath, ("main.md", "details.md", "image.bin"))
    (root / main).write_text("# Main\n\n[Details](details.md)\n", encoding="utf-8")
    (root / design).write_text("# Details\n\n![Image](image.bin?size=full)\n", encoding="utf-8")
    (root / asset).write_bytes(b"\x00\xff")
    meta = {"format": 1}

    _normalize_bundle(root, target, main, [design], [asset], meta)

    assert [entry["path"] for entry in meta["artifacts"]] == ["spec.md", "design/details.md"]
    assert 'href=' not in (target / "spec.md").read_text()
    assert "[Details](design/details.md)" in (target / "spec.md").read_text()
    assert "![Image](../assets/image.bin?size=full)" in (target / "design/details.md").read_text()
    assert (target / "assets/image.bin").read_bytes() == b"\x00\xff"


def test_rejects_unselected_link_target_during_normalization(tmp_path):
    main = PurePosixPath("main.md")
    (tmp_path / main).write_text("# Main\n\n[Other](other.md)\n", encoding="utf-8")
    with pytest.raises(ArtifactError, match="main.md: unresolved local link 'other.md'"):
        _normalize_bundle(tmp_path, tmp_path / "output", main, [], [], {"format": 1})


@pytest.mark.parametrize("path", ["../outside", "/absolute", "D:drive", "meta.json"])
def test_rejects_unsafe_external_paths(path):
    with pytest.raises(ArtifactError):
        _relative(path)


def test_expands_regular_files_and_rejects_symlinks(tmp_path):
    directory = tmp_path / "docs"
    directory.mkdir()
    (directory / "one.md").write_text("# One", encoding="utf-8")
    (directory / "two.md").write_text("# Two", encoding="utf-8")
    files = list(_regular_files(tmp_path, _relative("docs")))
    assert [file.as_posix() for file in files] == ["docs/one.md", "docs/two.md"]
    assert _read_text(tmp_path, files[0], {".md"}) == "# One"
    (directory / "link").symlink_to(directory / "one.md")
    with pytest.raises(ArtifactError, match="symbolic link"):
        list(_regular_files(tmp_path, _relative("docs")))


def test_parses_external_fields_without_overwriting_reserved_keys():
    assert _parse_fields(["custom=3"]) == {"custom": 3}
    with pytest.raises(ArtifactError, match="reserved"):
        _parse_fields(["task=null"])
    with pytest.raises(ArtifactError, match="out of range"):
        _parse_fields(["custom=1e1000"])


def test_rejects_equivalent_target_spellings():
    with pytest.raises(ArtifactError, match="Conflicting export paths"):
        _check_collisions(map(PurePosixPath, ("assets/media/foo", "assets/Media/bar")))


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
