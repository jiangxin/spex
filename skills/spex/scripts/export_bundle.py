"""Stage and publish a specification directory or archive."""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import stat
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

from common import atomic_json_text
from export_candidate import has_pending_todo, open_export_candidate, read_marker
from export_sources import is_internal_export_path
from spec_artifacts import META_FILE, TODO_FILE, ArtifactError

_LOCAL_METADATA_FIELDS = {"workdir", "main_worktree"}


def _destination(source, target):
    direct = target.endswith("/")
    path = Path(target).absolute()
    if direct:
        output, kind = path, "directory"
    elif target.endswith(".tar.gz"):
        output, kind = path, "tar.gz"
    elif target.endswith(".zip"):
        output, kind = path, "zip"
    else:
        output, kind = path / source.name, "directory"
    try:
        output = output.parent.resolve() / output.name
        resolved = output.resolve()
    except RuntimeError as exc:
        raise ArtifactError(f"{output}: cannot resolve export destination: {exc}") from exc
    if resolved.is_relative_to(source):
        raise ArtifactError(f"{output}: export destination is inside the source specification")
    return output, kind, direct


def _check_target(output, direct):
    if not os.path.lexists(output):
        return None
    info = output.lstat()
    if direct and stat.S_ISDIR(info.st_mode) and not any(output.iterdir()):
        return info
    raise FileExistsError(f"{output}: export destination already exists")


def _entries(source, directory, metadata=None):
    for path in sorted(directory.iterdir()):
        relative = path.relative_to(source)
        if is_internal_export_path(relative):
            continue
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            yield path, relative, True
            yield from _entries(source, path, metadata)
        elif stat.S_ISREG(mode):
            if metadata is not None and relative.parts == (META_FILE,):
                path = metadata
            yield path, relative, False
        else:
            raise ArtifactError(f"{path}: expected a regular file or directory")


def _stage_metadata(source, staging_dir) -> Path | None:
    """Return a replacement metadata path, or None to copy the original as-is."""
    original = source / META_FILE
    data = json.loads(original.read_text(encoding="utf-8"))
    if not _LOCAL_METADATA_FIELDS.intersection(data):
        return None
    for field in _LOCAL_METADATA_FIELDS:
        data.pop(field, None)
    metadata = staging_dir / META_FILE
    metadata.write_text(atomic_json_text(data), encoding="utf-8")
    shutil.copystat(original, metadata)
    return metadata


def _copy_directory(source, stage, metadata):
    stage.mkdir()
    for path, relative, is_directory in _entries(source, source, metadata):
        target = stage / relative
        if is_directory:
            target.mkdir()
        else:
            shutil.copyfile(path, target)


def _write_archive(source, stage, kind, metadata):
    if kind == "zip":
        with zipfile.ZipFile(
            stage, "w", compression=zipfile.ZIP_DEFLATED, strict_timestamps=False,
        ) as archive:
            archive.writestr(f"{source.name}/", b"")
            for path, relative, is_directory in _entries(source, source, metadata):
                name = (Path(source.name) / relative).as_posix()
                archive.write(path, name + "/" if is_directory else name)
    else:
        with tarfile.open(stage, "w:gz") as archive:
            archive.add(source, arcname=source.name, recursive=False)
            for path, relative, _ in _entries(source, source, metadata):
                name = (Path(source.name) / relative).as_posix()
                archive.add(path, arcname=name, recursive=False)


def _rename_new_directory(stage, output):
    # POSIX rename can overwrite an empty directory. Use exclusive rename
    # on the supported Unix implementations so competing creates are safe.
    libc = ctypes.CDLL(None, use_errno=True)
    old, new = os.fsencode(stage), os.fsencode(output)
    if sys.platform == "darwin":
        result = libc.renamex_np(old, new, 0x00000004)  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, old, -100, new, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise OSError("Exclusive directory publication is unavailable on this platform")
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), output)


def _publish_directory(stage, output, existing):
    if existing is None:
        _rename_new_directory(stage, output)
        return
    current = _check_target(output, direct=True)
    if current is None or not os.path.samestat(existing, current):
        raise FileExistsError(f"{output}: export destination changed during staging")
    stage.chmod(stat.S_IMODE(current.st_mode))
    os.replace(stage, output)


def publish_export(candidate, target: str, *, preview=False) -> dict:
    """Publish a locked candidate, or return an external candidate's file list."""
    if not target:
        raise ArtifactError("An export destination is required")
    with open_export_candidate(candidate, preview=preview) as source:
        output, kind, direct = _destination(source, target)
        existing = _check_target(output, direct)
        result = {"spec_name": source.name, "output_path": str(output), "format": kind}
        if preview:
            pending = has_pending_todo(read_marker(source))
            result["files"] = sorted(
                relative.as_posix()
                for _, relative, is_directory in _entries(source, source)
                if not is_directory and not (pending and relative.as_posix() == TODO_FILE)
            )
            return result
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".spex-export-stage-", dir=output.parent) as temp:
            staging_dir = Path(temp)
            metadata = _stage_metadata(source, staging_dir)
            stage = staging_dir / "bundle"
            if kind == "directory":
                _copy_directory(source, stage, metadata)
                _publish_directory(stage, output, existing)
            else:
                _write_archive(source, stage, kind, metadata)
                os.link(stage, output)
        return result
