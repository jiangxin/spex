"""Ensure standalone commands cannot overwrite another specification session."""

import json
import shlex
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import archive
import create_helper
import hooks
import meta_helper
import pytest
import review_helper
import spec_lock
import spec_session
import todo_helper
from spec_session import SESSION_ENV, SessionError, guard_spec, start_session


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    spec = tmp_path / "specs" / "example"
    spec.mkdir(parents=True)
    task = {
        "id": 1, "name": "Step", "details": "Original", "completed_at": "done",
        "commit_title": "beef: initial",
    }
    (spec / "todo.json").write_text(json.dumps([task]), encoding="utf-8")
    (spec / "todo.json.lock").write_text("[]", encoding="utf-8")
    (spec / "meta.json").write_text('{"description": "Original"}', encoding="utf-8")
    for module in (create_helper, meta_helper, review_helper, todo_helper):
        monkeypatch.setattr(module, "resolve_spec_dir", lambda _: spec)
    return spec


@pytest.mark.parametrize(("command", "argv"), [
    (todo_helper.main, ["edit", "example", "--id", "1", "--commit-title", "bad: overwritten"]),
    (todo_helper.main, ["transaction", "rollback", "example"]),
    (meta_helper.main, ["example", "description", "Changed"]),
    (review_helper.main, ["init", "example", "--step", "1", "--commit", "beef"]),
    (create_helper.main, ["register-artifacts", "example", "--stdin"]),
    (create_helper.main, ["finalize", "example"]),
])
def test_active_apply_blocks_standalone_mutations(bundle, command, argv):
    owner = start_session(bundle, "apply")["owner"]
    before = {path: path.read_bytes() for path in bundle.iterdir()}
    with pytest.raises(SystemExit, match=f"occupied by apply session {owner}"):
        command(argv)
    assert {path: path.read_bytes() for path in bundle.iterdir()} == before


def test_modify_owner_cannot_edit_live_todo_without_candidate(bundle, monkeypatch):
    (bundle / "todo.json.lock").unlink()
    owner = spec_lock.acquire(bundle, "modify")["owner"]
    todo_path = bundle / "todo.json"
    before = todo_path.read_bytes()
    command = ["edit", "--todo-file", str(todo_path), "--id", "1", "--details", "Updated"]
    with pytest.raises(SystemExit, match="locked by modify"):
        todo_helper.main(command)
    monkeypatch.setenv(SESSION_ENV, owner)
    with pytest.raises(SystemExit, match="prepared candidate"):
        todo_helper.main(command)
    assert todo_path.read_bytes() == before


@pytest.mark.slow
def test_synchronous_hook_can_read_but_cannot_write_locked_todo(bundle, monkeypatch):
    monkeypatch.setenv(SESSION_ENV, spec_lock.acquire(bundle, "apply")["owner"])
    todo = bundle / "todo.json"
    before = todo.read_bytes()
    cli = Path(todo_helper.__file__).with_name("spex")
    command = shlex.join([str(cli), "todo-helper"])
    path = shlex.quote(str(todo))
    hook_path = bundle.parents[1] / "post-action"
    hook_path.write_text(
        f"#!/bin/sh\nset -e\n{command} show --todo-file {path}\n"
        f"if {command} edit --todo-file {path} --id 1 --details Changed; then exit 2; fi\n",
        encoding="utf-8",
    )
    hook_path.chmod(0o700)
    monkeypatch.setattr(hooks, "_resolve_hook_roots", lambda _: [hook_path.parent])

    with guard_spec(bundle, write=True):
        result = hooks.run_hook("post-action", {})

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)[0]["details"] == "Original"
    assert "specification lock held" in result.stderr
    assert todo.read_bytes() == before


