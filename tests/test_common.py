import json
import logging
import re
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from common import (
    ICON_ARCHIVED,
    ICON_COMPLETED,
    ICON_IN_PROGRESS,
    Spec,
    SpecMeta,
    _create_default_toml,
    _resolve_template_roots,
    clear_spex_root_cache,
    format_spec,
    format_spec_metadata,
    format_step_status,
    get_archives_dir,
    get_spec_description,
    get_specs_dir,
    get_spex_root,
    get_spex_roots,
    get_spex_tomls,
    get_template,
    load_meta,
    local_iso_timestamp,
    normalize_prompt_entry,
    parse_front_matter_description,
    resolve_spec_dir,
    wrap_text,
)

# Import at module scope: the autouse conftest fixture patches
# init._install_cli before test bodies run, so tests that exercise the
# real install logic must capture it here.
from init import _install_cli as real_install_cli


def _init_git_repo(path):
    subprocess.run(["git", "init", str(path)], capture_output=True, check=True)


@pytest.fixture(autouse=True)
def _clear_cache():
    clear_spex_root_cache()
    yield


@pytest.mark.slow
def test_default_uses_cwd(monkeypatch, tmp_path):
    repo = tmp_path / "my-app"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / ".spex.toml").write_text(
        '[spex]\ninherit_config = false\nspex_root = ".spex"\n', encoding="utf-8"
    )
    monkeypatch.chdir(repo)

    result = get_spex_root()
    assert result == str(repo / ".spex")


@pytest.mark.slow
def test_custom_workdir(tmp_path):
    repo = tmp_path / "project-x"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / ".spex.toml").write_text(
        '[spex]\ninherit_config = false\nspex_root = ".spex"\n', encoding="utf-8"
    )

    result = get_spex_root(str(repo))
    assert result == str(repo / ".spex")


@pytest.mark.slow
def test_subdirectory_resolves_to_repo_root(tmp_path):
    repo = tmp_path / "my-app"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / ".spex.toml").write_text(
        '[spex]\ninherit_config = false\nspex_root = ".spex"\n', encoding="utf-8"
    )
    subdir = repo / "src" / "lib"
    subdir.mkdir(parents=True)

    result = get_spex_root(str(subdir))
    assert result == str(repo / ".spex")


def test_not_a_git_repo(monkeypatch, tmp_path):
    workdir = tmp_path / "no-repo"
    workdir.mkdir()
    (workdir / ".spex.toml").write_text(
        '[spex]\ninherit_config = false\nspex_root = ".spex"\n', encoding="utf-8"
    )
    monkeypatch.chdir(workdir)

    result = get_spex_root(str(workdir))
    assert result == str((workdir / ".spex").resolve())


def test_require_git_raises_outside_repo(monkeypatch, tmp_path):
    workdir = tmp_path / "no-repo"
    workdir.mkdir()
    (workdir / ".spex.toml").write_text(
        '[spex]\ninherit_config = false\nspex_root = ".spex"\n', encoding="utf-8"
    )

    with pytest.raises(RuntimeError, match="Not inside a git repository"):
        get_spex_root(str(workdir), require_git=True)


@pytest.mark.slow
def test_require_git_ok_inside_repo(monkeypatch, tmp_path):
    repo = tmp_path / "my-app"
    repo.mkdir()
    _init_git_repo(repo)
    custom_path = tmp_path / "my-specs"
    (repo / ".spex.toml").write_text(
        f'[spex]\ninherit_config = false\nspex_root = "{custom_path}"\n', encoding="utf-8"
    )

    result = get_spex_root(str(repo), require_git=True)
    assert result == str(custom_path.resolve())


@pytest.mark.slow
def test_naming_convention(tmp_path):
    repo = tmp_path / "hello-world"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / ".spex.toml").write_text(
        '[spex]\ninherit_config = false\nspex_root = ".spex"\n', encoding="utf-8"
    )

    result = get_spex_root(str(repo))
    spec_path = Path(result)

    assert spec_path.parent == repo
    assert spec_path.name == ".spex"


@pytest.mark.slow
def test_specs_dir(tmp_path):
    repo = tmp_path / "my-app"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / ".spex.toml").write_text(
        '[spex]\ninherit_config = false\nspex_root = ".spex"\n', encoding="utf-8"
    )

    result = get_specs_dir(str(repo))
    assert result == repo / ".spex" / "specs"


@pytest.mark.slow
def test_archives_dir(tmp_path):
    repo = tmp_path / "my-app"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / ".spex.toml").write_text(
        '[spex]\ninherit_config = false\nspex_root = ".spex"\n', encoding="utf-8"
    )

    result = get_archives_dir(str(repo))
    assert result == repo / ".spex" / "archives"


def test_local_iso_timestamp_format():
    ts = local_iso_timestamp()
    pattern = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$"
    assert re.match(pattern, ts), f"Unexpected format: {ts}"


@pytest.mark.slow
def test_toml_relative_path_in_repo(tmp_path):
    repo = tmp_path / "my-app"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / ".spex.toml").write_text(
        '[spex]\ninherit_config = false\nspex_root = "shared/specs"\n', encoding="utf-8"
    )

    result = get_spex_root(str(repo))
    assert result == str(repo / "shared" / "specs")


@pytest.mark.slow
def test_repo_toml_takes_priority(monkeypatch, tmp_path):
    repo = tmp_path / "my-app"
    repo.mkdir()
    _init_git_repo(repo)
    custom_path = tmp_path / "from-repo-yaml"
    # Write repo-level .spex.toml
    (repo / ".spex.toml").write_text(
        f'[spex]\ninherit_config = false\nspex_root = "{custom_path}"\n', encoding="utf-8"
    )
    # Write home-level ~/.spex.toml (should be lower priority)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".spex.toml").write_text(
        '[spex]\ninherit_config = false\nspex_root = "/should/not/use"\n', encoding="utf-8"
    )

    result = get_spex_root(str(repo))
    assert result == str(custom_path.resolve())


@pytest.mark.slow
def test_default_fallback_when_no_config(monkeypatch, tmp_path):
    fakehome = tmp_path / "fakehome"
    fakehome.mkdir()
    monkeypatch.setattr("config.Path.home", lambda: fakehome)
    monkeypatch.setattr("common.Path.home", lambda: fakehome)
    repo = tmp_path / "my-app"
    repo.mkdir()
    _init_git_repo(repo)

    result = get_spex_root(str(repo))
    assert result == str((fakehome / ".spex").resolve())
    assert (fakehome / ".spex.toml").exists()


@pytest.mark.slow
def test_default_creates_specs_dir(tmp_path):
    repo = tmp_path / "my-app"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / ".spex.toml").write_text(
        '[spex]\ninherit_config = false\nspex_root = ".spex"\n', encoding="utf-8"
    )

    specs_dir = repo / ".spex"
    assert not specs_dir.exists()

    get_spex_root(str(repo))
    assert specs_dir.is_dir()


@pytest.mark.slow
def test_default_creates_internal_gitignore(tmp_path):
    repo = tmp_path / "my-app"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / ".spex.toml").write_text(
        '[spex]\ninherit_config = false\nspex_root = ".spex"\n', encoding="utf-8"
    )

    get_spex_root(str(repo))

    spex_dir = repo / ".spex"
    gitignore = spex_dir / ".gitignore"
    assert gitignore.exists()
    content = gitignore.read_text()
    assert "/specs/" in content
    assert "/archives/" in content
    assert "/sessions/" in content


@pytest.mark.slow
def test_xdg_config_fallback(monkeypatch, tmp_path):
    repo = tmp_path / "my-app"
    repo.mkdir()
    _init_git_repo(repo)
    custom_path = tmp_path / "from-user"
    # No repo-level .spex.toml; use ~/.spex.toml as fallback
    (tmp_path / ".spex.toml").write_text(
        f'[spex]\ninherit_config = false\nspex_root = "{custom_path}"\n', encoding="utf-8"
    )
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    result = get_spex_root(str(repo))
    assert result == str(custom_path.resolve())


@pytest.mark.slow
def test_home_toml_fallback(monkeypatch, tmp_path):
    repo = tmp_path / "my-app"
    repo.mkdir()
    _init_git_repo(repo)
    custom_path = tmp_path / "from-home"
    # No repo-level config; use ~/.spex.toml as fallback
    (tmp_path / ".spex.toml").write_text(
        f'[spex]\ninherit_config = false\nspex_root = "{custom_path}"\n', encoding="utf-8"
    )
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    result = get_spex_root(str(repo))
    assert result == str(custom_path.resolve())


