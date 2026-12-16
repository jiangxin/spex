"""Helper utilities for spec creation."""

from __future__ import annotations

import json
import re
import secrets
import shlex
import shutil
import subprocess
import sys
from contextlib import nullcontext
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from cli import ArgumentParser, nonempty_spec_name
from common import (
    DEFAULT_SPEX_BRANCH_PREFIX,
    SpecMeta,
    atomic_write_json,
    get_spex_root,
    load_meta,
    logger,
    resolve_spec_dir,
    strip_date_prefix,
    wrap_text,
)
from repo_artifacts import bound_git_environment, bound_repository_worktree
from spec_artifacts import (
    DEFAULT_MAIN,
    DESIGN_FORMAT,
    META_FILE,
    TODO_FILE,
    TODO_LOCK,
    ArtifactError,
    manifest_entries,
    read_main_artifact,
    resolve_artifacts,
    validate_artifact_layout,
)
from spec_session import (
    finish_session,
    guard_spec,
    guard_spec_command,
    start_session,
    update_session,
)
from task_mode import SOFTWARE, TASK_MODES, template_filename

SPEC_NAME_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-[a-z0-9][a-z0-9-]*$")
DATE_PREFIX_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-")
# Short create name (no date prefix): [a-z0-9][a-z0-9-]* and ≤31 bytes.
CREATE_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]*$")
MAX_CREATE_NAME_BYTES = 31
MAX_SPEC_NAME_BYTES = 64


def _modify_spec_dir(name):
    specs_dir = Path(get_spex_root(auto_init=False)) / "specs"
    return resolve_spec_dir(name, specs_dir=specs_dir)


def _start_modify(args):
    from modify_session import guard_modify
    from published_revision import guard_create

    spec_dir = _modify_spec_dir(args.name)
    with guard_spec_command(spec_dir, write=True):
        try:
            guard_create(spec_dir)
            guard_modify(spec_dir)
        except ValueError as exc:
            sys.exit(str(exc))
        backup = spec_dir / TODO_LOCK
        if backup.exists() or backup.is_symlink():
            sys.exit(f"Unfinished todo transaction: {backup}")
        record = start_session(spec_dir, "modify", phase="selected")
        print(json.dumps({"owner": record["owner"]}))


def _cancel_modify(args):
    spec_dir = _modify_spec_dir(args.name)
    with guard_spec_command(spec_dir, write=True) as active:
        if not active or active["kind"] != "modify" or active.get("phase") != "selected":
            sys.exit(f"{spec_dir}: only a modify session before preparation can be canceled")
        finish_session(spec_dir, active["owner"])


def _prepare_owned_modify(spec_dir, active, request):
    import modify_session
    from meta_helper import save_modify_request

    phase = active.get("phase")
    if active["kind"] != "modify" or phase not in ("selected", "snapshot", "saving-request"):
        sys.exit(f"{spec_dir}: cannot begin modify during {active['kind']} phase {phase}")
    owner = active["owner"]
    meta = load_meta(spec_dir)
    if meta is None or type(meta.version) is not int or meta.version < 1:
        sys.exit(f"{spec_dir}: expected metadata with a valid baseline version")
    prompts = meta.prompts if isinstance(meta.prompts, list) else []
    if phase == "selected":
        active = update_session(spec_dir, owner, phase="snapshot", baseline_version=meta.version)
    if phase == "saving-request":
        saved = prompts[-1] if prompts else None
        if (request is None or len(prompts) != active.get("request_count")
                or not isinstance(saved, dict) or saved.get("text") != request):
            sys.exit(f"{spec_dir}: request save is unverified; inspect the pre-action and metadata")
    else:
        modify_session.begin(spec_dir, baseline_version=active["baseline_version"])
        if request is not None:
            update_session(spec_dir, owner, phase="saving-request", request_count=len(prompts) + 1)
            save_modify_request(spec_dir, request)
    update_session(spec_dir, owner, phase="editing")


def _do_modify_session(args):
    import modify_session
    from published_revision import guard_create, publication_lock

    try:
        spec_dir = _modify_spec_dir(args.name)
        with publication_lock(spec_dir) as active:
            guard_create(spec_dir)
            if args.staged:
                if not active or active["kind"] != "modify":
                    sys.exit("Staged modify preparation requires an owned modify session")
                request = sys.stdin.read() if args.stdin_flag else None
                _prepare_staged_modify(spec_dir, active, request)
            elif active and active.get("staged"):
                sys.exit("This owned modification requires --staged")
            elif active:
                request = sys.stdin.read() if args.stdin_flag else None
                _prepare_owned_modify(spec_dir, active, request)
            else:
                modify_session.begin(spec_dir)
                if args.stdin_flag:
                    from meta_helper import save_modify_request

                    save_modify_request(spec_dir)
    except KeyboardInterrupt:
        if not args.stdin_flag:
            raise
        sys.exit("Modify request save interrupted. Check the spec state before starting again.")
    except (OSError, RuntimeError, ValueError) as exc:
        sys.exit(str(exc))


def _prepare_staged_modify(spec_dir, active, request):
    from modify_stage import (
        begin_stage,
        materialize,
        read_staged_meta,
        update_stage,
        verify_editing,
    )

    phase = active.get("phase")
    if phase == "selected":
        active = update_session(
            spec_dir, active["owner"], phase="stage-copy", staged=True,
            stage_id=begin_stage(spec_dir)["stage_id"],
        )
        phase = "stage-copy"
    if not active.get("staged") or phase not in (
        "stage-copy", "stage-ready", "stage-request-saving", "editing",
    ):
        raise ValueError(f"{spec_dir}: cannot prepare staged modify in phase {phase}")
    digest = _request_digest(request) if request is not None else None
    if phase == "stage-copy":
        _, files = materialize(spec_dir, {**active, "request_digest": digest})
        active = update_stage(
            spec_dir, active, phase="stage-ready", baseline_files=files, request_digest=digest,
        )
        phase = "stage-ready"
    if phase == "stage-ready" and active.get("request_digest", "") != digest:
        raise ValueError("retry with the original staged request")
    baseline, candidate = verify_editing(spec_dir, active)
    meta = read_staged_meta(candidate)
    if phase == "stage-ready":
        if request is None:
            update_stage(spec_dir, active, phase="editing", pre_action="not_needed")
        else:
            active = _run_staged_pre_action(spec_dir, active, meta, request)
            phase = "stage-request-saving"
            meta = read_staged_meta(candidate)
    if phase in ("stage-request-saving", "editing") and active.get("pre_action") not in (
        "succeeded", "not_needed",
    ):
        raise ValueError("unverified modify pre-action")
    if phase == "stage-request-saving":
        from meta_helper import write_modify_request

        if request is None or _request_digest(request) != active.get("request_digest"):
            raise ValueError(f"{candidate / META_FILE}: retry with the original staged request")
        recorded = _staged_request(baseline, meta)
        if recorded is None:
            write_modify_request(meta, request, candidate)
        elif not isinstance(recorded, dict) or recorded.get("text") != request:
            raise ValueError(f"{candidate / META_FILE}: request differs from staged preparation")
        update_stage(spec_dir, active, phase="editing")
    elif phase == "editing" and (request is not None or active.get("request_digest") is not None):
        recorded = _staged_request(baseline, meta)
        original = recorded.get("text") if isinstance(recorded, dict) else None
        if (not isinstance(original, str)
                or _request_digest(original) != active.get("request_digest")
                or request is not None and original != request):
            raise ValueError(f"{candidate / META_FILE}: request differs from staged preparation")
    main = manifest_entries(meta.artifacts)[0]
    print(json.dumps({"staging_path": str(candidate), "main_path": main.path}))


