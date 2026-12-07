"""Validate source selection and external candidate normalization."""

import json
from pathlib import PurePosixPath

import pytest
from export_sources import (
    EXPORT_MARKER,
    EXTERNAL_TASKS,
    is_internal_export_path,
    open_native_candidate,
)
from spec_artifacts import ArtifactError
from spec_session import SessionError, start_session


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
