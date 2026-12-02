"""Verify portable repository references across distinct checkouts and revisions."""

import subprocess
from types import SimpleNamespace

import pytest
from archive import move_spec
from repo_artifacts import (
    bound_repository_worktree,
    parse_repo_reference,
    resolve_repo_reference,
)
from spec_artifacts import ArtifactError


def _git(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], stderr=subprocess.PIPE, text=True,
    ).strip()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.name", "Artifact Test")
    _git(root, "config", "user.email", "test@example.invalid")
    (root / "docs").mkdir()
    (root / "docs/迁移 notes.md").write_text("# Original\n", encoding="utf-8")
    (root / "shortcut.md").symlink_to("docs/迁移 notes.md")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "Initial artifacts")
    return root


@pytest.mark.parametrize("uri", [
    "spex-repo:", "spex-repo:/", "spex-repo://host/file.md", "spex-repo:///docs/file.md",
    "spex-repo:/docs//file.md", "spex-repo:/docs/../file.md", "spex-repo:/%2e%2e/file.md",
    "spex-repo:/docs%2ffile.md", "spex-repo:/docs%5cfile.md", "spex-repo:/file%00.md",
    "spex-repo:/file.md?", "spex-repo:/file.md?branch=HEAD", "spex-repo:/file%xx.md",
    "spex-repo:/file%ff.md", "spex-repo:/./file.md", "spex-repo:/docs/",
])
def test_invalid_uri_has_reference_in_diagnostic(uri):
    with pytest.raises(ArtifactError) as failure:
        parse_repo_reference(uri)
    assert uri in str(failure.value)


def test_parse_decodes_path_and_fragment():
    assert parse_repo_reference("spex-repo:/docs/migration%20notes.md#data%2Dmodel") == (
        "docs/migration notes.md", "data-model",
    )


def test_missing_checkout_is_explicit():
    with pytest.raises(ArtifactError, match="file.md: no bound Git checkout"):
        resolve_repo_reference("spex-repo:/file.md", None)


def test_legacy_reference_fallback_requires_local_storage(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    shared = tmp_path / "shared"
    shared.mkdir()
    linked = root / "linked"
    linked.symlink_to(shared, target_is_directory=True)
    project = SimpleNamespace(
        top_workdir=root, is_related_to=lambda meta: not meta.get("project_name"),
    )
    local = root / ".spex/specs/legacy"
    assert bound_repository_worktree({"name": "legacy"}, project, local) == root.resolve()
    for external in (shared / "legacy", linked / "legacy"):
        assert bound_repository_worktree({}, project, external) is None
    missing_checkout = tmp_path / "removed-checkout"
    assert bound_repository_worktree(
        {"workdir": str(missing_checkout)}, project, local,
    ) == missing_checkout.resolve()
    for meta in (
        {"main_worktree": str(root)},
        {"workdir": "invalid-relative-path"},
        {"remote_url": "https://example.invalid/team/repo"},
        {"project_name": "other"},
        {"workspace_bound": True},
        {"pending_workspace_binding": {"workdir": str(root)}},
    ):
        assert bound_repository_worktree(meta, project, local) is None
    project.top_workdir = None
    assert bound_repository_worktree({}, project, local) is None


@pytest.mark.slow
def test_reference_ignores_inherited_git_location(tmp_path, repo, monkeypatch):
    other = tmp_path / "other"
    _git(tmp_path, "clone", str(repo), str(other))
    _git(other, "config", "user.name", "Artifact Test")
    _git(other, "config", "user.email", "test@example.invalid")
    (other / "docs/迁移 notes.md").write_text("# Other\n", encoding="utf-8")
    _git(other, "commit", "-am", "Change the document in the other repository")
    uri = "spex-repo:/docs/迁移%20notes.md"
    expected = resolve_repo_reference(uri, repo)
    assert resolve_repo_reference(uri, other).content == b"# Other\n"

    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(repo))
    assert resolve_repo_reference(uri, repo) == expected


@pytest.mark.slow
def test_reference_survives_relocation_and_archival(tmp_path, repo):
    uri = "spex-repo:/docs/%E8%BF%81%E7%A7%BB%20notes.md#original"
    original = resolve_repo_reference(uri, repo)
    bundle = tmp_path / "specs/example"
    bundle.mkdir(parents=True)
    (bundle / "spec.md").write_text(uri, encoding="utf-8")
    relocated = tmp_path / "relocated"
    _git(tmp_path, "clone", str(repo), str(relocated))
    archived = move_spec(bundle, tmp_path / "archives")
    reference = (archived / "spec.md").read_text(encoding="utf-8")
    assert resolve_repo_reference(reference, relocated) == original
    assert original.content == b"# Original\n"
    assert original.fragment == "original"


@pytest.mark.slow
def test_reference_reads_pinned_objects_and_rejects_non_files(repo):
    oid = _git(repo, "rev-parse", "HEAD")
    uri = "spex-repo:/docs/迁移%20notes.md"
    (repo / "docs/迁移 notes.md").write_text("# Later\n", encoding="utf-8")
    (repo / "uncommitted.md").write_text("# Uncommitted\n", encoding="utf-8")
    assert resolve_repo_reference(uri, repo).content == b"# Original\n"
    _git(repo, "commit", "-am", "Advance document")
    assert resolve_repo_reference(uri, repo).content == b"# Later\n"
    assert resolve_repo_reference(uri, repo, commit_oid=oid).content == b"# Original\n"
    for path in ("shortcut.md", "docs"):
        with pytest.raises(ArtifactError, match="not a regular file"):
            resolve_repo_reference(f"spex-repo:/{path}", repo)
    legacy_checkout = bound_repository_worktree(
        {}, SimpleNamespace(top_workdir=repo, is_related_to=lambda _meta: True),
        repo / ".spex/specs/legacy",
    )
    with pytest.raises(ArtifactError, match="uncommitted.md.*missing from commit"):
        resolve_repo_reference("spex-repo:/uncommitted.md", legacy_checkout)
    with pytest.raises(ArtifactError, match=f"{'a' * 40}"):
        resolve_repo_reference(uri, repo, commit_oid="a" * 40)
    with pytest.raises(ArtifactError, match="not a Git worktree root"):
        resolve_repo_reference(uri, repo / "docs")
