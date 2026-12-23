"""Test specification publication and archive portability."""

import json
import os
import stat
import tarfile
import zipfile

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


def test_private_files_excluded_from_exports_and_snapshots(native, tmp_path):
    from archive import archive_single_spec
    from published_revision import fingerprint
    from spec_lock import acquire, release

    original = fingerprint(native)
    lock = acquire(native, "apply")
    assert fingerprint(native) == original
    release(native, lock["owner"])
    for name in ("temp.tmp", ".todo.json.lock.partial", ".modify-stale"):
        (native / name).write_text("temporary")
    assert fingerprint(native) == original
    output = tmp_path / "bundle.zip"
    publish_export(native, str(output))
    with zipfile.ZipFile(output) as bundle:
        assert not any(bundle.read(name) == b"temporary" for name in bundle.namelist())
    assert archive_single_spec(native.name, tmp_path, tmp_path / "out", force=True) is None


def test_publish_race_does_not_overwrite_empty_directory(native, tmp_path, monkeypatch):
    from export_bundle import _copy_directory

    output = tmp_path / "out" / native.name

    def racing_copy(source, stage, metadata):
        _copy_directory(source, stage, metadata)
        output.mkdir()

    monkeypatch.setattr("export_bundle._copy_directory", racing_copy)
    with pytest.raises(FileExistsError):
        publish_export(native, str(output.parent))
    assert not any(output.iterdir())
    assert list(output.parent.iterdir()) == [output]


def test_invalid_targets_and_cleanup(native, tmp_path):
    with pytest.raises(ArtifactError, match="inside"):
        publish_export(native, str(native / "sub.zip"))
    output = tmp_path / "out.zip"
    os.mkfifo(native / "special")
    with pytest.raises(ArtifactError, match="regular file"):
        publish_export(native, str(output))
    assert set(tmp_path.iterdir()) == {native}
    output.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        publish_export(native, str(output))
    assert output.read_bytes() == b"keep"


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


def test_exports_valid_task_bytes_with_alternate_filename(tmp_path, export_context):
    filename = "planning.data"
    path = "tasks/planning.data"
    payload = b'[{"id":5,"name":"Task","details":"","completed_at":"","commit_title":""}]\r\n'
    (tmp_path / "spec.md").write_text("# Spec\n", encoding="utf-8")
    (tmp_path / filename).write_bytes(payload)
    candidate = prepare_external(
        tmp_path, name="portable", spec="spec.md", task=filename, task_mode="software",
    )
    archive_path = tmp_path / "out.zip"
    publish_export(candidate, str(archive_path))
    with zipfile.ZipFile(archive_path) as archive:
        assert json.loads(archive.read("portable/meta.json"))["task"] == path
        assert archive.read(f"portable/{path}") == payload


@pytest.mark.parametrize("kind", ["zip", "tar.gz"])
def test_archive_roundtrip(external, tmp_path, kind):
    (external / "debug.log").write_text("internal")
    target = tmp_path / f"portable.{kind}"
    preview = publish_export(external, str(target), preview=True)
    assert not target.exists()
    assert publish_export(external, str(target))["format"] == kind
    unpacked = tmp_path / "unpacked"
    unpacked.mkdir()
    if kind == "zip":
        with zipfile.ZipFile(target) as archive:
            names = archive.namelist()
            archive.extractall(unpacked)
    else:
        with tarfile.open(target) as archive:
            names = archive.getnames()
            if hasattr(tarfile, "data_filter"):
                archive.extractall(unpacked, filter="data")
            else:
                # Validate this test's archive on Python 3.9 builds without filters.
                for member in archive:
                    assert member.isfile() or member.isdir()
                    assert (unpacked / member.name).resolve().is_relative_to(unpacked.resolve())
                archive.extractall(unpacked)
    assert {name.split("/")[0] for name in names} == {"portable"}
    assert not any(EXPORT_MARKER in name for name in names)
    expected = ["assets/image.bin", "design/plan.md", "meta.json", "spec.md", "todo.json"]
    assert preview["files"] == expected
    assert sorted(
        p.relative_to(unpacked / "portable").as_posix()
        for p in (unpacked / "portable").rglob("*") if p.is_file()
    ) == expected
    for path in expected:
        assert (unpacked / "portable" / path).read_bytes() == (external / path).read_bytes()


@pytest.mark.parametrize("candidate", ["native", "external"])
@pytest.mark.parametrize("suffix", ["/", ".zip", ".tar.gz"])
def test_export_omits_local_workspace_paths(candidate, suffix, request, tmp_path):
    source = request.getfixturevalue(candidate)
    metadata = source / "meta.json"
    portable = json.loads(metadata.read_bytes())
    bound = {**portable, "workdir": "/previous/workdir", "main_worktree": ""}
    original = json.dumps(bound).encode()
    metadata.write_bytes(original)

    result = publish_export(source, str(tmp_path / "result") + suffix)
    member = f"{source.name}/meta.json"
    if suffix == ".zip":
        with zipfile.ZipFile(result["output_path"]) as archive:
            exported = archive.read(member)
    elif suffix == ".tar.gz":
        with tarfile.open(result["output_path"]) as archive:
            exported = archive.extractfile(member).read()
    else:
        exported = (tmp_path / "result" / "meta.json").read_bytes()

    assert json.loads(exported) == portable
    assert metadata.read_bytes() == original
