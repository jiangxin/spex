"""Verify the export phases through the normal Spex executable."""

import json
import subprocess
from pathlib import Path

import pytest

SPEX = Path(__file__).resolve().parents[1] / "skills" / "spex" / "scripts" / "spex"


@pytest.fixture
def cli(tmp_path, monkeypatch):
    tmp_path = tmp_path.resolve()
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("SPEX_LOG_DIR", str(tmp_path / "forced logs"))
    monkeypatch.delenv("SPEX_SPEC_SESSION", raising=False)

    def run(*args, stdin=None, ok=True):
        result = subprocess.run(
            [str(SPEX), *map(str, args)], input=stdin, cwd=tmp_path,
            capture_output=True, text=True, check=False,
        )
        if ok:
            assert result.returncode == 0, result.stderr
        else:
            assert result.returncode != 0
            assert result.stdout == ""
            assert result.stderr
            assert "Traceback" not in result.stderr
        return result

    return run


def test_export_help(cli):
    assert "export --candidate" in cli("--help").stdout
    help_text = cli("export", "--help").stdout
    assert "--candidate" in help_text
    assert "--prepare" in help_text
    assert "--meta" not in help_text
    assert "--task " in help_text
    assert "--tasks" not in help_text
    assert "--plan " not in help_text


@pytest.mark.parametrize("arguments", [
    ["--meta", "meta.json", "out"],
    ["--candidate", "native"],
    ["--candidate", "native", "--name", "other", "out"],
    ["--prepare", "--candidate", "native", "out"],
    ["--prepare", "--source-dir", ".", "--name", "external"],
    ["--prepare", "--source-dir", ".", "--name", "x", "--spec", "x.md", "out"],
    ["--prepare", "--plan", "plan.md"],
    ["--prepare", "--tasks", "tasks.md"],
])
def test_export_argument_errors(cli, arguments):
    cli("export", *arguments, ok=False)


def test_native_export_cli_preserves_source(cli, tmp_path, export_metadata):
    tmp_path = tmp_path.resolve()
    source = tmp_path / "native bundle"
    source.mkdir()
    (source / "spec.md").write_text("# Native specification\n", encoding="utf-8")
    (source / "meta.json").write_text(json.dumps(export_metadata), encoding="utf-8")
    todo = b'[{"id":1,"name":"Done","completed_at":"2026-12-02"}]\n'
    (source / "todo.json").write_bytes(todo)
    output = tmp_path / "result.zip"
    preview = cli("export", "--candidate", source, "--preview", "--json", "--", output, ok=False)
    assert "--preview requires a prepared external candidate" in preview.stderr
    assert not output.exists()
    result = cli("-d", "export", "--candidate", source, "--json", str(output) + "/")
    assert json.loads(result.stdout) == {
        "spec_name": source.name, "output_path": str(output), "format": "directory",
    }
    assert (output / "todo.json").read_bytes() == todo
    assert {path.name for path in source.iterdir()} == {"spec.md", "meta.json", "todo.json"}
    assert not (tmp_path / "forced logs").exists()
    assert cli("export", "--candidate", source, "another result").stdout.strip() == str(
        tmp_path / "another result" / source.name
    )
    cli("export", "--candidate", source, str(output) + "/", ok=False)


def test_export_reports_destination_symlink_loop(cli, tmp_path, export_metadata):
    source = tmp_path / "native"
    source.mkdir()
    (source / "spec.md").write_text("# Native specification\n", encoding="utf-8")
    (source / "meta.json").write_text(json.dumps(export_metadata), encoding="utf-8")
    loop = tmp_path / "loop"
    loop.symlink_to("loop")
    result = cli("export", "--candidate", source, loop / "result.zip", ok=False)
    assert "loop" in result.stderr.lower()


