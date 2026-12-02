"""Verify that first-apply resource preparation can safely resume."""

import io
import json
import subprocess
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from apply_binding import BindingError, plan_branch, prepare_branch
from apply_helper import _do_verify_handoff, _ensure_branch, _prepare_workspace
from common import SpecMeta, atomic_write_json, load_meta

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


def test_general_handoff_uses_legacy_session_checkout(repo, tmp_path, monkeypatch, capsys):
    checkout = tmp_path / "linked"
    git(repo, "worktree", "add", "-b", "execution", str(checkout))
    git(checkout, "-c", "user.name=Test", "-c", "user.email=test@example.org",
        "commit", "--allow-empty", "-m", "Execution commit")
    root = checkout / "spex"
    spec = root / "specs" / "guide"
    spec.mkdir(parents=True)
    atomic_write_json(spec / "meta.json", {
        "workdir": str(repo), "task_mode": "general", "spex_branch": "execution",
    })
    atomic_write_json(spec / "todo.json", [{
        "id": 1, "name": "Write guide", "details": "", "completed_at": "",
        "commit_title": "", "skip_commit": True,
    }])
    active = {"git": {"worktree": str(checkout)}, "spex_root": str(root)}
    ctx = SimpleNamespace(top_workdir=repo, cwd=repo, spex_root=tmp_path / "other")
    monkeypatch.setattr("common.resolve_spec_dir", lambda name: spec)
    monkeypatch.setattr("config.get_project_context", lambda: ctx)
    monkeypatch.setattr("apply_helper.guard_apply", lambda path: nullcontext(active))
    monkeypatch.setattr("apply_helper.verify_task", lambda *_: None)
    evidence = [{
        "kind": "inspection", "criterion": "Guide checked",
        "location": "guide.md", "observation": "Guide exists",
    }]
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(evidence)))

    head = git(checkout, "rev-parse", "HEAD")
    _do_verify_handoff(SimpleNamespace(name=spec.name, id=1, head=head))

    assert json.loads(capsys.readouterr().out)["task_id"] == 1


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


def test_binding_retries_in_original_workspace(repo, tmp_path, monkeypatch):
    from config import get_project_context

    spec = tmp_path / "spec"
    spec.mkdir()
    path = spec / "meta.json"
    atomic_write_json(path, SpecMeta(name="example", branch="main").to_dict())
    ctx = get_project_context(repo)
    args = SimpleNamespace(
        worktree=False, worktree_if_unbound=False, confirm_project_mismatch=False,
    )

    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr("apply_binding.switch_branch", interrupt)
        with pytest.raises(KeyboardInterrupt):
            _prepare_workspace(spec, load_meta(spec), ctx, args)

    saved = load_meta(spec)
    assert not saved.workdir
    assert saved.extras["pending_workspace_binding"]["branch"] == "spex/example"
    other = get_project_context(tmp_path)
    args.worktree = True
    with pytest.raises(BindingError, match="pending in-place"):
        _prepare_workspace(spec, saved, other, args)
    args.worktree = False
    args.worktree_if_unbound = True
    _prepare_workspace(spec, saved, other, args)
    saved = load_meta(spec)
    assert saved.workdir == saved.main_worktree == str(repo)
    assert saved.extras["workspace_bound"]
    assert "pending_workspace_binding" not in saved.extras
    assert git(repo, "branch", "--show-current") == "spex/example"

    repo.rename(tmp_path / "moved")
    with pytest.raises(BindingError, match="is unavailable"):
        _prepare_workspace(spec, saved, other, args)


def test_refuses_reuse_of_unrelated_path(repo, tmp_path):
    branch, commit = plan_branch(["spex/example"], "main", repo)
    checkout = tmp_path / "existing"
    checkout.mkdir()
    (checkout / "keep").write_text("unrelated\n")

    with pytest.raises(BindingError, match="already exists"):
        prepare_branch(repo, branch, commit, "intent", checkout)
    assert (checkout / "keep").read_text() == "unrelated\n"


