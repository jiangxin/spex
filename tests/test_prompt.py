"""Tests for prompt.py: future_tasks metadata and all-done detection."""

import io
import json
import logging
import re
import subprocess
from dataclasses import asdict

import pytest
from common import clear_spex_root_cache
from config import clear_config_cache
from spec_artifacts import DEFAULT_MAIN


def _init_git_repo(path):
    subprocess.run(["git", "init", str(path)], capture_output=True, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@test.com"],
        cwd=str(path),
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=str(path),
        capture_output=True,
        check=True,
    )


def _make_task(
    task_id,
    name="Task",
    details="Details here",
    completed=False,
    commit_title=None,
    skip_commit=None,
):
    """Create a single todo item dict."""
    if commit_title is None:
        commit_title = f"commit for {task_id}" if completed else ""
    item = {
        "id": task_id,
        "name": name,
        "details": details,
        "completed_at": "2026-01-01T00:00:00Z" if completed else "",
        "commit_title": commit_title,
    }
    if skip_commit is not None:
        item["skip_commit"] = skip_commit
    return item


def _setup_topic(tmp_path, spec_name, tasks):
    """Set up a git repo with spex root, spec dir, and todo.json."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_git_repo(repo)

    spex_root = repo / ".spex"
    specs_dir = spex_root / "specs"
    spec_dir = specs_dir / spec_name
    spec_dir.mkdir(parents=True)

    # Write todo.json
    todo_path = spec_dir / "todo.json"
    todo_path.write_text(json.dumps(tasks), encoding="utf-8")

    # Write meta.json
    meta_path = spec_dir / "meta.json"
    meta_path.write_text(
        json.dumps({"workdir": str(repo)}), encoding="utf-8"
    )

    # Write a minimal spec.md
    spec_path = spec_dir / "spec.md"
    spec_path.write_text("# Test Spec\n\nSome content.", encoding="utf-8")

    return repo, spec_dir


@pytest.fixture(autouse=True)
def _clear_cache():
    clear_spex_root_cache()
    clear_config_cache()
    yield
    clear_spex_root_cache()
    clear_config_cache()


@pytest.mark.slow
class TestAllDoneDetection:
    """Test that apply-one-task exits cleanly when all tasks are done."""

    def test_exit_code_all_done(self, tmp_path, monkeypatch, capsys):
        """Non-JSON mode, all tasks done -> exit(0), empty stdout."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step", completed=True),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        monkeypatch.setattr(
            "sys.argv", ["prompt", "apply-one-task", "test-topic"]
        )
        monkeypatch.setattr("sys.stdin", open("/dev/null"))

        from prompt import main

        with pytest.raises(SystemExit) as exc_info:
            main()
        assert exc_info.value.code == 0

        captured = capsys.readouterr()
        assert captured.out == ""

    def test_exit_code_error(self, tmp_path, monkeypatch, caplog):
        """Error scenario (missing template) -> exit(1)."""
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_git_repo(repo)
        monkeypatch.chdir(repo)

        monkeypatch.setattr(
            "sys.argv", ["prompt", "nonexistent-template"]
        )
        monkeypatch.setattr("sys.stdin", open("/dev/null"))

        from prompt import main

        with caplog.at_level(logging.ERROR):
            with pytest.raises(SystemExit) as exc_info:
                main()
        assert exc_info.value.code == 1
        assert caplog.text != ""

    def test_all_done_render_prompt_returns_none(self, tmp_path, monkeypatch):
        """render_prompt() returns None when all tasks are done."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step", completed=True),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        from prompt import render_prompt

        result = render_prompt("apply-one-task", "test-topic")
        assert not result


@pytest.mark.slow
class TestFutureTasks:
    """Test future_tasks metadata collection."""

    def test_multiple_undone_tasks_populates_future_tasks(
        self, tmp_path, monkeypatch
    ):
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step", completed=False),
            _make_task("step-3", name="Third step", completed=False),
            _make_task("step-4", name="Fourth step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)


        from prompt import _build_metadata

        metadata = _build_metadata("apply-one-task", "test-topic")

        # Current task should be step-2
        assert metadata["current_task_id"] == 2
        assert "step-2" in metadata["current_task_description"]
        # future_tasks should contain step-3 and step-4
        assert "- **step-3/4**: Third step" in metadata["future_tasks"]
        assert "- **step-4/4**: Fourth step" in metadata["future_tasks"]
        # step-2 should NOT be in future_tasks
        assert "step-2" not in metadata["future_tasks"]

    def test_single_undone_task_empty_future_tasks(
        self, tmp_path, monkeypatch
    ):
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)


        from prompt import _build_metadata

        metadata = _build_metadata("apply-one-task", "test-topic")

        # Current task should be step-2
        assert "step-2" in metadata["current_task_description"]
        # future_tasks should be empty string
        assert metadata["future_tasks"] == ""

    def test_no_todo_file_empty_future_tasks(self, tmp_path, monkeypatch):
        """When there is no todo.json, future_tasks defaults to empty."""
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_git_repo(repo)

        spex_root = repo / ".spex"
        specs_dir = spex_root / "specs"
        spec_dir = specs_dir / "test-topic"
        spec_dir.mkdir(parents=True)

        # Write meta.json but NO todo.json
        meta_path = spec_dir / "meta.json"
        meta_path.write_text(
            json.dumps({"workdir": str(repo)}), encoding="utf-8"
        )
        spec_path = spec_dir / "spec.md"
        spec_path.write_text("# Spec\n", encoding="utf-8")

        monkeypatch.chdir(repo)


        from prompt import _build_metadata

        metadata = _build_metadata("apply-one-task", "test-topic")

        assert metadata["current_task_id"] == ""
        assert metadata["future_tasks"] == ""

    def test_future_tasks_format(self, tmp_path, monkeypatch):
        """Verify exact format of future_tasks: '- {id}: {name}' per line."""
        tasks = [
            _make_task("step-1", name="Do A", completed=False),
            _make_task("step-2", name="Do B", completed=False),
            _make_task("step-3", name="Do C", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)


        from prompt import _build_metadata

        metadata = _build_metadata("apply-one-task", "test-topic")

        assert "- **step-2/3**: Do B" in metadata["future_tasks"]
        assert "- **step-3/3**: Do C" in metadata["future_tasks"]


@pytest.mark.parametrize(("references", "expected"), [
    ("Child", "## Child\nChild body"),
    ("Last；Child, Last", "## Last ##\nLast body\n\n## Child\nChild body"),
    ("Parent", "# Parent\nParent body\n## Child\nChild body\n## Last ##\nLast body"),
    ("Child; Missing", ""),
    ("Repeated", ""),
    ("Fenced", ""),
    ("Tilde fence", ""),
    ("Commented", ""),
    ("Indented", ""),
    ("", ""),
])
def test_spec_excerpt_uses_only_unambiguous_atx_headings(references, expected):
    from prompt import _spec_excerpt

    content = "\r\n".join([
        "# Parent", "Parent body", "## Child", "Child body", "## Last ##", "Last body",
        "# Repeated", "# Repeated", "````markdown", "```", "# Fenced", "<!--",
        "````", "~~~markdown", "# Tilde fence", "~~~", "<!--", "```", "# Commented",
        "-->", "    # Indented",
    ])
    assert _spec_excerpt(content, references) == expected


@pytest.mark.parametrize("empty_heading", ["#", "#   ", "# ###"])
def test_spec_excerpt_stops_at_empty_heading_and_ignores_inline_comment_markers(empty_heading):
    from prompt import _spec_excerpt

    selected = "# Delivery\nDeliver the artifact."
    content = (
        "# Intro\nUse `` `<!--` `` or `<!--` to mark an example.\n"
        f"{selected}\n{empty_heading}\nUnrelated text.\n# End\nEnd text.\n"
    )
    assert _spec_excerpt(content, "Delivery") == selected
    assert _spec_excerpt(content, "Delivery,") == ""


@pytest.mark.slow
@pytest.mark.parametrize(("mode", "details"), [
    ("software", "Spec sections: Verification\nAcceptance commands: make check"),
    ("general", "规格章节：Verification\n验收命令：make check"),
])
def test_create_todo_section_reference_drives_apply_prompt(
    tmp_path, monkeypatch, capsys, mode, details,
):
    from prompt import main

    name = "test-topic"
    repo, spec_dir = _setup_topic(tmp_path, name, [])
    monkeypatch.chdir(repo)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    spec = "# Goal\nFull scope.\n\n## Verification\nUse the verified output.\n"
    spec_path = spec_dir / "spec.md"
    spec_path.write_text(spec, encoding="utf-8")
    (spec_dir / "meta.json").write_text(json.dumps({"task_mode": mode}), encoding="utf-8")

    main(["create-todo", name])
    create_prompt = capsys.readouterr().out
    reference_format = "Spec sections: <heading>" if mode == "software" else "规格章节：<标题>"
    assert reference_format in create_prompt

    todo_path = spec_dir / "todo.json"
    task = _make_task(
        1, name="Current step", details=f"{details}\n已知文件：out.md\n依赖：Prior work",
    )
    todo_path.write_text(json.dumps([task]), encoding="utf-8")
    main(["apply-one-task", name, "--json"])
    excerpt_prompt = json.loads(capsys.readouterr().out)["prompt"]
    assert excerpt_prompt.index("Current step") < excerpt_prompt.index("<specification>")
    assert "## Verification\nUse the verified output." in excerpt_prompt
    assert "Full scope." not in excerpt_prompt
    assert str(spec_path.resolve()) in excerpt_prompt
    assert "Acceptance commands: make check" in excerpt_prompt
    assert "Known files: out.md" in excerpt_prompt
    assert "Dependencies: Prior work" in excerpt_prompt

    for legacy_details in ("Legacy step", "Reference: Verification", "规格章节：Missing"):
        task["details"] = legacy_details
        todo_path.write_text(json.dumps([task]), encoding="utf-8")
        main(["apply-one-task", name, "--json"])
        assert spec in json.loads(capsys.readouterr().out)["prompt"]

    task["details"] = details
    todo_path.write_text(json.dumps([task]), encoding="utf-8")
    prefix = "general-" if mode == "general" else ""
    override = repo / ".spex" / "templates" / f"{prefix}apply-one-task.md"
    override.write_text("Custom prompt:\n{{ spec_content }}", encoding="utf-8")
    main(["apply-one-task", name, "--json"])
    assert json.loads(capsys.readouterr().out)["prompt"] == f"Custom prompt:\n{spec}"


@pytest.mark.slow
@pytest.mark.parametrize("mode", ["general", "software"])
@pytest.mark.parametrize("multi_spec", [False, True])
def test_apply_templates_preserve_layout_after_config_change(
    tmp_path, monkeypatch, capsys, mode, multi_spec,
):
    import review_helper
    from config import load_config
    from prompt import main

    name = "bound-design"
    relative = "data.md" if multi_spec else "spec.md"
    details = f"[Checkpoint]({relative}#backfill) and [Stop policy]({relative}#stop)"
    repo, spec_dir = _setup_topic(tmp_path, name, [_make_task(1, details=details)])
    monkeypatch.chdir(repo)
    config = repo / ".spex.toml"
    settings = '[spex]\nspex_root = ".spex"\nstep_review = true\n'
    monkeypatch.setenv("SPEX_CONFIG_FILE", str(config))
    config.write_text(settings + f"multi_spec = {str(multi_spec).lower()}\n")
    meta = spec_dir / "meta.json"
    stored = json.loads(meta.read_text())
    stored["task_mode"] = mode
    stored["multi_spec"] = multi_spec
    stored["artifacts"] = [asdict(DEFAULT_MAIN)]
    substantive = (
        '<a id="backfill"></a>\n## Backfill\nOnly fill empty values. Save each checkpoint.\n'
        '<a id="stop"></a>\n## Stop condition\nStop and record the batch on validation failure.\n'
    )
    (spec_dir / relative).write_text(substantive)
    if multi_spec:
        (spec_dir / "unrelated.md").write_text(
            "# Unrelated mechanism\n" + "unrelated payload " * 4000,
        )
        stored["artifacts"].extend([
            {**asdict(DEFAULT_MAIN), "path": relative, "role": "supporting"},
            {**asdict(DEFAULT_MAIN), "path": "unrelated.md", "role": "supporting"},
        ])
    meta.write_text(json.dumps(stored))
    main(["apply-one-task", name, "--json"])
    implementation = _parse_json_stdout(capsys.readouterr().out)["prompt"]
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    main(["apply-commit", name, "--json"])
    commit_prompt = _parse_json_stdout(capsys.readouterr().out)["prompt"]
    assert "<requirement>" in commit_prompt
    assert "<current-task>" in commit_prompt
    assert details in commit_prompt

    config.write_text(settings + f"multi_spec = {str(not multi_spec).lower()}\n")
    clear_config_cache()
    assert load_config()["multi_spec"] is (not multi_spec)
    main(["apply-one-task", name, "--json"])
    assert _parse_json_stdout(capsys.readouterr().out)["prompt"] == implementation
    main(["apply-commit", name, "--json"])
    assert _parse_json_stdout(capsys.readouterr().out)["prompt"] == commit_prompt

    moved = spec_dir / "renamed.md"
    (spec_dir / relative).rename(moved)
    moved.write_text(substantive.replace(
        "Only fill empty values. Save each checkpoint.", "Use the newly published checkpoint.",
    ))
    stored = json.loads(meta.read_text())
    if multi_spec:
        stored["artifacts"][1]["path"] = moved.name
    else:
        stored["artifacts"] = [{**asdict(DEFAULT_MAIN), "path": moved.name}]
    meta.write_text(json.dumps(stored))
    revised_details = details.replace(f"{relative}#", f"{moved.name}#")
    (spec_dir / "todo.json").write_text(json.dumps([_make_task(1, details=revised_details)]))

    review_helper.main(["init", name, "--step", "1", "--commit", "abc1234"])
    review_helper.main([
        "append", name, "--step", "1", "--id", "r1-f1", "--severity", "major",
        "--category", "tests", "--title", "Exercise retry", "--details", "Verify the checkpoint.",
    ])
    capsys.readouterr()
    main(["apply-review", name, "--commit", "abc1234", "--json"])
    review = _parse_json_stdout(capsys.readouterr().out)["prompt"]
    main(["apply-fix", name, "--commit", "abc1234", "--json"])
    fix = _parse_json_stdout(capsys.readouterr().out)["prompt"]
    assert "Only fill empty values. Save each checkpoint." in implementation
    for rendered in (review, fix):
        assert f'ref="{moved.name}#backfill"' in rendered
        assert f'ref="{moved.name}#stop"' in rendered
        assert "Use the newly published checkpoint." in rendered
        assert "Stop and record the batch on validation failure." in rendered
        assert "Only fill empty values." not in rendered
        assert "unrelated payload" not in rendered
    main(["task-source", name, "--ref", f"{moved.name}#backfill"])
    assert "Use the newly published checkpoint." in capsys.readouterr().out

    assert "execution_bindings" not in json.loads(meta.read_text())
    tasks = [_make_task(1, details="Legacy task with no explicit reference.")]
    (spec_dir / "todo.json").write_text(json.dumps(tasks))
    main(["apply-one-task", name, "--json"])
    legacy = _parse_json_stdout(capsys.readouterr().out)["prompt"]
    expected_main = "# Test Spec" if multi_spec else "Use the newly published checkpoint."
    assert expected_main in legacy
    assert "Only fill empty values." not in legacy


@pytest.mark.slow
@pytest.mark.parametrize("owned", [False, True])
def test_task_source_reads_omitted_repository_material_at_apply_checkout(
    tmp_path, monkeypatch, capsys, owned,
):
    import spec_lock
    from prompt import main
    from spec_session import SESSION_ENV

    name = "omitted-source"
    details = "[Design](spec.md#local)"
    repo, spec_dir = _setup_topic(
        tmp_path, name, [_make_task(1, details=details)],
    )
    monkeypatch.chdir(repo)
    ref = "spex-repo:/manual.md#manual"
    (spec_dir / "spec.md").write_text(
        f'[procedure]: {ref}\n\n<a id="local"></a>\n## Local\nRead [the procedure][procedure].',
    )
    guide = repo / "manual.md"
    guide.write_text('<a id="manual"></a>\n## Procedure\n' + "Original procedure. " * 250)
    subprocess.run(["git", "add", "manual.md"], check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "Document procedure"], check=True, capture_output=True)

    def advance_head():
        guide.write_text('<a id="manual"></a>\n## Procedure\nReplacement procedure.')
        subprocess.run(
            ["git", "commit", "-am", "Replace procedure"], check=True, capture_output=True,
        )

    if owned:
        advance_head()
        oid = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        task = _make_task(1, details=details, commit_title=f"{oid[:12]}: Replace procedure")
        (spec_dir / "todo.json").write_text(json.dumps([task]))
        monkeypatch.setenv(SESSION_ENV, spec_lock.acquire(spec_dir, "apply")["owner"])

    override = repo / ".spex" / "templates" / "apply-one-task.md"
    override.parent.mkdir()
    override.write_text("Custom implementation prompt.")
    main(["apply-one-task", name, "--json"])
    rendered = _parse_json_stdout(capsys.readouterr().out)["prompt"]
    assert rendered.startswith("Custom implementation prompt.")
    assert f'<omitted ref="{ref}">' in rendered
    assert f"spex prompt task-source {name}" in rendered
    assert "Original procedure." not in rendered and "Replacement procedure." not in rendered
    if owned:
        assert spec_lock.status(spec_dir)["command"] == "apply"
        assert "execution_bindings" not in json.loads((spec_dir / "meta.json").read_text())
        import prompt

        monkeypatch.setattr(prompt, "TASK_ARTIFACT_CONTEXT_BYTES", 16000)
        for template in ("apply-review", "apply-fix"):
            if template == "apply-fix":
                guide.unlink()
                subprocess.run(
                    ["git", "commit", "--amend", "-a", "--no-edit"],
                    check=True, capture_output=True,
                )
            context = prompt._build_metadata(template, name)["artifact_context"]
            assert "Original procedure." in context and "Replacement procedure." not in context
    else:
        advance_head()
    main(["task-source", name, "--ref", ref])
    returned = capsys.readouterr().out
    assert ("Original procedure." in returned) is owned
    assert ("Replacement procedure." in returned) is not owned


@pytest.mark.slow
def test_binary_repository_dependency_is_rendered_and_available_as_exact_bytes(
    tmp_path, monkeypatch, capsysbinary,
):
    from artifact_links import validate_document_links
    from prompt import main

    name = "binary-source"
    repo, spec_dir = _setup_topic(tmp_path, name, [_make_task(1)])
    monkeypatch.chdir(repo)
    reference = "spex-repo:/fixture.bin"
    (spec_dir / "spec.md").write_text(f"# Task\n[Fixture]({reference})")
    blob = b"\x00\xff\x81\r\n"
    fixture = repo / "fixture.bin"
    fixture.write_bytes(blob)
    subprocess.run(["git", "add", "fixture.bin"], check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "Add fixture"], check=True, capture_output=True)
    validate_document_links(spec_dir, (DEFAULT_MAIN,), worktree=repo)

    main(["apply-one-task", name, "--json"])
    rendered = _parse_json_stdout(capsysbinary.readouterr().out.decode())["prompt"]
    assert f'<artifact ref="{reference}">Binary repository file.</artifact>' in rendered
    assert "add `--raw` and direct stdout to a file" in rendered
    with pytest.raises(SystemExit, match="binary repository file; read with --raw"):
        main(["task-source", name, "--ref", reference])
    assert capsysbinary.readouterr().out == b""
    main(["task-source", name, "--ref", reference, "--raw"])
    assert capsysbinary.readouterr().out == blob


@pytest.mark.slow
class TestApplyOneTaskRendering:
    """Test rendered output of apply-one-task template."""

    def test_no_constraints_section(self, tmp_path, monkeypatch):
        """Rendered template must NOT contain a '## Constraints' section."""
        tasks = [
            _make_task("step-1", name="First step", completed=False),
            _make_task("step-2", name="Second step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)


        from prompt import render_prompt

        rendered = render_prompt("apply-one-task", "test-topic")
        assert "## Constraints" not in rendered

    def test_contains_important_emphasis(self, tmp_path, monkeypatch):
        """Rendered template must contain the single-task emphasis block."""
        tasks = [
            _make_task("step-1", name="First step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)


        from prompt import render_prompt

        rendered = render_prompt("apply-one-task", "test-topic")
        assert "Only implement THIS task" in rendered

    def test_future_steps_section_present_when_nonempty(
        self, tmp_path, monkeypatch
    ):
        """When future_tasks is non-empty, '## Future Steps' appears."""
        tasks = [
            _make_task("step-1", name="First step", completed=False),
            _make_task("step-2", name="Second step", completed=False),
            _make_task("step-3", name="Third step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)


        from prompt import render_prompt

        rendered = render_prompt("apply-one-task", "test-topic")
        assert "## Future Steps" in rendered
        assert "- **step-2/3**: Second step" in rendered
        assert "- **step-3/3**: Third step" in rendered

    def test_future_steps_section_absent_when_empty(
        self, tmp_path, monkeypatch
    ):
        """When future_tasks is empty, '## Future Steps' must NOT appear."""
        tasks = [
            _make_task("step-1", name="Only step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)


        from prompt import render_prompt

        rendered = render_prompt("apply-one-task", "test-topic")
        assert "## Future Steps" not in rendered

    def test_completed_steps_use_concise_format(
        self, tmp_path, monkeypatch
    ):
        """Completed steps render id+name only, not verbose details."""
        verbose_details = "Long acceptance criteria and bullet list here"
        tasks = [
            _make_task(
                f"step-{i}",
                name=f"Completed step {i}",
                details=verbose_details,
                completed=True,
            )
            for i in range(1, 6)
        ] + [
            _make_task(
                "step-6",
                name="Current step",
                details="Implement the current task",
                completed=False,
            ),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        from prompt import render_prompt

        rendered = render_prompt("apply-one-task", "test-topic")
        assert "<completed-steps>" in rendered
        for i in range(1, 6):
            assert f"- **step-{i}/6**: Completed step {i}" in rendered
        assert verbose_details not in rendered
        assert "Implement the current task" in rendered


@pytest.mark.slow
class TestTaskIdStderr:
    """Test that apply-one-task emits task_id to stderr via main()."""

    def test_main_emits_task_id_to_stderr(self, tmp_path, monkeypatch, capsys):
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        monkeypatch.setattr(
            "sys.argv", ["prompt", "apply-one-task", "test-topic"]
        )
        monkeypatch.setattr("sys.stdin", open("/dev/null"))

        from prompt import main

        main()

        captured = capsys.readouterr()
        assert "task_id=2" in captured.err

    def test_main_no_task_id_for_other_templates(
        self, tmp_path, monkeypatch, capsys
    ):
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step", details="Do something"),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        monkeypatch.setattr(
            "sys.argv", ["prompt", "apply-commit", "test-topic"]
        )
        monkeypatch.setattr("sys.stdin", open("/dev/null"))

        from prompt import main

        main()

        captured = capsys.readouterr()
        assert "task_id=" not in captured.err


@pytest.mark.slow
class TestJsonMode:
    """Test --json flag for apply-one-task."""

    def test_prompt_json_mode(self, tmp_path, monkeypatch, capsys):
        """--json outputs JSON with task_id and prompt keys."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        monkeypatch.setattr(
            "sys.argv",
            ["prompt", "apply-one-task", "test-topic", "--json"],
        )
        monkeypatch.setattr("sys.stdin", open("/dev/null"))

        from prompt import main

        main()

        captured = capsys.readouterr()
        # stderr must NOT contain task_id= in JSON mode
        assert "task_id=" not in captured.err
        # stdout must be valid JSON with expected keys
        data = json.loads(captured.out)
        assert data["task_id"] == 2
        assert "step-2" in data["prompt"]
        assert "all_done" not in data
        assert data["resume_phase"] == "implement"
        assert data["commit_title"] == ""
        assert data["skip_commit"] == "false"

    def test_resume_review_after_failed_completion(self, tmp_path, monkeypatch, capsys):
        """Rollback preserves the independently committed title for review."""
        import todo_helper
        from prompt import main

        name = "test-topic"
        commit_title = "deadbeef: feat: first"
        repo, spec_dir = _setup_topic(tmp_path, name, [_make_task("step-1")])
        monkeypatch.chdir(repo)
        todo_path = spec_dir / "todo.json"

        todo_helper.main(["transaction", "start", name])
        todo_helper.main(["edit", name, "--id", "1", "--commit-title", commit_title])
        todo_helper.main(["transaction", "commit", name])
        saved = todo_path.read_bytes()

        def fail_after_edit(*args):
            raise OSError("interrupted completion")

        monkeypatch.setattr(todo_helper, "_emit_todo_edit_apply_anchor", fail_after_edit)
        todo_helper.main(["transaction", "start", name])
        with pytest.raises(OSError, match="interrupted completion"):
            todo_helper.main([
                "edit", name, "--id", "1", "--completed-at", "now",
                "--commit-title", "f00dbeef: feat: first",
            ])
        interrupted = json.loads(todo_path.read_bytes())[0]
        assert interrupted["completed_at"]
        assert interrupted["commit_title"] == "f00dbeef: feat: first"
        todo_helper.main(["transaction", "rollback", name])
        assert todo_path.read_bytes() == saved
        assert not todo_path.with_suffix(".json.lock").exists()

        main(["apply-one-task", name, "--json"])

        data = json.loads(capsys.readouterr().out)
        assert data["task_id"] == 1
        assert data["resume_phase"] == "review"
        assert data["commit_title"] == commit_title
        assert data["skip_commit"] == "false"

    def test_prompt_json_all_done(self, tmp_path, monkeypatch, capsys):
        """--json all-done outputs JSON with all_done=true and exits 0."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step", completed=True),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        monkeypatch.setattr(
            "sys.argv",
            ["prompt", "apply-one-task", "test-topic", "--json"],
        )
        monkeypatch.setattr("sys.stdin", open("/dev/null"))

        from prompt import main

        with pytest.raises(SystemExit) as exc_info:
            main()
        assert exc_info.value.code == 0

        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["task_id"] == ""
        assert data["prompt"] == ""
        assert data["all_done"] is True
        assert data["resume_phase"] == ""
        assert data["commit_title"] == ""
        assert data["skip_commit"] == ""
        # stderr must NOT contain error message in JSON mode
        assert "all tasks are completed" not in captured.err


@pytest.mark.slow
class TestStdinExtraVars:
    """Test --stdin flag and JSON stdin behavior."""

    def test_stdin_flag_reads_raw_text_as_prompt_context(
        self, tmp_path, monkeypatch, capsys
    ):
        """--stdin reads raw text from stdin and sets prompt_context."""
        tasks = [
            _make_task("step-1", name="First step", details="Do first"),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        monkeypatch.setattr(
            "sys.argv",
            ["prompt", "apply-commit", "test-topic", "--stdin"],
        )
        monkeypatch.setattr("sys.stdin", io.StringIO("Fix the login bug"))

        from prompt import main

        main()

        captured = capsys.readouterr()
        assert "<current-task>" in captured.out
        assert "First step" in captured.out

    @pytest.mark.parametrize("mode", ["software", "general"])
    def test_apply_commit_renders_optional_implementation_report(
        self, tmp_path, monkeypatch, capsys, mode,
    ):
        from prompt import main

        name = "test-topic"
        repo, spec_dir = _setup_topic(tmp_path, name, [_make_task(1)])
        monkeypatch.chdir(repo)
        (spec_dir / "meta.json").write_text(json.dumps({"task_mode": mode}), encoding="utf-8")
        args = ["apply-commit", name, "--json"]

        monkeypatch.setattr("sys.stdin", io.StringIO(""))
        main(args)
        assert "<implementation-report>" not in json.loads(capsys.readouterr().out)["prompt"]

        report = {
            "implementation_motivation": "Identify the actual reason",
            "implementation_scope": 'Updated "out.md"',
            "implementation_checks": 'make check passed\nInspected `$output`',
        }
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(report)))
        main(args)
        rendered = json.loads(capsys.readouterr().out)["prompt"]
        actual = rendered.split("<implementation-report>\n", 1)[1].split(
            "\n</implementation-report>", 1,
        )[0]
        assert actual == (
            'Motivation: Identify the actual reason\nScope: Updated "out.md"\n'
            'Verification: make check passed\nInspected `$output`'
        )

    def test_without_stdin_flag_json_provides_extra_vars(
        self, tmp_path, monkeypatch, capsys
    ):
        """Without --stdin, valid JSON from stdin is parsed as extra_vars."""
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_git_repo(repo)
        monkeypatch.chdir(repo)

        json_input = json.dumps({
            "spec_content_concise": "My spec",
            "current_task_description": "Build feature X",
        })
        monkeypatch.setattr(
            "sys.argv", ["prompt", "apply-commit"]
        )
        monkeypatch.setattr("sys.stdin", io.StringIO(json_input))

        from prompt import main

        main()

        captured = capsys.readouterr()
        assert "<requirement>" in captured.out
        assert "My spec" in captured.out
        assert "<current-task>" in captured.out
        assert "Build feature X" in captured.out


class TestBuildTaskContext:
    """Test _build_task_context helper function."""

    @pytest.mark.parametrize("description", ["Metadata summary", "", None])
    def test_summary_uses_metadata_description_with_legacy_fallback(self, tmp_path, description):
        from prompt import _build_task_context

        (tmp_path / "spec.md").write_text(
            "---\ndescription: Front matter summary\n---\n# Requirement\n\nBody.\n",
            encoding="utf-8",
        )
        meta = {} if description is None else {"description": description}
        (tmp_path / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        summary = _build_task_context(tmp_path)["spec_content_concise"]
        assert summary.startswith(description or "Front matter summary")
        if description:
            assert "Front matter summary" not in summary

    def test_build_task_context(self, tmp_path):
        """Verifies correct return with sample spec data."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step", details="Do second thing"),
            _make_task("step-3", name="Third step"),
        ]
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_git_repo(repo)

        spex_root = repo / ".spex"
        specs_dir = spex_root / "specs"
        spec_dir = specs_dir / "test-topic"
        spec_dir.mkdir(parents=True)

        todo_path = spec_dir / "todo.json"
        todo_path.write_text(json.dumps(tasks), encoding="utf-8")

        spec_path = spec_dir / "spec.md"
        spec_path.write_text("# My Spec\n\nSpec body.", encoding="utf-8")

        from prompt import _build_task_context

        result = _build_task_context(spec_dir)

        assert result["spec_content"] == "# My Spec\n\nSpec body."
        assert "- **step-1/3**: First step" in result["completed_tasks"]
        assert result["current_task_id"] == 2
        assert "- **step-2/3**: Second step" in result["current_task_description"]
        assert "Do second thing" in result["current_task_description"]
        assert "- **step-3/3**: Third step" in result["future_tasks"]
        # Current task should NOT appear in future_tasks
        assert "step-2" not in result["future_tasks"]

    def test_build_task_context_includes_spec_content_concise(self, tmp_path):
        """Verifies spec_content_concise is present and trimmed."""
        tasks = [
            _make_task("step-1", name="First step", completed=False),
        ]
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_git_repo(repo)

        spex_root = repo / ".spex"
        specs_dir = spex_root / "specs"
        spec_dir = specs_dir / "test-topic"
        spec_dir.mkdir(parents=True)

        todo_path = spec_dir / "todo.json"
        todo_path.write_text(json.dumps(tasks), encoding="utf-8")

        spec_path = spec_dir / "spec.md"
        spec_path.write_text(
            "---\ndescription: My desc.\n---\n\n"
            "<!-- spex:begin:requirement -->\n# Requirement\n\nDo X.\n\n"
            "<!-- spex:begin:user-clarification -->\n# User Clarification\n\nNone.\n\n"
            "<!-- spex:begin:detailed-design -->\n# Detailed Design\n\nDesign Y.\n\n"
            "<!-- spex:begin:test-plan -->\n# Test Plan\n\nTest Z.\n\n"
            "<!-- spex:begin:constraints -->\n# Constraints\n\nBe simple.\n",
            encoding="utf-8",
        )

        from prompt import _build_task_context

        result = _build_task_context(spec_dir)

        assert "spec_content_concise" in result
        concise = result["spec_content_concise"]
        assert "My desc." in concise
        assert "# Requirement" in concise
        assert "# User Clarification" in concise
        assert "# Detailed Design" not in concise
        assert "# Test Plan" not in concise
        assert "# Constraints" not in concise

    def test_build_task_context_all_done(self, tmp_path):
        """Verifies behavior when all tasks are completed."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step", completed=True),
        ]
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_git_repo(repo)

        spex_root = repo / ".spex"
        specs_dir = spex_root / "specs"
        spec_dir = specs_dir / "test-topic"
        spec_dir.mkdir(parents=True)

        todo_path = spec_dir / "todo.json"
        todo_path.write_text(json.dumps(tasks), encoding="utf-8")

        spec_path = spec_dir / "spec.md"
        spec_path.write_text("# Done Spec\n", encoding="utf-8")

        from prompt import _build_task_context

        result = _build_task_context(spec_dir)

        assert result["spec_content"] == "# Done Spec\n"
        assert "- **step-1/2**: First step" in result["completed_tasks"]
        assert "- **step-2/2**: Second step" in result["completed_tasks"]
        assert result["current_task_id"] == ""
        assert result["current_task_description"] == ""
        assert result["future_tasks"] == ""
        assert result["resume_phase"] == "implement"
        assert result["current_commit_title"] == ""
        assert result["skip_commit"] == "false"

    def test_resume_phase_implement_without_commit_title(self, tmp_path):
        """Undone task with empty commit_title → resume at implement."""
        tasks = [
            _make_task("step-1", name="First", completed=False),
        ]
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_git_repo(repo)
        spec_dir = repo / ".spex" / "specs" / "test-topic"
        spec_dir.mkdir(parents=True)
        (spec_dir / "todo.json").write_text(json.dumps(tasks), encoding="utf-8")
        (spec_dir / "spec.md").write_text("# Spec\n", encoding="utf-8")

        from prompt import _build_task_context

        result = _build_task_context(spec_dir)
        assert result["current_task_id"] == 1
        assert result["resume_phase"] == "implement"
        assert result["current_commit_title"] == ""
        assert result["skip_commit"] == "false"

    def test_resume_phase_review_with_commit_title(self, tmp_path):
        """commit_title set but completed_at empty → resume at review."""
        tasks = [
            _make_task(
                "step-1",
                name="First",
                completed=False,
                commit_title="abc1234: feat: something",
            ),
        ]
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_git_repo(repo)
        spec_dir = repo / ".spex" / "specs" / "test-topic"
        spec_dir.mkdir(parents=True)
        (spec_dir / "todo.json").write_text(json.dumps(tasks), encoding="utf-8")
        (spec_dir / "spec.md").write_text("# Spec\n", encoding="utf-8")

        from prompt import _build_task_context

        result = _build_task_context(spec_dir)
        assert result["current_task_id"] == 1
        assert result["resume_phase"] == "review"
        assert result["current_commit_title"] == "abc1234: feat: something"
        assert result["skip_commit"] == "false"

    def test_skip_commit_defaults_to_false(self, tmp_path):
        """Missing skip_commit on current task normalizes to false."""
        tasks = [
            _make_task("step-1", name="First", completed=False),
        ]
        spec_dir = tmp_path / "specs" / "skip-default"
        spec_dir.mkdir(parents=True)
        (spec_dir / "todo.json").write_text(json.dumps(tasks), encoding="utf-8")
        (spec_dir / "spec.md").write_text("# Spec\n", encoding="utf-8")

        from prompt import _build_task_context

        result = _build_task_context(spec_dir)
        assert result["skip_commit"] == "false"
        assert result["resume_phase"] == "implement"

    def test_skip_commit_true_stays_implement(self, tmp_path):
        """skip_commit=true with empty commit_title resumes at implement."""
        tasks = [
            _make_task(
                "step-1",
                name="Docs only",
                completed=False,
                skip_commit="true",
            ),
        ]
        spec_dir = tmp_path / "specs" / "skip-true"
        spec_dir.mkdir(parents=True)
        (spec_dir / "todo.json").write_text(json.dumps(tasks), encoding="utf-8")
        (spec_dir / "spec.md").write_text("# Spec\n", encoding="utf-8")

        from prompt import _build_task_context

        result = _build_task_context(spec_dir)
        assert result["skip_commit"] == "true"
        assert result["resume_phase"] == "implement"
        assert result["current_commit_title"] == ""

    def test_skip_commit_auto_normalized(self, tmp_path):
        """skip_commit=auto is emitted as normalized string."""
        tasks = [
            _make_task(
                "step-1",
                name="Maybe commit",
                completed=False,
                skip_commit="auto",
            ),
        ]
        spec_dir = tmp_path / "specs" / "skip-auto"
        spec_dir.mkdir(parents=True)
        (spec_dir / "todo.json").write_text(json.dumps(tasks), encoding="utf-8")
        (spec_dir / "spec.md").write_text("# Spec\n", encoding="utf-8")

        from prompt import _build_task_context

        result = _build_task_context(spec_dir)
        assert result["skip_commit"] == "auto"
        assert result["resume_phase"] == "implement"

    def test_resume_review_ignores_skip_commit(self, tmp_path):
        """Non-empty commit_title still resumes review regardless of skip_commit."""
        tasks = [
            _make_task(
                "step-1",
                name="First",
                completed=False,
                commit_title="abc1234: feat: something",
                skip_commit="true",
            ),
        ]
        spec_dir = tmp_path / "specs" / "skip-review"
        spec_dir.mkdir(parents=True)
        (spec_dir / "todo.json").write_text(json.dumps(tasks), encoding="utf-8")
        (spec_dir / "spec.md").write_text("# Spec\n", encoding="utf-8")

        from prompt import _build_task_context

        result = _build_task_context(spec_dir)
        assert result["skip_commit"] == "true"
        assert result["resume_phase"] == "review"


class TestTrimSpecContent:
    """Test _trim_spec_content helper function."""

    def test_include_strategy_with_markers(self):
        """Include: when requirement/user-clarification found, keep only those."""
        from prompt import _trim_spec_content

        spec = (
            "---\n"
            "description: |\n"
            "  My project description.\n"
            "---\n\n"
            "<!-- spex:begin:requirement -->\n"
            "# Requirement\n\n"
            "Build the login API.\n\n"
            "<!-- spex:begin:user-clarification -->\n"
            "# User Clarification\n\n"
            "Use JWT tokens.\n\n"
            "<!-- spex:begin:detailed-design -->\n"
            "# Detailed Design\n\n"
            "Create /login endpoint.\n\n"
            "<!-- spex:begin:test-plan -->\n"
            "# Test Plan\n\n"
            "Test with pytest.\n\n"
            "<!-- spex:begin:constraints -->\n"
            "# Constraints\n\n"
            "Keep it simple.\n"
        )
        result = _trim_spec_content(spec)
        assert "My project description." in result
        assert "# Requirement" in result
        assert "Build the login API." in result
        assert "# User Clarification" in result
        assert "Use JWT tokens." in result
        assert "# Detailed Design" not in result
        assert "Create /login endpoint." not in result
        assert "# Test Plan" not in result
        assert "# Constraints" not in result

    def test_exclude_strategy_with_markers(self):
        """Exclude: when no requirement/user-clarification, drop excluded sections."""
        from prompt import _trim_spec_content

        spec = (
            "---\n"
            "description: My desc.\n"
            "---\n\n"
            "<!-- spex:begin:overview -->\n"
            "# Overview\n\n"
            "General overview.\n\n"
            "<!-- spex:begin:detailed-design -->\n"
            "# Detailed Design\n\n"
            "Design details.\n\n"
            "<!-- spex:begin:test-plan -->\n"
            "# Test Plan\n\n"
            "Test stuff.\n\n"
            "<!-- spex:begin:constraints -->\n"
            "# Constraints\n\n"
            "Be simple.\n"
        )
        result = _trim_spec_content(spec)
        assert "My desc." in result
        assert "# Overview" in result
        assert "General overview." in result
        assert "# Detailed Design" not in result
        assert "# Test Plan" not in result
        assert "# Constraints" not in result

    def test_include_strategy_without_markers(self):
        """Include fallback: heading-based, keep Requirement/User Clarification."""
        from prompt import _trim_spec_content

        spec = (
            "---\n"
            "description: Short desc.\n"
            "---\n\n"
            "# Requirement\n\n"
            "Do the thing.\n\n"
            "# User Clarification\n\n"
            "None needed.\n\n"
            "# Detailed Design\n\n"
            "Design here.\n\n"
            "# Test Plan\n\n"
            "Test stuff.\n\n"
            "# Constraints\n\n"
            "Be simple.\n"
        )
        result = _trim_spec_content(spec)
        assert "Short desc." in result
        assert "# Requirement" in result
        assert "Do the thing." in result
        assert "# User Clarification" in result
        assert "# Detailed Design" not in result
        assert "# Test Plan" not in result
        assert "# Constraints" not in result

    def test_exclude_strategy_without_markers(self):
        """Exclude fallback: heading-based, no Requirement/User Clarification."""
        from prompt import _trim_spec_content

        spec = (
            "---\n"
            "description: Fallback desc.\n"
            "---\n\n"
            "# Overview\n\n"
            "Some overview.\n\n"
            "# Detailed Design\n\n"
            "Design.\n\n"
            "# Test Plan\n\n"
            "Tests.\n\n"
            "# Constraints\n\n"
            "Simple.\n"
        )
        result = _trim_spec_content(spec)
        assert "Fallback desc." in result
        assert "# Overview" in result
        assert "Some overview." in result
        assert "# Detailed Design" not in result
        assert "# Test Plan" not in result
        assert "# Constraints" not in result

    def test_empty_input(self):
        """Empty input returns empty string."""
        from prompt import _trim_spec_content

        assert _trim_spec_content("") == ""

    def test_only_front_matter(self):
        """Spec with only front-matter returns description."""
        from prompt import _trim_spec_content

        spec = "---\ndescription: Just a description.\n---\n"
        result = _trim_spec_content(spec)
        assert "Just a description." in result


@pytest.mark.slow
class TestApplyCommitWithTopic:
    """Test apply-commit loads spec and task context from a spec."""

    def test_spec_provides_content_and_current_task(self, tmp_path, monkeypatch):
        """apply-commit with a spec name loads spec content, completed, current, future tasks."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task(
                "step-2", name="Add login API", details="Implement /login endpoint"
            ),
            _make_task("step-3", name="Add tests"),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)


        from prompt import render_prompt

        rendered = render_prompt("apply-commit", "test-topic")
        assert "<requirement>" in rendered
        assert "# Test Spec" in rendered
        assert "<completed-steps>" in rendered
        assert "**step-1/3**: First step" in rendered
        assert "<current-task>" in rendered
        assert "Add login API" in rendered
        assert "Implement /login endpoint" in rendered
        assert "**step-3/3**: Add tests" in rendered

    def test_spec_all_done_empty_next_task(self, tmp_path, monkeypatch):
        """apply-commit with a spec name but all tasks done returns None."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step", completed=True),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        from prompt import render_prompt

        result = render_prompt("apply-commit", "test-topic")
        assert not result

    def test_no_spec_fails_validation(self, tmp_path, monkeypatch):
        """apply-commit without a spec name returns None (no spec to render)."""
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_git_repo(repo)
        monkeypatch.chdir(repo)

        from prompt import render_prompt

        result = render_prompt("apply-commit")
        assert not result


@pytest.mark.slow
class TestApplyCommitUserIdentity:
    """Test apply-commit guidance routes identity through the owned helper."""

    def test_user_identity_in_commit_command(self, tmp_path, monkeypatch):
        """A saved identity is handled by the owned helper."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Add feature", details="Implement X"),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)

        # Add user_name and user_email to meta.json
        meta_path = spec_dir / "meta.json"
        meta_path.write_text(
            json.dumps({
                "workdir": str(repo),
                "user_name": "John Doe",
                "user_email": "john@example.com",
            }),
            encoding="utf-8",
        )
        monkeypatch.chdir(repo)

        from prompt import render_prompt

        rendered = render_prompt("apply-commit", "test-topic")
        assert "Phase 5 commit helper" in rendered
        assert "John Doe" not in rendered
        assert "john@example.com" not in rendered

    def test_no_user_identity_uses_default(self, tmp_path, monkeypatch):
        """An unspecified identity also routes through the owned helper."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Add feature", details="Implement X"),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        from prompt import render_prompt

        rendered = render_prompt("apply-commit", "test-topic")
        assert "Phase 5 commit helper" in rendered
        assert "-c user.name" not in rendered

    def test_user_identity_skipped_when_matches_runtime(
        self, tmp_path, monkeypatch
    ):
        """The prompt needs no Git options when saved and current settings agree."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Add feature", details="Implement X"),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)

        # Write meta.json with explicit user identity
        meta_path = spec_dir / "meta.json"
        meta_path.write_text(
            json.dumps({
                "workdir": str(repo),
                "user_name": "John Doe",
                "user_email": "john@example.com",
            }),
            encoding="utf-8",
        )
        monkeypatch.chdir(repo)

        # Mock get_project_context to return matching identity
        from pathlib import Path as _Path
        from unittest.mock import patch

        from config import ProjectContext

        mock_ctx = ProjectContext(
            cwd=_Path(str(repo)),
            top_workdir=_Path(str(repo)),
            main_worktree=None,
            remote_url="",
            branch="main",
            user_name="John Doe",
            user_email="john@example.com",
        )
        with patch("prompt.get_project_context", return_value=mock_ctx):
            from prompt import render_prompt

            rendered = render_prompt("apply-commit", "test-topic")

        assert "Phase 5 commit helper" in rendered
        assert "-c user.name" not in rendered
        assert "-c user.email" not in rendered




