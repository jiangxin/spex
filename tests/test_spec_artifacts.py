"""Artifact manifest compatibility and validation."""

import json
import os
import re
from dataclasses import asdict

import pytest
from common import load_meta
from spec_artifacts import DEFAULT_MAIN, ArtifactError, resolve_artifacts


@pytest.mark.parametrize("legacy", [{}, {"artifacts": []}, {
    "artifacts": [{"path": "notes.md", "kind": "design"}],
}])
def test_legacy_resolution_is_read_only(tmp_path, legacy):
    meta_path = tmp_path / "meta.json"
    original = json.dumps(legacy, indent=2)
    meta_path.write_text(original, encoding="utf-8")
    for name in ("spec.md", "notes.md"):
        (tmp_path / name).write_text("# Design", encoding="utf-8")
    resolved = resolve_artifacts(tmp_path, load_meta(tmp_path).artifacts)
    assert resolved[0] == DEFAULT_MAIN
    if legacy.get("artifacts"):
        assert resolved[1].role == "supporting"
        assert resolved[1].format == "markdown"
    assert meta_path.read_text(encoding="utf-8") == original


def test_alternate_main_round_trips(tmp_path):
    manifest = [{**asdict(DEFAULT_MAIN), "path": "guide/start.md"}]
    meta_path = tmp_path / "meta.json"
    meta_path.write_text(json.dumps({"artifacts": manifest}), encoding="utf-8")
    (tmp_path / "guide").mkdir()
    (tmp_path / "guide/start.md").write_text("# Start", encoding="utf-8")
    meta = load_meta(tmp_path)
    assert meta.to_dict()["artifacts"] == manifest
    assert resolve_artifacts(tmp_path, meta.artifacts)[0].path == "guide/start.md"


def test_rejects_duplicate_filesystem_paths(tmp_path):
    main = tmp_path / "spec.md"
    main.write_text("# Design", encoding="utf-8")
    alias = tmp_path / "SPEC.md"
    if not alias.exists():
        os.link(main, alias)
    manifest = [asdict(DEFAULT_MAIN), {"path": alias.name, "kind": "design"}]
    with pytest.raises(ArtifactError, match="Duplicate artifact path: SPEC.md.*spec.md"):
        resolve_artifacts(tmp_path, manifest)


@pytest.mark.parametrize("path, message", [
    ("/main.md", "bundle-relative"), ("../main.md", "bundle-relative"),
    ("C:/main.md", "bundle-relative"), ("main.txt", "Markdown"),
    ("assets/main.md", "Reserved"), ("versions/main.md", "Reserved"),
    ("meta.json/main.md", "Reserved"), ("todo.json.lock/main.md", "Reserved"),
    ("modify-pending.json/main.md", "Reserved"), (".git/main.md", "Reserved"),
    (".modify-work/main.md", "Reserved"), ("stage.lock/main.md", "Reserved"),
])
def test_rejects_invalid_manifest_paths(tmp_path, path, message):
    with pytest.raises(ArtifactError, match=message) as exc:
        resolve_artifacts(tmp_path, [{**asdict(DEFAULT_MAIN), "path": path}])
    assert path in str(exc.value)


@pytest.mark.parametrize("manifest, message", [
    ([asdict(DEFAULT_MAIN), {"path": "./spec.md", "kind": "notes"}], "Duplicate.*spec.md"),
    ([asdict(DEFAULT_MAIN), {**asdict(DEFAULT_MAIN), "path": "other.md"}],
     "Multiple main.*spec.md.*other.md"),
    ([{**asdict(DEFAULT_MAIN), "format": "html"}], "spec.md.*unsupported"),
    ([{**asdict(DEFAULT_MAIN), "role": "supporting"}], "designate one main"),
    ([], "spec.md.*cannot read"),
    ([{**asdict(DEFAULT_MAIN), "path": "missing.md"}], "missing.md.*cannot read"),
])
def test_invalid_manifest_has_specific_diagnostic(tmp_path, manifest, message):
    with pytest.raises(ArtifactError, match=message):
        resolve_artifacts(tmp_path, manifest)


@pytest.mark.parametrize("path", ["link.md", "link/main.md"])
def test_rejects_symbolic_link_components(tmp_path, path):
    target = tmp_path / "target"
    target.mkdir()
    (target / "main.md").touch()
    (tmp_path / "link").symlink_to(target, target_is_directory=True)
    (tmp_path / "link.md").symlink_to(target / "main.md")
    with pytest.raises(ArtifactError, match=re.escape(path) + ".*symbolic link"):
        resolve_artifacts(tmp_path, [{**asdict(DEFAULT_MAIN), "path": path}])


def test_rejects_non_utf8_and_non_regular_main(tmp_path):
    path = tmp_path / "spec.md"
    path.mkdir()
    with pytest.raises(ArtifactError, match="spec.md.*regular file"):
        resolve_artifacts(tmp_path, [])
    path.rmdir()
    path.write_bytes(b"\xff")
    with pytest.raises(ArtifactError, match="spec.md.*UTF-8"):
        resolve_artifacts(tmp_path, [])
