"""Exercise delivery using an isolated checkout and the saved specification bundle."""

import base64
import json
import shutil
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest
from archive import move_spec
from repo_artifacts import resolve_repo_reference
from spec_artifacts import DEFAULT_MAIN
from spec_session import SESSION_ENV

SPEX = Path(__file__).resolve().parents[1] / "skills" / "spex" / "scripts" / "spex"
REFERENCE = "spex-repo:/docs/operations.md#checkpoint"
MIGRATION_POLICY = (
    "For every data migration, write design/migration.md with the mapping, checkpoints, "
    "replay, stop, rollback, and acceptance criteria. Link it from the main document."
)
MIGRATION_MAPPING = "Copy customer_id to the optional billing_customer_id column."
MIGRATION_REQUIREMENT = (
    MIGRATION_MAPPING + " Only fill empty values so replay preserves completed rows."
)
MIGRATION_DESIGN = (
    f"{MIGRATION_MAPPING}\n"
    "Only fill empty values so replay preserves completed rows.\n"
    "Save a checkpoint after each batch. Resume at the last successful checkpoint.\n"
    "Stop on validation failure. Roll back only rows changed by the failed batch.\n"
    "Acceptance: replay a completed batch and check that its values stay unchanged.\n"
)
IMAGE = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a7fkAAAAASUVORK5CYII="
)


def _git(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], stderr=subprocess.PIPE, text=True,
    ).strip()


def _files(bundle):
    return {path.relative_to(bundle): path.read_bytes() for path in bundle.rglob("*")
            if path.is_file()}