@pytest.mark.slow
class TestModifySpecTemplate:
    """Test modify-spec template and prompt logging behavior."""

    @pytest.mark.parametrize(("mode", "prefix", "topic"), [
        ("software", "", "data migration"),
        ("general", "general-", "delivery procedures"),
    ])
    def test_modify_spec_renders_selected_layout_policy(
        self, tmp_path, monkeypatch, mode, prefix, topic,
    ):
        from prompt import render_prompt

        name = "test-topic"
        repo, spec_dir = _setup_topic(tmp_path, name, [])
        monkeypatch.chdir(repo)
        (spec_dir / "meta.json").write_text(
            json.dumps({"task_mode": mode}), encoding="utf-8",
        )
        request = {"prompt_context": "Revise the migration plan."}
        rendered = render_prompt("modify-spec", name, extra_vars=request)
        assert "Start from the registered layout." in rendered
        assert "independent review" in rendered
        assert topic in rendered

        override = repo / ".spex" / "templates" / f"{prefix}modify-spec.md"
        override.write_text(
            "{{ prompt_context }}\nAlways split migration plans.", encoding="utf-8",
        )
        rendered = render_prompt("modify-spec", name, extra_vars=request)
        assert rendered.startswith("Revise the migration plan.\nAlways split migration plans.")
        assert "independent review" not in rendered

    def test_general_modify_prompts_preserve_mode_and_progress(self, tmp_path, monkeypatch):
        task = _make_task("step-1", name="Deliver report", completed=True)
        task["acceptance_evidence"] = [{"kind": "inspection", "observation": "Passed"}]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", [task])
        monkeypatch.chdir(repo)
        meta_path = spec_dir / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["task_mode"] = "general"
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        todo_path = spec_dir / "todo.json"
        before = todo_path.read_bytes()
        templates = repo / ".spex/templates"
        templates.mkdir()
        (templates / "modify-todo.md").write_text("Software override", encoding="utf-8")

        from prompt import render_prompt

        spec_prompt = render_prompt(
            "modify-spec", "test-topic",
            extra_vars={"prompt_context": "Revise report", "task_mode": "software"},
        )
        assert "Update the delivery specification" in spec_prompt
        assert "Revise report" in spec_prompt
        assert "Deliver report" in spec_prompt
        assert "Software override" not in render_prompt("modify-todo", "test-topic")
        (templates / "general-modify-todo.md").write_text("General override", encoding="utf-8")
        rendered = render_prompt("modify-todo", "test-topic")
        assert rendered.startswith("General override")
        assert "# Test Spec" in rendered
        assert todo_path.read_bytes() == before

    def test_modify_spec_renders_with_prompt_context(self, tmp_path, monkeypatch):
        """modify-spec template renders spec_content and prompt_context."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step"),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)


        from prompt import render_prompt

        rendered = render_prompt(
            "modify-spec", "test-topic",
            extra_vars={"prompt_context": "Add caching to the API"},
        )
        assert "<user-request>" in rendered
        assert "Add caching to the API" in rendered
        assert "<old-specification>" in rendered
        assert "# Test Spec" in rendered
        assert "**step-1/2**: First step" in rendered

    def test_modify_spec_missing_prompt_context_fails(self, tmp_path, monkeypatch):
        """modify-spec without prompt_context fails validation."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)


        from prompt import render_prompt

        with pytest.raises(SystemExit):
            render_prompt("modify-spec", "test-topic")

    def test_main_modify_spec_renders_with_stdin(
        self, tmp_path, monkeypatch, capsys
    ):
        """main() renders modify-spec template when using --stdin."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step"),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        monkeypatch.setattr(
            "sys.argv",
            ["prompt", "modify-spec", "test-topic", "--stdin"],
        )
        monkeypatch.setattr("sys.stdin", io.StringIO("Refactor the auth module"))

        from prompt import main

        main()

        captured = capsys.readouterr()
        assert "<user-request>" in captured.out
        assert "Refactor the auth module" in captured.out


@pytest.mark.slow
class TestModifyTodoTemplate:
    """Test modify-todo template rendering and side-effects."""

    def test_modify_todo_renders_spec_and_completed_tasks(
        self, tmp_path, monkeypatch
    ):
        """modify-todo renders spec_content and completed_tasks."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step", completed=False),
            _make_task("step-3", name="Third step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)


        from prompt import render_prompt

        rendered = render_prompt("modify-todo", "test-topic")
        assert "<updated-specification>" in rendered
        assert "# Test Spec" in rendered
        assert "<completed-steps>" in rendered
        assert "**step-1/3**: First step" in rendered

    def test_modify_todo_no_completed_tasks(self, tmp_path, monkeypatch):
        """modify-todo without completed tasks omits completed-steps section."""
        tasks = [
            _make_task("step-1", name="First step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)


        from prompt import render_prompt

        rendered = render_prompt("modify-todo", "test-topic")
        assert "<updated-specification>" in rendered
        assert "<completed-steps>" not in rendered



@pytest.mark.slow
class TestCliApplyOneTask:
    """Test cli_apply_one_task handler directly."""

    def test_json_mode_output(self, tmp_path, monkeypatch, capsys):
        """cli_apply_one_task --json outputs JSON with task_id and prompt."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        from prompt import cli_apply_one_task

        cli_apply_one_task(["test-topic", "--json"])

        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["task_id"] == 2
        assert "step-2" in data["prompt"]
        assert "task_id=" not in captured.err

    def test_non_json_emits_task_id_stderr(self, tmp_path, monkeypatch, capsys):
        """cli_apply_one_task without --json emits task_id to stderr."""
        tasks = [
            _make_task("step-1", name="First step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        from prompt import cli_apply_one_task

        cli_apply_one_task(["test-topic"])

        captured = capsys.readouterr()
        assert "task_id=1" in captured.err
        assert captured.out.strip()  # should have rendered output

    def test_all_done_json(self, tmp_path, monkeypatch, capsys):
        """cli_apply_one_task --json all-done outputs all_done=true."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        from prompt import cli_apply_one_task

        with pytest.raises(SystemExit) as exc_info:
            cli_apply_one_task(["test-topic", "--json"])
        assert exc_info.value.code == 0

        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["all_done"] is True

    def test_all_done_non_json(self, tmp_path, monkeypatch, capsys):
        """cli_apply_one_task without --json exits 0 with empty output."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        from prompt import cli_apply_one_task

        with pytest.raises(SystemExit) as exc_info:
            cli_apply_one_task(["test-topic"])
        assert exc_info.value.code == 0

        captured = capsys.readouterr()
        assert captured.out == ""


@pytest.mark.slow
class TestCliApplyCommit:
    """Test cli_apply_commit handler directly."""

    def test_renders_commit_prompt(self, tmp_path, monkeypatch, capsys):
        """cli_apply_commit renders commit instructions."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Add feature", details="Implement X"),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", open("/dev/null"))

        from prompt import cli_apply_commit

        cli_apply_commit(["test-topic"])

        captured = capsys.readouterr()
        assert "<current-task>" in captured.out
        assert "Add feature" in captured.out

    def test_all_done_exits_zero(self, tmp_path, monkeypatch, capsys):
        """cli_apply_commit exits 0 with empty output when all done."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", open("/dev/null"))

        from prompt import cli_apply_commit

        with pytest.raises(SystemExit) as exc_info:
            cli_apply_commit(["test-topic"])
        assert exc_info.value.code == 0


@pytest.mark.slow
class TestCliModifySpec:
    """Test cli_modify_spec handler directly."""

    def test_stdin_included_in_output(self, tmp_path, monkeypatch, capsys):
        """cli_modify_spec with --stdin includes prompt_context in output."""
        tasks = [
            _make_task("step-1", name="First step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", io.StringIO("Add caching support"))

        from prompt import cli_modify_spec

        cli_modify_spec(["test-topic", "--stdin"])

        captured = capsys.readouterr()
        assert "Add caching support" in captured.out

    def test_json_mode_output(self, tmp_path, monkeypatch, capsys):
        """cli_modify_spec --json outputs JSON with prompt key."""
        tasks = [
            _make_task("step-1", name="First step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", io.StringIO("Refactor module"))

        from prompt import cli_modify_spec

        cli_modify_spec(["test-topic", "--stdin", "--json"])

        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert "prompt" in data
        assert "Refactor module" in data["prompt"]

    def test_renders_without_rewriting_todo(self, tmp_path, monkeypatch, capsys):
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        todo_path = spec_dir / "todo.json"
        original = todo_path.read_bytes()
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", io.StringIO("Revise the plan"))

        from prompt import cli_modify_spec

        cli_modify_spec(["test-topic", "--stdin", "--json"])

        assert "Revise the plan" in json.loads(capsys.readouterr().out)["prompt"]
        assert todo_path.read_bytes() == original


@pytest.mark.slow
class TestCliModifyTodo:
    """Test cli_modify_todo handler directly."""

    def test_renders_without_rewriting_todo(self, tmp_path, monkeypatch, capsys):
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        todo_path = spec_dir / "todo.json"
        original = todo_path.read_bytes()
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", io.StringIO(""))

        from prompt import cli_modify_todo

        cli_modify_todo(["test-topic", "--json"])

        assert "First step" in json.loads(capsys.readouterr().out)["prompt"]
        assert todo_path.read_bytes() == original

    def test_json_mode_output(self, tmp_path, monkeypatch, capsys):
        """cli_modify_todo --json outputs JSON with prompt key."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Second step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", open("/dev/null"))

        from prompt import cli_modify_todo

        cli_modify_todo(["test-topic", "--json"])

        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert "prompt" in data


@pytest.mark.slow
class TestMainRouting:
    """Test main() subcommand routing."""

    def test_routes_to_apply_one_task(self, tmp_path, monkeypatch, capsys):
        """main() routes apply-one-task to cli_apply_one_task."""
        tasks = [
            _make_task("step-1", name="First step", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        from prompt import main

        main(["apply-one-task", "test-topic", "--json"])

        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert data["task_id"] == 1

    def test_fallback_to_cli_render(self, tmp_path, monkeypatch, caplog):
        """main() falls back to cli_render for unknown template names."""
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_git_repo(repo)
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", open("/dev/null"))

        from prompt import main

        with caplog.at_level(logging.ERROR):
            with pytest.raises(SystemExit) as exc_info:
                main(["nonexistent-template"])
        assert exc_info.value.code == 1
        assert "Error" in caplog.text

    def test_help_flag(self, capsys):
        """main() --help prints usage and exits 0."""
        from prompt import main

        with pytest.raises(SystemExit) as exc_info:
            main(["--help"])
        assert exc_info.value.code == 0

        captured = capsys.readouterr()
        assert "apply-one-task" in captured.out
        assert "modify-spec" in captured.out

    def test_no_args_prints_usage_to_stderr(self, capsys):
        """main() with no args prints usage to stderr and exits 2."""
        from prompt import main

        with pytest.raises(SystemExit) as exc_info:
            main([])
        assert exc_info.value.code == 2

        captured = capsys.readouterr()
        assert "usage:" in captured.err


class TestValidateRequiredMeta:
    """Test validate_required_meta (lines 29-53)."""

    def test_no_front_matter_returns_early(self, capsys):
        """No front-matter -> validate_required_meta returns without error."""
        from prompt import validate_required_meta
        validate_required_meta("no front matter here", {"key": "val"})
        # Should not exit or print error

    def test_no_required_key_returns_early(self, capsys):
        """Front-matter without required key -> no validation."""
        from prompt import validate_required_meta
        content = "---\nversion: 1.0\n---\n\nbody"
        validate_required_meta(content, {})

    def test_missing_required_exits_1(self, caplog):
        """Missing required metadata key -> exit 1 with error."""
        from prompt import validate_required_meta
        content = "---\nrequired:\n  - spec_content\n  - current_task\n---\n\nbody"
        with caplog.at_level(0):
            with pytest.raises(SystemExit) as exc_info:
                validate_required_meta(content, {"spec_content": "ok"})
        assert exc_info.value.code == 1
        assert "missing required metadata" in caplog.text

    def test_all_required_present_no_exit(self, caplog):
        """All required metadata present -> no exit."""
        from prompt import validate_required_meta
        content = "---\nrequired:\n  - name\n  - version\n---\n\nbody"
        with caplog.at_level(0):
            validate_required_meta(content, {"name": "test", "version": "1"})
        assert "missing" not in caplog.text


class TestFormatItemBrief:
    """Test _format_item_brief (line 70)."""

    def test_brief_format(self):
        """_format_item_brief returns concise one-liner."""
        from prompt import _format_item_brief
        result = _format_item_brief({
            "id": 1, "name": "Do something",
        }, 2)
        assert result == "- step-1/2: Do something *(details omitted)*"

    def test_brief_missing_name(self):
        """_format_item_brief handles a missing name."""
        from prompt import _format_item_brief
        result = _format_item_brief({"id": 1}, 1)
        assert result == "- step-1/1:  *(details omitted)*"


class TestBuildTaskContextNoSpec:
    """Test _build_task_context when spec.md is missing (line 171)."""

    def test_no_spec_md_returns_empty_content(self, tmp_path):
        """When spec.md doesn't exist, spec_content is empty string."""
        from prompt import _build_task_context
        spec_dir = tmp_path / "specs" / "no-spec"
        spec_dir.mkdir(parents=True)
        # No spec.md
        (spec_dir / "meta.json").write_text(
            json.dumps({"name": "no-spec"}), encoding="utf-8",
        )
        result = _build_task_context(spec_dir)
        assert result["spec_content"] == ""
        assert result["spec_content_concise"] == ""


class TestBuildTaskContextNoTodo:
    """Test _build_task_context when no todo.json (lines 226-231)."""

    def test_no_todo_returns_empty_tasks(self, tmp_path):
        """When todo.json doesn't exist, all task fields are empty."""
        from prompt import _build_task_context
        spec_dir = tmp_path / "specs" / "no-todo"
        spec_dir.mkdir(parents=True)
        (spec_dir / "meta.json").write_text(
            json.dumps({"name": "no-todo"}), encoding="utf-8",
        )
        (spec_dir / "spec.md").write_text("# Spec\n", encoding="utf-8")
        result = _build_task_context(spec_dir)
        assert result["completed_tasks"] == ""
        assert result["completed_tasks_concise"] == ""
        assert result["current_task_id"] == ""
        assert result["current_task_description"] == ""
        assert result["future_tasks"] == ""
        assert result["future_tasks_concise"] == ""
        assert result["skip_commit"] == "false"


class TestBuildTaskContextVerboseOverflow:
    """Test _build_task_context when tasks exceed verbose_items (lines 182-186, 205-213)."""

    def test_completed_tasks_brief_overflow(self, tmp_path):
        """Completed tasks beyond verbose_items use brief format."""
        from prompt import _build_task_context
        spec_dir = tmp_path / "specs" / "overflow"
        spec_dir.mkdir(parents=True)
        (spec_dir / "meta.json").write_text(
            json.dumps({"name": "overflow"}), encoding="utf-8",
        )
        (spec_dir / "spec.md").write_text("# Spec\n", encoding="utf-8")
        tasks = [
            {"id": f"s{i}", "name": f"Task {i}", "details": "details",
             "completed_at": "2026-01-01"}
            for i in range(25)
        ]
        (spec_dir / "todo.json").write_text(json.dumps(tasks), encoding="utf-8")
        result = _build_task_context(spec_dir, verbose_items=20)
        # Should contain brief items for overflow
        assert "*(details omitted)*" in result["completed_tasks"]

    def test_future_tasks_brief_overflow(self, tmp_path):
        """Future tasks beyond verbose_items use brief format."""
        from prompt import _build_task_context
        spec_dir = tmp_path / "specs" / "future-overflow"
        spec_dir.mkdir(parents=True)
        (spec_dir / "meta.json").write_text(
            json.dumps({"name": "future-overflow"}), encoding="utf-8",
        )
        (spec_dir / "spec.md").write_text("# Spec\n", encoding="utf-8")
        tasks = [{"id": "s0", "name": "Done", "completed_at": "2026-01-01"}]
        tasks.extend([
            {"id": f"s{i}", "name": f"Future {i}", "details": "details",
             "completed_at": ""}
            for i in range(1, 25)
        ])
        (spec_dir / "todo.json").write_text(json.dumps(tasks), encoding="utf-8")
        result = _build_task_context(spec_dir, verbose_items=20)
        # Should contain brief items for overflow future tasks
        assert "*(details omitted)*" in result["future_tasks"]


class TestOutputRendered:
    """Test _output_rendered (lines 327-332)."""

    def test_output_to_file_creates_parent_dirs(self, tmp_path, capsys):
        """_output_rendered creates parent directories for output path."""
        from prompt import _output_rendered
        out_path = tmp_path / "deep" / "nested" / "dir" / "output.md"
        _output_rendered("content", str(out_path))
        assert out_path.read_text(encoding="utf-8") == "content"

    def test_output_to_stdout(self, capsys):
        """_output_rendered prints to stdout when no output_path."""
        from prompt import _output_rendered
        _output_rendered("hello stdout", None)
        assert capsys.readouterr().out.strip() == "hello stdout"


class TestNormalizeSubcmd:
    """Test _normalize_subcmd (line 652)."""

    def test_underscores_to_hyphens(self):
        """_normalize_subcmd converts underscores to hyphens."""
        from prompt import _normalize_subcmd
        assert _normalize_subcmd("apply_one_task") == "apply-one-task"

    def test_hyphens_unchanged(self):
        """_normalize_subcmd leaves hyphens unchanged."""
        from prompt import _normalize_subcmd
        assert _normalize_subcmd("apply-one-task") == "apply-one-task"

@pytest.mark.slow
class TestMainRoutingDirect:
    """Test main() routing for all subcommands (lines 657-692)."""

    def test_routes_to_apply_commit(self, tmp_path, monkeypatch, capsys):
        """main() routes apply-commit to _do_apply_commit."""
        repo, spec_dir = _setup_topic(tmp_path, "routing-test", [
            _make_task("s1", completed=False),
        ])
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", open("/dev/null"))

        from prompt import main
        main(["apply-commit", "routing-test"])

        out = capsys.readouterr().out
        assert "<current-task>" in out

    def test_routes_to_modify_spec(self, tmp_path, monkeypatch, capsys):
        """main() routes modify-spec to _do_modify_spec."""
        repo, spec_dir = _setup_topic(tmp_path, "modify-test", [
            _make_task("s1", completed=False),
        ])
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", io.StringIO("modify this"))

        from prompt import main
        main(["modify-spec", "modify-test", "--stdin"])

        out = capsys.readouterr().out
        assert "<user-request>" in out

    def test_routes_to_modify_todo(self, tmp_path, monkeypatch, capsys):
        """main() routes modify-todo to _do_modify_todo."""
        repo, spec_dir = _setup_topic(tmp_path, "mod-todo-test", [
            _make_task("s1", completed=True),
            _make_task("s2", completed=False),
        ])
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", open("/dev/null"))

        from prompt import main
        main(["modify-todo", "mod-todo-test"])

        out = capsys.readouterr().out
        assert "todo" in out.lower() or "step" in out.lower()

    def test_fallback_to_cli_render(self, tmp_path, monkeypatch, caplog):
        """main() falls back to cli_render for unknown subcommand."""
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_git_repo(repo)
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", open("/dev/null"))

        from prompt import main
        with caplog.at_level(logging.ERROR):
            with pytest.raises(SystemExit) as exc_info:
                main(["nonexistent-template"])
        assert exc_info.value.code == 1

    def test_no_args_exits_2(self, capsys):
        """main() with no args prints help and exits 2."""
        from prompt import main
        with pytest.raises(SystemExit) as exc_info:
            main([])
        assert exc_info.value.code == 2
        assert "usage:" in capsys.readouterr().err.lower()

    def test_underscore_subcmd_normalized(self, tmp_path, monkeypatch, capsys):
        """main() accepts underscore subcmd and normalizes to hyphen."""
        repo, spec_dir = _setup_topic(tmp_path, "us-test", [
            _make_task("s1", completed=False),
        ])
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", open("/dev/null"))

        from prompt import main
        main(["apply_commit", "us-test"])

        out = capsys.readouterr().out
        assert "<current-task>" in out


@pytest.mark.slow
class TestCliApplyOneTaskDirect:
    """Test cli_apply_one_task directly (lines 471-472)."""

    def test_cli_apply_one_task_json(self, tmp_path, monkeypatch, capsys):
        """cli_apply_one_task --json outputs JSON."""
        repo, spec_dir = _setup_topic(tmp_path, "cli-aot", [
            _make_task("s1", completed=False),
        ])
        monkeypatch.chdir(repo)
        from prompt import cli_apply_one_task
        cli_apply_one_task(["cli-aot", "--json"])
        out = capsys.readouterr().out
        data = json.loads(out)
        assert data["task_id"] == 1

    def test_cli_apply_one_task_all_done_json(self, tmp_path, monkeypatch, capsys):
        """cli_apply_one_task --json all-done outputs all_done=true."""
        repo, spec_dir = _setup_topic(tmp_path, "cli-aot-done", [
            _make_task("s1", completed=True),
        ])
        monkeypatch.chdir(repo)
        from prompt import cli_apply_one_task
        with pytest.raises(SystemExit) as exc_info:
            cli_apply_one_task(["cli-aot-done", "--json"])
        assert exc_info.value.code == 0
        data = json.loads(capsys.readouterr().out)
        assert data["all_done"] is True


@pytest.mark.slow
class TestCliApplyCommitDirect:
    """Test cli_apply_commit directly (lines 521-522)."""

    def test_cli_apply_commit(self, tmp_path, monkeypatch, capsys):
        """cli_apply_commit renders commit prompt."""
        repo, spec_dir = _setup_topic(tmp_path, "cli-ac", [
            _make_task("s1", completed=False),
        ])
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", open("/dev/null"))
        from prompt import cli_apply_commit
        cli_apply_commit(["cli-ac"])
        out = capsys.readouterr().out
        assert "<current-task>" in out


@pytest.mark.slow
class TestCliModifySpecDirect:
    """Test cli_modify_spec directly (lines 567-568)."""

    def test_cli_modify_spec_json(self, tmp_path, monkeypatch, capsys):
        """cli_modify_spec --json outputs JSON prompt."""
        repo, spec_dir = _setup_topic(tmp_path, "cli-ms", [
            _make_task("s1", completed=False),
        ])
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", io.StringIO("change req"))
        from prompt import cli_modify_spec
        cli_modify_spec(["cli-ms", "--stdin", "--json"])
        out = capsys.readouterr().out
        data = json.loads(out)
        assert "prompt" in data



@pytest.mark.slow
class TestCliModifyTodoDirect:
    """Test cli_modify_todo directly (lines 612-613)."""

    def test_cli_modify_todo_json(self, tmp_path, monkeypatch, capsys):
        """cli_modify_todo --json outputs JSON prompt."""
        repo, spec_dir = _setup_topic(tmp_path, "cli-mt", [
            _make_task("s1", completed=True),
            _make_task("s2", completed=False),
        ])
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", open("/dev/null"))
        from prompt import cli_modify_todo
        cli_modify_todo(["cli-mt", "--json"])
        out = capsys.readouterr().out
        data = json.loads(out)
        assert "prompt" in data


@pytest.mark.slow
class TestCliRender:
    """Test cli_render (lines 618-647)."""

    def test_cli_render_template_not_found(self, tmp_path, monkeypatch, caplog):
        """cli_render with missing template exits 1."""
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_git_repo(repo)
        monkeypatch.chdir(repo)
        monkeypatch.setattr("sys.stdin", open("/dev/null"))
        from prompt import cli_render
        with caplog.at_level(logging.ERROR):
            with pytest.raises(SystemExit) as exc_info:
                cli_render(["nonexistent", "x"])
        assert exc_info.value.code == 1


@pytest.mark.slow
class TestReadStdinExtraVars:
    """Test _read_stdin_extra_vars (lines 477-490)."""

    def test_stdin_flag_returns_prompt_context(self, monkeypatch):
        """With --stdin flag, returns {'prompt_context': text}."""
        import io
        monkeypatch.setattr("sys.stdin", io.StringIO("user input"))
        from prompt import _read_stdin_extra_vars
        result = _read_stdin_extra_vars(stdin_flag=True)
        assert result == {"prompt_context": "user input"}

    def test_no_flag_returns_parsed_json(self, monkeypatch):
        """Without --stdin flag, parses stdin as JSON."""
        import io
        monkeypatch.setattr("sys.stdin", io.StringIO('{"key": "val"}'))
        from prompt import _read_stdin_extra_vars
        result = _read_stdin_extra_vars(stdin_flag=False)
        assert result == {"key": "val"}

    def test_invalid_json_exits_1(self, monkeypatch, caplog):
        """Invalid JSON without --stdin flag exits 1."""
        import io
        monkeypatch.setattr("sys.stdin", io.StringIO("{bad json}"))
        from prompt import _read_stdin_extra_vars
        with caplog.at_level(logging.ERROR):
            with pytest.raises(SystemExit) as exc_info:
                _read_stdin_extra_vars(stdin_flag=False)
        assert exc_info.value.code == 1
        assert "stdin must be valid JSON" in caplog.text

    def test_empty_stdin_returns_none(self, monkeypatch):
        """Empty stdin returns None."""
        import io
        monkeypatch.setattr("sys.stdin", io.StringIO(""))
        from prompt import _read_stdin_extra_vars
        result = _read_stdin_extra_vars(stdin_flag=False)
        assert result is None


def _parse_json_stdout(out: str):
    """Parse JSON from stdout that may include a leading path line."""
    start = out.index("{")
    return json.loads(out[start:])


def _pin_step_review_enabled(monkeypatch):
    """Force the apply-review path regardless of home/project TOML."""
    import prompt as prompt_mod
    from config import get_project_context as _real_get_project_context

    def _wrapped(workdir=None):
        ctx = _real_get_project_context(workdir)
        ctx.config = {**dict(ctx.config), "step_review": True}
        return ctx

    monkeypatch.setattr(prompt_mod, "get_project_context", _wrapped)


class TestApplyReviewStepReviewGate:
    """step_review config short-circuits apply-review without rendering."""

    def test_skipped_json_when_step_review_false(self, monkeypatch, capsys):
        from types import SimpleNamespace

        import prompt as prompt_mod

        monkeypatch.setattr(
            prompt_mod,
            "get_project_context",
            lambda: SimpleNamespace(config={"step_review": False}),
        )
        monkeypatch.setattr(
            prompt_mod,
            "_build_metadata",
            lambda *a, **k: {"current_task_id": 1},
        )
        args = SimpleNamespace(
            name="test-topic", commit_sha="deadbeef", json_mode=True, output=None,
        )
        with pytest.raises(SystemExit) as exc_info:
            prompt_mod._do_apply_review(args)
        assert exc_info.value.code == 0
        data = json.loads(capsys.readouterr().out)
        assert data["skipped"] is True
        assert data["step_review"] is False
        assert data["prompt"] == ""
        assert data["task_id"] == 1
        assert data["commit_sha"] == "deadbeef"
        assert "skip_review" not in data

    def test_skip_path_propagates_metadata_lookup_failure(
        self, monkeypatch, capsys,
    ):
        from types import SimpleNamespace

        import prompt as prompt_mod

        monkeypatch.setattr(
            prompt_mod,
            "get_project_context",
            lambda: SimpleNamespace(config={"step_review": False}),
        )

        def _fail(*a, **k):
            raise SystemExit(1)

        monkeypatch.setattr(prompt_mod, "_build_metadata", _fail)
        args = SimpleNamespace(
            name="missing-spec", commit_sha="deadbeef", json_mode=True, output=None,
        )
        with pytest.raises(SystemExit) as exc_info:
            prompt_mod._do_apply_review(args)
        assert exc_info.value.code == 1
        assert capsys.readouterr().out == ""

    @pytest.mark.parametrize(
        "config",
        [
            pytest.param({"step_review": True}, id="explicit-true"),
            pytest.param({}, id="unset-defaults-true"),
        ],
    )
    def test_renders_when_step_review_enabled(
        self, monkeypatch, capsys, config,
    ):
        from types import SimpleNamespace

        import prompt as prompt_mod

        def _enrich(
            metadata, spec_name, commit_sha=None, finding_id=None, mode=None,
        ):
            metadata["commit_sha"] = commit_sha or ""
            metadata["review_round"] = 1
            metadata["review_file"] = ""
            metadata["step_id"] = "step-1"
            metadata["mode"] = mode or "full"
            metadata["skip_delta"] = False
            return metadata

        monkeypatch.setattr(
            prompt_mod,
            "get_project_context",
            lambda: SimpleNamespace(config=config),
        )
        monkeypatch.setattr(
            prompt_mod,
            "_build_metadata",
            lambda *a, **k: {
                "current_task_id": "step-1",
                "current_task_description": "Work",
            },
        )
        monkeypatch.setattr(prompt_mod, "_enrich_review_metadata", _enrich)
        monkeypatch.setattr(
            prompt_mod, "render_prompt",
            lambda *a, **k: "Review Checklist full prompt",
        )
        args = SimpleNamespace(
            name="", commit_sha="deadbeef", json_mode=True, output=None, mode=None,
        )
        prompt_mod._do_apply_review(args)
        data = json.loads(capsys.readouterr().out)
        assert data.get("skipped") is not True
        assert "skip_review" not in data
        assert "Review Checklist" in data["prompt"]
        assert data["commit_sha"] == "deadbeef"


class TestCompactReviewContext:
    """Fast unit tests for compact full/delta review prompt context."""

    def test_normalize_review_mode(self):
        from prompt import normalize_review_mode

        assert normalize_review_mode("full") == "full"
        assert normalize_review_mode("DELTA") == "delta"
        assert normalize_review_mode(None) == "full"
        assert normalize_review_mode("other") == "full"

    def test_extract_acceptance_criteria(self):
        from prompt import extract_acceptance_criteria

        text = (
            "- Do the work\n\n"
            "**Acceptance criteria**: payloads are distinct "
            "and size drops.\n"
        )
        assert "payloads are distinct" in extract_acceptance_criteria(text)

    def test_should_render_delta_minor_only_false(self):
        from prompt import should_render_delta_prompt

        data = {
            "step_id": "step-1",
            "commit_sha": "abc",
            "round": 1,
            "findings": [
                {
                    "id": "r1-f1", "severity": "minor", "category": "other",
                    "title": "nit", "details": "x", "completed_at": "",
                },
            ],
            "pending_findings": ["r1-f1"],
            "pending_has_major": False,
        }
        assert should_render_delta_prompt(data) is False

    def test_should_render_delta_with_major_true(self):
        from prompt import should_render_delta_prompt

        data = {
            "step_id": "step-1",
            "commit_sha": "abc",
            "round": 1,
            "findings": [
                {
                    "id": "r1-f1", "severity": "major", "category": "tests",
                    "title": "missing", "details": "x", "completed_at": "",
                },
            ],
            "pending_findings": ["r1-f1"],
            "pending_has_major": True,
        }
        assert should_render_delta_prompt(data) is True

    def test_should_render_delta_from_awaiting_delta_after_complete(self):
        """Durable awaiting_delta warrants delta after pending is cleared."""
        from prompt import should_render_delta_prompt

        data = {
            "step_id": "step-1",
            "commit_sha": "fixed",
            "round": 1,
            "mode": "full",
            "findings": [
                {
                    "id": "r1-f1", "severity": "major", "category": "tests",
                    "title": "missing", "details": "x",
                    "completed_at": "2026-09-10T12:00:00",
                },
            ],
            "pending_findings": [],
            "pending_has_major": False,
            "fixed_commit_sha": "fixed",
            "awaiting_delta": True,
        }
        assert should_render_delta_prompt(data) is True
        data["awaiting_delta"] = False
        assert should_render_delta_prompt(data) is False

    def test_full_and_delta_payloads_structurally_distinct(self):
        from prompt import build_compact_review_context

        meta = {
            "spec_content": "FULL SPEC " * 500,
            "spec_content_concise": "Requirement summary only.",
            "current_task_description": (
                "- **step-3**: Work\n  Details.\n\n"
                "  **Acceptance criteria**: must shrink.\n"
            ),
            "completed_tasks": "SHOULD NOT APPEAR",
            "completed_tasks_concise": "SHOULD NOT APPEAR",
            "future_tasks": "FUTURE BODY SHOULD NOT APPEAR",
            "future_tasks_concise": "FUTURE BODY SHOULD NOT APPEAR",
            "commit_sha": "deadbeef",
        }
        review = {
            "step_id": "step-3",
            "commit_sha": "deadbeef",
            "round": 1,
            "mode": "full",
            "findings": [
                {
                    "id": "r1-f1", "severity": "major", "category": "tests",
                    "title": "Missing tests", "details": "Add coverage",
                    "completed_at": "",
                },
                {
                    "id": "r1-done", "severity": "minor", "category": "other",
                    "title": "Done nit", "details": "completed details",
                    "completed_at": "2026-01-01T00:00:00Z",
                },
            ],
            "pending_findings": ["r1-f1"],
            "pending_has_major": True,
            "fix_base_commit_sha": "base0001",
            "fixed_commit_sha": "fixed002",
            "check_evidence": None,
        }
        full = build_compact_review_context(
            meta, mode="full", review_data=review, include_diff=False,
        )
        delta = build_compact_review_context(
            meta, mode="delta", review_data=review, include_diff=False,
        )
        assert full["mode"] == "full"
        assert delta["mode"] == "delta"
        assert full["fixed_commit_sha"] == ""
        assert delta["fixed_commit_sha"] == "fixed002"
        assert delta["fix_base_commit_sha"] == "base0001"
        assert full["completed_tasks"] == ""
        assert full["future_tasks"] == ""
        assert full["spec_content"] == ""
        assert "Requirement summary" in full["spec_content_concise"]
        assert "must shrink" in full["acceptance_criteria"]
        assert "Missing tests" in full["open_findings"]
        assert "completed details" not in full["open_findings"]
        assert "SHOULD NOT APPEAR" not in full["open_findings"]
        assert full["mode"] != delta["mode"] or (
            full["fixed_commit_sha"] != delta["fixed_commit_sha"]
        )
        assert full["finding_ids"] == "r1-f1"
        assert full["finding_id_list"] == ["r1-f1"]
        assert full["pending_has_major"] is True

    def test_batch_open_findings_lists_all_ids_without_filter(self):
        """Without finding_id, compact context lists the full open batch."""
        from prompt import build_compact_review_context

        meta = {
            "spec_content_concise": "Summary",
            "current_task_description": "Work",
            "commit_sha": "abc",
        }
        review = {
            "step_id": "step-1",
            "commit_sha": "abc",
            "round": 1,
            "findings": [
                {
                    "id": "r1-f1", "severity": "minor", "category": "other",
                    "title": "A", "details": "a", "completed_at": "",
                },
                {
                    "id": "r1-f2", "severity": "major", "category": "tests",
                    "title": "B", "details": "b", "completed_at": "",
                },
            ],
            "pending_findings": [],
            "pending_has_major": False,
        }
        ctx = build_compact_review_context(
            meta, mode="full", review_data=review, include_diff=False,
        )
        assert ctx["finding_id_list"] == ["r1-f1", "r1-f2"]
        assert ctx["finding_ids"] == "r1-f1, r1-f2"
        assert "A" in ctx["open_findings"] and "B" in ctx["open_findings"]
        assert ctx["has_major"] is True

    def test_apply_fix_template_batch_render_no_pre_complete(self):
        """Rendered apply-fix: one amend, no pre-amend completed_at write."""
        from prompt import render_prompt

        rendered = render_prompt(
            "apply-fix",
            metadata={
                "spec_content_concise": "Requirement summary",
                "current_task_description": "Implement batch fix",
                "current_task_id": "step-4",
                "step_id": "step-4",
                "commit_sha": "deadbeef",
                "review_round": 1,
                "review_file": "/tmp/review-step-4.json",
                "spex_skill_dir": "/tmp/fake-skill",
                "open_findings": (
                    "### r1-f1 (minor)\nA\n\n### r1-f2 (major)\nB"
                ),
                "finding_ids": "r1-f1, r1-f2",
                "spec_name": "demo-spec",
                "acceptance_criteria": "one amend",
            },
        )
        collapsed = " ".join(rendered.lower().split())
        assert "complete finding batch" in collapsed
        assert "r1-f1, r1-f2" in rendered
        assert "Amend exactly once" in rendered
        amend_fences = [
            b for b in re.findall(r"```bash\n(.*?)```", rendered, re.S)
            if "commit --amend" in b
        ]
        assert len(amend_fences) == 1
        assert "--completed-at" not in rendered
        assert "edit --step" not in rendered
        assert "Do **not** mark findings complete" in rendered
        assert "complete-batch" in rendered
        assert "processed_ids" in rendered
        assert "check_evidence" in rendered

    def test_apply_prompt_size_cap_preserves_protected(self):
        from prompt import (
            DEFAULT_REVIEW_PROMPT_MAX_BYTES,
            apply_prompt_size_cap,
            measure_prompt_bytes,
        )

        fields = {
            "spec_content_concise": "S" * 20_000,
            "current_task_description": "TASK-KEEP-ME" + ("T" * 5_000),
            "commit_diff": "D" * 30_000,
            "open_findings": "FINDING-PROTECTED-CONTENT",
            "acceptance_criteria": "ACCEPT-PROTECTED",
        }
        capped = apply_prompt_size_cap(fields, 8_000)
        total = measure_prompt_bytes(
            "".join(v for v in capped.values() if isinstance(v, str))
        )
        assert total <= 8_000
        assert "FINDING-PROTECTED-CONTENT" in capped["open_findings"]
        assert "ACCEPT-PROTECTED" in capped["acceptance_criteria"]
        assert capped["current_task_description"]
        assert "TASK-KEEP-ME" in capped["current_task_description"]
        assert measure_prompt_bytes(capped["spec_content_concise"]) < 20_000
        assert measure_prompt_bytes(capped["commit_diff"]) < 30_000
        assert DEFAULT_REVIEW_PROMPT_MAX_BYTES < 30_000

    def test_build_compact_large_diff_keeps_task_description(self, monkeypatch):
        """Large diff must not zero current_task_description under the cap."""
        from prompt import (
            DEFAULT_REVIEW_PROMPT_MAX_BYTES,
            build_compact_review_context,
            measure_prompt_bytes,
        )

        monkeypatch.setattr(
            "prompt.fetch_review_diff",
            lambda *a, **k: "DIFF-LINE\n" * 20_000,
        )
        meta = {
            "spec_content_concise": "Requirement summary only.",
            "current_task_description": (
                "- **step-3**: UNIQUE-TASK-TOKEN Work\n"
                "  Details for the current step.\n\n"
                "  **Acceptance criteria**: must remain visible.\n"
            ),
            "commit_sha": "deadbeef",
        }
        result = build_compact_review_context(
            meta,
            mode="full",
            review_data={
                "step_id": "step-3",
                "commit_sha": "deadbeef",
                "round": 1,
                "mode": "full",
                "findings": [],
            },
            commit_sha="deadbeef",
            max_bytes=DEFAULT_REVIEW_PROMPT_MAX_BYTES,
        )
        assert result["current_task_description"]
        assert "UNIQUE-TASK-TOKEN" in result["current_task_description"]
        assert "must remain visible" in result["acceptance_criteria"]
        total = measure_prompt_bytes(
            result["spec_content_concise"]
            + result["current_task_description"]
            + result["acceptance_criteria"]
            + result["open_findings"]
            + result["commit_diff"]
        )
        assert total <= DEFAULT_REVIEW_PROMPT_MAX_BYTES

    def test_check_evidence_reusable_requires_matching_sha(
        self, monkeypatch,
    ):
        import prompt as prompt_mod

        evidence = {
            "commit_sha": "abc1234567890",
            "checks": [
                {
                    "command": "pytest",
                    "exit_code": 0,
                    "completed_at": "2026-01-01T00:00:00Z",
                },
            ],
        }
        monkeypatch.setattr(
            "review_helper.is_project_tree_clean",
            lambda **kwargs: (True, []),
        )
        assert prompt_mod.is_check_evidence_reusable(
            evidence, "abc1234567890",
        ) is True
        assert prompt_mod.is_check_evidence_reusable(
            evidence, "ffffffffffffffff",
        ) is False

    def test_check_evidence_invalidated_when_dirty(self, monkeypatch):
        import prompt as prompt_mod

        evidence = {
            "commit_sha": "abc1234567890",
            "checks": [
                {
                    "command": "pytest",
                    "exit_code": 0,
                    "completed_at": "2026-01-01T00:00:00Z",
                },
            ],
        }
        assert prompt_mod.is_check_evidence_reusable(
            evidence, "abc1234567890", tree_clean=False,
        ) is False
        assert prompt_mod.is_check_evidence_reusable(
            evidence, "abc1234567890", tree_clean=True,
        ) is True

    def test_apply_review_template_full_mode_checklist(self):
        """Full mode keeps the complete Round 1 checklist."""
        from prompt import render_prompt

        rendered = render_prompt(
            "apply-review",
            metadata={
                "spec_content_concise": "Requirement summary",
                "current_task_description": "Implement feature",
                "commit_sha": "deadbeef",
                "review_round": 1,
                "review_file": "/tmp/review-step-5.json",
                "step_id": "step-5",
                "spex_skill_dir": "/tmp/fake-skill",
                "spec_name": "demo-spec",
                "review_mode": "full",
                "mode": "full",
                "check_evidence_reusable": False,
                "acceptance_criteria": "full checklist preserved",
            },
        )
        assert "Mode: **full**" in rendered
        assert "Round 1 policy" in rendered
        assert "**major** and **minor**" in rendered
        assert "**Lint and tests**" in rendered
        assert "**Commit message quality**" in rendered
        assert "**Code review**" in rendered
        assert "focused review of the fix delta" not in rendered
        assert "Fix base:" not in rendered
        assert "No reusable check evidence" in rendered
        assert "Run the project's lint" in rendered

    def test_apply_review_template_delta_mode_focused(self):
        """Delta mode reviews only the fix range + integration impact."""
        from prompt import render_prompt

        rendered = render_prompt(
            "apply-review",
            metadata={
                "spec_content_concise": "Requirement summary",
                "current_task_description": "Fix majors",
                "commit_sha": "fixed002",
                "review_round": 1,
                "review_file": "/tmp/review-step-5.json",
                "step_id": "step-5",
                "spex_skill_dir": "/tmp/fake-skill",
                "spec_name": "demo-spec",
                "review_mode": "delta",
                "mode": "delta",
                "fix_base_commit_sha": "base0001",
                "fixed_commit_sha": "fixed002",
                "check_evidence_reusable": False,
                "open_findings": "### r1-f1 (major)\nMissing tests",
                "acceptance_criteria": "focused post-fix review",
            },
        )
        assert "Mode: **delta**" in rendered
        assert "Fix base: `base0001`" in rendered
        assert "Fixed commit: `fixed002`" in rendered
        assert "base0001..fixed002" in rendered
        assert "focused review of the fix delta" in rendered
        assert "**Verify fixes**" in rendered
        assert "**Integration impact**" in rendered
        assert "Round 1 policy" not in rendered
        assert "**Commit message quality**" not in rendered
        assert "git diff base0001..fixed002" in rendered

    def test_apply_review_template_no_new_major_outcome(self):
        """Delta template instructs do-nothing when no new major appears."""
        from prompt import render_prompt

        rendered = render_prompt(
            "apply-review",
            metadata={
                "spec_content_concise": "Req",
                "current_task_description": "Task",
                "commit_sha": "fixed002",
                "review_round": 1,
                "review_file": "/tmp/review.json",
                "step_id": "step-5",
                "spex_skill_dir": "/tmp/fake-skill",
                "spec_name": "demo",
                "review_mode": "delta",
                "mode": "delta",
                "fix_base_commit_sha": "base0001",
                "fixed_commit_sha": "fixed002",
            },
        )
        collapsed = " ".join(rendered.lower().split())
        assert "no new major" in collapsed
        assert "do **nothing**" in rendered or "do nothing" in collapsed
        assert "do not call `append`" in collapsed or "do not call append" in collapsed

    def test_apply_review_template_new_major_outcome(self):
        """Delta template permits recording only newly introduced majors."""
        from prompt import render_prompt

        rendered = render_prompt(
            "apply-review",
            metadata={
                "spec_content_concise": "Req",
                "current_task_description": "Task",
                "commit_sha": "fixed002",
                "review_round": 1,
                "review_file": "/tmp/review.json",
                "step_id": "step-5",
                "spex_skill_dir": "/tmp/fake-skill",
                "spec_name": "demo",
                "review_mode": "delta",
                "mode": "delta",
                "fix_base_commit_sha": "base0001",
                "fixed_commit_sha": "fixed002",
            },
        )
        collapsed = " ".join(rendered.lower().split())
        assert "new major" in collapsed
        assert "only record **new major**" in rendered
        assert "Do NOT append minor issues" in rendered
        assert "newly introduced majors" in collapsed or "new major(s)" in collapsed

    def test_apply_review_template_reuses_check_evidence(self):
        """Valid evidence skips identical lint/test reruns; invalid requires them."""
        from prompt import render_prompt

        base = {
            "spec_content_concise": "Req",
            "current_task_description": "Task",
            "commit_sha": "deadbeef",
            "review_round": 1,
            "review_file": "/tmp/review.json",
            "step_id": "step-5",
            "spex_skill_dir": "/tmp/fake-skill",
            "spec_name": "demo",
            "review_mode": "full",
            "mode": "full",
        }
        reusable = render_prompt(
            "apply-review",
            metadata={**base, "check_evidence_reusable": True},
        )
        assert "Reuse the persisted lint/test evidence" in reusable
        assert "do **not** re-run identical successful checks" in reusable
        assert "No reusable check evidence" not in reusable
        assert "Reuse valid HEAD-bound check evidence" in reusable
        assert "Continue with remaining non-check checklist" in reusable
        assert "Record any known failures" not in reusable

        required = render_prompt(
            "apply-review",
            metadata={**base, "check_evidence_reusable": False},
        )
        assert "No reusable check evidence" in required
        assert "Run the project's lint" in required

    @pytest.mark.slow
    def test_minor_only_skips_delta_prompt_json(
        self, tmp_path, monkeypatch, capsys,
    ):
        """delta mode with only minor findings must not render a prompt."""
        tasks = [
            _make_task(
                "step-1",
                name="Work",
                details=(
                    "Do stuff.\n\n"
                    "**Acceptance criteria**: compact payloads.\n"
                ),
            ),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "delta-skip", tasks)
        monkeypatch.chdir(repo)
        _pin_step_review_enabled(monkeypatch)

        import review_helper
        from prompt import main

        review_helper.main([
            "init", "delta-skip",
            "--step", "step-1", "--commit", "cafebabe",
        ])
        review_helper.main([
            "append", "delta-skip",
            "--step", "step-1",
            "--id", "r1-f1", "--severity", "minor",
            "--category", "other",
            "--title", "Style nit",
            "--details", "optional",
        ])
        review_helper.main([
            "set-pending", "delta-skip",
            "--step", "step-1",
            "--ids", "r1-f1",
            "--base-commit", "cafebabe",
        ])
        capsys.readouterr()

        with pytest.raises(SystemExit) as exc_info:
            main([
                "apply-review", "delta-skip",
                "--commit", "cafebabe", "--mode", "delta", "--json",
            ])
        assert exc_info.value.code == 0
        data = _parse_json_stdout(capsys.readouterr().out)
        assert data.get("skipped") is True
        assert data.get("reason") == "minor_only"
        assert data.get("mode") == "delta"
        assert data.get("prompt") == ""
        assert data.get("prompt_bytes") == 0

    @pytest.mark.slow
    def test_major_batch_renders_delta_review_prompt(
        self, tmp_path, monkeypatch, capsys,
    ):
        """Major pending batch receives a focused delta apply-review prompt."""
        tasks = [
            _make_task(
                "step-1",
                name="Work",
                details=(
                    "Do stuff.\n\n"
                    "**Acceptance criteria**: focused post-fix review.\n"
                ),
            ),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "delta-major", tasks)
        monkeypatch.chdir(repo)
        _pin_step_review_enabled(monkeypatch)

        import review_helper
        from prompt import main

        review_helper.main([
            "init", "delta-major",
            "--step", "step-1", "--commit", "fixed002",
        ])
        review_helper.main([
            "append", "delta-major",
            "--step", "step-1",
            "--id", "r1-f1", "--severity", "major",
            "--category", "tests",
            "--title", "Missing tests",
            "--details", "Add coverage",
        ])
        review_helper.main([
            "set-pending", "delta-major",
            "--step", "step-1",
            "--ids", "r1-f1",
            "--base-commit", "base0001",
        ])
        # Simulate amend success so delta context has a fixed SHA.
        path = review_helper.resolve_review_path("delta-major", "step-1")
        data = review_helper.load_review(path)
        data["fixed_commit_sha"] = "fixed002"
        data["mode"] = "delta"
        review_helper.save_review(path, data)
        capsys.readouterr()

        main([
            "apply-review", "delta-major",
            "--commit", "fixed002", "--mode", "delta", "--json",
        ])
        out = _parse_json_stdout(capsys.readouterr().out)
        assert out.get("skipped") is not True
        assert out["mode"] == "delta"
        assert out["fix_base_commit_sha"] == "base0001"
        assert out["fixed_commit_sha"] == "fixed002"
        assert out["has_major"] is True
        prompt = out["prompt"]
        assert "Mode: **delta**" in prompt
        assert "focused review of the fix delta" in prompt
        assert "base0001" in prompt
        assert "Missing tests" in prompt
        assert out["prompt_bytes"] > 0

    @pytest.mark.slow
    def test_context_excludes_completed_and_future_bodies(
        self, tmp_path, monkeypatch, capsys,
    ):
        tasks = [
            _make_task(
                "step-1",
                name="Done step",
                details="COMPLETED_BODY_UNIQUE_TOKEN",
                completed=True,
            ),
            _make_task(
                "step-2",
                name="Current",
                details=(
                    "Implement now.\n\n"
                    "**Acceptance criteria**: no future leakage.\n"
                ),
            ),
            _make_task(
                "step-3",
                name="Later",
                details="FUTURE_BODY_UNIQUE_TOKEN",
            ),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "compact-ctx", tasks)
        (spec_dir / "spec.md").write_text(
            "<!-- spex:begin:requirement -->\n# Requirement\n"
            "Relevant req.\n"
            "<!-- spex:begin:detailed-design -->\n# Detailed Design\n"
            "LONG_DESIGN_SHOULD_DROP\n",
            encoding="utf-8",
        )
        monkeypatch.chdir(repo)
        _pin_step_review_enabled(monkeypatch)

        from prompt import main

        main([
            "apply-review", "compact-ctx",
            "--commit", "cafebabe", "--mode", "full", "--json",
        ])
        data = _parse_json_stdout(capsys.readouterr().out)
        prompt = data["prompt"]
        assert "COMPLETED_BODY_UNIQUE_TOKEN" not in prompt
        assert "FUTURE_BODY_UNIQUE_TOKEN" not in prompt
        assert "LONG_DESIGN_SHOULD_DROP" not in prompt
        assert "no future leakage" in data.get("acceptance_criteria", "")
        assert data["mode"] == "full"
        assert data["prompt_bytes"] < 30_000
        assert data["prompt_bytes"] == len(prompt.encode("utf-8"))


@pytest.mark.slow
class TestApplyReviewAndFix:
    """Test apply-review and apply-fix prompt rendering."""

    def test_apply_review_renders_checklist(self, tmp_path, monkeypatch, capsys):
        """apply-review includes review checklist and commit SHA."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task(
                "step-2", name="Add login API", details="Implement /login"
            ),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)
        _pin_step_review_enabled(monkeypatch)

        import review_helper
        from prompt import main

        review_helper.main([
            "init", "test-topic",
            "--step", "step-2", "--commit", "deadbeef",
        ])
        capsys.readouterr()  # drain init path on stdout

        main([
            "apply-review", "test-topic",
            "--commit", "deadbeef", "--json",
        ])
        data = _parse_json_stdout(capsys.readouterr().out)
        assert "Review Checklist" in data["prompt"]
        assert "deadbeef" in data["prompt"]
        assert data["review_round"] == 1
        assert data["task_id"] == 2
        assert "review-helper" in data["prompt"]
        assert "step-2/2" in data["prompt"]
        assert "--step 2" in data["prompt"]
        assert "--commit" in data["prompt"]
        assert "Do NOT call `review-helper init`" in data["prompt"]
        assert "git checkout" in data["prompt"]
        assert "detached HEAD" in data["prompt"]
        assert "FORBIDDEN" in data["prompt"]

    def test_apply_fix_batch_includes_all_open_findings(
        self, tmp_path, monkeypatch, capsys,
    ):
        """apply-fix injects the full open batch in one fix prompt."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Add feature"),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        import review_helper
        from prompt import main

        review_helper.main([
            "init", "test-topic",
            "--step", "step-2", "--commit", "abc1234",
        ])
        review_helper.main([
            "append", "test-topic",
            "--step", "step-2",
            "--id", "r1-f1", "--severity", "major",
            "--category", "tests",
            "--title", "Missing unit tests",
            "--details", "Add tests for edge cases",
        ])
        review_helper.main([
            "append", "test-topic",
            "--step", "step-2",
            "--id", "r1-f2", "--severity", "minor",
            "--category", "other",
            "--title", "Other nit",
            "--details", "Tighten naming",
        ])
        capsys.readouterr()  # drain helper stdout

        main([
            "apply-fix", "test-topic",
            "--commit", "abc1234", "--json",
        ])
        data = _parse_json_stdout(capsys.readouterr().out)
        prompt = data["prompt"]
        assert "Missing unit tests" in prompt
        assert "Other nit" in prompt
        # Normalize whitespace across wrapped lines.
        collapsed = " ".join(prompt.lower().split())
        assert "complete finding batch" in collapsed
        assert "Amend exactly once" in prompt
        assert "lint/test" in collapsed
        assert "commit --amend" in prompt
        amend_fences = [
            b for b in re.findall(r"```bash\n(.*?)```", prompt, re.S)
            if "commit --amend" in b
        ]
        assert len(amend_fences) == 1
        # No pre-amend completed_at write — orchestrator owns completion.
        assert "--completed-at" not in prompt
        assert "edit --step" not in prompt
        assert "Do **not** mark findings complete" in prompt
        assert "complete-batch" in prompt
        assert data["task_id"] == 2
        assert data["finding_ids"] == ["r1-f1", "r1-f2"]
        assert "detached HEAD" in prompt
        assert "git checkout" in prompt
        assert "processed_ids" in prompt
        assert "check_evidence" in prompt
        assert "new_head" in prompt

    def test_apply_fix_legacy_finding_id_keeps_full_batch(
        self, tmp_path, monkeypatch, capsys,
    ):
        """Legacy --finding-id validates membership but does not shrink batch."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task("step-2", name="Add feature"),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        import review_helper
        from prompt import main

        review_helper.main([
            "init", "test-topic",
            "--step", "step-2", "--commit", "abc1234",
        ])
        for fid, title in (("r1-f1", "First"), ("r1-f2", "Second")):
            review_helper.main([
                "append", "test-topic",
                "--step", "step-2",
                "--id", fid, "--severity", "minor",
                "--category", "other",
                "--title", title,
                "--details", f"Details for {fid}",
            ])
        capsys.readouterr()

        main([
            "apply-fix", "test-topic",
            "--commit", "abc1234", "--finding-id", "r1-f1", "--json",
        ])
        data = _parse_json_stdout(capsys.readouterr().out)
        assert "First" in data["prompt"]
        assert "Second" in data["prompt"]
        assert data["finding_ids"] == ["r1-f1", "r1-f2"]
        assert data["finding_id"] == "r1-f1"

    def test_apply_fix_rejects_finding_outside_batch(
        self, tmp_path, monkeypatch, caplog,
    ):
        """--finding-id not in the open batch exits non-zero."""
        tasks = [
            _make_task("step-1", name="Work", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        import review_helper
        from prompt import main

        review_helper.main([
            "init", "test-topic",
            "--step", "step-1", "--commit", "abc1234",
        ])
        review_helper.main([
            "append", "test-topic",
            "--step", "step-1",
            "--id", "r1-f1", "--severity", "minor",
            "--category", "other",
            "--title", "Only one",
            "--details", "x",
        ])

        with caplog.at_level(logging.ERROR):
            with pytest.raises(SystemExit) as exc_info:
                main([
                    "apply-fix", "test-topic",
                    "--commit", "abc1234", "--finding-id", "missing",
                ])
        assert exc_info.value.code == 1
        assert "not in the open fix batch" in caplog.text

    def test_apply_fix_rejects_empty_finding_batch(
        self, tmp_path, monkeypatch, caplog, capsys,
    ):
        """Empty open/pending batch exits non-zero (including --json)."""
        tasks = [
            _make_task("step-1", name="Work", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        import review_helper
        from prompt import main

        review_helper.main([
            "init", "test-topic",
            "--step", "step-1", "--commit", "abc1234",
        ])
        # No findings appended → resolved batch is empty.
        capsys.readouterr()  # drain helper stdout

        with caplog.at_level(logging.ERROR):
            with pytest.raises(SystemExit) as exc_info:
                main([
                    "apply-fix", "test-topic",
                    "--commit", "abc1234", "--json",
                ])
        assert exc_info.value.code == 1
        assert "open fix batch is empty" in caplog.text
        # --json callers must not receive a successful prompt payload.
        assert capsys.readouterr().out.strip() == ""

    def test_apply_fix_prefers_pending_batch(
        self, tmp_path, monkeypatch, capsys,
    ):
        """When pending_findings is set, apply-fix renders that batch only."""
        tasks = [
            _make_task("step-1", name="Work", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)

        import review_helper
        from prompt import main

        review_helper.main([
            "init", "test-topic",
            "--step", "step-1", "--commit", "abc1234",
        ])
        for fid, title in (
            ("r1-f1", "In batch"),
            ("r1-f2", "Also in batch"),
            ("r1-f3", "Outside pending"),
        ):
            review_helper.main([
                "append", "test-topic",
                "--step", "step-1",
                "--id", fid, "--severity", "minor",
                "--category", "other",
                "--title", title,
                "--details", f"Details {fid}",
            ])
        review_helper.main([
            "set-pending", "test-topic",
            "--step", "step-1",
            "--ids", "r1-f1,r1-f2",
            "--base-commit", "abc1234",
        ])
        capsys.readouterr()

        main([
            "apply-fix", "test-topic",
            "--commit", "abc1234", "--json",
        ])
        data = _parse_json_stdout(capsys.readouterr().out)
        assert data["finding_ids"] == ["r1-f1", "r1-f2"]
        assert "In batch" in data["prompt"]
        assert "Also in batch" in data["prompt"]
        assert "Outside pending" not in data["prompt"]
        assert "exactly one" not in data["prompt"].lower()

    def test_apply_review_requires_commit_without_file(
        self, tmp_path, monkeypatch, caplog,
    ):
        """apply-review without review file and without --commit exits 1."""
        tasks = [
            _make_task("step-1", name="Work", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)
        _pin_step_review_enabled(monkeypatch)

        from prompt import main

        with caplog.at_level(logging.ERROR):
            with pytest.raises(SystemExit) as exc_info:
                main(["apply-review", "test-topic"])
        assert exc_info.value.code == 1
        assert "--commit is required" in caplog.text

    def test_main_routes_apply_review(self, tmp_path, monkeypatch, capsys):
        """main() routes apply-review subcommand."""
        tasks = [
            _make_task("step-1", name="Work", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        monkeypatch.chdir(repo)
        _pin_step_review_enabled(monkeypatch)

        from prompt import main

        main([
            "apply-review", "test-topic",
            "--commit", "cafebabe", "--json",
        ])
        data = json.loads(capsys.readouterr().out)
        assert "prompt" in data
        assert data["commit_sha"] == "cafebabe"
        assert data.get("skipped") is not True
        assert "skip_review" not in data

    def test_apply_review_skipped_when_step_review_false(
        self, tmp_path, monkeypatch, capsys,
    ):
        """step_review=false short-circuits apply-review with skipped JSON."""
        tasks = [
            _make_task("step-1", name="Work", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        (repo / ".spex.toml").write_text(
            "[spex]\ninherit_config = false\nstep_review = false\n", encoding="utf-8",
        )
        monkeypatch.setattr("config.Path.home", lambda: tmp_path / "fakehome")
        monkeypatch.chdir(repo)

        from prompt import main

        clear_config_cache()
        try:
            with pytest.raises(SystemExit) as exc_info:
                main([
                    "apply-review", "test-topic",
                    "--commit", "deadbeef", "--json",
                ])
            assert exc_info.value.code == 0
            data = _parse_json_stdout(capsys.readouterr().out)
            assert data["skipped"] is True
            assert data["step_review"] is False
            assert data["prompt"] == ""
            assert data["task_id"] == 1
            assert data["commit_sha"] == "deadbeef"
            assert "skip_review" not in data
            assert "Review Checklist" not in data["prompt"]
        finally:
            clear_config_cache()

    def test_apply_review_renders_when_step_review_true(
        self, tmp_path, monkeypatch, capsys,
    ):
        """step_review=true keeps the full apply-review prompt payload."""
        tasks = [
            _make_task("step-1", name="Work", completed=False),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "test-topic", tasks)
        (repo / ".spex.toml").write_text(
            "[spex]\ninherit_config = false\nstep_review = true\n", encoding="utf-8",
        )
        monkeypatch.setattr("config.Path.home", lambda: tmp_path / "fakehome")
        monkeypatch.chdir(repo)

        from prompt import main

        clear_config_cache()
        try:
            main([
                "apply-review", "test-topic",
                "--commit", "cafebabe", "--json",
            ])
            data = _parse_json_stdout(capsys.readouterr().out)
            assert data.get("skipped") is not True
            assert "skip_review" not in data
            assert data["prompt"]
            assert "Review Checklist" in data["prompt"]
            assert data["commit_sha"] == "cafebabe"
            assert data["task_id"] == 1
        finally:
            clear_config_cache()

    def test_apply_review_large_diff_keeps_prompt_and_task(
        self, tmp_path, monkeypatch, capsys,
    ):
        """Large synthetic diff must not empty apply-review prompt/task."""
        tasks = [
            _make_task("step-1", name="First step", completed=True),
            _make_task(
                "step-2",
                name="UNIQUE-LARGE-DIFF-TASK",
                details=(
                    "Implement feature.\n\n"
                    "**Acceptance criteria**: keep task visible under size cap."
                ),
            ),
        ]
        repo, spec_dir = _setup_topic(tmp_path, "large-diff-topic", tasks)
        monkeypatch.chdir(repo)
        _pin_step_review_enabled(monkeypatch)

        # Real large commit so fetch_review_diff returns a monopolizing patch.
        big = repo / "big_payload.txt"
        big.write_text("X" * 80_000, encoding="utf-8")
        subprocess.run(
            ["git", "add", "big_payload.txt"],
            cwd=str(repo), capture_output=True, check=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "add large payload"],
            cwd=str(repo), capture_output=True, check=True,
        )
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo), capture_output=True, text=True, check=True,
        ).stdout.strip()

        import review_helper
        from prompt import (
            _build_metadata,
            _enrich_review_metadata,
            main,
            measure_prompt_bytes,
        )

        review_helper.main([
            "init", "large-diff-topic",
            "--step", "step-2", "--commit", sha,
        ])
        capsys.readouterr()

        main([
            "apply-review", "large-diff-topic",
            "--commit", sha, "--json",
        ])
        data = _parse_json_stdout(capsys.readouterr().out)
        assert data.get("all_done") is not True
        assert data["prompt"]
        assert data["prompt_bytes"] > 0
        assert data["prompt_bytes"] == measure_prompt_bytes(data["prompt"])
        assert "UNIQUE-LARGE-DIFF-TASK" in data["prompt"]
        assert "Review Checklist" in data["prompt"]

        # Metadata after enrichment/size-cap must retain task description.
        metadata = _build_metadata("apply-review", "large-diff-topic")
        _enrich_review_metadata(
            metadata, "large-diff-topic", commit_sha=sha, mode="full",
        )
        assert metadata.get("current_task_description")
        assert "UNIQUE-LARGE-DIFF-TASK" in metadata["current_task_description"]