@pytest.mark.parametrize("managed", [False, True])
def test_bound_branch_mode_ignores_caller_config(repo, tmp_path, managed):
    from config import get_project_context

    spec = tmp_path / "spec"
    spec.mkdir()
    path = spec / "meta.json"
    atomic_write_json(path, SpecMeta(name="example", branch="main").to_dict())
    ctx = get_project_context(repo)
    ctx.config["branch_management"] = managed
    args = SimpleNamespace(
        worktree=False, worktree_if_unbound=False, confirm_project_mismatch=False,
    )
    _prepare_workspace(spec, load_meta(spec), ctx, args)
    original_metadata = path.read_bytes()
    branch = "spex/example" if managed else "main"

    caller = SimpleNamespace(top_workdir=tmp_path, config={"branch_management": not managed})
    args.worktree_if_unbound = True
    for reapply in (_prepare_workspace, _ensure_branch):
        git(repo, "switch", "main")
        if reapply is _prepare_workspace:
            reapply(spec, load_meta(spec), caller, args)
        else:
            reapply(spec, caller)
        assert git(repo, "branch", "--show-current") == branch
        assert path.read_bytes() == original_metadata


def test_batch_worktree_option_binds_an_unbound_spec(repo, tmp_path, monkeypatch):
    from config import get_project_context

    monkeypatch.setattr("worktree.worktree_root", lambda: tmp_path / "worktrees")
    spec = tmp_path / "new-spec"
    spec.mkdir()
    atomic_write_json(spec / "meta.json", SpecMeta(name="example", branch="main").to_dict())
    args = SimpleNamespace(worktree=False, worktree_if_unbound=True, confirm_project_mismatch=False)
    _prepare_workspace(spec, load_meta(spec), get_project_context(repo), args)
    meta = load_meta(spec)
    assert meta.spex_worktree
    assert "use_git_worktree" not in meta.to_dict()
    assert git(meta.spex_worktree, "branch", "--show-current") == meta.spex_branch
    assert git(repo, "branch", "--show-current") == "main"


def test_missing_base_is_rejected_before_git_changes(repo):
    with pytest.raises(BindingError, match="Cannot resolve apply base"):
        plan_branch(["spex/example"], "missing", repo)
    assert not git(repo, "branch", "--list", "spex/*")


def test_create_and_apply_across_checkouts(repo, tmp_path):
    from config import get_project_context
    from create_helper import _write_meta
    from repo_artifacts import bound_repository_worktree, resolve_repo_reference

    checkout = tmp_path / "other-checkout"
    git(tmp_path, "clone", str(repo), str(checkout))
    git(repo, "remote", "add", "origin", "https://example.org/group/repo.git")
    git(checkout, "remote", "set-url", "origin", "git@example.org:group/repo.git")
    creator = get_project_context(repo)
    target = get_project_context(checkout)
    spec = tmp_path / "cross-checkout"
    spec.mkdir()
    (spec / "spec.md").write_text("# Cross-checkout spec\n")
    meta = _write_meta(spec, creator, "spec requirement", "2026-12-02")
    assert meta.project_name == "group/repo"
    assert not {"workdir", "main_worktree", "use_git_worktree"} & meta.to_dict().keys()
    assert bound_repository_worktree(meta.to_dict(), creator) == repo
    source = bound_repository_worktree(meta.to_dict(), target)
    assert resolve_repo_reference("spex-repo:/tracked.txt", source).content == b"initial\n"

    args = SimpleNamespace(
        worktree=False, worktree_if_unbound=False, confirm_project_mismatch=False,
    )
    _prepare_workspace(spec, load_meta(spec), target, args)
    bound = load_meta(spec)
    assert bound.workdir == bound.main_worktree == str(checkout)
    _prepare_workspace(spec, bound, creator, args)
    assert load_meta(spec).to_dict() == bound.to_dict()
    assert git(repo, "branch", "--show-current") == "main"