@pytest.mark.slow
def test_toml_auto_initializes(tmp_path):
    repo = tmp_path / "my-app"
    repo.mkdir()
    _init_git_repo(repo)
    custom_path = tmp_path / "custom-spex"
    (repo / ".spex.toml").write_text(
        f'[spex]\ninherit_config = false\nspex_root = "{custom_path}"\n', encoding="utf-8"
    )

    result = get_spex_root(str(repo))
    assert result == str(custom_path.resolve())
    assert (custom_path / "specs").is_dir()
    assert (custom_path / "archives").is_dir()


@pytest.mark.slow
def test_toml_missing_key_skipped(monkeypatch, tmp_path):
    monkeypatch.setattr("config.Path.home", lambda: tmp_path / "fakehome")
    repo = tmp_path / "my-app"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / ".spex.toml").write_text(
        'other_key = "some_value"\n', encoding="utf-8"
    )

    result = get_spex_root(str(repo))
    assert result == str((tmp_path / "fakehome" / ".spex").resolve())


class TestCreateDefaultToml:
    def test_creates_when_missing(self, monkeypatch, tmp_path):
        fakehome = tmp_path / "fakehome"
        fakehome.mkdir()
        monkeypatch.setattr("common.Path.home", lambda: fakehome)
        monkeypatch.setattr("config.Path.home", lambda: fakehome)
        install = MagicMock()
        monkeypatch.setattr("init._install_cli", install)

        assert _create_default_toml() == "created"
        content = (fakehome / ".spex.toml").read_text()
        assert "[spex]" in content
        assert "# debug = false" in content
        install.assert_called_once()

    def test_skips_cli_install_when_toml_exists(self, monkeypatch, tmp_path):
        fakehome = tmp_path / "fakehome"
        fakehome.mkdir()
        monkeypatch.setattr("common.Path.home", lambda: fakehome)
        monkeypatch.setattr("config.Path.home", lambda: fakehome)
        (fakehome / ".spex.toml").write_text("[spex]\n", encoding="utf-8")
        install = MagicMock()
        monkeypatch.setattr("init._install_cli", install)

        assert _create_default_toml() in ("updated", "unchanged")
        install.assert_not_called()

    def test_upgrades_existing_without_wipe(self, monkeypatch, tmp_path):
        fakehome = tmp_path / "fakehome"
        fakehome.mkdir()
        monkeypatch.setattr("common.Path.home", lambda: fakehome)
        monkeypatch.setattr("config.Path.home", lambda: fakehome)
        toml_path = fakehome / ".spex.toml"
        toml_path.write_text(
            '[spex]\nspex_root = "/keep"\ndebug = true\nextra = 1\n',
            encoding="utf-8",
        )

        assert _create_default_toml() == "updated"
        content = toml_path.read_text()
        assert 'spex_root = "/keep"' in content
        assert "debug = true" in content
        assert "extra = 1" in content
        assert "# branch_management = true" in content


class TestEnsureCliInstalled:
    """The CLI install hook fires only on first-time toml creation."""

    def _fake_home(self, monkeypatch, tmp_path):
        fakehome = tmp_path / "fakehome"
        fakehome.mkdir()
        monkeypatch.setattr("common.Path.home", lambda: fakehome)
        monkeypatch.setattr("config.Path.home", lambda: fakehome)
        return fakehome

    def test_installs_symlink_and_warns_when_off_path(
        self, monkeypatch, tmp_path, caplog
    ):
        fakehome = self._fake_home(monkeypatch, tmp_path)
        monkeypatch.setattr("init._install_cli", real_install_cli)
        monkeypatch.setattr("shutil.which", lambda name: None)

        with caplog.at_level(logging.WARNING, logger="spex"):
            assert _create_default_toml() == "created"

        link = fakehome / ".local" / "bin" / "spex"
        assert link.is_symlink()
        scripts_spex = (
            Path(__file__).resolve().parent.parent
            / "skills" / "spex" / "scripts" / "spex"
        )
        assert link.resolve() == scripts_spex
        assert "not found on PATH" in caplog.text

    def test_no_warning_when_already_on_path(
        self, monkeypatch, tmp_path, caplog
    ):
        fakehome = self._fake_home(monkeypatch, tmp_path)
        monkeypatch.setattr("init._install_cli", real_install_cli)
        monkeypatch.setattr(
            "shutil.which",
            lambda name: str(fakehome / ".local" / "bin" / name),
        )

        with caplog.at_level(logging.WARNING, logger="spex"):
            assert _create_default_toml() == "created"

        assert (fakehome / ".local" / "bin" / "spex").is_symlink()
        assert "not found on PATH" not in caplog.text

    def test_install_failure_never_blocks_creation(
        self, monkeypatch, tmp_path, caplog
    ):
        fakehome = self._fake_home(monkeypatch, tmp_path)

        def boom(**kwargs):
            raise RuntimeError("no network")

        monkeypatch.setattr("init._install_cli", boom)

        with caplog.at_level(logging.WARNING, logger="spex"):
            assert _create_default_toml() == "created"

        assert (fakehome / ".spex.toml").is_file()
        assert "could not install spex CLI" in caplog.text


    @pytest.mark.parametrize("kind", ["file", "foreign_link", "dangling", "correct_link"])
    def test_auto_install_preserves_existing_target(self, monkeypatch, tmp_path, kind):
        fakehome = self._fake_home(monkeypatch, tmp_path)
        monkeypatch.setattr("init._install_cli", real_install_cli)
        monkeypatch.setattr("shutil.which", lambda *a: None)
        target = fakehome / ".local/bin/spex"
        target.parent.mkdir(parents=True)
        if kind == "file":
            target.write_text("custom launcher")
        else:
            source = tmp_path / "other-cli"
            if kind == "correct_link":
                source = Path(__file__).resolve().parents[1] / "skills/spex/scripts/spex"
            elif kind == "foreign_link":
                source.write_text("another installation")
            target.symlink_to(source)
        before = target.lstat()
        original = target.readlink() if target.is_symlink() else target.read_bytes()
        assert _create_default_toml() == "created"
        assert target.lstat().st_ino == before.st_ino
        assert (target.readlink() if target.is_symlink() else target.read_bytes()) == original

    def test_auto_install_preserves_other_path_installation(self, monkeypatch, tmp_path):
        fakehome = self._fake_home(monkeypatch, tmp_path)
        executable = tmp_path / "other-spex"
        executable.write_text("existing installation")
        monkeypatch.setattr("init._install_cli", real_install_cli)
        monkeypatch.setattr("shutil.which", lambda *a: str(executable))
        assert _create_default_toml() == "created"
        assert not (fakehome / ".local/bin/spex").exists()
        assert executable.read_text() == "existing installation"

    def test_auto_install_does_not_clobber_a_racing_creator(self, monkeypatch, tmp_path):
        fakehome = self._fake_home(monkeypatch, tmp_path)
        monkeypatch.setattr("init._install_cli", real_install_cli)
        monkeypatch.setattr("shutil.which", lambda *a: None)

        def raced(path, *args, **kwargs):
            path.write_text("concurrent launcher")
            raise FileExistsError("created concurrently")

        monkeypatch.setattr(Path, "symlink_to", raced)
        assert _create_default_toml() == "created"
        assert (fakehome / ".local/bin/spex").read_text() == "concurrent launcher"


@pytest.mark.slow
def test_auto_init_creates_home_toml(monkeypatch, tmp_path):
    """get_spex_root creates ~/.spex.toml when no config exists."""
    fakehome = tmp_path / "fakehome"
    fakehome.mkdir()
    monkeypatch.setattr("config.Path.home", lambda: fakehome)
    monkeypatch.setattr("common.Path.home", lambda: fakehome)
    repo = tmp_path / "my-app"
    repo.mkdir()
    _init_git_repo(repo)

    toml_path = fakehome / ".spex.toml"
    assert not toml_path.exists()

    get_spex_root(str(repo))

    assert toml_path.exists()
    assert "spex_root" in toml_path.read_text()


@pytest.mark.slow
def test_auto_init_skips_toml_when_exists(monkeypatch, tmp_path):
    """get_spex_root does not overwrite existing .spex.toml."""
    repo = tmp_path / "my-app"
    repo.mkdir()
    _init_git_repo(repo)
    (repo / ".spex.toml").write_text(
        '[spex]\ninherit_config = false\nspex_root = ".spex"\n', encoding="utf-8"
    )

    get_spex_root(str(repo))

    assert (repo / ".spex.toml").read_text() == (
        '[spex]\ninherit_config = false\nspex_root = ".spex"\n'
    )