def _request_digest(request):
    import hashlib

    return hashlib.sha256(request.encode("utf-8")).hexdigest()


def _staged_request(baseline, meta):
    from modify_stage import read_staged_meta

    previous = read_staged_meta(baseline).prompts
    index = len(previous) if isinstance(previous, list) else 0
    prompts = meta.prompts if isinstance(meta.prompts, list) else []
    return prompts[index] if index < len(prompts) else None


def _run_staged_pre_action(spec_dir, active, meta, request):
    from meta_helper import run_metadata_pre_action
    from modify_stage import update_stage

    started = False

    def before_execute():
        nonlocal started, active
        active = update_stage(
            spec_dir, active, phase="stage-request-running", pre_action="started",
            request_digest=_request_digest(request),
        )
        started = True

    try:
        ran = run_metadata_pre_action(spec_dir, meta, "modify", before_execute=before_execute)
    except (Exception, SystemExit):
        if started:
            update_stage(spec_dir, active, pre_action="failed")
        raise
    return update_stage(
        spec_dir, active, phase="stage-request-saving",
        pre_action="succeeded" if ran else "not_needed", request_digest=_request_digest(request),
    )


def validate_create_name(name: str, description: str) -> dict:
    """Validate Phase 3 create name/description; return normalized fields.

    Raises ValueError with a human-readable reason on failure.
    """
    if name is None or not str(name).strip():
        raise ValueError("name is required and must be non-empty.")
    name = str(name).strip()

    if DATE_PREFIX_PATTERN.match(name):
        raise ValueError(
            f"name '{name}' must not include a YYYY-MM-DD-HH-MM- date "
            "prefix; prepare-spec adds it."
        )

    if not CREATE_NAME_PATTERN.match(name):
        raise ValueError(
            f"invalid name '{name}'. Must match [a-z0-9][a-z0-9-]* "
            "(lowercase letters, digits, hyphens; must start with "
            "alphanumeric)."
        )

    name_bytes = len(name.encode("utf-8"))
    if name_bytes > MAX_CREATE_NAME_BYTES:
        raise ValueError(
            f"name '{name}' is {name_bytes} bytes; must be at most "
            f"{MAX_CREATE_NAME_BYTES} bytes."
        )

    if description is None:
        raise ValueError("description is required and must be non-empty.")
    description = str(description)
    if not description.strip():
        raise ValueError("description is required and must be non-empty.")
    if "\n" in description or "\r" in description:
        raise ValueError(
            "description must be a single line (no embedded newlines)."
        )

    return {"name": name, "description": description.strip()}


def _do_validate_name(args):
    """CLI: validate create name/description; print JSON on success."""
    try:
        result = validate_create_name(args.name, args.description)
    except ValueError as e:
        logger.error("Error: %s", e)
        sys.exit(1)
    print(json.dumps(result))


def _require_spex_root() -> str:
    """Return spex_root or exit with an error."""
    import config as cfg

    spex_root = cfg.get_project_context().spex_root
    if not spex_root:
        logger.error(
            "Error: cannot determine spex_root. "
            "Configure .spex.toml with spex_root.",
        )
        sys.exit(1)
    return spex_root


def _begin_temporary_log() -> tuple[str, Path]:
    """Create a fresh directory, retrying an ID collision."""
    from debug_log import temporary_log_dir

    spex_root = _require_spex_root()
    for _ in range(10):
        log_id = secrets.token_hex(16)
        directory = temporary_log_dir(spex_root, log_id)
        directory.parent.mkdir(parents=True, exist_ok=True)
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            continue
        return log_id, directory
    raise OSError("could not allocate a unique temporary log ID")


def _do_begin_log(log_route, checkout=None) -> None:
    from debug_log import CREATE_CHECKOUT_NAME, DEBUG_LOG_NAME

    try:
        log_id, directory = _begin_temporary_log()
        if checkout is not None:
            atomic_write_json(directory / CREATE_CHECKOUT_NAME, checkout)
    except (OSError, ValueError) as exc:
        sys.exit(f"Error starting create log: {exc}")
    if log_route is not None:
        log_route.directory = directory
    print(json.dumps({"log_id": log_id, "log_path": str(directory / DEBUG_LOG_NAME)}))


def _do_end_log(args) -> None:
    from debug_log import temporary_log_dir

    try:
        directory = temporary_log_dir(_require_spex_root(), args.log_id)
        shutil.rmtree(directory)
    except FileNotFoundError:
        return
    except (OSError, ValueError) as exc:
        sys.exit(f"Error ending create log: {exc}")