@pytest.mark.slow
@pytest.mark.parametrize("remote", ["", "https://example.com/team/project.git"])
def test_external_cli_prepare_plan_and_publish(cli, tmp_path, export_metadata, remote):
    tmp_path = tmp_path.resolve()
    subprocess.run(["git", "init", "-q", "-b", export_metadata["branch"]],
                   cwd=tmp_path, check=True)
    for key, field in [
        ("user.name", "user_name"), ("user.email", "user_email"),
        ("project.name", "project_name"),
    ]:
        subprocess.run(["git", "config", "--local", key, export_metadata[field]],
                       cwd=tmp_path, check=True)
    if remote:
        subprocess.run(["git", "remote", "add", "origin", remote], cwd=tmp_path, check=True)
    source = tmp_path / "external source"
    source.mkdir()
    (source / "requirement.md").write_text("# External work\n", encoding="utf-8")
    task = b'[{"id":5,"name":"Task","details":"","completed_at":"","commit_title":""}]\r\n'
    (source / "external.json").write_bytes(task)
    prepare = (
        "export", "--prepare", "--source-dir", source, "--name", "portable",
        "--spec", "requirement.md",
    )
    assert "--task-mode software or general" in cli(*prepare, ok=False).stderr
    prepare += ("--task-mode", "software")
    with_task = (*prepare, "--task", "external.json", "--field", "estimate=3")
    prepared = json.loads(cli(*with_task).stdout)
    candidate = Path(prepared["candidate_path"])
    assert prepared["spec_name"] == candidate.name == "portable"
    assert prepared["task_status"] == "valid"
    assert prepared["task_source"] == "external.json"
    assert candidate.parent.name.startswith("spex-export-")

    destination = tmp_path / "published"
    publish = ("export", "--candidate", candidate, "--json", destination)
    preview = json.loads(cli(
        "export", "--candidate", candidate, "--preview", "--json", "--", destination,
    ).stdout)
    output = destination / "portable"
    assert preview == {
        "spec_name": "portable", "output_path": str(output), "format": "directory",
        "files": ["meta.json", "spec.md", "tasks/external.json"],
    }
    assert not destination.exists()
    assert json.loads(cli(*publish).stdout) == {
        "spec_name": "portable", "output_path": str(output), "format": "directory",
    }
    assert {item.name for item in output.iterdir()} == {"spec.md", "meta.json", "tasks"}
    meta = json.loads((output / "meta.json").read_text())
    assert meta["estimate"] == 3
    assert {key: meta[key] for key in export_metadata} == {**export_metadata, "remote_url": remote}
    assert meta["task"] == "tasks/external.json"
    assert (output / meta["task"]).read_bytes() == task
    no_task = json.loads(cli(*prepare).stdout)
    assert no_task["task_status"] == "missing"
    assert no_task["task_source"] == ""
    empty_output = tmp_path / "without-task"
    pending = ("--candidate", no_task["candidate_path"])
    before = json.loads(cli(
        "export", *pending, "--preview", str(empty_output) + "/",
    ).stdout)
    assert before["files"] == ["meta.json", "spec.md"]
    assert not empty_output.exists()
    assert "must be committed" in cli(
        "export", *pending, str(empty_output) + "/", ok=False,
    ).stderr
    cli("todo-helper", "transaction", "start", *pending)
    cli("todo-helper", "append", *pending, "--step-name", "Implement",
        "--details-from-stdin", stdin="[Spec](spec.md#source)\n\nCommit policy: required\n")
    cli("todo-helper", "transaction", "commit", *pending)
    preview = json.loads(cli(
        "export", *pending, "--preview", str(empty_output) + "/",
    ).stdout)
    assert preview["files"] == ["meta.json", "spec.md", "todo.json"]
    cli("export", "--candidate", no_task["candidate_path"], str(empty_output) + "/")
    assert json.loads((empty_output / "meta.json").read_bytes())["task"] == "todo.json"
    (source / "todo.md").write_text("- Preserve this task\n", encoding="utf-8")
    corrected = json.loads(cli(*prepare, "--task", "./todo.md").stdout)
    assert corrected["task_source"] == "todo.md"
    assert corrected["task_status"] == "invalid"
    converted = ("--candidate", corrected["candidate_path"])
    converted_output = str(tmp_path / "converted") + "/"
    assert json.loads(cli(
        "export", *converted, "--preview", converted_output,
    ).stdout)["files"] == ["meta.json", "spec.md"]
    task_prompt = cli("prompt", "create-todo", *converted).stdout
    assert "Preserve this task" in task_prompt
    assert "Retain source IDs as references in details" in task_prompt
    assert "test-first sequences" in task_prompt
    cli("todo-helper", "transaction", "start", *converted)
    cli("todo-helper", "append", *converted, "--step-name", "Preserve this task",
        "--details-from-stdin", stdin="[Spec](spec.md#source)\n\nCommit policy: required\n")
    cli("todo-helper", "transaction", "commit", *converted)
    cli("export", *converted, converted_output)
    assert sorted(p.name for p in (tmp_path / "converted").iterdir()) == [
        "meta.json", "spec.md", "todo.json",
    ]
    (source / "tasks.bin").write_bytes(b"\xff\x00")
    invalid = json.loads(cli(*prepare, "--task", "tasks.bin").stdout)
    assert invalid["task_status"] == "invalid"
    assert "UTF-8 JSON" in invalid["task_diagnostic"]
    prompt = cli("prompt", "create-todo", "--candidate", invalid["candidate_path"]).stdout
    assert "tasks.bin" in prompt and "not readable as UTF-8" in prompt
    (candidate / ".spex-export.json").unlink()
    rejected = tmp_path / "rejected"
    cli("export", "--candidate", candidate, rejected, ok=False)
    assert not rejected.exists()

    subprocess.run(["git", "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "Init"],
                   cwd=tmp_path, check=True)
    subprocess.run(["git", "checkout", "--detach", "-q"], cwd=tmp_path, check=True)
    diagnostic = cli(*prepare, ok=False).stderr
    assert "detached HEAD" in diagnostic and "--branch <baseline-branch>" in diagnostic
    overridden = json.loads(cli(*prepare, "--branch", "custom-base").stdout)
    override_meta = Path(overridden["candidate_path"]) / "meta.json"
    assert json.loads(override_meta.read_text())["branch"] == "custom-base"