class TestResolveSpecDir:
    def test_exact_match(self, tmp_path):
        specs = tmp_path / "specs"
        specs.mkdir()
        spec = specs / "2026-01-01-my-topic"
        spec.mkdir()
        result = resolve_spec_dir("2026-01-01-my-topic", specs_dir=specs)
        assert result == spec

    def test_fuzzy_match(self, tmp_path):
        specs = tmp_path / "specs"
        specs.mkdir()
        spec = specs / "2026-01-01-10-00-my-topic"
        spec.mkdir()
        result = resolve_spec_dir("my-topic", specs_dir=specs)
        assert result == spec

    def test_ambiguous_match(self, tmp_path):
        specs = tmp_path / "specs"
        specs.mkdir()
        (specs / "2026-01-01-my-topic-a").mkdir()
        (specs / "2026-01-02-my-topic-b").mkdir()
        with pytest.raises(SystemExit) as exc_info:
            resolve_spec_dir("my-topic", specs_dir=specs)
        assert exc_info.value.code == 1

    def test_not_found(self, tmp_path):
        specs = tmp_path / "specs"
        specs.mkdir()
        with pytest.raises(SystemExit) as exc_info:
            resolve_spec_dir("nonexistent", specs_dir=specs)
        assert exc_info.value.code == 1


@pytest.mark.slow
class TestLinkedWorktreeResolution:
    """Verify specs resolve to main worktree's .spex/ from a linked worktree."""

    @pytest.fixture()
    def linked_repo(self, tmp_path, git_test_identity):
        """Create a git repo with a linked worktree and a spec in .spex/specs/."""
        main = tmp_path / "main"
        main.mkdir()
        subprocess.run(
            ["git", "init", str(main)], capture_output=True, check=True,
        )
        subprocess.run(
            ["git", "-C", str(main), "commit",
             "--allow-empty", "-m", "init"],
            capture_output=True, check=True,
        )

        toml = main / ".spex.toml"
        toml.write_text('[spex]\ninherit_config = false\nspex_root = ".spex"\n', encoding="utf-8")
        specs = main / ".spex" / "specs"
        specs.mkdir(parents=True)
        spec = specs / "2026-01-15-10-00-my-feature"
        spec.mkdir()
        meta = SpecMeta(
            name="my-feature",
            workdir=str(main),
            main_worktree=str(main),
        )
        (spec / "meta.json").write_text(
            json.dumps(meta.to_dict(), indent=2), encoding="utf-8",
        )

        linked = tmp_path / "linked"
        subprocess.run(
            ["git", "-C", str(main), "worktree", "add",
             str(linked), "-b", "feature"],
            capture_output=True, check=True,
        )

        clear_spex_root_cache()
        return main, linked, spec

    def test_get_spex_root_from_linked(self, linked_repo, monkeypatch):
        main, linked, _ = linked_repo
        monkeypatch.chdir(linked)

        result = get_spex_root()

        assert result == str(main / ".spex")

    def test_get_specs_dir_from_linked(self, linked_repo, monkeypatch):
        main, linked, _ = linked_repo
        monkeypatch.chdir(linked)

        result = get_specs_dir()

        assert result == main / ".spex" / "specs"

    def test_get_specs_dir_no_args_same_as_explicit(self, linked_repo, monkeypatch):
        """get_specs_dir() and get_specs_dir(top_workdir) return the same path."""
        main, linked, _ = linked_repo
        monkeypatch.chdir(linked)

        no_args = get_specs_dir()
        clear_spex_root_cache()
        explicit = get_specs_dir(str(linked))

        assert no_args == explicit
        assert no_args == main / ".spex" / "specs"

    def test_resolve_spec_dir_from_linked(self, linked_repo, monkeypatch):
        main, linked, spec = linked_repo
        monkeypatch.chdir(linked)

        result = resolve_spec_dir("my-feature")

        assert result == spec

    def test_get_archives_dir_from_linked(self, linked_repo, monkeypatch):
        main, linked, _ = linked_repo
        monkeypatch.chdir(linked)

        result = get_archives_dir()

        assert result == main / ".spex" / "archives"

    def test_subdir_of_linked_worktree(self, linked_repo, monkeypatch):
        """Running from a subdirectory of the linked worktree still works."""
        main, linked, spec = linked_repo
        subdir = linked / "src" / "lib"
        subdir.mkdir(parents=True)
        monkeypatch.chdir(subdir)

        assert get_specs_dir() == main / ".spex" / "specs"
        clear_spex_root_cache()
        assert resolve_spec_dir("my-feature") == spec


@pytest.mark.usefixtures("isolated_home")
class TestGetTemplate:
    @pytest.fixture(autouse=True)
    def isolated_skill_templates(self, monkeypatch, tmp_path):
        skill_path = tmp_path / "skill"
        (skill_path / "templates").mkdir(parents=True)
        monkeypatch.setattr("common._get_skill_path", lambda: skill_path)

    def test_get_template_generic(self, monkeypatch, tmp_path):
        """get_template works with any template name."""
        from unittest.mock import patch

        from common import (
            EXAMPLES_TEMPLATE_DIR,
            TEMPLATE_DIR,
            _get_skill_path,
            clear_spex_root_cache,
        )
        from config import ProjectContext

        clear_spex_root_cache()

        skill_path = _get_skill_path()
        test_template = skill_path / TEMPLATE_DIR / "test-tpl.md"
        test_template.write_text('---\nversion: "1.0.0"\n---\n\n# Test TPL')

        ctx = ProjectContext(
            cwd=tmp_path,
            top_workdir=tmp_path,
            main_worktree=tmp_path,
            remote_url="",
            branch="",
            user_name="",
            user_email="",
            spex_tomls=[],
            config={},
            spex_root=str(tmp_path),
            spex_roots=[str(tmp_path)],
        )
        try:
            with patch("common.get_project_storage", return_value=ctx):
                result = get_template("test-tpl.md")
            assert "# Test TPL" in result
            assert "---" in result
            synced = tmp_path / TEMPLATE_DIR / EXAMPLES_TEMPLATE_DIR / "test-tpl.md"
            assert synced.exists()
        finally:
            test_template.unlink()

    def test_resolve_template_roots_order(self, monkeypatch, tmp_path):
        """Only the selected root and built-in template directory are searched."""
        from unittest.mock import patch

        from common import TEMPLATE_DIR, _get_skill_path
        from config import ProjectContext

        clear_spex_root_cache()

        ctx = ProjectContext(
            cwd=tmp_path,
            top_workdir=tmp_path,
            main_worktree=tmp_path,
            remote_url="",
            branch="",
            user_name="",
            user_email="",
            spex_tomls=[],
            config={},
            spex_root=str(tmp_path),
            spex_roots=[str(tmp_path), str(tmp_path.parent)],
        )
        with patch("common.get_project_storage", return_value=ctx):
            roots = _resolve_template_roots()

        assert len(roots) == 2
        assert roots[0] == Path(str(tmp_path)) / TEMPLATE_DIR
        assert roots[-1] == _get_skill_path() / TEMPLATE_DIR

    def test_get_template_spex_root_wins(self, monkeypatch, tmp_path):
        """spex_root template takes priority over skill_path."""
        from unittest.mock import patch

        from common import TEMPLATE_DIR, _get_skill_path
        from config import ProjectContext

        clear_spex_root_cache()

        # Place different content at two levels
        (tmp_path / TEMPLATE_DIR).mkdir(parents=True, exist_ok=True)
        (tmp_path / TEMPLATE_DIR / "prio-tpl.md").write_text("spex_root content")

        skill_path = _get_skill_path()
        (skill_path / TEMPLATE_DIR / "prio-tpl.md").write_text("skill content")

        ctx = ProjectContext(
            cwd=tmp_path,
            top_workdir=tmp_path,
            main_worktree=tmp_path,
            remote_url="",
            branch="",
            user_name="",
            user_email="",
            spex_tomls=[],
            config={},
            spex_root=str(tmp_path),
            spex_roots=[str(tmp_path)],
        )
        with patch("common.get_project_storage", return_value=ctx):
            result = get_template("prio-tpl.md")
        assert result == "spex_root content"

        # Clean up
        (tmp_path / TEMPLATE_DIR / "prio-tpl.md").unlink()
        (skill_path / TEMPLATE_DIR / "prio-tpl.md").unlink()

    def test_get_template_skill_fallback(self, tmp_path):
        """Skill template used when spex_root templates/ has no match."""
        from unittest.mock import patch

        from common import TEMPLATE_DIR, _get_skill_path
        from config import ProjectContext

        clear_spex_root_cache()

        skill_path = _get_skill_path()
        test_src = skill_path / TEMPLATE_DIR / "fallback-tpl.md"
        test_src.write_text("skill fallback content")

        ctx = ProjectContext(
            cwd=tmp_path,
            top_workdir=tmp_path,
            main_worktree=tmp_path,
            remote_url="",
            branch="",
            user_name="",
            user_email="",
            spex_tomls=[],
            config={},
            spex_root=str(tmp_path),
            spex_roots=[str(tmp_path)],
        )
        try:
            with patch("common.get_project_storage", return_value=ctx):
                result = get_template("fallback-tpl.md")
            assert result == "skill fallback content"
        finally:
            test_src.unlink()

    def test_get_template_raises_when_missing(self, tmp_path):
        """FileNotFoundError raised when template not found in any root."""
        from unittest.mock import patch

        from common import TEMPLATE_DIR, _get_skill_path
        from config import ProjectContext

        clear_spex_root_cache()

        skill_path = _get_skill_path()
        unlikely = "__nonexistent-template-xyz__"

        ctx = ProjectContext(
            cwd=tmp_path,
            top_workdir=tmp_path,
            main_worktree=tmp_path,
            remote_url="",
            branch="",
            user_name="",
            user_email="",
            spex_tomls=[],
            config={},
            spex_root=str(tmp_path),
            spex_roots=[str(tmp_path)],
        )
        with patch("common.get_project_storage", return_value=ctx):
            with pytest.raises(FileNotFoundError, match=unlikely):
                get_template(f"{unlikely}.md")

        if (skill_path / TEMPLATE_DIR / f"{unlikely}.md").exists():
            (skill_path / TEMPLATE_DIR / f"{unlikely}.md").unlink()