def _append_create_debug_anchor(log_path: Path, line: str) -> None:
    """Append a CREATE debug anchor; propagate OSError (hard success signal).

    Unlike APPLY's soft ``append_debug_anchor`` (tee best-effort), CREATE
    handoff/post-action anchors must fail loud so prepare can restore
    its temporary logs if the prepare-ok marker cannot be written.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    text = line if line.endswith("\n") else f"{line}\n"
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(text)


def _append_prepare_anchor(spec_dir: Path, spec_name: str) -> tuple[Path, int, bytes] | None:
    from debug_log import debug_enabled, prepare_spec_log_parent, spec_debug_log_path

    if debug_enabled(sys.argv):
        log_path = spec_debug_log_path(spec_dir)
        if not prepare_spec_log_parent(log_path):
            raise OSError(f"Cannot write spec log: {log_path}")
        offset = log_path.stat().st_size if log_path.exists() else 0
        anchor = f"===== CREATE prepare-spec ok name={spec_name} =====\n"
        _append_create_debug_anchor(log_path, anchor)
        return log_path, offset, anchor.encode("utf-8")
    return None


def _remove_prepare_anchor(log_path: Path, offset: int, anchor: bytes) -> None:
    """Undo the marker before returning the logs of a failed preparation."""
    try:
        with log_path.open("r+b") as handle:
            handle.seek(offset)
            if handle.read(len(anchor)) == anchor:
                tail = handle.read()
                handle.seek(offset)
                handle.write(tail)
                handle.truncate()
    except OSError as err:
        logger.warning("Could not remove prepare marker from %s: %s", log_path, err)


def create_spec(spec, specs_dir, auto_prefix=True):
    """Create a spec directory under specs_dir.

    Returns (spec_name, spec_dir) tuple.
    Raises ValueError on invalid input, FileExistsError if spec exists.
    """
    specs_dir = Path(specs_dir)

    if not DATE_PREFIX_PATTERN.match(spec) and auto_prefix:
        prefix = datetime.now().strftime("%Y-%m-%d-%H-%M")
        spec = f"{prefix}-{spec}"

    if not SPEC_NAME_PATTERN.match(spec):
        raise ValueError(
            f"invalid spec name '{spec}'. "
            "Must match YYYY-MM-DD-HH-MM-<name> with [a-z0-9-]."
        )

    if len(spec.encode("utf-8")) > MAX_SPEC_NAME_BYTES:
        raise ValueError(f"spec name '{spec}' exceeds {MAX_SPEC_NAME_BYTES} bytes.")

    spec_dir = specs_dir / spec
    if spec_dir.exists():
        raise FileExistsError(f"'{spec}' already exists, use a different name.")

    specs_dir.mkdir(parents=True, exist_ok=True)
    spec_dir.mkdir()
    return (spec, spec_dir)


def is_incomplete_spec_dir(spec_dir: Path) -> bool:
    """True when a directory exists but has no main document yet.

    Prefer :func:`is_incomplete_spec_stub` before deleting; this helper only
    answers whether the main document is missing.
    """
    path = Path(spec_dir)
    if not path.is_dir():
        return False
    meta = load_meta(path)
    main = manifest_entries(meta.artifacts if meta else [])[0]
    main_path = path / main.path
    return not (main_path.exists() or main_path.is_symlink())


def is_incomplete_spec_stub(
    spec_dir: Path,
    specs_dir: Path | str | None = None,
) -> bool:
    """True for a prepare-spec stub that is safe to discard.

    Requires a dated spec directory name, no ``spec.md``, and either an empty
    directory or only stub allowlist files with prepare-stage metadata. When
    ``specs_dir`` is set, the path must be a direct child of that directory.
    """
    path = Path(spec_dir)
    if path.is_symlink() or not is_incomplete_spec_dir(path):
        return False
    if not SPEC_NAME_PATTERN.match(path.name):
        return False
    if specs_dir is not None:
        parent = path.parent.resolve()
        expected = Path(specs_dir).resolve()
        if parent != expected:
            return False
    entries = list(path.iterdir())
    if not entries:
        return True
    from debug_log import spec_logs_only

    meta_path = path / "meta.json"
    if not meta_path.is_file() or meta_path.is_symlink():
        return False
    meta = load_meta(path)
    if meta is None or meta.version != 1 or manifest_entries(meta.artifacts) != (DEFAULT_MAIN,):
        return False
    return spec_logs_only(
        [entry for entry in entries if entry.name != "meta.json"],
    )


def discard_incomplete_spec(
    spec_dir: Path,
    specs_dir: Path | str | None = None,
) -> bool:
    """Remove a prepare-spec stub directory.

    Returns True if the directory was removed. Raises ValueError when the
    path exists but is not a safe stub (has ``spec.md``, unexpected files,
    bad name, or wrong parent under ``specs_dir``).
    """
    path = Path(spec_dir)
    if not path.exists():
        return False
    if not path.is_dir():
        raise ValueError(f"Not a spec directory: {path}")
    with guard_spec(path, write=True):
        return _discard_stub(path, specs_dir)


def _discard_stub(path, specs_dir):
    if not is_incomplete_spec_dir(path):
        raise ValueError(
            f"Refusing to discard '{path.name}': main document already exists"
        )
    if not is_incomplete_spec_stub(path, specs_dir=specs_dir):
        raise ValueError(
            f"Refusing to discard '{path.name}': not a prepare-spec stub "
            "(require dated name under specs/, empty or meta.json-only "
            "with optional debug.log files)"
        )
    shutil.rmtree(path)
    return True


def _write_meta(spec_dir, ctx, prompt, timestamp, description="", *, task_mode=SOFTWARE):
    """Write meta.json into spec_dir with project context and prompt."""
    multi_spec = ctx.config.get("multi_spec", False)
    if not isinstance(multi_spec, bool):
        raise ValueError("[spex].multi_spec must be a boolean")
    meta = SpecMeta(
        name=strip_date_prefix(Path(spec_dir).name),
        project_name=ctx.project_name,
        remote_url=ctx.remote_url,
        branch=ctx.branch,
        user_name=ctx.user_name,
        user_email=ctx.user_email,
        created_at=timestamp,
        prompts=[{"text": prompt, "timestamp": timestamp}] if prompt else [],
        description=wrap_text(description) if description else "",
        task_mode=task_mode,
        artifacts=[asdict(DEFAULT_MAIN)],
        multi_spec=multi_spec,
        format=DESIGN_FORMAT if multi_spec else None,
    )
    meta_path = Path(spec_dir) / "meta.json"
    atomic_write_json(meta_path, meta.to_dict())
    return meta


def list_working_tree_dirty_paths(
    cwd: str | Path | None = None,
) -> list[str]:
    """Return relative dirty paths from ``git status --porcelain``.

    Reuses ``apply_helper.parse_porcelain_paths`` for path extraction.
    Raises ``subprocess.CalledProcessError`` on git failure.
    """
    from apply_helper import parse_porcelain_paths

    porcelain = subprocess.check_output(
        ["git", "status", "--porcelain"],
        cwd=cwd,
        text=True,
        stderr=subprocess.PIPE,
    )
    paths: list[str] = []
    for line in porcelain.splitlines():
        if line:
            paths.extend(parse_porcelain_paths(line))
    return paths


def validate_create_branch(
    config: dict, cwd: str | Path | None = None,
) -> str:
    """Validate whether branch creation is enabled and feasible.

    Prints errors to stderr and exits on failure.
    Returns the current branch name on success.
    """
    from branch import get_current_branch, switch_branch

    try:
        current = get_current_branch(cwd)
    except subprocess.CalledProcessError as e:
        logger.error(f"Error: cannot determine current branch: {e}")
        sys.exit(1)
    except RuntimeError as e:
        logger.error(f"Error: {e}")
        sys.exit(1)

    if not bool(config["branch_management"]):
        logger.info("Note: branch management is not enabled in .spex.toml, "
                    "will not create new branch for spec.")
        return current

    main_branch = config["main_branch_name"]
    if main_branch and current != main_branch:
        try:
            dirty_paths = list_working_tree_dirty_paths(cwd)
        except subprocess.CalledProcessError as e:
            logger.error(
                "Error: cannot check working tree status: %s",
                e.stderr.strip() if e.stderr else e,
            )
            sys.exit(1)
        if dirty_paths:
            logger.error(
                "Working tree is dirty; refusing to switch to '%s'. "
                "Commit or stash first, or switch manually: %s",
                main_branch,
                dirty_paths,
            )
            sys.exit(1)
        logger.warning(
            f"Warning: current branch '{current}' does not match "
            f"main_branch_name '{main_branch}'. "
            f"Switching to '{main_branch}'...",
        )
        try:
            switch_branch(main_branch, cwd)
        except subprocess.CalledProcessError as e:
            logger.error(
                f"Error: failed to switch to '{main_branch}': "
                f"{e.stderr.strip() or e}",
            )
            sys.exit(-1)
        logger.info(f"Switched to branch '{main_branch}'.")
        return main_branch

    if current.startswith(DEFAULT_SPEX_BRANCH_PREFIX):
        logger.error(
            f"Error: current branch '{current}' starts with "
            f"'{DEFAULT_SPEX_BRANCH_PREFIX}'.\n"
            f"Hint: configure 'main_branch_name' in .spex.toml "
            f"to enable automatic branch switching.",
        )
        sys.exit(1)

    return current


def cli_create_validate() -> None:
    """CLI: validate branch creation feasibility."""

    import config as cfg

    ctx = cfg.get_project_context()
    current = validate_create_branch(ctx.config, cwd=ctx.main_worktree)
    if current:
        logger.info(f"Valid: currently on branch '{current}'")


def _verify_create_checkout(worktree, branch=None) -> dict[str, str]:
    """Compare the requested checkout to Git's view of the invoking directory."""
    if not isinstance(worktree, str) or not Path(worktree).is_absolute():
        raise ValueError("expected worktree must be an absolute path")
    expected = Path(worktree).resolve()
    env = bound_git_environment()
    root = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], env=env, text=True, capture_output=True,
    )
    if root.returncode:
        raise ValueError(
            f"expected worktree {expected}, could not resolve Git root at {Path.cwd()}"
        )
    actual = Path(root.stdout.rstrip("\n")).resolve()
    if actual != expected:
        raise ValueError(f"expected worktree {expected}, found {actual}")
    head = subprocess.run(
        ["git", "symbolic-ref", "--quiet", "HEAD"], env=env, text=True, capture_output=True,
    )
    ref = head.stdout.rstrip("\n")
    if head.returncode or not ref.startswith("refs/heads/"):
        expected_branch = branch or "an attached branch"
        raise ValueError(f"expected branch {expected_branch} in {actual}, found detached HEAD")
    actual_branch = ref.removeprefix("refs/heads/")
    if branch is not None and actual_branch != branch:
        raise ValueError(f"expected branch {branch!r} in {actual}, found {actual_branch!r}")
    return {"worktree": str(actual), "branch": actual_branch}


