"""Artifact manifest compatibility and validation."""

import json
import os
import re
from dataclasses import asdict

import pytest
from archive import move_spec
from common import Spec, get_spec_description, load_meta
from create_helper import cli_post_action, is_incomplete_spec_dir
from spec_artifacts import DEFAULT_MAIN, ArtifactError, resolve_artifacts, validate_artifact_layout


@pytest.mark.parametrize("format_version", [0, 2, True, 1.0, "1"])
def test_rejects_unsupported_spec_formats(tmp_path, format_version):
    with pytest.raises(ArtifactError, match="Unsupported spec format"):
        validate_artifact_layout(tmp_path, (DEFAULT_MAIN,), format_version)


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


def test_alternate_main_description_and_archive(tmp_path, monkeypatch):
    spec = tmp_path / "spec"
    (spec / "guide").mkdir(parents=True)
    (spec / "assets").mkdir()
    main = spec / "guide/start.md"
    content = (
        "---\ndescription: Bundle description\n---\n"
        "[Notes](notes.md)\n![Diagram](../assets/map.png)\n"
    )
    main.write_text(content, encoding="utf-8")
    (spec / "spec.md").write_text("---\ndescription: Unregistered\n---\n", encoding="utf-8")
    (main.parent / "notes.md").write_text("# Notes\n", encoding="utf-8")
    (spec / "assets/map.png").write_bytes(b"image")
    manifest = [
        {**asdict(DEFAULT_MAIN), "path": "guide/start.md"},
        {"path": "guide/notes.md", "role": "supporting", "kind": "design", "format": "markdown"},
    ]
    (spec / "meta.json").write_text(json.dumps({"artifacts": manifest}), encoding="utf-8")
    todo = [{"id": 1, "name": "Step", "details": "", "completed_at": "", "commit_title": ""}]
    (spec / "todo.json").write_text(json.dumps(todo), encoding="utf-8")
    assert not is_incomplete_spec_dir(spec)
    assert get_spec_description(spec) == "Bundle description"
    monkeypatch.setattr("create_helper.resolve_spec_dir", lambda _: spec)
    monkeypatch.setattr("hooks.run_post_action", lambda *args, **kwargs: None)
    cli_post_action(["--name", spec.name])
    assert load_meta(spec).description == "Bundle description"
    archived = move_spec(spec, tmp_path / "archives")
    assert Spec.from_dir(archived).spec_content == content
    assert load_meta(archived).artifacts == manifest
    assert (archived / "guide/notes.md").read_text(encoding="utf-8") == "# Notes\n"
    assert (archived / "guide/../assets/map.png").read_bytes() == b"image"


def test_missing_registered_main_does_not_fall_back(tmp_path):
    (tmp_path / "spec.md").write_text("# Legacy", encoding="utf-8")
    manifest = [{**asdict(DEFAULT_MAIN), "path": "absent.md"}]
    (tmp_path / "meta.json").write_text(json.dumps({"artifacts": manifest}), encoding="utf-8")
    with pytest.raises(ArtifactError, match="absent.md"):
        get_spec_description(tmp_path)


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