class TestParseFrontMatterDescription:
    def test_single_line(self):
        content = '---\nversion: "0.0.1"\ndescription: A simple description\n---\n\n# Body'
        assert parse_front_matter_description(content) == "A simple description"

    def test_quoted_description(self):
        content = '---\ndescription: "Quoted description text"\n---\n\n# Body'
        assert parse_front_matter_description(content) == "Quoted description text"

    def test_single_quoted(self):
        content = "---\ndescription: 'Single quoted'\n---\n\n# Body"
        assert parse_front_matter_description(content) == "Single quoted"

    def test_block_scalar_pipe(self):
        content = (
            '---\nversion: "0.0.1"\ndescription: |\n'
            "  Line one of description\n"
            "  Line two of description\n"
            "---\n\n# Body"
        )
        result = parse_front_matter_description(content)
        assert result == "Line one of description Line two of description"

    def test_block_scalar_gt(self):
        content = (
            "---\ndescription: >\n"
            "  Folded line one\n"
            "  Folded line two\n"
            "---\n\n# Body"
        )
        result = parse_front_matter_description(content)
        assert result == "Folded line one Folded line two"

    def test_no_description_field(self):
        content = '---\nversion: "0.0.1"\n---\n\n# Body'
        assert parse_front_matter_description(content) == ""

    def test_no_front_matter(self):
        content = "# Just a heading\n\nSome text."
        assert parse_front_matter_description(content) == ""

    def test_block_scalar_stops_at_next_key(self):
        content = (
            "---\ndescription: |\n"
            "  Multi-line desc\n"
            "version: 1.0\n"
            "---\n\n# Body"
        )
        result = parse_front_matter_description(content)
        assert result == "Multi-line desc"


class TestGetSpecDescription:
    def test_reads_spec_md(self, tmp_path):
        spec = tmp_path / "spec.md"
        spec.write_text(
            '---\ndescription: "From spec file"\n---\n\n# Spec',
            encoding="utf-8",
        )
        assert get_spec_description(tmp_path) == "From spec file"

    def test_missing_spec_returns_empty(self, tmp_path):
        assert get_spec_description(tmp_path) == ""

    def test_no_description_returns_empty(self, tmp_path):
        spec = tmp_path / "spec.md"
        spec.write_text('---\nversion: "0.0.1"\n---\n\n# Spec', encoding="utf-8")
        assert get_spec_description(tmp_path) == ""


class TestFormatSpec:
    @staticmethod
    def _write_meta(spec_dir):
        (spec_dir / "meta.json").write_text(
            '{"name":"t","workdir":"","prompts":[]}', encoding="utf-8",
        )

    def test_verbose_0_header_only(self, tmp_path):
        spec_dir = tmp_path / "my-feature"
        spec_dir.mkdir()
        self._write_meta(spec_dir)
        out = format_spec(spec_dir, verbose=0)
        assert out.startswith("🔧 (0/0) my-feature")
        assert len(out.splitlines()) == 1

    def test_verbose_1_with_description(self, tmp_path):
        spec_dir = tmp_path / "my-feature"
        spec_dir.mkdir()
        self._write_meta(spec_dir)
        (spec_dir / "spec.md").write_text(
            '---\ndescription: "Build the API"\n---\n', encoding="utf-8",
        )
        out = format_spec(spec_dir, verbose=1)
        lines = out.splitlines()
        assert "Build the API" in lines[1]

    def test_verbose_2_with_todo(self, tmp_path):
        spec_dir = tmp_path / "my-feature"
        spec_dir.mkdir()
        self._write_meta(spec_dir)
        (spec_dir / "spec.md").write_text(
            '---\ndescription: "Build the API"\n---\n', encoding="utf-8",
        )
        todo_path = spec_dir / "todo.json"
        todo_path.write_text(
            '[{"id": "1", "name": "Design"}, {"id": "2", "name": "Code"}]',
            encoding="utf-8",
        )
        out = format_spec(spec_dir, verbose=2)
        lines = out.splitlines()
        assert "Build the API" in lines[1]
        assert "step-1/2: Design" in out
        assert "step-2/2: Code" in out

    def test_completed_shows_checkmark(self, tmp_path):
        spec_dir = tmp_path / "done"
        spec_dir.mkdir()
        self._write_meta(spec_dir)
        todo_path = spec_dir / "todo.json"
        todo_path.write_text(
            '[{"id": "1", "name": "Step", "completed_at": "2026-01-01"}]',
            encoding="utf-8",
        )
        out = format_spec(spec_dir, verbose=0)
        assert out.startswith("✅ (1/1) done")

    def test_path_without_meta_returns_error(self, tmp_path):
        spec_dir = tmp_path / "no-meta"
        spec_dir.mkdir()
        out = format_spec(spec_dir, verbose=0)
        assert "unable to load" in out

    def test_show_repo_flag(self, tmp_path):
        from common import Spec, SpecMeta
        t = Spec(name="my-topic", path=tmp_path / "my-topic",
                 meta=SpecMeta(workdir="/projects/myapp"),
                 done=2, total=5)
        out = format_spec(t, verbose=0, show_repo=True)
        assert "[myapp]" in out
        assert "(2/5)" in out


class TestDisplayWidth:
    def test_ascii(self):
        from common import display_width
        assert display_width("hello") == 5

    def test_cjk(self):
        from common import display_width
        assert display_width("你好") == 4

    def test_mixed(self):
        from common import display_width
        assert display_width("hello你好") == 9

    def test_truncate_cjk(self):
        from common import display_truncate
        result = display_truncate("你好世界测试文本", 10)
        from common import display_width
        assert display_width(result) <= 10
        assert result.endswith("...")

    def test_truncate_no_op(self):
        from common import display_truncate
        assert display_truncate("short", 10) == "short"

    def test_ljust_cjk(self):
        from common import display_ljust, display_width
        result = display_ljust("你好", 10)
        assert display_width(result) == 10
        assert result == "你好      "


@pytest.mark.slow
class TestGetSpexRoots:
    def test_returns_list(self, monkeypatch, tmp_path):
        """get_spex_roots returns a list of strings."""
        monkeypatch.setattr("config.Path.home", lambda: tmp_path / "fakehome")
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_git_repo(repo)
        (repo / ".spex").mkdir()
        (repo / ".spex.toml").write_text(
            '[spex]\ninherit_config = false\nspex_root = ".spex"\n', encoding="utf-8"
        )
        clear_spex_root_cache()

        result = get_spex_roots(str(repo))

        assert isinstance(result, list)
        assert len(result) >= 1
        assert str((repo / ".spex").resolve()) in result

    def test_home_default_when_no_root_is_found(self, monkeypatch, tmp_path):
        monkeypatch.setattr("config.Path.home", lambda: tmp_path / "fakehome")
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_git_repo(repo)
        clear_spex_root_cache()

        result = get_spex_roots(str(repo))

        home_default = str((tmp_path / "fakehome" / ".spex").resolve())
        assert result == [home_default]

    def test_only_nearest_root_when_nested(self, monkeypatch, tmp_path):
        monkeypatch.setattr("config.Path.home", lambda: tmp_path / "fakehome")
        # Create parent with .spex
        parent = tmp_path / "parent"
        parent.mkdir()
        (parent / ".spex").mkdir()
        # Create child with .spex
        child = parent / "child"
        child.mkdir()
        (child / ".spex").mkdir()
        _init_git_repo(child)
        clear_spex_root_cache()

        result = get_spex_roots(str(child))

        assert result == [str((child / ".spex").resolve())]


