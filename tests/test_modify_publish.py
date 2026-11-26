"""Verify staged publication rejects invalid inputs before changing live files."""

import json
import subprocess
from dataclasses import asdict
from types import SimpleNamespace

import modify_publish
import pytest
from common import SpecMeta
from config import ProjectContext
from modify_publish import prepare_publication
from modify_stage import bundle_files, fingerprint, materialize
from spec_artifacts import DEFAULT_MAIN, ArtifactError
from spec_session import start_session


@pytest.fixture
def draft(tmp_path):
    live = tmp_path / "spec"
    live.mkdir()
    (live / "spec.md").write_text("# Original", encoding="utf-8")
    (live / "meta.json").write_text('{"custom": true}', encoding="utf-8")
    tasks = [{"id": index, "name": f"Task {index}", "details": "Verify",
              "completed_at": "saved" if index == 1 else "", "commit_title": ""}
             for index in (1, 2)]
    (live / "todo.json").write_text(json.dumps(tasks), encoding="utf-8")

    def stage():
        active = start_session(live, "modify", phase="editing")
        candidate, files = materialize(live, active)
        active.update(staged=True, baseline_files=files, pre_action="not_needed")
        return candidate, active

    return live, stage


def test_publication_plan_validates_moves_and_normalizes_candidate(draft):
    live, stage = draft
    candidate, active = stage()
    (candidate / "notes").mkdir()
    (candidate / "spec.md").rename(candidate / "notes/entry.md")
    (candidate / "notes/entry.md").write_text(
        '---\ndescription: Updated\n---\n<a id="ready"></a>\n# Ready\n',
        encoding="utf-8",
    )
    metadata = {"version": 2, "custom": True,
                "artifacts": [{**asdict(DEFAULT_MAIN), "path": "notes/entry.md"}]}
    (candidate / "meta.json").write_text(json.dumps(metadata), encoding="utf-8")
    tasks = json.loads((candidate / "todo.json").read_text())
    tasks[1]["details"] = "[Ready](notes/entry.md#ready)"
    (candidate / "todo.json").write_text(json.dumps(tasks), encoding="utf-8")

    plan = prepare_publication(live, active)
    assert plan.version == 1 and plan.metadata == {**metadata, "description": "Updated"}
    assert plan.todo == tasks
    assert set(plan.candidate_files) == {"notes/entry.md", "meta.json", "todo.json"}
    assert fingerprint(live, bundle_files(live)) == active["baseline_files"]
    assert fingerprint(candidate, bundle_files(candidate)) == plan.candidate_files


@pytest.mark.parametrize(("invalid", "message"), [
    ("completed", "step-1: protected"),
    ("anchor", "step-2/2: .*missing explicit anchor"),
    ("collision", "conflicts with live path"),
    ("drift", "live specification changed"),
])
def test_bad_publication_plan_preserves_live_files(draft, invalid, message):
    live, stage = draft
    candidate, active = stage()
    tasks = json.loads((candidate / "todo.json").read_text())
    if invalid == "completed":
        tasks[0]["details"] = "Changed historical evidence"
    elif invalid == "anchor":
        tasks[1]["details"] = "[Missing](spec.md#missing)"
    elif invalid == "collision":
        (live / "existing.md").write_text("Unmanaged live file", encoding="utf-8")
        (candidate / "existing.md").write_text("Proposed collision", encoding="utf-8")
        entry = {**asdict(DEFAULT_MAIN), "path": "existing.md", "role": "supporting"}
        (candidate / "meta.json").write_text(json.dumps({
            "version": 2, "artifacts": [asdict(DEFAULT_MAIN), entry],
        }), encoding="utf-8")
    else:
        (live / "spec.md").write_text("Changed live", encoding="utf-8")
    (candidate / "todo.json").write_text(json.dumps(tasks), encoding="utf-8")
    before = {path: path.read_bytes() for path in live.iterdir() if path.is_file()}
    with pytest.raises(ValueError, match=message):
        prepare_publication(live, active)
    assert {path: path.read_bytes() for path in live.iterdir() if path.is_file()} == before


