"""Tests for read-only plan review and spec discovery."""

import json
import multiprocessing
import os
import shutil
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest
from spec_artifacts import DEFAULT_MAIN
from spec_lock import COMMANDS, acquire, release, status
from spec_session import SESSION_ENV, guard_spec

SPEX_DIR = Path(__file__).resolve().parents[1] / "skills" / "spex"


def test_review_plan_routes_explicit_and_free_form_requests():
    skill = (SPEX_DIR / "SKILL.md").read_text(encoding="utf-8")
    metadata, body = skill.split("---", 2)[1:]
    assert "modify, review-plan, apply" in metadata
    assert "`commands/review-plan.md`" in body
    intent = body.split("### Free-form Intent Inference", 1)[1]
    assert "review the development plan" in intent
    assert "检查任务拆分" in intent
    assert "combined plan review and edits are conflicting" in intent
    assert "changing the requirements, spec, or development plan" in intent
    assert "Match command words as whole tokens" in intent
    assert "`2026-11-18-14-56-review-plan`" in intent
    assert 'Too short/vague (e.g. "help", "review", "评审"' in intent


def test_review_plan_requires_a_read_only_probe_and_manual_handoff():
    sop = (SPEX_DIR / "commands" / "review-plan.md").read_text(encoding="utf-8")
    assert 'list --read-only --json -- "<probe>"' in sop
    assert sop.count("scripts/spex list ") == 1
    assert "Run the lookup once. On `[]`, report no match and stop." in sop
    assert "resolve-spec-list.md#candidate-selection" in sop
    acquire = 'lock acquire "$spec_path" --command review-plan'
    release = 'lock release "$spec_path"'
    assert sop.index("list --read-only") < sop.index(acquire) < sop.index("prompt review-plan")
    assert sop.index("prompt review-plan") < sop.index("Prepare Findings") < sop.index(release)
    assert sop.count('SPEX_SPEC_SESSION="$review_owner"') == 2
    assert "without credentials or inherited ownership" in sop
    assert "cancellation, render failure or any other early return" in sop
    assert "confirm all delegated work has stopped" in sop
    assert 'prompt review-plan --stdin -- "$spec_path" <<\'EOF\'' in sop
    assert "cli-contract.md#read-only-plan-review-prompt" in sop
    contract = (SPEX_DIR / "references" / "cli-contract.md").read_text(encoding="utf-8")
    review_contract = contract.split("## Read-only plan review prompt", 1)[1]
    assert "Run from the invoking project" in review_contract
    assert 'exact absolute `spec_path` from `list --read-only --json`' in review_contract
    assert "stderr with empty stdout" in review_contract
    assert "Pass redacted `$review_focus` as the heredoc body, empty when absent." in sop
    assert "Use a quoted delimiter that does not appear alone on a line in the focus." in sop
    assert "captured main document, supporting documents" in sop
    assert "under one shared read guard" in sop
    assert "stop on any helper failure" in sop
    assert "Use the rendered prompt as guidance" in sop
    assert "unfinished steps with a recorded `commit_title`" in sop
    assert "`/spex modify <spec-name> <suggested changes>`" in sop
    assert "for the user to run manually" in sop