@pytest.mark.slow
class TestGetSpexTomls:
    def test_returns_list_of_strings(self, monkeypatch, tmp_path):
        """get_spex_tomls returns a list of string paths."""
        monkeypatch.setattr("config.Path.home", lambda: tmp_path / "fakehome")
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_git_repo(repo)
        (repo / ".spex.toml").write_text(
            '[spex]\ninherit_config = false\nspex_root = ".spex"\n', encoding="utf-8"
        )
        clear_spex_root_cache()

        result = get_spex_tomls(str(repo))

        assert isinstance(result, list)
        assert len(result) >= 1
        assert all(isinstance(p, str) for p in result)
        assert str(repo / ".spex.toml") in result

    def test_empty_when_no_tomls(self, monkeypatch, tmp_path):
        """get_spex_tomls returns empty list when no .spex.toml exists."""
        monkeypatch.setattr("config.Path.home", lambda: tmp_path / "fakehome")
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_git_repo(repo)
        clear_spex_root_cache()

        result = get_spex_tomls(str(repo))

        assert result == []


class TestWrapText:
    def test_empty_string(self):
        assert wrap_text("") == ""

    def test_whitespace_only(self):
        assert wrap_text("   ") == ""

    def test_short_text_unchanged(self):
        assert wrap_text("Hello world") == "Hello world"

    def test_long_text_wraps(self):
        text = (
            "This is a long description that should be wrapped at word"
            " boundaries because it exceeds sixty-eight characters in"
            " total length"
        )
        result = wrap_text(text)
        for line in result.splitlines():
            assert len(line) <= 68

    def test_multiline_joined_then_wrapped(self):
        text = "Line one\nLine two\nLine three"
        result = wrap_text(text)
        assert "\n" not in result or all(
            len(line) <= 68 for line in result.splitlines()
        )
        assert "Line one Line two Line three" in result or result.startswith(
            "Line one"
        )

    def test_custom_width(self):
        text = "Short text that fits in forty chars easily"
        result = wrap_text(text, width=20)
        for line in result.splitlines():
            assert len(line) <= 20

    def test_wrap_text_literal_backslash_n(self):
        result = wrap_text("Add feature\\nfor users")
        assert "\\n" not in result
        assert "Add feature for users" == result

    def test_wrap_text_real_newline_still_works(self):
        result = wrap_text("Add feature\nfor users")
        assert "Add feature for users" == result

    def test_long_word_not_broken(self):
        text = "a " + "x" * 80 + " b"
        result = wrap_text(text)
        assert "x" * 80 in result


class TestNormalizePromptEntry:
    def test_string_input(self):
        result = normalize_prompt_entry("fix the bug")
        assert result == {"text": "fix the bug"}

    def test_dict_input(self):
        entry = {"text": "fix the bug", "timestamp": "2026-01-01T00:00:00+00:00"}
        result = normalize_prompt_entry(entry)
        assert result is entry
        assert result == {"text": "fix the bug", "timestamp": "2026-01-01T00:00:00+00:00"}

    def test_dict_without_timestamp(self):
        entry = {"text": "hello"}
        result = normalize_prompt_entry(entry)
        assert result == {"text": "hello"}


class TestSpecMeta:
    def test_project_name_round_trips_independently_of_spec_name(self):
        legacy = SpecMeta.from_dict({"name": "my-spec"})
        assert legacy.project_name == ""
        assert "project_name" not in legacy.to_dict()
        current = SpecMeta.from_dict({"name": "my-spec", "project_name": "org/project"})
        assert current.to_dict()["name"] == "my-spec"
        assert current.to_dict()["project_name"] == "org/project"

    def test_spec_meta_defaults(self):
        m = SpecMeta()
        assert m.name == ""
        assert m.workdir == ""
        assert m.main_worktree == ""
        assert m.remote_url == ""
        assert m.branch == ""
        assert m.user_name == ""
        assert m.user_email == ""
        assert m.created_at == ""
        assert m.prompts == []
        assert m.description == ""
        assert m.spex_branch == ""
        assert m.use_git_worktree is False
        assert m.spex_worktree == ""
        assert m.extras == {}
        assert m.version == 1

    def test_spec_meta_from_dict_full(self):
        data = {
            "name": "my-topic",
            "workdir": "/work",
            "main_worktree": "/main",
            "remote_url": "git@example.com:repo.git",
            "branch": "main",
            "user_name": "Alice",
            "user_email": "alice@example.com",
            "created_at": "2026-01-01T00:00:00+00:00",
            "prompts": ["do stuff"],
            "description": "A cool feature",
            "spex_branch": "spex/my-topic",
            "use_git_worktree": True,
            "spex_worktree": "/home/user/.spex/worktree/repo/my-topic",
            "task_mode": "general",
            "version": 3,
        }
        m = SpecMeta.from_dict(data)
        result = m.to_dict()
        assert result == data

    def test_spec_meta_from_dict_partial(self):
        data = {
            "name": "old-topic",
            "workdir": "/work",
            "main_worktree": "/main",
            "remote_url": "",
            "branch": "main",
            "user_name": "Bob",
            "user_email": "bob@example.com",
            "created_at": "2026-01-01T00:00:00+00:00",
            "prompts": [],
        }
        m = SpecMeta.from_dict(data)
        assert m.description == ""
        assert m.spex_branch == ""
        assert m.use_git_worktree is False
        assert m.spex_worktree == ""
        # description, spex_branch, spex_worktree omitted; use_git_worktree always written
        result = m.to_dict()
        assert "description" not in result
        assert "spex_branch" not in result
        assert "spex_worktree" not in result
        assert result["use_git_worktree"] is False
        assert result["version"] == 1

    def test_spec_meta_from_dict_extras(self):
        data = {
            "name": "t",
            "custom_key": "custom_value",
            "another": 42,
        }
        m = SpecMeta.from_dict(data)
        assert m.extras == {"custom_key": "custom_value", "another": 42}
        assert m.name == "t"

    def test_spec_meta_from_dict_legacy_topic_key(self):
        """Verify from_dict backward compatibility: 'topic' key maps to name."""
        m = SpecMeta.from_dict({"topic": "old"})
        assert m.name == "old"

    def test_spec_meta_to_dict_omits_empty(self):
        m = SpecMeta(name="t", description="", spex_branch="", spex_worktree="")
        result = m.to_dict()
        assert "description" not in result
        assert "spex_branch" not in result
        assert "spex_worktree" not in result
        assert result["name"] == "t"
        assert result["use_git_worktree"] is False

    def test_spec_meta_old_meta_missing_use_git_worktree(self):
        """Old meta.json without use_git_worktree key defaults to False."""
        m = SpecMeta.from_dict({
            "name": "legacy",
            "workdir": "/work",
            "branch": "main",
        })
        assert m.use_git_worktree is False
        assert m.spex_worktree == ""
        assert m.to_dict()["use_git_worktree"] is False
        assert "spex_worktree" not in m.to_dict()

    def test_spec_meta_to_dict_includes_extras(self):
        m = SpecMeta(
            name="t",
            extras={"custom": "val", "flag": True},
        )
        result = m.to_dict()
        assert result["custom"] == "val"
        assert result["flag"] is True
        assert "extras" not in result

    def test_spec_meta_prompts_mixed_format(self):
        prompts = [
            "simple string prompt",
            {"role": "user", "content": "dict prompt"},
        ]
        m = SpecMeta.from_dict({"prompts": prompts})
        assert m.prompts == prompts
        result = m.to_dict()
        assert result["prompts"] == prompts


