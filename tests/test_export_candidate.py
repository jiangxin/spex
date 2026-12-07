"""Exercise planning and publication guards for an export candidate."""

import json
import shutil

import pytest
from export_bundle import publish_export
from export_candidate import open_export_candidate, save_digest, todo_digest
from export_sources import EXPORT_MARKER, prepare_external
from prompt import main as prompt_main
from spec_artifacts import ArtifactError
from todo_helper import main as todo_main


@pytest.fixture
def prepared(tmp_path, monkeypatch, export_context):
    monkeypatch.setattr("export_sources.tempfile.tempdir", str(tmp_path))
    source = tmp_path / "external"
    spec = "specs/001-photo-organizer"
    files = {
        f"{spec}/source.md": "# Imported specification\n\n[Plan](design.md#plan)\n",
        f"{spec}/design.md": (
            '<a id="plan"></a>\n# Supporting design\n\n'
            '[UI](contracts/ui.md)\n\n'
            '```text\nspecs/001-photo-organizer/\n└── source.md\n```\n'
        ),
        f"{spec}/contracts/ui.md": (
            "# UI\n\n[Spec](../source.md)\n\n![Tile](../images/tile%20one.png?size=2)\n"
        ),
        f"{spec}/checklists/requirements.md": "# Requirements\n\n[Spec](../source.md)\n",
        f"{spec}/images/tile one.png": "tile",
        f"{spec}/tasks.md": "Old task <completed>\n",
        f"{spec}-reference/notes.md": "# Neighboring spec\n",
        ".specify/memory/constitution.md": "# Constitution\n",
    }
    for path, content in files.items():
        file = source / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")
    return prepare_external(
        source, name="portable-spec", spec=f"{spec}/source.md",
        documents=[f"{spec}/design.md", f"{spec}/contracts/ui.md",
                   f"{spec}/checklists/requirements.md", f"{spec}-reference/notes.md",
                   ".specify/memory/constitution.md"],
        assets=[f"{spec}/images"], task=f"{spec}/tasks.md", task_mode="software",
    )


def transaction(path, action):
    todo_main(["transaction", action, "--candidate", str(path)])


def append(path, monkeypatch, details="[Source](spec.md#source)", *,
           policy="required", skip_commit="false"):
    from io import StringIO

    if policy:
        details += f"\n\nCommit policy: {policy}\n"
    monkeypatch.setattr("sys.stdin", StringIO(details))
    todo_main(["append", "--candidate", str(path), "--step-name", "Plan work",
               "--details-from-stdin", "--skip-commit", skip_commit])


def test_render_and_commit_candidate(prepared, monkeypatch, capsys):
    monkeypatch.setattr("prompt.get_template", lambda _name: "Custom task prompt.")
    prompt_main(["create-todo", "--candidate", str(prepared)])
    rendered = capsys.readouterr().out
    assert "Custom task prompt." in rendered
    assert "Imported specification" in rendered
    assert "design/design.md" in rendered
    assert "Supporting design" in rendered
    assert "design/contracts/ui.md" in rendered
    assert "Old task &lt;completed&gt;" in rendered
    assert "Commit policy: VALUE" in rendered
    assert "Expected a UTF-8 JSON task list" in rendered
    with pytest.raises(ArtifactError, match="committed"):
        with open_export_candidate(prepared):
            pytest.fail("unplanned bundle was opened")
    transaction(prepared, "start")
    append(prepared, monkeypatch, "[Design](design/design.md#plan)")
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
    expected = [
        "assets/images/tile one.png",
        "design/.specify/memory/constitution.md",
        "design/checklists/requirements.md",
        "design/contracts/ui.md",
        "design/design.md",
        "design/specs/001-photo-organizer-reference/notes.md",
        "meta.json",
        "spec.md",
    ]
    assert preview["files"] == expected
    assert not (tmp_path / "published").exists()
    with pytest.raises(ArtifactError, match="must be committed"):
        publish_export(prepared, target)
    transaction(prepared, "start")
    append(prepared, monkeypatch)
    transaction(prepared, "commit")
    preview = publish_export(prepared, target, preview=True)
    result = publish_export(prepared, target)
    assert preview["files"] == [*expected, "todo.json"]
    published = tmp_path / "published"
    if suffix != "/":
        unpacked = tmp_path / "unpacked"
        shutil.unpack_archive(result["output_path"], unpacked)
        published = unpacked / prepared.name
    assert sorted(
        file.relative_to(published).as_posix() for file in published.rglob("*") if file.is_file()
    ) == preview["files"]
    assert (published / "todo.json").read_bytes() == (prepared / "todo.json").read_bytes()
    main = (published / "spec.md").read_text()
    meta = json.loads((published / "meta.json").read_bytes())
    assert sorted(item["path"] for item in meta["artifacts"]) == [*expected[1:6], "spec.md"]
    assert "[Plan](design/design.md#plan)" in main
    assert all(f"`{path}`" in main for path in expected if path != "meta.json")
    assert f"`{meta['task']}`" in main
    ui = (published / "design/contracts/ui.md").read_text()
    assert "[Spec](../../spec.md)" in ui
    assert "![Tile](../../assets/images/tile%20one.png?size=2)" in ui
    plan = (published / "design/design.md").read_text()
    assert "specs/001-photo-organizer/\n└── source.md" in plan
    assert "describe the source layout" in plan
    assert "[exported files](../spec.md#spex-export-files)" in plan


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


@pytest.mark.parametrize(("policy", "diagnostic"), [
    (None, "expected one Commit policy"),
    ("none", "expects skip_commit=true; found false"),
])
def test_candidate_enforces_commit_policy(prepared, monkeypatch, caplog, policy, diagnostic):
    transaction(prepared, "start")
    append(prepared, monkeypatch, policy=policy)
    with pytest.raises(SystemExit):
        transaction(prepared, "commit")
    assert diagnostic in caplog.text
    transaction(prepared, "rollback")

    transaction(prepared, "start")
    append(prepared, monkeypatch, policy="if-changed", skip_commit="auto")
    transaction(prepared, "commit")
    todo = prepared / "todo.json"
    tasks = json.loads(todo.read_text())
    assert tasks[0]["skip_commit"] == "auto"
    tasks[0]["skip_commit"] = "false"
    todo.write_text(json.dumps(tasks))
    save_digest(prepared, todo_digest(prepared))
    with pytest.raises(ArtifactError, match="expects skip_commit=auto; found false"):
        with open_export_candidate(prepared):
            pytest.fail("inconsistent commit policy was accepted")


def test_legacy_candidate_can_publish_without_policy(prepared, monkeypatch):
    path = prepared / EXPORT_MARKER
    marker = json.loads(path.read_text())
    del marker["task_contract"]
    path.write_text(json.dumps(marker))
    transaction(prepared, "start")
    append(prepared, monkeypatch, policy=None)
    transaction(prepared, "commit")
    with open_export_candidate(prepared):
        pass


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
