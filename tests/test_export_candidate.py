"""Exercise planning and publication guards for an export candidate."""

import json

import pytest
from export_candidate import open_export_candidate
from export_sources import EXPORT_MARKER, prepare_external
from spec_artifacts import ArtifactError


@pytest.fixture
def prepared(tmp_path, monkeypatch, export_context):
    monkeypatch.setattr("export_sources.tempfile.tempdir", str(tmp_path))
    source = tmp_path / "external"
    source.mkdir()
    (source / "source.md").write_text("# Imported specification\n", encoding="utf-8")
    (source / "design.md").write_text("# Supporting design\n", encoding="utf-8")
    (source / "todo.json").write_text("Old task <completed>\n", encoding="utf-8")
    return prepare_external(
        source, name="portable-spec", spec="source.md", documents=["design.md"],
        task="todo.json", task_mode="software",
    )


def test_invalid_marker_cannot_publish(prepared):
    (prepared / EXPORT_MARKER).write_text('{"spec_name":"other","todo_digest":null}')
    with pytest.raises(ArtifactError, match="invalid export preparation marker"):
        with open_export_candidate(prepared):
            pytest.fail("candidate with an invalid marker was accepted")


def test_pending_candidate_only_opens_for_preview(prepared):
    with open_export_candidate(prepared, preview=True) as directory:
        assert directory == prepared
        assert not (directory / "todo.json").exists()
    with pytest.raises(ArtifactError, match="must be committed"):
        with open_export_candidate(prepared):
            pytest.fail("pending candidate was accepted for publication")


def test_unmarked_native_candidate_keeps_completed_todo(tmp_path, export_metadata):
    (tmp_path / "meta.json").write_text(json.dumps({"topic": "legacy", **export_metadata}))
    (tmp_path / "spec.md").write_text("# Existing specification")
    todo = b'[{"id":1,"name":"Task","completed_at":"2026-12-02"}]'
    (tmp_path / "todo.json").write_bytes(todo)
    with open_export_candidate(tmp_path) as directory:
        assert (directory / "todo.json").read_bytes() == todo