class TestSpec:
    def test_spec_defaults(self, tmp_path):
        meta = SpecMeta()
        t = Spec(name="t", path=tmp_path, meta=meta)
        assert t.name == "t"
        assert t.path == tmp_path
        assert t.created_at == ""
        assert t.done == 0
        assert t.total == 0
        assert t.prompt == ""
        assert t.description == ""
        assert t.workdir == ""
        assert t.archived is False

    def test_spec_is_completed(self):
        p = Path("/tmp")
        meta = SpecMeta()
        assert Spec(name="t", path=p, meta=meta, done=0, total=0).is_completed is False
        assert Spec(name="t", path=p, meta=meta, done=1, total=3).is_completed is False
        assert Spec(name="t", path=p, meta=meta, done=3, total=3).is_completed is True

    def test_spec_icon(self):
        p = Path("/tmp")
        meta = SpecMeta()
        assert Spec(name="t", path=p, meta=meta, archived=True).icon == ICON_ARCHIVED
        assert (
            Spec(name="t", path=p, meta=meta, done=3, total=3).icon == ICON_COMPLETED
        )
        assert (
            Spec(name="t", path=p, meta=meta, done=1, total=3).icon == ICON_IN_PROGRESS
        )
        assert (
            Spec(name="t", path=p, meta=meta, done=0, total=0).icon == ICON_IN_PROGRESS
        )

    def test_spec_display_text(self, tmp_path):
        t1 = Spec(
            name="t", path=tmp_path,
            meta=SpecMeta(description="desc", prompts=["prompt"]),
        )
        assert t1.display_text == "desc"
        t2 = Spec(
            name="t", path=tmp_path,
            meta=SpecMeta(prompts=["prompt"]),
        )
        assert t2.display_text == "prompt"
        t3 = Spec(name="t", path=tmp_path, meta=SpecMeta())
        assert t3.display_text == ""

    def test_delegated_workdir(self, tmp_path):
        t = Spec(
            name="t", path=tmp_path,
            meta=SpecMeta(workdir="/some/path"),
        )
        assert t.workdir == "/some/path"

    def test_delegated_created_at(self, tmp_path):
        t = Spec(
            name="t", path=tmp_path,
            meta=SpecMeta(created_at="2026-01-01T00:00:00+00:00"),
        )
        assert t.created_at == "2026-01-01T00:00:00+00:00"

    def test_delegated_prompt_old_format(self, tmp_path):
        t = Spec(
            name="t", path=tmp_path,
            meta=SpecMeta(prompts=["first", "second"]),
        )
        assert t.prompt == "first"

    def test_delegated_prompt_new_format(self, tmp_path):
        t = Spec(
            name="t", path=tmp_path,
            meta=SpecMeta(prompts=[
                {"text": "structured prompt", "timestamp": "2026-01-01T00:00:00+00:00"},
            ]),
        )
        assert t.prompt == "structured prompt"

    def test_delegated_prompt_empty(self, tmp_path):
        t = Spec(name="t", path=tmp_path, meta=SpecMeta())
        assert t.prompt == ""

    def test_description_from_meta(self, tmp_path):
        t = Spec(
            name="t", path=tmp_path,
            meta=SpecMeta(description="from meta"),
        )
        assert t.description == "from meta"

    def test_description_fallback_to_spec(self, tmp_path):
        (tmp_path / "spec.md").write_text(
            '---\ndescription: "from spec"\n---\n\n# Body',
            encoding="utf-8",
        )
        t = Spec(name="t", path=tmp_path, meta=SpecMeta())
        assert t.description == "from spec"

    def test_description_meta_wins_over_spec(self, tmp_path):
        (tmp_path / "spec.md").write_text(
            '---\ndescription: "from spec"\n---\n\n# Body',
            encoding="utf-8",
        )
        t = Spec(
            name="t", path=tmp_path,
            meta=SpecMeta(description="from meta"),
        )
        assert t.description == "from meta"

    def test_spec_content_reads_file(self, tmp_path):
        content = '---\ndescription: "test"\n---\n\n# Body'
        (tmp_path / "spec.md").write_text(content, encoding="utf-8")
        t = Spec(name="t", path=tmp_path, meta=SpecMeta())
        assert t.spec_content == content

    def test_spec_content_missing_returns_none(self, tmp_path):
        t = Spec(name="t", path=tmp_path, meta=SpecMeta())
        assert t.spec_content is None

    def test_todo_data_delegates(self, tmp_path):
        todo = [{"id": "legacy-custom-5", "name": "Step 1"}]
        (tmp_path / "todo.json").write_text(
            json.dumps(todo), encoding="utf-8",
        )
        t = Spec(name="t", path=tmp_path, meta=SpecMeta())
        assert t.todo_data == [{"id": 1, "name": "Step 1"}]
        assert json.loads((tmp_path / "todo.json").read_text()) == todo

    def test_todo_data_missing_returns_none(self, tmp_path):
        t = Spec(name="t", path=tmp_path, meta=SpecMeta())
        assert t.todo_data is None

    def test_todo_progress(self, tmp_path):
        t = Spec(name="t", path=tmp_path, meta=SpecMeta(), done=2, total=5)
        assert t.todo_progress == (2, 5)

    def test_from_dir_valid(self, tmp_path):
        spec_dir = tmp_path / "my-topic"
        spec_dir.mkdir()
        meta_data = {
            "name": "my-topic",
            "workdir": "/work",
            "created_at": "2026-01-01T00:00:00+00:00",
            "prompts": ["do stuff"],
            "description": "A feature",
        }
        (spec_dir / "meta.json").write_text(
            json.dumps(meta_data), encoding="utf-8",
        )
        todo = [
            {"id": "1", "name": "Step 1", "completed_at": "2026-01-01"},
            {"id": "2", "name": "Step 2", "completed_at": ""},
        ]
        (spec_dir / "todo.json").write_text(
            json.dumps(todo), encoding="utf-8",
        )

        t = Spec.from_dir(spec_dir)
        assert t is not None
        assert t.name == "my-topic"
        assert t.path == spec_dir
        assert t.workdir == "/work"
        assert t.created_at == "2026-01-01T00:00:00+00:00"
        assert t.prompt == "do stuff"
        assert t.description == "A feature"
        assert t.done == 1
        assert t.total == 2
        assert t.archived is False

    def test_from_dir_missing_meta(self, tmp_path):
        spec_dir = tmp_path / "no-meta"
        spec_dir.mkdir()
        assert Spec.from_dir(spec_dir) is None

    def test_from_dir_invalid_meta(self, tmp_path):
        spec_dir = tmp_path / "bad-meta"
        spec_dir.mkdir()
        (spec_dir / "meta.json").write_text("not json", encoding="utf-8")
        assert Spec.from_dir(spec_dir) is None

    def test_from_dir_archived(self, tmp_path):
        spec_dir = tmp_path / "archived-topic"
        spec_dir.mkdir()
        (spec_dir / "meta.json").write_text(
            json.dumps({"name": "archived-topic"}), encoding="utf-8",
        )
        t = Spec.from_dir(spec_dir, archived=True)
        assert t is not None
        assert t.archived is True


class TestLoadMetaSpecMeta:
    def test_load_meta_returns_spec_meta(self, tmp_path):
        data = {
            "name": "my-feature",
            "workdir": "/work",
            "description": "A feature",
        }
        meta_path = tmp_path / "meta.json"
        meta_path.write_text(json.dumps(data), encoding="utf-8")
        result = load_meta(tmp_path)
        assert isinstance(result, SpecMeta)
        assert result.name == "my-feature"
        assert result.workdir == "/work"
        assert result.description == "A feature"

    def test_load_meta_missing_file(self, tmp_path):
        result = load_meta(tmp_path)
        assert result is None

    def test_load_meta_backward_compat(self, tmp_path):
        """Old meta.json with legacy 'topic' key still loads correctly."""
        data = {
            "topic": "old-topic",
            "workdir": "/work",
            "main_worktree": "/main",
            "remote_url": "",
            "branch": "main",
            "user_name": "Dev",
            "user_email": "dev@example.com",
            "created_at": "2025-01-01T00:00:00+00:00",
            "prompts": ["initial"],
        }
        meta_path = tmp_path / "meta.json"
        meta_path.write_text(json.dumps(data), encoding="utf-8")
        result = load_meta(tmp_path)
        assert isinstance(result, SpecMeta)
        assert result.name == "old-topic"
        assert result.description == ""
        assert result.spex_branch == ""
        assert result.prompts == ["initial"]