@pytest.mark.slow
@pytest.mark.parametrize("multi_spec", [False, True])
@pytest.mark.parametrize(("template", "save_versions"), [
    ("software", True), ("general", True), ("custom-default", True),
    ("custom-migration", True), ("custom-migration", False),
])
def test_create_and_modify_deliver_a_plan_without_original_sources(
    tmp_path, monkeypatch, template, save_versions, multi_spec,
):
    repo = tmp_path / "author"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.name", "Delivery Test")
    _git(repo, "config", "user.email", "test@example.invalid")
    (repo / "docs").mkdir()
    (repo / "docs/operations.md").write_text(
        '<a id="checkpoint"></a>\n## Checkpoint\nPersist a checkpoint after each successful batch.',
    )
    _git(repo, "add", "docs/operations.md")
    _git(repo, "commit", "-m", "Add tracked operations contract")
    revision = _git(repo, "rev-parse", "HEAD")
    original = tmp_path / "Author Brief.md"
    untracked = repo / "private-draft.md"
    untracked.write_text("Use the last recorded batch number as the resume point.")
    original.write_text(
        f"Source: [Author Brief](<{original}>).\n"
        "[Private draft](spex-repo:/private-draft.md).\n"
        + MIGRATION_REQUIREMENT,
    )

    mode = "general" if template == "general" else "software"
    storage = tmp_path / "author-storage"
    config = tmp_path / "author.toml"
    settings = (
        f'[spex]\nspex_root = "{storage}"\nbranch_management = false\n'
        f"save_spec_versions = {str(save_versions).lower()}\n"
    )
    config.write_text(settings + f"multi_spec = {str(multi_spec).lower()}\n")
    monkeypatch.setenv("SPEX_CONFIG_FILE", str(config))
    custom = template.startswith("custom-")
    migration_policy = template == "custom-migration"
    split = multi_spec and migration_policy
    if custom:
        templates = storage / "templates"
        templates.mkdir(parents=True)
        for filename in ("create-todo", "modify-spec", "modify-todo"):
            (templates / f"{filename}.md").write_text("Custom delivery guidance.")
        create_guidance = MIGRATION_POLICY if migration_policy else "Custom delivery guidance."
        (templates / "create-spec.md").write_text(create_guidance + "\n\n{{ prompt_context }}\n")
        (templates / "spec-template.md").write_text("# Custom specification skeleton")

    def run(*args, text="", cwd=repo, check=True):
        result = subprocess.run(
            [sys.executable, str(SPEX), *args], cwd=cwd, input=text, capture_output=True, text=True,
        )
        if check:
            assert result.returncode == 0, result.stderr
        return result

    proposal = json.loads(run(
        "create-helper", "prepare-spec", "--mode", mode,
        "--name", "portable-backfill", "--description", "Portable backfill",
        text=original.read_text(),
    ).stdout)
    assert proposal["multi_spec"] is multi_spec
    create_prompt = " ".join(proposal["spec_prompt"].split())
    assert MIGRATION_REQUIREMENT in create_prompt
    if custom:
        assert create_guidance in create_prompt
        assert "independent review" not in create_prompt
        assert proposal["spec_template"].strip() == "# Custom specification skeleton"
    else:
        assert "plain-text provenance" in create_prompt
        assert "independent review" in create_prompt
        headings = (
            ("# Delivery Plan", "# Acceptance Plan") if mode == "general"
            else ("# Detailed Design", "# Test Plan")
        )
        skeleton = proposal["spec_template"]
        for heading in ("# Requirement", "# User Clarification", *headings, "# Constraints"):
            assert heading in skeleton.splitlines()
    name, live = proposal["spec_name"], Path(proposal["spec_path"])

    (live / "assets").mkdir()
    (live / "assets/flow.png").write_bytes(IMAGE)
    unlinked = Path("assets/archive/input.bin")
    (live / unlinked).parent.mkdir()
    (live / unlinked).write_bytes(b"original input")
    main = live / "spec.md"
    # Simulate the author's layout decision for this small migration under each rendered policy.
    document = "design/migration.md" if split else "spec.md"
    design = live / document
    image = "../assets/flow.png" if split else "assets/flow.png"
    if split:
        design.parent.mkdir(parents=True)
        main.write_text(
            f"# Portable backfill\n\n{MIGRATION_REQUIREMENT}\n\n"
            "Acceptance: replay a completed batch and check that its values stay unchanged.\n\n"
            f"[Design]({document}#backfill).\n",
        )
    baseline = (
        ("" if split else f"# Portable backfill\n\n{MIGRATION_REQUIREMENT}\n\n") +
        '<a id="backfill"></a>\n## Backfill\n'
        + MIGRATION_DESIGN +
        f"[Operations contract]({REFERENCE}).\n"
        f"![Backfill flow]({image})\n"
        "Provenance: Author Brief, Backfill decision.\n"
    )
    manifest = {"artifacts": [asdict(DEFAULT_MAIN)]}
    if split:
        manifest["artifacts"].append(
            {**asdict(DEFAULT_MAIN), "path": document, "role": "supporting"},
        )
    for bad_reference in (str(original), "spex-repo:/private-draft.md"):
        design.write_text(baseline + f"[Excluded](<{bad_reference}>)\n")
        result = run(
            "create-helper", "register-artifacts", name, "--stdin",
            text=json.dumps(manifest), check=False,
        )
        assert result.returncode == 1
    design.write_text(baseline)
    run("meta-helper", name, "prompts", "--add-images", "assets/flow.png")
    if migration_policy:
        meta_before = (live / "meta.json").read_bytes()
        rejected_document = live / ("migration.md" if multi_spec else "design/migration.md")
        rejected_document.parent.mkdir(exist_ok=True)
        rejected_document.write_text(MIGRATION_DESIGN)
        rejected_manifest = {"artifacts": [
            asdict(DEFAULT_MAIN),
            {
                **asdict(DEFAULT_MAIN),
                "path": rejected_document.relative_to(live).as_posix(),
                "role": "supporting",
            },
        ]}
        failed = run(
            "create-helper", "register-artifacts", name, "--stdin",
            text=json.dumps(rejected_manifest), check=False,
        )
        assert failed.returncode == 1
        assert ("must be under design/" if multi_spec else "multi_spec=false") in failed.stderr
        assert (live / "meta.json").read_bytes() == meta_before
        rejected_document.unlink()
    run("create-helper", "register-artifacts", name, "--stdin", text=json.dumps(manifest))
    prompt = run("prompt", "create-todo", name).stdout
    assert "Only fill empty values" in prompt
    if not custom:
        assert "verification inputs available" in prompt
    run("todo-helper", "transaction", "start", name)
    run(
        "todo-helper", "append", name, "--step-name", "Backfill a batch", "--details",
        f"[Backfill]({document}#backfill). Verify replay preserves completed rows.",
    )
    history = live / "versions"
    if split:
        late_file = live / "design/unregistered.md"
        late_file.write_text("# Unregistered draft")
        failed = run("create-helper", "finalize", name, check=False)
        assert failed.returncode == 1 and "unregistered design files" in failed.stderr
        assert (live / "todo.json.lock").exists() and not history.exists()
        late_file.unlink()
    run("create-helper", "finalize", name)
    assert json.loads((live / "meta.json").read_text())["artifacts"] == manifest["artifacts"]
    initial = _files(history / "1")
    if save_versions:
        expected_paths = {Path(path) for path in ("meta.json", "todo.json", "spec.md", document)}
        assert set(initial) == expected_paths | {Path("assets/flow.png"), unlinked}
        assert all((live / path).read_bytes() == content for path, content in initial.items())
        assert initial[Path(document)] == baseline.encode()
        assert initial[Path("assets/flow.png")] == IMAGE
        assert initial[unlinked] == b"original input"
    else:
        assert not history.exists()

    config.write_text(settings + f"multi_spec = {str(not multi_spec).lower()}\n")
    metadata_before = (live / "meta.json").read_bytes()
    rejected = run(
        "meta-helper", name, "multi_spec", str(not multi_spec).lower(), check=False,
    )
    assert rejected.returncode == 1 and "fixed when" in rejected.stderr
    assert (live / "meta.json").read_bytes() == metadata_before
    request = original.read_text() + f"\nUse [private draft]({untracked}) for failure recovery."
    owner = json.loads(run("lock", "acquire", name, "--command", "modify").stdout)["owner"]
    monkeypatch.setenv(SESSION_ENV, owner)
    candidate = Path(json.loads(run(
        "create-helper", "begin-modify", name, "--staged", "--stdin", text=request,
    ).stdout)["staging_path"])
    rendered = run("prompt", "modify-spec", name, "--json", "--stdin", text=request).stdout
    modify = json.loads(rendered)["prompt"]
    assert "Only fill empty values" in modify
    if custom:
        assert "Custom delivery guidance." in modify
    else:
        assert "plain-text provenance" in " ".join(modify.split())
    (candidate / document).write_text(
        baseline + "On validation failure record the affected batch and stop. "
        "After repair resume from the last successful checkpoint.\n"
        "Acceptance: fail a batch and verify resume starts at its saved checkpoint.\n"
        "Provenance: Private draft, Failure recovery.\n",
    )
    plan = json.loads(run("prompt", "modify-todo", name, "--json").stdout)["prompt"]
    assert "resume from the last successful checkpoint" in plan
    run("todo-helper", "transaction", "start", name)
    run(
        "todo-helper", "edit", name, "--id", "1", "--details",
        f"[Backfill]({document}#backfill). Verify failure and checkpoint recovery.",
    )
    (candidate / unlinked).write_bytes(b"updated input")
    if split:
        late_file = candidate / "design/unregistered.md"
        late_file.write_text("# Unregistered draft")
        failed = run(
            "create-helper", "stage-artifacts", name, "--stdin",
            text=json.dumps(manifest), check=False,
        )
        assert failed.returncode == 1 and "unregistered design files" in failed.stderr
        failed = run("create-helper", "finalize-modify", name, check=False)
        assert failed.returncode == 1 and "unregistered design files" in failed.stderr
        assert (live / unlinked).read_bytes() == b"original input"
        assert not (history / "2").exists()
        late_file.unlink()
    run("create-helper", "finalize-modify", name)
    run("lock", "release", name)
    monkeypatch.delenv(SESSION_ENV)
    published = json.loads((live / "meta.json").read_text())
    assert published["multi_spec"] is multi_spec
    assert published.get("format") == (1 if multi_spec else None)
    assert published["artifacts"] == manifest["artifacts"]
    if save_versions:
        assert _files(history / "1") == initial
        current = _files(history / "2")
        assert set(current) == set(initial)
        assert all((live / path).read_bytes() == content for path, content in current.items())
        assert current[Path(document)] != initial[Path(document)]
        assert current[unlinked] == b"updated input"
    else:
        assert not history.exists()

    original.unlink()
    untracked.unlink()
    remote = tmp_path / "remote"
    _git(tmp_path, "clone", str(repo), str(remote))
    assert _git(remote, "rev-parse", "HEAD") == revision
    relocated = tmp_path / "delivery" / name
    shutil.copytree(live, relocated)
    meta_path = relocated / "meta.json"
    meta = json.loads(meta_path.read_text())
    # Bind the transported bundle to the matching remote checkout.
    meta.update(workdir=str(remote), main_worktree=str(remote))
    meta_path.write_text(json.dumps(meta))
    config.write_text(
        f'[spex]\nspex_root = "{tmp_path / "delivery"}"\n'
        f"multi_spec = {str(not multi_spec).lower()}\n",
    )
    expected = _files(relocated)

    for target in (relocated, tmp_path / "archive" / name):
        if target != relocated:
            assert move_spec(relocated, target.parent) == target
        reviewed = run("prompt", "review-plan", str(target), cwd=remote).stdout
        for clause in (
            *MIGRATION_DESIGN.splitlines(),
            "On validation failure record the affected batch and stop.",
            "After repair resume from the last successful checkpoint.",
            "Acceptance: fail a batch and verify resume starts",
            "Verify failure and checkpoint recovery.",
            "Provenance: Private draft, Failure recovery.",
            REFERENCE,
            image,
        ):
            assert clause in reviewed
        assert str(original) not in reviewed and str(untracked) not in reviewed
        assert "spex-repo:/private-draft.md" not in reviewed
        assert (target / "assets/flow.png").read_bytes() == IMAGE
        resolved = resolve_repo_reference(REFERENCE, remote, commit_oid=revision)
        assert resolved.content == (repo / "docs/operations.md").read_bytes()
        assert _files(target) == expected