def _guarded_create_precheck(worktree, branch):
    from config import get_project_context

    checkout = _verify_create_checkout(worktree, branch)
    config = get_project_context().config
    if config["branch_management"]:
        main_branch = config["main_branch_name"]
        if main_branch and main_branch != checkout["branch"]:
            raise ValueError(
                f"expected configured branch {main_branch!r} in {checkout['worktree']}, "
                f"found {checkout['branch']!r}"
            )
        if checkout["branch"].startswith(DEFAULT_SPEX_BRANCH_PREFIX):
            raise ValueError(f"cannot create a spec from branch {checkout['branch']!r}")
    return checkout


def _verify_create_log_checkout(directory, ctx):
    """Recheck a bound log before publishing anything to the specification directory."""
    from debug_log import CREATE_CHECKOUT_NAME

    path = directory / CREATE_CHECKOUT_NAME
    if path.is_symlink():
        raise ValueError(f"invalid create checkout record: {path}")
    if not path.exists():
        return
    if not path.is_file():
        raise ValueError(f"invalid create checkout record: {path}")
    checkout = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(checkout, dict) or not isinstance(checkout.get("branch"), str):
        raise ValueError(f"invalid create checkout record: {path}")
    verified = _verify_create_checkout(checkout.get("worktree"), checkout["branch"])
    if ctx.top_workdir != Path(verified["worktree"]) or ctx.branch != verified["branch"]:
        raise ValueError(
            f"expected project context {verified['worktree']} on {verified['branch']!r}, "
            f"found {ctx.top_workdir} on {ctx.branch!r}"
        )


def _do_precheck(args, log_route=None) -> None:
    """Validate create branch state, then optionally allocate a log."""
    checkout = None
    try:
        if args.expected_worktree is not None:
            checkout = _guarded_create_precheck(args.expected_worktree, args.expected_branch)
        elif args.expected_branch is not None:
            raise ValueError("--expected-branch requires --expected-worktree")
        else:
            cli_create_validate()
    except (OSError, ValueError) as err:
        sys.exit(str(err))
    if args.begin_log:
        _do_begin_log(log_route, checkout)


def _do_prepare_spec(args, log_route=None):
    try:
        if args.log_id is not None and log_route is None:
            from debug_log import TemporaryLogRoute, temporary_log_dir

            log_route = TemporaryLogRoute(temporary_log_dir(_require_spex_root(), args.log_id))
        source = log_route.directory if log_route is not None else None
        exit_code = _prepare_spec(args, log_route)
    except (Exception, SystemExit) as err:
        logger.error("Error preparing spec: %s", err)
        if args.log_id is not None and log_route is not None and source is not None:
            _report_prepare_retry(args, source, log_route.directory)
        sys.exit(3)
    if exit_code:
        sys.exit(exit_code)


def _report_prepare_retry(args, source: Path, current: Path) -> None:
    if current != source:
        logger.error(
            "Logs for ID %s remain at %s. Move that directory back to %s after "
            "fixing the rollback error, then discard the incomplete spec with: %s",
            args.log_id, current, source, shlex.join([
                "spex", "create-helper", "discard-incomplete", "--name", current.parent.name,
            ]),
        )
    command = [
        "spex", "create-helper", "prepare-spec", "--log-id", args.log_id,
        "--description", args.description, "--name", args.name, "--mode", args.mode,
    ]
    logger.error("Retry with the original requirement on stdin: %s", shlex.join(command))


