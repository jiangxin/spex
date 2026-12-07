"""Test specification publication and archive portability."""

import json
import stat

import pytest
from export_bundle import publish_export
from export_sources import EXPORT_MARKER, prepare_external
from spec_artifacts import ArtifactError


@pytest.fixture
def native(tmp_path, export_metadata):
    source = tmp_path / "native spec"
    source.mkdir()
    (source / "meta.json").write_text(json.dumps(export_metadata), encoding="utf-8")
    (source / "spec.md").write_text("# Native spec\n", encoding="utf-8")
    (source / "todo.json").write_text(
        '[{"id": 1, "name": "Existing", "completed_at": "2026-01-01"}]\n', encoding="utf-8",
    )
    for directory in ("versions", "logs"):
        (source / directory).mkdir()
        (source / directory / "log").write_bytes(b"private")
    (source / "assets").mkdir()
    (source / "assets" / "bytes.bin").write_bytes(b"\x00\x99")
    return source


@pytest.mark.parametrize(("target", "direct"), [("out path", False), ("out.zip/", True)])
def test_native_directory(native, tmp_path, monkeypatch, target, direct):
    monkeypatch.chdir(tmp_path)
    output = tmp_path / target if direct else tmp_path / target / native.name
    if direct:
        output.mkdir(mode=0o700)
    assert publish_export(native, target) == {
        "spec_name": native.name, "output_path": str(output), "format": "directory",
    }
    assert {p.name for p in output.iterdir()} == {"meta.json", "spec.md", "todo.json", "assets"}
    assert (output / "todo.json").read_bytes() == (native / "todo.json").read_bytes()
    assert (output / "assets" / "bytes.bin").read_bytes() == b"\x00\x99"
    if direct:
        assert stat.S_IMODE(output.stat().st_mode) == 0o700
    with pytest.raises(FileExistsError):
        publish_export(native, target)


def test_publish_race_does_not_overwrite_empty_directory(native, tmp_path, monkeypatch):
    from export_bundle import _copy_directory

    output = tmp_path / "out" / native.name

    def racing_copy(source, stage):
        _copy_directory(source, stage)
        output.mkdir()

    monkeypatch.setattr("export_bundle._copy_directory", racing_copy)
    with pytest.raises(FileExistsError):
        publish_export(native, str(output.parent))
    assert not any(output.iterdir())
    assert list(output.parent.iterdir()) == [output]


@pytest.fixture
def external(tmp_path, monkeypatch, export_context):
    monkeypatch.setattr("export_sources.tempfile.tempdir", str(tmp_path))
    source = tmp_path / "original"
    source.mkdir()
    (source / "main.md").write_text("# Imported requirements\n", encoding="utf-8")
    (source / "plan.md").write_text("# Imported plan\n", encoding="utf-8")
    (source / "image.bin").write_bytes(b"\x00\xff")
    (source / "todo.json").write_bytes(
        b'[{"id":1,"name":"New work","completed_at":"","commit_title":"",'
        b'"details":"[Input](spec.md#source)"}]\r\n'
    )
    return prepare_external(
        source, name="portable", spec="main.md", documents=["plan.md"],
        assets=["image.bin"], task="todo.json", task_mode="software",
    )


def test_external_directory_and_missing_marker(external, tmp_path):
    target = str(tmp_path / "parent")
    preview = publish_export(external, target, preview=True)
    assert not (tmp_path / "parent").exists()
    result = publish_export(external, target)
    output = tmp_path / "parent" / "portable"
    assert result["output_path"] == str(output)
    assert not (output / EXPORT_MARKER).exists()
    assert preview == {
        **result,
        "files": sorted(p.relative_to(output).as_posix() for p in output.rglob("*") if p.is_file()),
    }
    assert json.loads((output / "meta.json").read_bytes())["task"] == "todo.json"
    assert (output / "todo.json").read_bytes() == (external / "todo.json").read_bytes()
    with pytest.raises(FileExistsError):
        publish_export(external, target, preview=True)
    (external / EXPORT_MARKER).unlink()
    with pytest.raises(ArtifactError, match=EXPORT_MARKER):
        publish_export(external, str(tmp_path / "missing.zip"))
    with pytest.raises(ArtifactError, match=EXPORT_MARKER):
        publish_export(external, str(tmp_path / "absent" / "missing.zip"), preview=True)
    assert not (tmp_path / "absent").exists()
    assert not (tmp_path / "missing.zip").exists()