def test_saving_request_may_fill_legacy_metadata_defaults(draft):
    live, stage = draft
    candidate, active = stage()
    meta_path = candidate / "meta.json"
    metadata = SpecMeta.from_dict(json.loads(meta_path.read_text()))
    metadata.prompts.append({"text": "Update", "timestamp": "now"})
    meta_path.write_text(json.dumps(metadata.to_dict()), encoding="utf-8")
    assert prepare_publication(live, active).metadata["prompts"][-1]["text"] == "Update"


@pytest.mark.slow
def test_publish_plan_uses_bound_repository_commit(draft, tmp_path, monkeypatch):
    live, stage = draft
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init")
    git("config", "user.name", "Publish Test")
    git("config", "user.email", "test@example.invalid")
    reference = repo / "design.md"
    reference.write_text('<a id="contract"></a>\n# Committed', encoding="utf-8")
    git("add", "design.md")
    git("commit", "-m", "Document contract")
    oid = git("rev-parse", "HEAD")
    (live / "meta.json").write_text(json.dumps({"workdir": str(repo)}), encoding="utf-8")
    candidate, active = stage()
    (candidate / "spec.md").write_text(
        "[Contract](spex-repo:/design.md#contract)", encoding="utf-8",
    )
    reference.write_text("# Uncommitted replacement", encoding="utf-8")
    ctx = SimpleNamespace(top_workdir=repo, is_related_to=lambda _meta: True)
    monkeypatch.setattr(modify_publish, "get_project_context", lambda: ctx)
    plan = prepare_publication(live, active)
    assert (plan.repository_worktree, plan.repository_oid) == (repo, oid)
    ctx.is_related_to = lambda _meta: False
    with pytest.raises(ArtifactError, match="design.md#contract.*no bound Git checkout"):
        prepare_publication(live, active)


@pytest.mark.slow
def test_publication_selects_bound_checkout_over_related_linked_worktree(
    draft, tmp_path, monkeypatch,
):
    live, stage = draft
    main = tmp_path / "repo"
    main.mkdir()
    bound = tmp_path / "bound"
    sibling = tmp_path / "sibling"

    def git(cwd, *args):
        return subprocess.check_output(["git", "-C", str(cwd), *args], text=True).strip()

    git(main, "init")
    git(main, "config", "user.name", "Publish Test")
    git(main, "config", "user.email", "test@example.invalid")
    git(main, "commit", "--allow-empty", "-m", "Initial")
    git(main, "worktree", "add", "-b", "spec-branch", str(bound))
    git(main, "worktree", "add", "-b", "unrelated-branch", str(sibling))
    for checkout, anchor in ((bound, "contract"), (sibling, "sibling-only")):
        (checkout / "design.md").write_text(f'<a id="{anchor}"></a>\n# Design', encoding="utf-8")
        git(checkout, "add", "design.md")
        git(checkout, "commit", "-m", f"Add {anchor}")
    (live / "meta.json").write_text(json.dumps({
        "workdir": str(main), "main_worktree": str(main), "spex_worktree": str(bound),
    }), encoding="utf-8")
    candidate, active = stage()
    context = ProjectContext(
        cwd=sibling, top_workdir=sibling, main_worktree=main,
        remote_url="", branch="unrelated-branch", user_name="", user_email="",
    )
    monkeypatch.setattr(modify_publish, "get_project_context", lambda: context)
    spec = candidate / "spec.md"
    spec.write_text("[Contract](spex-repo:/design.md#contract)", encoding="utf-8")
    plan = prepare_publication(live, active)
    assert plan.repository_worktree == bound
    assert plan.repository_oid == git(bound, "rev-parse", "HEAD")

    spec.write_text("[Other](spex-repo:/design.md#sibling-only)", encoding="utf-8")
    with pytest.raises(ArtifactError, match="missing explicit anchor #sibling-only"):
        prepare_publication(live, active)