def _prepare_spec(args, log_route=None):
    """Create spec directory and return JSON with metadata."""
    import config as cfg
    import hooks
    import prompt as prompt_mod
    from common import get_specs_dir, local_iso_timestamp
    from template import TemplateError

    prompt = "" if sys.stdin.isatty() else sys.stdin.read().strip()

    try:
        validated = validate_create_name(args.name, args.description)
    except ValueError as e:
        logger.error("Error: %s", e)
        return 1

    ctx = cfg.get_project_context()
    source = log_route.directory if log_route is not None else None
    if source is not None:
        _verify_create_log_checkout(source, ctx)

    specs_dir = get_specs_dir()
    try:
        spec_name, spec_dir = create_spec(validated["name"], specs_dir)
    except (ValueError, FileExistsError) as e:
        logger.error(f"Error: {e}")
        return 1

    try:
        timestamp = local_iso_timestamp()
        meta = _write_meta(
            spec_dir, ctx, prompt, timestamp, validated["description"],
            task_mode=args.mode,
        )

        filename = template_filename("create-spec", args.mode)
        template_error = False
        try:
            spec_prompt = prompt_mod.render_prompt(
                "create-spec",
                metadata={
                    "prompt_context": prompt, "spec_name": spec_name, "task_mode": args.mode,
                },
            )
            if not spec_prompt.strip():
                raise TemplateError("Rendered prompt is empty")
        except SystemExit:
            # Required metadata validation already reports the missing fields.
            logger.error("Invalid metadata for %s.", filename)
            template_error = True
        except (OSError, UnicodeError, TemplateError) as err:
            logger.error("Error rendering %s: %s", filename, err)
            template_error = True

        if template_error:
            discard_incomplete_spec(spec_dir, specs_dir=specs_dir)
            return 2

        result = {
            "spec_name": spec_name,
            "spec_path": str(spec_dir),
            "spec_template": prompt_mod.render_prompt("spec-template", spec_name),
            "spec_prompt": spec_prompt,
            "task_mode": args.mode,
            "multi_spec": meta.multi_spec,
        }
        rendered = json.dumps(result, indent=2)
        with log_route.handoff(spec_dir) if log_route is not None else nullcontext():
            anchor = _append_prepare_anchor(spec_dir, spec_name)
            spex_branch = DEFAULT_SPEX_BRANCH_PREFIX + strip_date_prefix(spec_name)
            try:
                hooks.run_pre_action(
                    "create",
                    {"spex_branch": spex_branch},
                    workdir=ctx.top_workdir,
                    spec_name=spec_name,
                )
                print(rendered)
            except BaseException:
                if log_route is not None and anchor is not None:
                    _remove_prepare_anchor(*anchor)
                raise
    except BaseException:
        # prepare-spec owns the new directory until success; roll back stubs
        # so a retry with another name does not leave meta-only trees.
        if log_route is None or log_route.directory == source:
            try:
                discard_incomplete_spec(spec_dir, specs_dir=specs_dir)
            except ValueError as err:
                logger.warning("prepare-spec rollback skipped: %s", err)
        raise


def _do_discard_incomplete(args):
    """Remove a prepared spec directory that never received spec.md."""
    from common import get_specs_dir

    specs_dir = get_specs_dir()
    # resolve_spec_dir exits on missing / ambiguous names.
    spec_dir = resolve_spec_dir(args.name, specs_dir)
    try:
        removed = discard_incomplete_spec(spec_dir, specs_dir=specs_dir)
    except ValueError as e:
        logger.error("Error: %s", e)
        sys.exit(1)
    print(json.dumps({
        "discarded": removed,
        "spec_path": str(spec_dir),
    }, indent=2))


def cli_prepare_spec(argv=None):
    """CLI: create spec directory and return JSON with metadata."""

    args = _build_parser().parse(["prepare-spec"] + (argv or []))
    _do_prepare_spec(args)


def _git_diagnostic(exc):
    if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
        stderr = exc.stderr
        return (stderr.decode(errors="replace") if isinstance(stderr, bytes) else stderr).strip()
    return str(exc)


def _description_worktree(meta: SpecMeta, env: dict[str, str]) -> Path:
    errors = []
    for recorded in dict.fromkeys((meta.main_worktree, meta.workdir)):
        if not recorded:
            continue
        cwd = Path(recorded)
        try:
            if not cwd.is_absolute():
                raise ValueError("Expected an absolute worktree path.")
            result = subprocess.run(
                ["git", "rev-parse", "--show-toplevel"],
                cwd=cwd, capture_output=True, text=True, check=True, env=env,
            )
            if Path(result.stdout.rstrip("\n")).resolve() != cwd.resolve():
                raise ValueError("Recorded path is not the worktree root.")
            return cwd
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            errors.append(f"{recorded}: {_git_diagnostic(exc)}")
    details = "; ".join(errors) or "No worktree path was recorded."
    raise ValueError(f"Spec repository is unavailable: {details}")


def _restore_branch_description(worktree, branch, value):
    from branch import get_branch_description, set_branch_description, unset_branch_description

    env = bound_git_environment()
    cwd = _description_worktree(SpecMeta(workdir=worktree), env)
    try:
        if get_branch_description(branch, cwd, env=env) != value:
            if value is None:
                unset_branch_description(branch, cwd, env=env)
            else:
                set_branch_description(branch, value, cwd, env=env)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ValueError(f"{cwd}: branch.{branch}.description: {_git_diagnostic(exc)}") from exc


def _sync_modified_description(
    meta_path: Path, meta: SpecMeta, description: str, *, publishing=False,
) -> None:
    from branch import (
        get_branch_description,
        has_local_branch,
        set_branch_description,
        unset_branch_description,
    )

    branch = meta.spex_branch
    env = bound_git_environment()
    cwd = _description_worktree(meta, env) if branch else None
    changed_git = False
    try:
        if cwd is not None and has_local_branch(branch, cwd, env=env):
            previous = get_branch_description(branch, cwd, env=env)
            if previous != description:
                if publishing:
                    from modify_session import remember_branch_description

                    remember_branch_description(meta_path.parent, cwd, branch, previous)
                set_branch_description(branch, description, cwd, env=env)
                changed_git = True
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise ValueError(f"{cwd}: branch.{branch}.description: {_git_diagnostic(exc)}") from exc

    if meta.description == description:
        return
    meta.description = description
    try:
        atomic_write_json(meta_path, meta.to_dict())
    except OSError as exc:
        if changed_git:
            try:
                if previous is None:
                    unset_branch_description(branch, cwd, env=env)
                else:
                    set_branch_description(branch, previous, cwd, env=env)
            except (OSError, subprocess.CalledProcessError) as rollback_error:
                raise ValueError(
                    f"{exc}; could not restore branch.{branch}.description in "
                    f"{cwd}: {_git_diagnostic(rollback_error)}"
                ) from rollback_error
        raise


def _do_register_artifacts(args):
    spec_dir = resolve_spec_dir(args.name)
    with guard_spec_command(spec_dir, write=True):
        _register_artifacts(spec_dir)


def _read_manifest():
    payload = json.load(sys.stdin)
    manifest = payload.get("artifacts") if isinstance(payload, dict) else None
    if not isinstance(manifest, list) or not manifest or any(
        not isinstance(entry, dict) or not {"path", "role", "kind", "format"} <= entry.keys()
        for entry in manifest
    ):
        raise ValueError("Expected a complete artifacts array with path, role, kind, and format")
    return manifest


def _do_stage_artifacts(args):
    from modify_stage import editing_directory, replace_manifest

    spec_dir = _modify_spec_dir(args.name)
    with guard_spec_command(spec_dir, write=True) as active:
        candidate = editing_directory(spec_dir, active, write=True)
        if candidate == spec_dir:
            sys.exit("stage-artifacts requires an owned staged modification")
        try:
            replace_manifest(candidate, _read_manifest())
        except (OSError, ValueError) as exc:
            sys.exit(str(exc))