@pytest.mark.slow
@pytest.mark.parametrize("existing_spec", [False, True])
def test_read_only_list_leaves_storage_and_tracing_untouched(
    tmp_path, monkeypatch, existing_spec,
):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    config = tmp_path / ".spex.toml"
    config.write_text('[spex]\nspex_root = ".spex"\n', encoding="utf-8")
    monkeypatch.setenv("SPEX_CONFIG_FILE", str(config))
    trace_dir = tmp_path / "trace"
    monkeypatch.setenv("SPEX_LOG_DIR", str(trace_dir))
    storage = tmp_path / ".spex"
    spec_dir = storage / "specs" / "review-target"
    if existing_spec:
        spec_dir.mkdir(parents=True)
        (spec_dir / "meta.json").write_text(
            json.dumps({"workdir": str(tmp_path)}), encoding="utf-8",
        )
        (spec_dir / "spec.md").write_text("# Review target\n", encoding="utf-8")

    def snapshot():
        return {
            path.relative_to(storage): path.read_bytes() if path.is_file() else None
            for path in storage.rglob("*")
        }

    before = snapshot()
    result = subprocess.run(
        [sys.executable, str(SPEX_DIR / "scripts" / "spex"), "--debug",
         "list", "--read-only", "--json", "--", "review-target"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    expected = (
        [{"spec_name": spec_dir.name, "spec_path": str(spec_dir.resolve())}]
        if existing_spec else []
    )
    assert json.loads(result.stdout) == expected
    assert snapshot() == before
    assert storage.exists() == existing_spec
    assert not trace_dir.exists()


@pytest.fixture
def plan_prompt_project(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    skill = tmp_path / "skill"
    shutil.copytree(SPEX_DIR, skill, ignore=shutil.ignore_patterns("__pycache__"))
    cli = [sys.executable, str(skill / "scripts" / "spex"), "--debug"]
    roots = [tmp_path / "caller", tmp_path / "other"]
    configs = []
    for root in roots:
        spec = root / "specs" / "review-target"
        spec.mkdir(parents=True)
        (root / "templates").mkdir()
        (spec / "meta.json").write_text(json.dumps({"workdir": str(project)}))
        (spec / "spec.md").write_text(f"# {root.name} specification")
        (spec / "todo.json").write_text(json.dumps([
            {
                "id": "legacy-1" if i == 1 else i,
                "name": f"{root.name} step {i}",
                "details": "",
                "completed_at": "done",
                "commit_title": "",
            }
            for i in range(1, 92)
        ]))
        config = tmp_path / f"{root.name}.toml"
        config.write_text(f'[spex]\nspex_root = "{root}"\n')
        configs.append(config)

    def run(args, *, root=0, focus="", debug=True):
        monkeypatch.setenv("SPEX_CONFIG_FILE", str(configs[root]))
        monkeypatch.setenv("SPEX_LOG_DIR", str(tmp_path / "trace"))
        return subprocess.run(
            [*(cli if debug else cli[:-1]), *args],
            cwd=project, input=focus, capture_output=True, text=True,
        )

    def snapshot():
        return {
            path.relative_to(tmp_path): (
                (path.read_bytes(), path.stat().st_mtime_ns) if path.is_file() else None
            )
            for path in tmp_path.rglob("*")
        }

    return roots, run, snapshot


def _hold_spec(spec, command, barrier):
    owner = acquire(spec, command)["owner"]
    os.environ[SESSION_ENV] = owner
    try:
        if command == "review-plan":
            subprocess.run(
                [sys.executable, str(SPEX_DIR / "scripts/spex"),
                 "prompt", "review-plan", str(spec)],
                cwd=spec.parents[2] / "project", capture_output=True, check=True,
            )
        else:
            with guard_spec(spec, write=True, commands=(command,)):
                assert json.loads((spec / "todo.json").read_text())
        # Wait between helper calls, with no directory descriptor held.
        barrier.wait(timeout=15)
        barrier.wait(timeout=15)
    finally:
        release(spec, owner)


@pytest.mark.slow
@pytest.mark.parametrize("holder", COMMANDS)
@pytest.mark.parametrize("contender", COMMANDS)
def test_command_exclusion(plan_prompt_project, tmp_path, monkeypatch, holder, contender):
    (root, second), run, snapshot = plan_prompt_project
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SPEX_CONFIG_FILE", str(tmp_path / "caller.toml"))
    monkeypatch.delenv(SESSION_ENV, raising=False)
    spec = root / "specs/review-target"
    other = second / "specs/review-target"
    alias = tmp_path / "alias"
    alias.symlink_to(spec.parent, target_is_directory=True)
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    process = ctx.Process(target=_hold_spec, args=(spec, holder, barrier))
    args = ["lock", "acquire", str(alias / spec.name), "--command", contender]
    process.start()
    barrier.wait(timeout=15)
    try:
        before = snapshot()
        denied = run(args)
        assert denied.returncode != 0 and not denied.stdout
        assert f"locked by {holder}" in denied.stderr
        assert snapshot() == before
        parallel = run(["lock", "acquire", str(other), "--command", contender])
        assert parallel.returncode == 0, parallel.stderr
        release(other, json.loads(parallel.stdout)["owner"])
    finally:
        barrier.wait(timeout=15)
        process.join(15)
    assert process.exitcode == 0
    assert not status(spec)["locked"]
    retry = run(args)
    assert retry.returncode == 0, retry.stderr
    release(spec, json.loads(retry.stdout)["owner"])


@pytest.mark.slow
def test_apply_all_releases_each_spec_on_early_exit(plan_prompt_project, tmp_path, monkeypatch):
    (root, _), run, _ = plan_prompt_project
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv(SESSION_ENV, raising=False)
    specs = root / "specs"
    names = {"empty", "cancel", "failed"}
    for name in names:
        spec = specs / name
        shutil.copytree(specs / "review-target", spec)
        task = {"id": 1, "name": "Task", "completed_at": "", "commit_title": "", "details": ""}
        (spec / "todo.json").write_text(json.dumps([task]))
    selected = run(["list", "--json", "--must-undone-or-locked"])
    assert selected.returncode == 0, selected.stderr
    entries = json.loads(selected.stdout)
    assert {entry["spec_name"] for entry in entries} == names
    # The list is only a snapshot. Recheck progress under each new lock.
    (specs / "empty/todo.json").write_text("[]")
    (specs / "failed/todo.json").write_text('[{"id": 1}]')
    for entry in entries:
        assert not any(status(specs / name)["locked"] for name in names)
        path, name = entry["spec_path"], entry["spec_name"]
        lock = run(["lock", "acquire", path, "--command", "apply"])
        assert lock.returncode == 0, lock.stderr
        with monkeypatch.context() as owned:
            owned.setenv(SESSION_ENV, json.loads(lock.stdout)["owner"])
            try:
                action = "abandon" if name == "cancel" else "resume"
                result = run(["apply-helper", action, name])
                if name != "failed":
                    assert result.returncode == 0, result.stderr
                if name == "failed":
                    assert result.returncode != 0 and "missing required field" in result.stderr
                elif name == "empty":
                    assert json.loads(result.stdout)["all_done"]
                else:
                    assert json.loads(result.stdout)["resume_phase"] == "precheck"
            finally:
                released = run(["lock", "release", path])
                assert released.returncode == 0 and json.loads(released.stdout)["released"]
    assert not any(status(specs / name)["locked"] for name in names)


@pytest.mark.slow
@pytest.mark.parametrize("failed_render", [False, True])
def test_review_lock_spans_render_and_conclusion(
    plan_prompt_project, tmp_path, monkeypatch, failed_render,
):
    (root, _), run, snapshot = plan_prompt_project
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv(SESSION_ENV, raising=False)
    spec = root / "specs" / "review-target"
    if failed_render:
        (root / "templates" / "review-plan.md").write_text(" ")

    def git_status():
        return subprocess.check_output(
            ["git", "--no-optional-locks", "status", "--porcelain", "--branch"],
            cwd=tmp_path / "project",
        )

    status = git_status()
    before = snapshot()
    acquire = ["lock", "acquire", str(spec), "--command", "review-plan"]
    render = ["prompt", "review-plan", "--stdin", "--", str(spec)]
    acquired = run(acquire)
    assert acquired.returncode == 0, acquired.stderr
    owner = json.loads(acquired.stdout)["owner"]
    monkeypatch.setenv(SESSION_ENV, owner)
    try:
        result = run(render)
        assert owner not in result.stdout + result.stderr
        if failed_render:
            assert result.returncode != 0 and not result.stdout
        else:
            assert result.returncode == 0, result.stderr
            # The render process has exited. Hold the review open during contention.
            write = run([
                "todo-helper", "transaction", "start", "--todo-file", str(spec / "todo.json"),
            ], debug=False)
            assert write.returncode != 0 and "read-only" in write.stderr
            with monkeypatch.context() as competitor:
                competitor.delenv(SESSION_ENV)
                for args in (acquire, render):
                    denied = run(args)
                    assert denied.returncode != 0 and "locked by review-plan" in denied.stderr
                    assert owner not in denied.stdout + denied.stderr
    finally:
        released = run(["lock", "release", str(spec)])
        assert released.returncode == 0 and json.loads(released.stdout)["released"]
    assert git_status() == status
    assert snapshot() == before


@pytest.mark.slow
def test_review_plan_override_uses_caller_root_and_exact_selected_spec(plan_prompt_project):
    (caller, other), run, snapshot = plan_prompt_project
    for root in (caller, other):
        (root / "templates" / "review-plan.md").write_text(
            root.name + " template\n{{ spec_content }}\n{{ todo_json }}\n{{ prompt_context }}",
        )
    before = snapshot()
    selected = run(["list", "--read-only", "--json", "--", "review-target"], root=1)
    assert selected.returncode == 0, selected.stderr
    [entry] = json.loads(selected.stdout)
    result = run(
        ["prompt", "review_plan", "--stdin", "--", entry["spec_path"]],
        focus="Review dependencies",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("caller template\n# other specification")
    assert "caller specification" not in result.stdout
    assert "caller step" not in result.stdout
    for i in range(1, 92):
        assert f'"name": "other step {i}"' in result.stdout
    assert '"id": "legacy-1"' in result.stdout
    assert '"completed_at": "done"' in result.stdout
    assert "Review dependencies" in result.stdout
    assert snapshot() == before


@pytest.mark.slow
@pytest.mark.parametrize("mode", [None, "general"])
def test_review_plan_builtin_and_mode_specific_override(plan_prompt_project, mode):
    (caller, _), run, snapshot = plan_prompt_project
    spec = caller / "specs" / "review-target"
    if mode:
        (spec / "meta.json").write_text(json.dumps({"task_mode": mode}))
    args = ["prompt", "review-plan", str(spec)]
    before = snapshot()
    result = run(args)
    assert result.returncode == 0, result.stderr
    expected = "missing sources" if mode else "compatibility"
    assert expected in result.stdout
    assert snapshot() == before
    name = "general-review-plan.md" if mode else "review-plan.md"
    (caller / "templates" / name).write_text("Custom {{ task_mode }} review for {{ spec_name }}")
    result = run(args)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"Custom {mode or 'software'} review for review-target")
    assert "# caller specification" in result.stdout
    assert '"name": "caller step 91"' in result.stdout


@pytest.mark.slow
@pytest.mark.parametrize(("target", "contents", "error"), [
    ("template", "{% if prompt_context %}Focused{% endif %} \n", "rendered an empty prompt"),
    ("template", "{% invalid %}", "Error rendering review-plan"),
    ("todo.json", "{}", "top-level value must be an array"),
    ("todo.json", "[4]", "is not an object"),
    ("todo.json", '[{"id": 1}]', "missing required field 'name'"),
    ("todo.json", '[{"id": 1}, {"id": 1}]', "duplicate id '1'"),
    ("todo.json.lock", "", "Unfinished todo transaction"),
    ("meta.json", '{"task_mode": "invalid"}', "Invalid task mode"),
    ("spec.md", None, "spec.md"),
])
def test_review_plan_failures_are_read_only(plan_prompt_project, target, contents, error):
    (caller, other), run, snapshot = plan_prompt_project
    spec = other / "specs" / "review-target"
    template = caller / "templates" / "review-plan.md"
    path = template if target == "template" else spec / target
    if contents is None:
        path.unlink()
    else:
        path.write_text(contents)
    before = snapshot()
    result = run(["prompt", "review-plan", str(spec)])
    assert result.returncode != 0
    assert result.stdout == ""
    assert error in result.stderr
    if "empty prompt" in error:
        assert str(template) in result.stderr
    assert snapshot() == before


@pytest.mark.slow
def test_review_plan_resolves_main_nested_links_and_full_conflicting_design(plan_prompt_project):
    (caller, other), run, snapshot = plan_prompt_project
    spec = other / "specs" / "review-target"
    (spec / "design").mkdir()
    (spec / "design" / "main.md").write_text(
        "# Delivery\nUse the local path only. See [constraints](policy.md#access).",
    )
    policy = spec / "design" / "policy.md"
    policy.write_text(
        '<a id="access"></a>\n## Access\nRemote access is required. '
        'See [details](../details.md#introduced).',
    )
    details = spec / "details.md"
    details.write_text("# Missing the declared anchor")
    meta = {
        "artifacts": [
            {**asdict(DEFAULT_MAIN), "path": "design/main.md"},
            {**asdict(DEFAULT_MAIN), "path": "design/policy.md", "role": "supporting"},
            {**asdict(DEFAULT_MAIN), "path": "details.md", "role": "supporting"},
        ],
    }
    (spec / "meta.json").write_text(json.dumps(meta))
    (spec / "spec.md").unlink()
    args = ["prompt", "review-plan", str(spec)]
    before = snapshot()
    result = run(args)
    assert result.returncode == 1 and result.stdout == ""
    assert "design/policy.md" in result.stderr and "../details.md#introduced" in result.stderr
    assert snapshot() == before

    details.write_text('<a id="introduced"></a>\n## Requirement\nRemote consumers need it.')
    before = snapshot()
    result = run(args)
    assert result.returncode == 0, result.stderr
    assert 'path="design/main.md" role="main"' in result.stdout
    assert "Use the local path only." in result.stdout
    assert "Remote access is required." in result.stdout
    assert "Remote consumers need it." in result.stdout
    assert "cite both artifact paths and the conflicting sections" in result.stdout
    assert snapshot() == before

    template = caller / "templates" / "review-plan.md"
    template.write_text("Review the selected bundle.")
    before = snapshot()
    result = run(args)
    assert result.returncode == 0, result.stderr
    assert 'ref="design/policy.md"' in result.stdout
    assert "Use the local path only." in result.stdout
    assert '"name": "other step 91"' in result.stdout
    assert snapshot() == before


@pytest.mark.slow
def test_review_plan_rejects_modify_owner(
    plan_prompt_project, monkeypatch,
):
    (_, other), run, snapshot = plan_prompt_project
    spec = other / "specs" / "review-target"
    acquired = run(["lock", "acquire", str(spec), "--command", "modify"])
    assert acquired.returncode == 0, acquired.stderr
    monkeypatch.setenv(SESSION_ENV, json.loads(acquired.stdout)["owner"])
    before = snapshot()
    denied = run(["lock", "acquire", str(spec), "--command", "review-plan"])
    assert denied.returncode != 0 and not denied.stdout
    result = run(["prompt", "review-plan", str(spec)])
    assert result.returncode == 1 and result.stdout == ""
    assert "modify lock cannot authorize" in result.stderr
    assert snapshot() == before


@pytest.mark.slow
@pytest.mark.parametrize("completed", [True, False])
def test_review_plan_uses_current_checkout_and_ignores_legacy_bindings(
    plan_prompt_project, completed,
):
    (_, other), run, snapshot = plan_prompt_project
    project = other.with_name("project")
    bound = other.with_name("bound")

    def git(cwd, *args):
        return subprocess.check_output(["git", "-C", str(cwd), *args], text=True).strip()

    git(project, "config", "user.name", "Plan Review Test")
    git(project, "config", "user.email", "test@example.invalid")
    (project / "reference.md").write_text('<a id="old"></a>\n## Old\nPrior design')
    git(project, "add", "reference.md")
    git(project, "commit", "-m", "Original design")
    baseline_oid = git(project, "rev-parse", "HEAD")
    git(project, "worktree", "add", "-b", "bound", str(bound))
    (bound / "reference.md").write_text('<a id="current"></a>\n## Current\nLatest design')
    git(bound, "add", "reference.md")
    git(bound, "commit", "-m", "Replace the old design")
    assert git(bound, "rev-parse", "HEAD") != baseline_oid

    spec = other / "specs" / "review-target"
    metadata = {"workdir": str(project), "spex_worktree": str(bound)}
    (spec / "meta.json").write_text(json.dumps(metadata))
    (spec / "spec.md").write_text(
        '<a id="legacy"></a>\n## Legacy\n[Old design](spex-repo:/reference.md#old)',
    )
    todo = spec / "todo.json"
    tasks = json.loads(todo.read_text())
    tasks[0]["details"] = "[Legacy](spec.md#legacy)"
    if not completed:
        tasks[0]["completed_at"] = ""
        tasks[0]["commit_title"] = "1234abcd: feat: implement previous design"
    todo.write_text(json.dumps(tasks))
    current = spec / ("current.md" if completed else "spec.md")
    if completed:
        (spec / "spec.md").rename(current)
    current_text = '<a id="legacy"></a>\n## Current\n[Design](spex-repo:/reference.md#current)'
    current.write_text(current_text)
    metadata.update({
        "execution_bindings": {"1": {"snapshot": "missing", "commit_oid": "a" * 40}},
        "artifacts": [{**asdict(DEFAULT_MAIN), "path": current.name}],
    })
    (spec / "meta.json").write_text(json.dumps(metadata))
    args = ["prompt", "review-plan", str(spec)]
    before = snapshot()
    result = run(args)
    assert result.returncode == 0, result.stderr
    assert before == snapshot()

    if not completed:
        current.write_text(current_text.replace('"legacy"', '"renamed"'))
        before = snapshot()
        result = run(args)
        assert result.returncode == 1 and result.stdout == ""
        assert "step-1/91" in result.stderr and "missing explicit anchor #legacy" in result.stderr
        assert before == snapshot()
        current.write_text(current_text)

    unavailable = bound.with_name("unavailable")
    bound.rename(unavailable)
    before = snapshot()
    result = run(args)
    assert result.returncode == 1 and result.stdout == ""
    assert "spex-repo:/reference.md#current" in result.stderr
    assert str(bound) in result.stderr
    assert before == snapshot()
    unavailable.rename(bound)
