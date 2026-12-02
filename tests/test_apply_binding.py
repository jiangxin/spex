"""Verify that first-apply resource preparation can safely resume."""

import subprocess

import pytest
from apply_binding import BindingError, plan_branch, prepare_branch

pytestmark = pytest.mark.slow


def git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-b", "main")
    (path / "tracked.txt").write_text("initial\n")
    git(path, "add", "tracked.txt")
    git(path, "-c", "user.name=Test", "-c", "user.email=test@example.org",
        "commit", "-m", "Initial")
    return path


def test_resumes_resource_preparation(repo, tmp_path, monkeypatch):
    branch, commit = plan_branch(["spex/example"], "main", repo)
    checkout = tmp_path / "linked"

    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr("apply_binding.add_worktree", interrupted)
        with pytest.raises(KeyboardInterrupt):
            prepare_branch(repo, branch, commit, "intent", checkout)
    assert git(repo, "rev-parse", branch) == commit
    assert not checkout.exists()

    prepare_branch(repo, branch, commit, "intent", checkout)
    prepare_branch(repo, branch, commit, "intent", checkout)
    assert git(checkout, "branch", "--show-current") == branch
    assert git(repo, "branch", "--show-current") == "main"


def test_does_not_reuse_existing_branch(repo):
    git(repo, "branch", "spex/short")
    branch, commit = plan_branch(["spex/short", "spex/dated"], "main", repo)
    assert branch == "spex/dated"
    git(repo, "branch", branch)

    with pytest.raises(BindingError, match="does not belong"):
        prepare_branch(repo, branch, commit, "intent", None)
    assert git(repo, "branch", "--show-current") == "main"


def test_refuses_partially_checked_out_worktree(repo, tmp_path, monkeypatch):
    branch, commit = plan_branch(["spex/example"], "main", repo)
    checkout = tmp_path / "linked"

    def register_without_checkout(path, branch, *, cwd):
        git(cwd, "worktree", "add", "--no-checkout", str(path), branch)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr("apply_binding.add_worktree", register_without_checkout)
        with pytest.raises(KeyboardInterrupt):
            prepare_branch(repo, branch, commit, "intent", checkout)

    assert git(checkout, "rev-parse", "HEAD") == commit
    assert not (checkout / "tracked.txt").exists()
    with pytest.raises(BindingError, match="does not match the planned commit"):
        prepare_branch(repo, branch, commit, "intent", checkout)
    assert not (checkout / "tracked.txt").exists()


def test_prepares_in_place_and_rejects_wrong_intent(repo):
    branch, commit = plan_branch(["spex/example"], "main", repo)
    prepare_branch(repo, branch, commit, "intent", None)
    prepare_branch(repo, branch, commit, "intent", None)
    assert git(repo, "branch", "--show-current") == branch

    with pytest.raises(BindingError, match="does not belong"):
        prepare_branch(repo, branch, commit, "another-intent", None)


def test_refuses_reuse_of_unrelated_path(repo, tmp_path):
    branch, commit = plan_branch(["spex/example"], "main", repo)
    checkout = tmp_path / "existing"
    checkout.mkdir()
    (checkout / "keep").write_text("unrelated\n")

    with pytest.raises(BindingError, match="already exists"):
        prepare_branch(repo, branch, commit, "intent", checkout)
    assert (checkout / "keep").read_text() == "unrelated\n"


def test_missing_base_is_rejected_before_git_changes(repo):
    with pytest.raises(BindingError, match="Cannot resolve apply base"):
        plan_branch(["spex/example"], "missing", repo)
    assert not git(repo, "branch", "--list", "spex/*")