def _register_artifacts(spec_dir):
    from artifact_links import validate_document_links
    from config import get_project_context

    meta_path = spec_dir / META_FILE
    try:
        for name in (TODO_FILE, TODO_LOCK):
            path = spec_dir / name
            if path.exists() or path.is_symlink():
                raise ValueError(f"{path}: register artifacts before planning tasks; use modify")
        if spec_dir.is_symlink() or meta_path.is_symlink() or not meta_path.is_file():
            raise ValueError(f"Expected regular spec metadata at {meta_path}")
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"{meta_path}: expected a metadata object")
        multi_spec = data.get("multi_spec", False)
        if not isinstance(multi_spec, bool):
            raise ValueError(f"{meta_path}: multi_spec must be a boolean")
        ctx = get_project_context()
        if not ctx.is_related_to(data):
            raise ValueError(f"Spec {spec_dir.name!r} is bound to a different Git checkout")
        artifacts = resolve_artifacts(spec_dir, _read_manifest())
        if not multi_spec and artifacts != (DEFAULT_MAIN,):
            raise ValueError("multi_spec=false allows only the default spec.md main document")
        validate_artifact_layout(spec_dir, artifacts, data.get("format"))
        validate_document_links(spec_dir, artifacts, worktree=ctx.top_workdir)
        atomic_write_json(meta_path, {**data, "artifacts": [asdict(item) for item in artifacts]})
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))


def _do_post_action(args, *, spec_dir=None, before_notify=None, validate_references=False):
    spec_dir = spec_dir or resolve_spec_dir(args.name)
    with guard_spec_command(spec_dir, write=True):
        _post_action(
            args, spec_dir, before_notify=before_notify, validate_references=validate_references,
        )


def _post_action(
    args, spec_dir, *, validate_references, before_notify=None, before_execute=None,
    sync_description=True,
):
    """Validate todo.json and trigger post-action hook."""
    from common import parse_front_matter_description
    from config import get_project_context
    from todo_helper import validate_todo

    json_path = spec_dir / "todo.json"

    if not json_path.is_file():
        logger.error(f"Error: {json_path} not found.")
        sys.exit(1)

    data = validate_todo(json_path, allow_empty=False)
    logger.info(f"OK: {len(data)} step(s) validated.")

    # Synchronize the main document's description.
    meta_data = load_meta(spec_dir)
    try:
        if validate_references:
            from artifact_context import validate_task_references

            validate_task_references(spec_dir, meta_data.artifacts if meta_data else [], data)
            if meta_data and meta_data.format is not None:
                from artifact_links import validate_document_links

                artifacts = resolve_artifacts(spec_dir, meta_data.artifacts)
                validate_artifact_layout(spec_dir, artifacts, meta_data.format)
                worktree = bound_repository_worktree(
                    meta_data.to_dict(), get_project_context(), spec_dir,
                )
                validate_document_links(spec_dir, artifacts, worktree=worktree)
        spec_content = read_main_artifact(spec_dir, meta_data.artifacts if meta_data else [])
    except ArtifactError as exc:
        sys.exit(str(exc))
    if sync_description and spec_content is not None:
        desc = parse_front_matter_description(spec_content)
        if desc:
            meta_path = spec_dir / "meta.json"
            description = wrap_text(desc)
            if args.event_type == "modify":
                if meta_data is None:
                    sys.exit(f"Could not read spec metadata: {meta_path}")
                try:
                    _sync_modified_description(
                        meta_path, meta_data, description, publishing=before_notify is not None,
                    )
                except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                    sys.exit(f"Could not synchronize the spec description: {_git_diagnostic(exc)}")
            else:
                meta_data = meta_data or SpecMeta()
                meta_data.description = description
                atomic_write_json(meta_path, meta_data.to_dict())

    import hooks
    from debug_log import debug_enabled, prepare_spec_log_parent, spec_debug_log_path

    meta = load_meta(spec_dir)
    spec_name = spec_dir.name
    ctx = get_project_context()
    workdir = (meta.workdir if meta else "") or (
        str(ctx.top_workdir) if ctx.in_git_workdir() else None
    )
    done = sum(
        1 for item in data
        if isinstance(item, dict) and item.get("completed_at")
    )
    undone = len(data) - done
    spex_branch = meta.spex_branch if meta else ""

    if debug_enabled(sys.argv):
        log_path = spec_debug_log_path(spec_dir)
        if not prepare_spec_log_parent(log_path):
            raise OSError(f"Cannot write spec log: {log_path}")
        _append_create_debug_anchor(
            log_path,
            f"===== CREATE post-action ok name={spec_name} "
            f"steps={len(data)} =====",
        )

    if before_notify is not None and not before_notify(data):
        return
    options = {}
    if before_execute is not None:
        options = {"before_execute": before_execute, "require_success": True}
    try:
        hooks.run_post_action(
            args.event_type,
            {"spex_branch": spex_branch, "done": done, "undone": undone},
            workdir or None,
            spec_name,
            **options,
        )
    except Exception as exc:
        if before_notify is None:
            raise
        logger.warning("Could not send %s post-action notification: %s", args.event_type, exc)


def cli_post_action(argv=None):
    """CLI: validate todo.json and trigger post-action hook."""

    args = _build_parser().parse(["post-action"] + (argv or []))
    _do_post_action(args)


def _commit_finalized_todo(spec_name, todo_path, backup_path, *, modify=False, session=None):
    """Commit the todo transaction with a commit-only recovery diagnostic."""
    import todo_helper

    attempts = 2 if modify else 1
    for attempt in range(attempts):
        try:
            todo_helper.cmd_transaction(todo_path, "commit", publication_locked=True)
            return
        except (SystemExit, UnicodeError) as exc:
            if isinstance(exc, UnicodeError):
                logger.error("Could not read %s: %s", todo_path, exc)
            if attempt + 1 < attempts:
                logger.info("Retrying todo transaction commit for %s.", spec_name)
                continue
            if modify:
                logger.error("Todo transaction backup: %s", backup_path)
            if session:
                recovery = "resume-modify" if session.get("staged") else "finalize-modify"
                logger.error(
                    "Recovery command with the same SPEX_SPEC_SESSION: "
                    "spex create-helper %s %s",
                    recovery, shlex.quote(spec_name),
                )
            else:
                logger.error(
                    "Recovery command: spex todo-helper transaction commit %s",
                    shlex.quote(spec_name),
                )
            if modify:
                sys.exit(3)
            raise


def capture_branch_description(plan):
    """Capture the prepublication Git branch description for rollback."""
    from branch import get_branch_description, has_local_branch

    meta = SpecMeta.from_dict(plan.metadata)
    if not plan.frontmatter_description or not meta.spex_branch:
        return None
    env = bound_git_environment()
    worktree = _description_worktree(meta, env)
    if not has_local_branch(meta.spex_branch, worktree, env=env):
        return None
    return {
        "worktree": str(worktree), "branch": meta.spex_branch,
        "before": get_branch_description(meta.spex_branch, worktree, env=env),
        "after": plan.metadata["description"],
    }