class TestSpecPropertiesDirect:
    """Test Spec property delegation (lines 149, 153, 157, 161, 165, 169)."""

    def test_main_worktree_property(self, tmp_path):
        """Spec.main_worktree delegates to meta.main_worktree."""
        from common import Spec, SpecMeta
        spec_dir = tmp_path / "specs" / "prop-test"
        spec_dir.mkdir(parents=True)
        meta = SpecMeta.from_dict({
            "name": "prop-test",
            "workdir": str(tmp_path),
            "main_worktree": "/main/wt",
        })
        (spec_dir / "meta.json").write_text(
            json.dumps(meta.to_dict()), encoding="utf-8",
        )
        spec = Spec.from_dir(spec_dir)
        assert spec.main_worktree == "/main/wt"

    def test_remote_url_property(self, tmp_path):
        """Spec.remote_url delegates to meta.remote_url."""
        from common import Spec
        spec_dir = tmp_path / "specs" / "url-test"
        spec_dir.mkdir(parents=True)
        (spec_dir / "meta.json").write_text(
            json.dumps({"name": "url-test", "remote_url": "git@x.com:r.git"}),
            encoding="utf-8",
        )
        spec = Spec.from_dir(spec_dir)
        assert spec.remote_url == "git@x.com:r.git"

    def test_branch_property(self, tmp_path):
        """Spec.branch delegates to meta.branch."""
        from common import Spec
        spec_dir = tmp_path / "specs" / "branch-test"
        spec_dir.mkdir(parents=True)
        (spec_dir / "meta.json").write_text(
            json.dumps({"name": "branch-test", "branch": "feature"}),
            encoding="utf-8",
        )
        spec = Spec.from_dir(spec_dir)
        assert spec.branch == "feature"

    def test_user_name_property(self, tmp_path):
        """Spec.user_name delegates to meta.user_name."""
        from common import Spec
        spec_dir = tmp_path / "specs" / "user-test"
        spec_dir.mkdir(parents=True)
        (spec_dir / "meta.json").write_text(
            json.dumps({"name": "user-test", "user_name": "Dev"}),
            encoding="utf-8",
        )
        spec = Spec.from_dir(spec_dir)
        assert spec.user_name == "Dev"

    def test_user_email_property(self, tmp_path):
        """Spec.user_email delegates to meta.user_email."""
        from common import Spec
        spec_dir = tmp_path / "specs" / "email-test"
        spec_dir.mkdir(parents=True)
        (spec_dir / "meta.json").write_text(
            json.dumps({"name": "email-test", "user_email": "d@x.com"}),
            encoding="utf-8",
        )
        spec = Spec.from_dir(spec_dir)
        assert spec.user_email == "d@x.com"

    def test_spex_branch_property(self, tmp_path):
        """Spec.spex_branch delegates to meta.spex_branch."""
        from common import Spec
        spec_dir = tmp_path / "specs" / "spex-test"
        spec_dir.mkdir(parents=True)
        (spec_dir / "meta.json").write_text(
            json.dumps({"name": "spex-test", "spex_branch": "spex/test"}),
            encoding="utf-8",
        )
        spec = Spec.from_dir(spec_dir)
        assert spec.spex_branch == "spex/test"


class TestLoadMetaEdgeCases:
    """Test load_meta edge cases (lines 405, 414-417)."""

    def test_load_meta_non_dict_json(self, tmp_path):
        """load_meta returns None when JSON is not a dict."""
        from common import load_meta
        spec_dir = tmp_path / "specs" / "non-dict"
        spec_dir.mkdir(parents=True)
        (spec_dir / "meta.json").write_text('["a", "b"]', encoding="utf-8")
        assert load_meta(spec_dir) is None


class TestGetSpecWorkdir:
    """Test get_spec_workdir (lines 414-417)."""

    def test_returns_workdir(self, tmp_path):
        """get_spec_workdir returns workdir from meta.json."""
        from common import get_spec_workdir
        spec_dir = tmp_path / "specs" / "wt-test"
        spec_dir.mkdir(parents=True)
        (spec_dir / "meta.json").write_text(
            json.dumps({"name": "wt-test", "workdir": "/my/work"}),
            encoding="utf-8",
        )
        assert get_spec_workdir(spec_dir) == "/my/work"

    def test_returns_empty_when_no_meta(self, tmp_path):
        """get_spec_workdir returns '' when no meta.json."""
        from common import get_spec_workdir
        spec_dir = tmp_path / "specs" / "no-meta"
        spec_dir.mkdir(parents=True)
        assert get_spec_workdir(spec_dir) == ""


class TestHasUndoneTasks:
    """Test has_undone_tasks (lines 515-518)."""

    def test_returns_true_when_incomplete(self, tmp_path):
        """has_undone_tasks returns True when there are incomplete tasks."""
        from common import has_undone_tasks
        spec_dir = tmp_path / "specs" / "undone"
        spec_dir.mkdir(parents=True)
        (spec_dir / "todo.json").write_text(
            json.dumps([{"id": "s1", "completed_at": ""}]),
            encoding="utf-8",
        )
        assert has_undone_tasks(spec_dir) is True

    def test_returns_false_when_all_done(self, tmp_path):
        """has_undone_tasks returns False when all tasks completed."""
        from common import has_undone_tasks
        spec_dir = tmp_path / "specs" / "done"
        spec_dir.mkdir(parents=True)
        (spec_dir / "todo.json").write_text(
            json.dumps([{"id": "s1", "completed_at": "2026-01-01"}]),
            encoding="utf-8",
        )
        assert has_undone_tasks(spec_dir) is False

    def test_returns_false_when_no_todo(self, tmp_path):
        """has_undone_tasks returns False when no todo.json."""
        from common import has_undone_tasks
        spec_dir = tmp_path / "specs" / "no-todo"
        spec_dir.mkdir(parents=True)
        assert has_undone_tasks(spec_dir) is False


SUMMARY_KEYS = {
    "spec_name", "spec_path", "description", "task_mode", "created_at",
    "archived", "workdir", "branch", "spex_branch", "use_git_worktree",
    "spex_worktree", "completed_steps", "total_steps", "next_step",
}

DEMO_TODO = [
    {"id": 1, "name": "Design", "completed_at": "2026-01-01T00:00:00+00:00"},
    {"id": 2, "name": "Code", "commit_title": "abc1234: add code"},
    {"id": 3, "name": "Test"},
]


def _demo_spec(tmp_path, **meta_kwargs):
    meta = SpecMeta(**meta_kwargs)
    return Spec(name="demo", path=tmp_path / "demo", meta=meta, done=0, total=0)


class TestStepSummary:
    def test_completed_status(self):
        step = Spec.step_summary(
            {"id": 1, "name": "One", "completed_at": "2026-01-01T00:00:00+00:00"},
        )
        assert step == {
            "id": 1,
            "name": "One",
            "status": "completed",
            "commit_title": None,
            "completed_at": "2026-01-01T00:00:00+00:00",
        }

    def test_review_pending_status(self):
        step = Spec.step_summary({"id": 2, "name": "Two", "commit_title": "abc1234: done"})
        assert step["status"] == "review_pending"
        assert step["commit_title"] == "abc1234: done"
        assert step["completed_at"] is None

    def test_pending_status(self):
        step = Spec.step_summary({"id": 3, "name": "Three"})
        assert step["status"] == "pending"
        assert step["commit_title"] is None
        assert step["completed_at"] is None

    def test_missing_fields_defaults(self):
        step = Spec.step_summary({})
        assert step["id"] == ""
        assert step["name"] == ""

    def test_completed_at_wins_over_commit_title(self):
        step = Spec.step_summary({
            "id": 4,
            "name": "Four",
            "commit_title": "abc1234: done",
            "completed_at": "2026-01-01T00:00:00+00:00",
        })
        assert step["status"] == "completed"
        assert step["completed_at"] == "2026-01-01T00:00:00+00:00"

    def test_format_step_status(self):
        completed = Spec.step_summary(DEMO_TODO[0])
        assert format_step_status(completed) == "Completed | 2026-01-01"
        review = Spec.step_summary(DEMO_TODO[1])
        assert format_step_status(review) == "Review pending | abc1234: add code"
        pending = Spec.step_summary(DEMO_TODO[2])
        assert format_step_status(pending) == "Pending"


class TestSpecSummary:
    def test_field_whitelist(self, tmp_path):
        summary = _demo_spec(tmp_path, user_email="dev@example.com").summary([])
        assert set(summary) == SUMMARY_KEYS
        assert "user_email" not in summary
        assert "prompts" not in summary
        assert "remote_url" not in summary

    def test_next_step_is_first_incomplete(self, tmp_path):
        summary = _demo_spec(tmp_path).summary(DEMO_TODO)
        assert summary["next_step"] == {"id": 2, "name": "Code", "status": "review_pending"}
        assert summary["completed_steps"] == 1
        assert summary["total_steps"] == 3

    def test_all_completed_has_no_next_step(self, tmp_path):
        todo = [
            {"id": 1, "name": "One", "completed_at": "2026-01-01T00:00:00+00:00"},
            {"id": 2, "name": "Two", "completed_at": "2026-01-02T00:00:00+00:00"},
        ]
        summary = _demo_spec(tmp_path).summary(todo)
        assert summary["next_step"] is None
        assert summary["completed_steps"] == summary["total_steps"] == 2

    def test_empty_todo(self, tmp_path):
        summary = _demo_spec(tmp_path).summary([])
        assert summary["total_steps"] == 0
        assert summary["completed_steps"] == 0
        assert summary["next_step"] is None

    def test_non_dict_entries_are_tolerated(self, tmp_path):
        summary = _demo_spec(tmp_path).summary([{"id": 1, "name": "A"}, "junk"])
        assert summary["total_steps"] == 2
        assert summary["completed_steps"] == 0
        assert summary["next_step"] == {"id": 1, "name": "A", "status": "pending"}

    def test_metadata_values(self, tmp_path):
        spec = _demo_spec(
            tmp_path,
            description="Demo spec",
            created_at="2026-01-01T00:00:00+00:00",
            workdir="/projects/app",
            branch="main",
            spex_branch="spex/demo",
            use_git_worktree=True,
            spex_worktree="/projects/app-demo",
            task_mode="general",
        )
        summary = spec.summary(DEMO_TODO)
        assert summary["spec_name"] == "demo"
        assert summary["spec_path"] == str(tmp_path / "demo")
        assert summary["description"] == "Demo spec"
        assert summary["task_mode"] == "general"
        assert summary["archived"] is False
        assert summary["workdir"] == "/projects/app"
        assert summary["branch"] == "main"
        assert summary["spex_branch"] == "spex/demo"
        assert summary["use_git_worktree"] is True
        assert summary["spex_worktree"] == "/projects/app-demo"

    def test_empty_optional_fields_become_none(self, tmp_path):
        summary = _demo_spec(tmp_path).summary([])
        assert summary["description"] is None
        assert summary["created_at"] is None
        assert summary["workdir"] is None
        assert summary["branch"] is None
        assert summary["spex_branch"] is None
        assert summary["spex_worktree"] is None


