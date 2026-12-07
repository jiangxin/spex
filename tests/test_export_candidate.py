"""Exercise planning and publication guards for an export candidate."""

import json
import shutil

import pytest
from export_bundle import publish_export
from export_candidate import open_export_candidate
from export_sources import EXPORT_MARKER, prepare_external
from prompt import main as prompt_main
from spec_artifacts import ArtifactError
from todo_helper import main as todo_main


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


def transaction(path, action):
    todo_main(["transaction", action, "--candidate", str(path)])


def append(path, monkeypatch, details="[Source](spec.md#source)"):
    from io import StringIO

    monkeypatch.setattr("sys.stdin", StringIO(details))
    todo_main(["append", "--candidate", str(path), "--step-name", "Plan work",
               "--details-from-stdin"])


def test_render_and_commit_candidate(prepared, monkeypatch, capsys):
    monkeypatch.setattr("prompt.get_template", lambda _name: "Custom task prompt.")
    prompt_main(["create-todo", "--candidate", str(prepared)])
    rendered = capsys.readouterr().out
    assert "Custom task prompt." in rendered
    assert "Imported specification" in rendered
    assert "design/design.md" in rendered
    assert "Old task &lt;completed&gt;" in rendered
    assert "Expected a UTF-8 JSON task list" in rendered
    with pytest.raises(ArtifactError, match="committed"):
        with open_export_candidate(prepared):
            pytest.fail("unplanned bundle was opened")
    transaction(prepared, "start")
    append(prepared, monkeypatch)
    transaction(prepared, "commit")
    with open_export_candidate(prepared) as directory:
        tasks = json.loads((directory / "todo.json").read_text())
        assert [(task["id"], task["completed_at"]) for task in tasks] == [(1, "")]
    transaction(prepared, "start")
    with pytest.raises(ArtifactError, match="committed"):
        with open_export_candidate(prepared):
            pytest.fail("open transaction was accepted")
    transaction(prepared, "rollback")
    with pytest.raises(ArtifactError, match="committed"):
        with open_export_candidate(prepared):
            pytest.fail("rolled-back transaction was accepted")


@pytest.mark.parametrize("suffix", ["/", ".zip", ".tar.gz"])
def test_exports_generated_todo_only(prepared, monkeypatch, tmp_path, suffix):
    target = str(tmp_path / "published") + suffix
    preview = publish_export(prepared, target, preview=True)
    assert preview["files"] == ["design/design.md", "meta.json", "spec.md"]
    assert not (tmp_path / "published").exists()
    with pytest.raises(ArtifactError, match="must be committed"):
        publish_export(prepared, target)
    transaction(prepared, "start")
    append(prepared, monkeypatch)
    transaction(prepared, "commit")
    preview = publish_export(prepared, target, preview=True)
    result = publish_export(prepared, target)
    assert preview["files"] == ["design/design.md", "meta.json", "spec.md", "todo.json"]
    published = tmp_path / "published"
    if suffix != "/":
        unpacked = tmp_path / "unpacked"
        shutil.unpack_archive(result["output_path"], unpacked)
        published = unpacked / prepared.name
    assert sorted(
        file.relative_to(published).as_posix() for file in published.rglob("*") if file.is_file()
    ) == preview["files"]
    assert (published / "todo.json").read_bytes() == (prepared / "todo.json").read_bytes()


def test_invalid_plan_rolls_back_and_retries(prepared, monkeypatch):
    transaction(prepared, "start")
    append(prepared, monkeypatch, "[Missing](spec.md#missing)")
    with pytest.raises(SystemExit):
        transaction(prepared, "commit")
    transaction(prepared, "rollback")
    assert not (prepared / "todo.json").exists()
    transaction(prepared, "start")
    append(prepared, monkeypatch)
    transaction(prepared, "commit")
    todo = prepared / "todo.json"
    todo.write_bytes(todo.read_bytes() + b" ")
    with pytest.raises(ArtifactError, match="committed"):
        with open_export_candidate(prepared):
            pytest.fail("modified plan was accepted")


@pytest.mark.parametrize("details", [
    "Implement the changes.",
    "[Source](spec.md)",
    "[Source](spec.md#source) and [Document](spec.md)",
])
def test_commit_rejects_tasks_without_explicit_anchors(prepared, monkeypatch, caplog, details):
    transaction(prepared, "start")
    append(prepared, monkeypatch, details)
    with pytest.raises(SystemExit):
        transaction(prepared, "commit")
    assert "step-1/1: task references must include explicit bundle anchors" in caplog.text
    transaction(prepared, "rollback")
    assert not (prepared / "todo.json").exists()


@pytest.mark.parametrize("finish", [False, True])
def test_missing_marker_cannot_publish(prepared, monkeypatch, finish):
    if finish:
        transaction(prepared, "start")
        append(prepared, monkeypatch)
        transaction(prepared, "commit")
    (prepared / EXPORT_MARKER).unlink()
    with pytest.raises(ArtifactError, match=EXPORT_MARKER):
        with open_export_candidate(prepared):
            pytest.fail("candidate with a missing marker was accepted")


def test_invalid_marker_cannot_publish(prepared):
    (prepared / EXPORT_MARKER).write_text('{"spec_name":"other","todo_digest":null}')
    with pytest.raises(ArtifactError, match="invalid export preparation marker"):
        with open_export_candidate(prepared):
            pytest.fail("candidate with an invalid marker was accepted")


def test_commit_rejects_empty_or_completed_plan(prepared, monkeypatch, caplog):
    transaction(prepared, "start")
    todo = prepared / "todo.json"
    todo.write_text("[]")
    with pytest.raises(SystemExit):
        transaction(prepared, "commit")
    assert "empty array" in caplog.text
    append(prepared, monkeypatch)
    tasks = json.loads(todo.read_text())
    tasks[0]["completed_at"] = "2026-12-02"
    todo.write_text(json.dumps(tasks))
    with pytest.raises(SystemExit):
        transaction(prepared, "commit")
    assert "must be unfinished" in caplog.text
    transaction(prepared, "rollback")
    assert not todo.exists()


def test_unmarked_native_candidate_keeps_completed_todo(tmp_path, export_metadata):
    (tmp_path / "meta.json").write_text(json.dumps({"topic": "legacy", **export_metadata}))
    (tmp_path / "spec.md").write_text("# Existing specification")
    todo = b'[{"id":1,"name":"Task","completed_at":"2026-12-02"}]'
    (tmp_path / "todo.json").write_bytes(todo)
    with open_export_candidate(tmp_path) as directory:
        assert (directory / "todo.json").read_bytes() == todo