def sync_staged_branch_description(spec_dir, state, *, restore=False):
    """Sync only the branch recorded in the durable publication intent."""
    from branch import (
        get_branch_description,
        has_local_branch,
        set_branch_description,
        unset_branch_description,
    )

    if state is None:
        return
    meta = load_meta(spec_dir)
    env = bound_git_environment()
    worktree = _description_worktree(meta, env)
    branch = state["branch"]
    if (str(worktree) != state["worktree"] or meta.spex_branch != branch
            or not has_local_branch(branch, worktree, env=env)):
        raise ValueError(f"{spec_dir}: staged description branch changed: {branch}")
    previous = get_branch_description(branch, worktree, env=env)
    if previous not in (state["before"], state["after"]):
        raise ValueError(f"{spec_dir}: branch description changed outside the modification")
    desired = state["before" if restore else "after"]
    if previous != desired:
        if desired is None:
            unset_branch_description(branch, worktree, env=env)
        else:
            set_branch_description(branch, desired, worktree, env=env)
        if get_branch_description(branch, worktree, env=env) != desired:
            raise ValueError(f"{spec_dir}: could not verify the branch description")


def _resume_modify(spec_dir, args, active):
    phase = active["phase"]
    if phase == "stage-request-running":
        from modify_stage import update_stage, verify_editing

        if active.get("pre_action") not in ("started", "failed"):
            raise ValueError("invalid pre-action state for interrupted request")
        if not args.confirm_hook_succeeded:
            raise ValueError(
                "pre-action may have external side effects; verify its outcome before "
                "using resume-modify --confirm-hook-succeeded with --stdin",
            )
        request = sys.stdin.read() if args.stdin_flag else None
        if request is None or _request_digest(request) != active.get("request_digest"):
            raise ValueError("supply the original request using --stdin")
        verify_editing(spec_dir, active)
        active = update_stage(
            spec_dir, active, phase="stage-request-saving", pre_action="succeeded",
        )
        _prepare_staged_modify(spec_dir, active, request)
    elif phase in ("selected", "stage-copy", "stage-ready", "stage-request-saving", "editing"):
        if args.confirm_hook_succeeded:
            raise ValueError(f"no pre-action or post-action to confirm during {phase}")
        if args.stdin_flag or phase == "editing":
            request = sys.stdin.read() if args.stdin_flag else None
            _prepare_staged_modify(spec_dir, active, request)
        else:
            print(json.dumps({"phase": phase}))
    elif phase in ("publishing", "publish-hook", "publish-commit", "published", "retired"):
        if args.stdin_flag:
            raise ValueError(f"unexpected request input during {phase}")
        if args.confirm_hook_succeeded:
            if phase != "publish-hook" or active.get("post_action") != "started":
                raise ValueError(f"no post-action to confirm during {phase}")
            from modify_stage import update_stage

            active = update_stage(
                spec_dir, active, phase="publish-commit", post_action="succeeded",
            )
        _finalize_staged(spec_dir, args, active, recover=True)
    else:
        raise ValueError(f"cannot resume during {phase}; use rollback-modify")


def _recover_modify(args, *, rollback=False):
    import modify_session
    from modify_publish import rollback as rollback_publication
    from spec_session import SESSION_FILE

    spec_dir = _modify_spec_dir(args.name)
    with guard_spec_command(spec_dir, write=True) as active:
        pending = spec_dir / modify_session.PENDING_NAME
        if rollback and (pending.exists() or pending.is_symlink()) and (
            not active or active["kind"] == "modify" and not active.get("staged")
        ):
            try:
                modify_session.rollback(spec_dir, _restore_branch_description)
                if active:
                    finish_session(spec_dir, active["owner"])
            except (OSError, ValueError) as exc:
                sys.exit(str(exc))
            return
        if active is None:
            print(json.dumps({"already_clean": True}))
            return
        if active["kind"] != "modify" or (
            not active.get("staged") and active["phase"] not in ("selected", "rolled-back")
        ):
            sys.exit(f"{spec_dir}: expected an owned staged modification")
        try:
            if rollback:
                rollback_publication(
                    spec_dir, active,
                    confirm_hook_no_effect=args.confirm_hook_no_effect,
                    restore_branch=lambda path, state: sync_staged_branch_description(
                        path, state, restore=True,
                    ),
                )
            else:
                _resume_modify(spec_dir, args, active)
        except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
            sys.exit(f"{spec_dir / SESSION_FILE}: {exc}")


def _finalize_staged(spec_dir, args, active, *, recover=False):
    from modify_publish import publish

    args.event_type = "modify"

    def run_hook(session, before_execute):
        _post_action(
            args, spec_dir, validate_references=False,
            before_execute=before_execute, sync_description=False,
        )

    def commit_todo(todo_path, backup_path, session):
        _commit_finalized_todo(args.name, todo_path, backup_path, modify=True, session=session)

    try:
        publish(
            spec_dir, active, capture_branch=capture_branch_description,
            sync_branch=sync_staged_branch_description,
            run_post_action=run_hook, commit_todo=commit_todo,
        )
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        if recover:
            raise
        sys.exit(str(exc))


def _do_finalize(args, *, modify=False):
    """Run post-action work and commit any open todo transaction."""
    import published_revision
    from modify_session import guard_modify

    spec_dir = resolve_spec_dir(args.name)
    try:
        with published_revision.publication_lock(spec_dir) as active:
            if active:
                if active.get("staged"):
                    if not modify or active["kind"] != "modify":
                        sys.exit(f"{spec_dir}: expected finalize-modify for the staged candidate")
                    _finalize_staged(spec_dir, args, active)
                    return
                phase = active.get("phase")
                if (
                    not modify or active["kind"] != "modify"
                    or phase not in ("editing", "committing")
                ):
                    sys.exit(f"{spec_dir}: cannot finalize during {active['kind']} phase {phase}")
            try:
                if modify:
                    published_revision.guard_create(spec_dir)
                else:
                    guard_modify(spec_dir)
            except ValueError as exc:
                sys.exit(str(exc))
            _finalize(spec_dir, args, modify=modify, session=active)
    except published_revision.PublicationBusyError as exc:
        sys.exit(str(exc))
    except (OSError, ValueError) as exc:
        if not modify:
            raise
        sys.exit(str(exc))


def _finalize(spec_dir, args, *, modify, session):
    import modify_session
    import published_revision
    from config import load_config

    todo_path = spec_dir / "todo.json"
    backup_path = todo_path.with_name(f"{todo_path.name}.lock")
    has_transaction = backup_path.exists() or backup_path.is_symlink()
    if not modify and not has_transaction:
        logger.warning("Todo transaction backup '%s' not found; skipping commit.", backup_path)

    args.event_type = "modify" if modify else "create"
    pending_name = modify_session.PENDING_NAME if modify else published_revision.CREATE_PENDING
    pending = spec_dir / pending_name
    recovering = modify_session.publication_pending(spec_dir) if modify else (
        pending.exists() or pending.is_symlink()
    )
    if not recovering:
        prepare = modify_session.prepare if modify else published_revision.prepare_create
        save_versions = load_config()["save_spec_versions"]
        if type(save_versions) is not bool:
            sys.exit("save_spec_versions must be a boolean.")

        def before_notify(data):
            return prepare(spec_dir, data, has_transaction, save_versions=save_versions)

        _do_post_action(
            args, spec_dir=spec_dir, before_notify=before_notify,
            validate_references=not modify,
        )
    if session and session["phase"] != "committing":
        update_session(spec_dir, session["owner"], phase="committing")
    if has_transaction or pending.exists() or pending.is_symlink():
        _commit_finalized_todo(args.name, todo_path, backup_path, modify=modify, session=session)
    if session:
        finish_session(spec_dir, session["owner"])