class TestFormatSpecMetadata:
    def test_default_fields_and_next_step(self, tmp_path):
        spec = _demo_spec(
            tmp_path,
            created_at="2026-01-01T00:00:00+00:00",
            workdir="/projects/app",
            branch="main",
            spex_branch="spex/demo",
        )
        lines = format_spec_metadata(spec.summary(DEMO_TODO))
        assert lines == [
            "Created: 2026-01-01T00:00:00+00:00",
            "Project: /projects/app",
            "Base branch: main",
            "Spex branch: spex/demo",
            "Next: step-2/3: Code [Review pending]",
        ]

    def test_full_adds_lifecycle_fields(self, tmp_path):
        spec = _demo_spec(
            tmp_path,
            description="Demo spec",
            created_at="2026-01-01T00:00:00+00:00",
            workdir="/projects/app",
            branch="main",
            spex_branch="spex/demo",
            spex_worktree="/projects/app-demo",
        )
        lines = format_spec_metadata(spec.summary(DEMO_TODO), full=True)
        assert lines[:2] == ["Description: Demo spec", "Spec path: " + str(tmp_path / "demo")]
        assert "Spex worktree: /projects/app-demo" in lines
        assert lines[-3:] == [
            "Lifecycle: Active",
            "Linked worktree: Disabled",
            "Next: step-2/3: Code [Review pending]",
        ]

    def test_full_archived_worktree_enabled(self, tmp_path):
        spec = _demo_spec(
            tmp_path,
            use_git_worktree=True,
            spex_worktree="/projects/app-demo",
        )
        spec.archived = True
        lines = format_spec_metadata(spec.summary([]), full=True)
        assert "Lifecycle: Archived" in lines
        assert "Linked worktree: Enabled" in lines
        assert lines[-1] == "Next: No tasks"

    def test_empty_fields_are_omitted(self, tmp_path):
        lines = format_spec_metadata(_demo_spec(tmp_path).summary([]))
        assert not any(line.startswith("Created:") for line in lines)
        assert not any(line.startswith("Project:") for line in lines)
        assert not any(line.startswith("Spex branch:") for line in lines)

    def test_worktree_flag_without_full(self, tmp_path):
        spec = _demo_spec(tmp_path, spex_worktree="/projects/app-demo")
        lines = format_spec_metadata(spec.summary([]), worktree=True)
        assert "Spex worktree: /projects/app-demo" in lines
        assert not any(line.startswith("Lifecycle:") for line in lines)

    def test_next_step_completed_and_no_tasks(self, tmp_path):
        all_done = [{"id": 1, "name": "One", "completed_at": "2026-01-01T00:00:00+00:00"}]
        spec = _demo_spec(tmp_path)
        assert format_spec_metadata(spec.summary(all_done))[-1] == "Next: Completed"
        assert format_spec_metadata(spec.summary([]))[-1] == "Next: No tasks"


class TestFormatSpecWithMetadata:
    @staticmethod
    def _make_spec_dir(tmp_path):
        spec_dir = tmp_path / "demo"
        spec_dir.mkdir()
        (spec_dir / "meta.json").write_text(
            json.dumps({
                "name": "demo",
                "description": "Demo spec",
                "task_mode": "general",
                "workdir": "/projects/app",
                "branch": "main",
            }),
            encoding="utf-8",
        )
        (spec_dir / "todo.json").write_text(json.dumps(DEMO_TODO), encoding="utf-8")
        return spec_dir

    def test_verbose_1_header_and_metadata(self, tmp_path):
        spec = Spec.from_dir(self._make_spec_dir(tmp_path))
        out = format_spec(spec, verbose=1, metadata=True)
        lines = out.splitlines()
        assert lines[0].endswith("[general]")
        assert "Demo spec" in lines[1]
        assert "    Project: /projects/app" in lines
        assert "    Next: step-2/3: Code [Review pending]" in lines
        assert "step-1/3" not in out

    def test_verbose_0_header_only(self, tmp_path):
        spec = Spec.from_dir(self._make_spec_dir(tmp_path))
        lines = format_spec(spec, verbose=0, metadata=True).splitlines()
        assert len(lines) == 1
        assert lines[0].endswith("[general]")
        assert "Demo spec" not in lines[0]
        assert "Next:" not in lines[0]

    def test_header_progress_matches_summary(self, tmp_path):
        spec = Spec.from_dir(self._make_spec_dir(tmp_path))
        summary = spec.summary(spec.todo_data)
        assert (summary["completed_steps"], summary["total_steps"]) == (1, 3)
        header = format_spec(spec, verbose=1, metadata=True).splitlines()[0]
        assert "(1/3)" in header

    def test_path_input_with_metadata(self, tmp_path):
        spec_dir = self._make_spec_dir(tmp_path)
        out = format_spec(spec_dir, verbose=1, metadata=True)
        assert out.splitlines()[0].endswith("[general]")
        assert "    Next: step-2/3: Code [Review pending]" in out

    def test_malformed_todo_entries_do_not_break_listing(self, tmp_path):
        spec_dir = tmp_path / "demo"
        spec_dir.mkdir()
        (spec_dir / "meta.json").write_text(
            json.dumps({"name": "demo", "task_mode": "general"}),
            encoding="utf-8",
        )
        (spec_dir / "todo.json").write_text(
            json.dumps([{"name": "A"}, "junk"]),
            encoding="utf-8",
        )
        spec = Spec.from_dir(spec_dir)
        out = format_spec(spec, verbose=1, metadata=True)
        assert "Next: step-1/2: A [Pending]" in out
        assert "step-1/2: A [Pending]" in format_spec(spec, verbose=2, metadata=True)

    def test_verbose_2_step_status_suffixes(self, tmp_path):
        spec = Spec.from_dir(self._make_spec_dir(tmp_path))
        out = format_spec(spec, verbose=2, metadata=True)
        assert "step-1/3: Design [Completed | 2026-01-01]" in out
        assert "step-2/3: Code [Review pending | abc1234: add code]" in out
        assert "step-3/3: Test [Pending]" in out

    def test_verbose_2_ordering(self, tmp_path):
        spec = Spec.from_dir(self._make_spec_dir(tmp_path))
        lines = format_spec(spec, verbose=2, metadata=True).splitlines()
        assert lines[0].endswith("[general]")
        assert lines[1].strip() == "Demo spec"
        assert lines[2].startswith("    Project:")
        next_index = next(i for i, line in enumerate(lines) if line.strip().startswith("Next:"))
        assert lines[next_index + 1] == ""
        assert lines[next_index + 2].startswith("    step-1/3:")

    def test_metadata_defaults_off(self, tmp_path):
        spec = Spec.from_dir(self._make_spec_dir(tmp_path))
        out = format_spec(spec, verbose=2)
        assert "[general]" not in out
        assert "Next:" not in out
        assert "step-1/3: Design" in out
        assert "[" not in out.splitlines()[-1]

    def test_metadata_suppresses_spex_worktree_at_verbose_1(self, tmp_path):
        spec_dir = tmp_path / "demo"
        spec_dir.mkdir()
        (spec_dir / "meta.json").write_text(
            json.dumps({
                "name": "demo",
                "spex_worktree": "/projects/app-demo",
                "use_git_worktree": True,
            }),
            encoding="utf-8",
        )
        spec = Spec.from_dir(spec_dir)
        assert "Spex worktree:" not in format_spec(spec, verbose=1, metadata=True)
        assert "Spex worktree:" in format_spec(spec, verbose=2, metadata=True)

