"""Test specification publication and archive portability."""

import json
import stat

import pytest
from export_bundle import publish_export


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