def cli_finalize(argv=None):
    """CLI: finish create post-actions and commit its todo transaction."""
    args = _build_parser().parse(["finalize"] + (argv or []))
    _do_finalize(args)


def _build_parser():
    """Build the top-level parser with subcommand sub-parsers."""
    parser = ArgumentParser(
        prog="spex create-helper",
        description="Helper utilities for spec creation.",
    )
    subs = parser.add_subparsers(dest="subcmd", title="Subcommands")

    p_precheck = subs.add_parser(
        "precheck",
        description="Validate branch creation feasibility.",
        help="Validate branch creation feasibility",
    )
    p_precheck.add_argument(
        "--begin-log", action="store_true",
        help="Allocate an isolated create log after validation",
    )
    p_precheck.add_argument("--expected-worktree", help="Expected absolute Git worktree root")
    p_precheck.add_argument("--expected-branch", help="Expected branch in that worktree")

    p_end_log = subs.add_parser("end-log", help="Remove an isolated create log")
    p_end_log.add_argument("--log-id", required=True, help="Allocated temporary log ID")

    p_validate_name = subs.add_parser(
        "validate-name",
        description=(
            "Validate create Phase 3 name and description."
        ),
        help="Validate create Phase 3 name and description",
    )
    p_validate_name.add_argument(
        "--name", required=True, help="Short spec name (no date prefix)",
    )
    p_validate_name.add_argument(
        "--description", required=True,
        help="Single-line brief description",
    )

    p_prepare = subs.add_parser(
        "prepare-spec",
        description=(
            "Create spec directory and return JSON metadata."
        ),
        help="Create spec directory and return JSON metadata",
    )
    p_prepare.add_argument(
        "--name", required=True, help="Spec name",
    )
    p_prepare.add_argument("--log-id", help="Allocated temporary log ID")
    p_prepare.add_argument(
        "--description", default="",
        help="Brief description (saved to meta.json)",
    )
    p_prepare.add_argument(
        "--mode", choices=TASK_MODES, default=SOFTWARE, help="Task mode (default: software)",
    )

    p_discard = subs.add_parser(
        "discard-incomplete",
        description=(
            "Remove a prepared spec directory that has no spec.md yet."
        ),
        help="Discard an incomplete (no spec.md) spec directory",
    )

    p_discard.add_argument(
        "--name", required=True,
        help="Spec name or path fragment to resolve under specs/",
    )

    p_register = subs.add_parser("register-artifacts", help="Validate and replace the manifest")
    p_register.add_argument("name", type=nonempty_spec_name, metavar="<spec-name>")
    p_register.add_argument(
        "--stdin", action="store_true", required=True, help="Read JSON manifest",
    )
    p_stage = subs.add_parser("stage-artifacts", help="Replace the owned candidate manifest")
    p_stage.add_argument("name", type=nonempty_spec_name, metavar="<spec-name>")
    p_stage.add_argument("--stdin", action="store_true", required=True, help="Read JSON manifest")

    p_post = subs.add_parser(
        "post-action",
        description=(
            "Validate todo.json and run post-action hook."
        ),
        help="Validate todo.json and run post-action hook",
    )
    p_post.add_argument(
        "--name", required=True, help="Spec name",
    )
    p_post.add_argument(
        "--event-type", default="create",
        help="Hook event type (default: create)",
    )

    p_finalize = subs.add_parser(
        "finalize",
        description=(
            "Validate the todo plan, run create post-action, and "
            "commit its transaction."
        ),
        help="Finalize create and commit its todo transaction",
    )
    p_finalize.add_argument(
        "name", type=nonempty_spec_name, metavar="<spec-name>",
    )

    p_finalize_modify = subs.add_parser(
        "finalize-modify", help="Finalize modify and commit its todo transaction if open",
    )
    p_finalize_modify.add_argument("name", type=nonempty_spec_name, metavar="<spec-name>")

    snapshot = subs.add_parser("begin-modify", help="Freeze the live spec before editing")
    snapshot.add_argument("name", type=nonempty_spec_name, metavar="<spec-name>")
    snapshot.add_argument(
        "--stdin", action="store_true", dest="stdin_flag",
        help="Run pre-action and save the modification request from stdin",
    )
    snapshot.add_argument("--staged", action="store_true", help="Prepare an isolated candidate")
    for action, help_text in (
        ("start-modify", "Acquire ownership before reading a modification baseline"),
        ("cancel-modify", "Release ownership before preparing a modification"),
    ):
        subs.add_parser(action, help=help_text).add_argument(
            "name", type=nonempty_spec_name, metavar="<spec-name>",
        )
    resume = subs.add_parser("resume-modify", help="Resume an owned staged modification")
    resume.add_argument("name", type=nonempty_spec_name, metavar="<spec-name>")
    resume.add_argument(
        "--stdin", action="store_true", dest="stdin_flag", help="Read original request",
    )
    resume.add_argument(
        "--confirm-hook-succeeded", action="store_true",
        help="Record an independently verified pre-action or post-action success",
    )
    rollback = subs.add_parser("rollback-modify", help="Restore an owned unpublished baseline")
    rollback.add_argument("name", type=nonempty_spec_name, metavar="<spec-name>")
    rollback.add_argument(
        "--confirm-hook-no-effect", action="store_true",
        help="Cancel after verifying the interrupted hook had no external effect",
    )

    return parser


def main(argv=None, *, log_route=None):
    """Parse args, route to subcommand."""

    parser = _build_parser()
    args = parser.parse(argv)

    if not args.subcmd:
        parser.print_help(sys.stderr)
        sys.exit(2)

    if args.subcmd == "precheck":
        _do_precheck(args, log_route)
    elif args.subcmd == "end-log":
        _do_end_log(args)
    elif args.subcmd == "validate-name":
        _do_validate_name(args)
    elif args.subcmd == "prepare-spec":
        _do_prepare_spec(args, log_route)
    elif args.subcmd == "discard-incomplete":
        _do_discard_incomplete(args)
    elif args.subcmd == "register-artifacts":
        _do_register_artifacts(args)
    elif args.subcmd == "stage-artifacts":
        _do_stage_artifacts(args)
    elif args.subcmd == "post-action":
        _do_post_action(args)
    elif args.subcmd == "finalize":
        _do_finalize(args)
    elif args.subcmd == "finalize-modify":
        _do_finalize(args, modify=True)
    elif args.subcmd == "begin-modify":
        _do_modify_session(args)
    elif args.subcmd == "start-modify":
        _start_modify(args)
    elif args.subcmd == "cancel-modify":
        _cancel_modify(args)
    elif args.subcmd in ("resume-modify", "rollback-modify"):
        _recover_modify(args, rollback=args.subcmd == "rollback-modify")