@pytest.mark.slow
def test_background_hook_cannot_retain_or_reuse_lock(bundle, monkeypatch):
    root = bundle.parents[1]
    cli = Path(todo_helper.__file__).with_name("spex")
    todo = bundle / "todo.json"
    command = shlex.join([str(cli), "todo-helper", "show", "--todo-file", str(todo)])
    hook = root / "post-action"
    hook.write_text(
        "#!/bin/sh\n"
        "("
        "for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do "
        "[ -e trigger ] && break; sleep 0.2; done; "
        "[ -e trigger ] || exit 1; "
        f"{command} >stdout 2>stderr; echo $? >result.tmp; mv result.tmp result"
        ") </dev/null >/dev/null 2>&1 &\n",
        encoding="utf-8",
    )
    hook.chmod(0o700)
    monkeypatch.setattr(hooks, "_resolve_hook_roots", lambda _: [root])
    with guard_spec(bundle, write=True):
        assert hooks.run_hook("post-action", {}, root).returncode == 0

    with guard_spec(bundle, write=True):
        (root / "trigger").touch()
        result = root / "result"
        deadline = time.monotonic() + 4
        while not result.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert result.read_text().strip() == "1"
        assert "specification lock held" in (root / "stderr").read_text()


@pytest.mark.slow
def test_admitted_hook_reader_protects_full_read_scope(bundle, monkeypatch):
    root = bundle.parents[1]
    reader = root / "reader.py"
    reader.write_text(
        "import sys, time\nfrom pathlib import Path\n"
        "sys.path.insert(0, sys.argv[1])\nfrom spec_session import guard_spec\n"
        "with guard_spec(Path(sys.argv[2])):\n"
        "    Path('admitted').touch()\n"
        "    deadline = time.monotonic() + 10\n"
        "    while not Path('release').exists() and time.monotonic() < deadline:\n"
        "        time.sleep(0.02)\n"
        "    assert Path('release').exists()\n"
        "    assert Path(sys.argv[2], 'todo.json').read_bytes()\n",
        encoding="utf-8",
    )
    scripts = Path(spec_session.__file__).parent
    command = shlex.join([sys.executable, str(reader), str(scripts), str(bundle)])
    hook = root / "post-action"
    hook.write_text(
        f"#!/bin/sh\n{command} </dev/null >reader.stdout 2>reader.stderr &\n"
        "while [ ! -e admitted ]; do kill -0 $! || exit 1; sleep 0.02; done\n",
        encoding="utf-8",
    )
    hook.chmod(0o700)
    monkeypatch.setattr(hooks, "_resolve_hook_roots", lambda _: [root])
    draining = Event()
    flock = spec_session.fcntl.flock

    def observe_drain(descriptor, mode):
        if mode == spec_session.fcntl.LOCK_EX:
            draining.set()
        return flock(descriptor, mode)

    monkeypatch.setattr(spec_session.fcntl, "flock", observe_drain)

    def run_hook_under_guard():
        with guard_spec(bundle, write=True):
            return hooks.run_hook("post-action", {}, root)

    with ThreadPoolExecutor(max_workers=1) as executor:
        running = executor.submit(run_hook_under_guard)
        try:
            assert draining.wait(5)
            assert (root / "admitted").exists()
            assert not running.done()
            with pytest.raises(SessionError, match="specification lock held"):
                with guard_spec(bundle, write=True):
                    pytest.fail("writer entered during the admitted read")
        finally:
            (root / "release").touch()
        assert running.result(timeout=5).returncode == 0
    with guard_spec(bundle, write=True):
        assert (root / "reader.stderr").read_text() == ""


def test_archive_force_leaves_owned_or_uncommitted_specs_untouched(bundle, caplog):
    from spec_session import finish_session

    owner = start_session(bundle, "apply")["owner"]
    archives = bundle.parents[1] / "archives"
    assert archive.archive_single_spec(bundle.name, bundle.parent, archives, force=True) is None
    assert "occupied by apply session" in caplog.text
    finish_session(bundle, owner)
    assert archive.archive_single_spec(bundle.name, bundle.parent, archives, force=True) is None
    assert "open todo transaction" in caplog.text
    assert bundle.is_dir()
    assert not archives.exists()
