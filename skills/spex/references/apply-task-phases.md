# Apply Task Phases (Phase 2–7)

Shared Phases 2–7 for both apply commands. Follow the caller's routing.
Load and follow `references/cli-contract.md` exactly.

## Phase 2: Validate Branch

- Apply the Todo status recovery gate below before running precheck.
- If an interrupted apply session exists, use
  [Resume an interrupted apply](#resume-an-interrupted-apply).
- Acquire apply ownership before branch setup or task selection.

```bash
$spex_skill_dir/scripts/spex apply-helper start-session --name "$spec_name"
```

- On exit 0 bind `$apply_owner` from JSON `owner`. If `all_done` is true,
  stop with the caller's completed-spec result. On other failures follow
  the CLI diagnostic and stop. Use `--owner-pid <pid>` when the
  executor has a process that remains alive for the entire apply.
- Prefix every later spec-specific Spex invocation for this spec with
  `SPEX_SPEC_SESSION="$apply_owner"`. Pass this owner explicitly to
  implementation, review, and fix sub-agents. It stays bound across
  all tasks in `apply`. Preserve the session on failure.
- Side effects: with branch management enabled, prepares
  `spex/<name>` based on `meta.branch`, recording `spex_branch` in
  `meta.json` and setting the branch description as needed. After
  successful setup, runs the apply pre-action hook when configured.

```bash
$spex_skill_dir/scripts/spex apply-helper precheck --name "$spec_name" --json
```

- For a named or single-step apply with `--worktree`, include
  `--worktree` in precheck. For batch apply with `--worktree`, use
  `--worktree-if-unbound` to keep any existing or pending bindings.
  Without a worktree option, default to in-place on first apply and
  reuse the existing mode on subsequent calls.
- If precheck stops because the project identity was not confirmed,
  show the diagnostic and ask whether to execute the selected spec in
  the reported workspace. On explicit approval, repeat precheck in
  the same directory with the same owner and options, adding
  `--confirm-project-mismatch`. Stop on refusal or absent approval.
  Confirm separately for each mismatching spec in batch mode.
- On any other non-zero exit -> STOP (cli-contract).
- On success, bind `$spex_root` from JSON `spex_root`. This is the
  absolute path from the caller's configuration after branch setup
  and pre-action, equivalent to the former config Paths output.
  If the result is invalid or the path is missing or relative, report
  the error and STOP.
- Bind `$spex_worktree` from JSON `coding_path`. Require an absolute
  path for both linked and in-place execution. Use it for
  implementation, Git, review, and fixes. Keep the IDE root and
  workspace unchanged. The JSON `spex_worktree` field reports only
  the dedicated worktree and is empty for in-place execution.
- Use `$spex_root` for dirty filtering and staging exclusions.
  Pass both paths to the Phases 4–5 sub-agent in `apply`.

### Resume an interrupted apply

Verify the prior executor has exited, then run:

```bash
$spex_skill_dir/scripts/spex apply-helper resume "$spec_name"
```

If no PID was recorded, use `--confirm-stopped` only after confirming
the prior executor stopped. If the helper reports a live PID, preserve
the session and stop. A successful takeover returns a new `owner`.
Reuse the existing branch and worktree. Route `resume_phase=precheck`
to branch validation without starting another session. An owned precheck
may retry branch validation after a failure before pre-action. If the
helper reports an unverified pre-action outcome, inspect the hook and
preserve the session without rerunning it. Route
`select-task`, `implement`, or `review` through Phase 3 without
rerunning pre-action. For those three routes, bind and validate
`spex_root` and `coding_path` from the resume JSON using the
same path contract as precheck. A verified nonfinal task completion resumes at
the next unfinished task.
The helper restores a missing commit title only after verifying the
commit's task marker, parent, and tree. New commits keep the marker
in the local Git reflog. Legacy sessions still verify their saved trailer.

For `resume_phase=finished`, report verified completion and stop.
For `resume_phase=post-action`, report that todo is committed and use
the new owner for manual recovery. When `post_action=pending`, give
the operator this command:

```bash
SPEX_SPEC_SESSION="$apply_owner" $spex_skill_dir/scripts/spex apply-helper post-action --name "$spec_name"
```

When `post_action=started` or `failed`, ask the operator to verify
the external outcome. Use `--confirm-succeeded` to record verified
success or `--retry` only when the operator chooses to rerun the hook.
These actions release ownership after success. Never run either action
automatically during resume.

Use `apply-helper abandon "$spec_name"` to release a confirmed
uncommitted session. Follow the same executor check for takeover.
The current owner may abandon explicitly using its session variable.
Preserve the worktree and todo state.

## Phase 3: Build Prompt / Resume Gate

- Before the caller runs `prompt apply-one-task`, apply the Todo
  status recovery gate below.
- For an explicitly reported split interruption, follow the matching
  manual recovery in [the split reference](apply-step-split.md) before
  normal routing. The operator identifies the interrupted split.

Caller runs `prompt apply-one-task` and handles `all_done` per its SOP.
Parse JSON stdout and route as follows.

- Save:
  - `$task_prompt` ← `"prompt"` (never call this `$prompt`)
  - `$current_task_id` ← `"task_id"` (integer, starting at 1). Pass
    its decimal value as `--id` to todo-helper and `--step` to
    review-helper. Use the `step-<num>/<count>` label in summaries.
  - `$resume_phase` ← `"resume_phase"` (`implement` or `review`)
  - `$commit_title` ← `"commit_title"` (may be empty)
  - `$skip_commit` ← `"skip_commit"` (`false` | `auto` | `true`;
    missing → `false`)
  - `$task_mode` ← `"task_mode"` (missing → `software`). Reset
    the mode and clear prior acceptance evidence on every task prompt.
    Record the full `$base_head` with `git rev-parse HEAD` in the bound
    worktree before implementation or sub-agent launch.

- **Single render:** Call `prompt apply-one-task` **once** per task
  iteration. Reuse `$task_prompt` for Phase 4 and sub-agent
  handoff. Do **not** re-run unless `$task_prompt` was lost
  (e.g. new session).

- The task prompt uses the current published specification. Load every
  `<omitted ref="…">` source before acting with
  [the task source helper](task-artifacts.md#read-an-omitted-task-source).

- Step incomplete until `completed_at` set. IF `commit_title` set
  AND `completed_at` empty -> `$resume_phase` is `review` (skip
  implement/commit)

- **Route (shared):**
  - IF `$resume_phase` is `review` -> `$did_commit` ← `true`
    (commit already happened; durable: non-empty `commit_title`
    and empty `completed_at`); skip Phases 4–5 -> Phase 6. Do
    NOT set `$commit_sha` from `HEAD` here — Phase 6
    **6-entry** resolves it (prefer review file's `commit_sha`)
  - IF `$resume_phase` is `implement` -> Phase 4 (then Phase 5
    only when `$skip_commit` requires a commit). Caller may wrap
    Phases 4–5 in a sub-agent (`apply` — see
    `apply-subagent-handoff.md`) or run them in-session
    (`apply-one-step`)
  - Phase 4 intentional STOP (`false`+clean, `true`+dirty) is
    **FAIL** — leave `completed_at` unset; do **not** enter
    Phase 7. Do **not** treat intentional STOP as
    `outcome=skip_commit`

## Phase 4: Execute Task

- Using `$task_prompt` as guide (from Phase 3 — do **not** re-run
  `prompt apply-one-task`), implement current task. Follow rendered
  prompt precisely (spec, completed steps, task description,
  guidelines)
- When `$spex_worktree` is non-empty, run file edits and git
  ops in that directory (`working_directory`); do not switch
  the IDE root
- Before making edits, record the dirty CLI result as the split baseline.
  If the current task needs multiple independently verifiable commits,
  load [the active-step split rules](apply-step-split.md). Follow its
  eligibility checks before editing the todo plan. Continue with the
  narrowed first step and use its scoped commit path in Phase 5.
- Deliver production code + tests together when the step changes
  code; docs-only / no-op steps may leave the tree clean
- For `general`, read the agreed sources and write local outputs only
  to agreed paths. Resolve repository-relative paths in the bound
  worktree. Write versioned outputs only if the step can commit.
  Reuse existing outputs that pass the task
  criteria. Stop with the task unfinished if an input or verification
  fails. Keep the output paths and a successful record for each criterion:
  `kind: command`, `criterion`, `command`, integer `exit_code: 0`; or
  `kind: inspection`, `criterion`, `location`, `observation`.
- Do NOT create git commit here — Phase 5 handles commit when
  required
- `$dirty` = **whole working tree** after implementation (not
  this-step delta). Pre-existing dirty paths outside `$spex_root`
  count. Prefer a clean tree before `skip_commit=true`

### Dirty check (CLI)

```bash
$spex_skill_dir/scripts/spex apply-helper dirty --json --name "$spec_name"
```

- IF non-zero exit -> STOP (cli-contract)
- ELSE parse stdout JSON: `$dirty` ← `"dirty"` (bool). Optional:
  `"paths"`, `"spex_root"` (absolute)
- Prefer `--spex-root "$spex_root"` when the Paths bind must be
  forced; otherwise CLI uses Paths absolute `spex_root`
- Always pass `--name "$spec_name"` so dirty checks the bound
  execution directory.
- Clean skip (`auto`/`true` + not `$dirty`) still must satisfy
  the task acceptance criteria

**Debug only** — equivalent porcelain semantics (encoded by the
CLI; do **not** re-implement by hand in normal apply):

1. `git status --porcelain`
2. Each line: path(s) after status (rename: both sides of
   ` -> `; strip surrounding quotes)
3. Resolve each path to absolute (join with
   `git rev-parse --show-toplevel` when relative). Compare
   against Paths absolute `$spex_root` only
4. Path is under `$spex_root` iff it equals `$spex_root` or
   starts with `$spex_root` + `/` (directory boundary — never
   bare string prefix; avoids treating `.spex.toml` as under
   `.spex`)
5. Drop a line only if **every** path on that line is under
   `$spex_root`
6. `$dirty` ← true iff any line remains

### skip_commit six-arm matrix

Branch on `$skip_commit` + `$dirty`:

| `$skip_commit` | `$dirty` | Action |
|----------------|----------|--------|
| `false` | no | report issue -> **FAIL/STOP** (not `outcome=skip_commit`; no Phase 7) |
| `true` | yes | report issue (must be clean) -> **FAIL/STOP** (not OK; no Phase 7) |
| `false` | yes | continue Phase 5 |
| `auto` | yes | continue Phase 5 |
| `true` | no | `$did_commit=false`; skip Phase 5–6; caller continues without review |
| `auto` | no | `$did_commit=false`; skip Phase 5–6; caller continues without review |

Skip arms (`true`/`auto` + not `$dirty`):

- **apply** Phases 4–5 sub-agent: return to main with
  `outcome=skip_commit` (do **not** run Phase 7 inside the
  sub-agent)
- **apply-one-step** (in-session): continue to Phase 7

Intentional FAIL/STOP arms must **not** be reported or retried as
OK skip paths.

## Phase 5: Commit (record commit_title only)

- Enter only when Phase 4 routed here (`$skip_commit=false`, or
  `$skip_commit=auto` with `$dirty`)
- From the completed execution, build `$implementation_report_json`
  as a single-line JSON object with these string fields:
  - `implementation_motivation`: the reason for the change.
  - `implementation_scope`: what changed or was delivered.
  - `implementation_checks`: checks actually run and their outcomes.
- Redact secrets before JSON serialization. Use the serialized object
  as the body of the quoted heredoc. Use the report as context for
  writing the commit message.
- CMD:

```bash
$spex_skill_dir/scripts/spex prompt apply-commit "$spec_name" <<'EOF'
$implementation_report_json
EOF
```

- **Single render:** Call `prompt apply-commit` **once** per commit.
  Save output as `$commit_prompt` and reuse for staging/commit. Do
  **not** re-run unless `$commit_prompt` was lost.

- `$commit_prompt` ← output. Using `$commit_prompt`, stage and
  commit (when `$spex_worktree` is set, run git in that cwd):
  - For a split, follow the scoped staging rules in
    [the active-step split reference](apply-step-split.md). Stage only
    the narrowed first step.
  - Otherwise, prefer staging **all** dirty paths outside `$spex_root` so the
    tree is clean after this commit. Leftover dirty paths poison
    later `skip_commit=true|auto` steps (false STOP / unwanted
    commits)
  - Do NOT stage any files under `$spex_root/`

- Commit with the owned helper. It saves the staged tree and unique
  task marker before committing in the bound worktree. Git records the
  marker in the local reflog. Pass the supplied commit message to Git.

```bash
$spex_skill_dir/scripts/spex apply-helper commit-task \
  --name "$spec_name" --id "$current_task_id" <<'EOF'
<commit message>
EOF
```

- Exit 0: bind `$commit_title` and short `$commit_sha` from JSON
  `commit_title` and `commit_sha`. Set `$did_commit` to `true`.
- If the helper fails before Git changes HEAD, fix and retry once.
  On HEAD drift or unverified commit evidence, preserve the session and
  stop. Verify the existing commit before any recovery write.

- **Persist commit_title now — do NOT set `completed_at` yet**
  (review/fix may still be pending; enables interrupt resume).
  Persist **before** any return to main or residual-dirty STOP:
  `commit_title` routes the next task prompt to review. An owned task
  whose HEAD moved before its title was saved must recover the commit
  intent before rendering another implementation prompt.
  Use a short transaction for this edit:

```bash
$spex_skill_dir/scripts/spex todo-helper transaction start "$spec_name"
```

```bash
$spex_skill_dir/scripts/spex todo-helper edit "$spec_name" \
  --id "$current_task_id" --commit-title "$commit_title"
```

- After the edit succeeds:

```bash
$spex_skill_dir/scripts/spex todo-helper transaction commit "$spec_name"
```

- ON_FAIL of start, edit, or commit: follow Todo status transaction
  failures below and STOP. Report the task ID and existing Git commit
  title. Resolve any backup and verify the recorded title before
  resuming apply. If the title is missing, repeat only the transaction
  for saving the existing title. Withhold a successful handoff until
  persistence succeeds.
- For a split, follow the reference's post-commit cleanup and isolated
  verification after persisting `commit_title`, before the dirty gate
  and before handing off to review. Stop if any check fails.
- Returning to the main session is only allowed **after** persist
  succeeds
- Recompute `$dirty` via the same Phase 4 dirty CLI
  (`apply-helper dirty --json --name "$spec_name"`). IF `$dirty`
  -> report leftover paths excl. `$spex_root` -> STOP (do not
  Phase 6/7; do not set `completed_at`). The commit already
  happened, so persist ran first; do **not** skip persisting on residual dirty
- When returning to main from Phases 4–5 sub-agent (persist OK
  and not residual-dirty STOP): report `outcome=committed`

## Phases 4–5 execution-failure retry

ON_FAIL Phases 4–5 **execution** errors only before a Git commit
succeeds. After a Git commit, use Phase 5 persistence recovery.
Intentional Phase 4 STOP is **not** retryable. If a split plan was
saved, follow the split reference's explicit recovery instead of this
retry path. For eligible failures,
report and retry **once** with these preconditions:

1. Run `apply-helper dirty --json --name "$spec_name"` to
   capture current state
2. Choose explicitly between:
   - **(a) default**: keep dirty changes; pass "partial implementation + dirty paths" as context to the retry (`apply`: fresh Phases 4–5 sub-agent; `apply-one-step`: in-session retry — same protocol, no new sub-agent)
   - **(b)**: `git restore` to a clean tree, then re-run
3. The report **must** state which option was taken
4. IF still fails -> STOP

Commands Load this section with a one-line pointer; do **not**
duplicate the four steps in `apply.md` / `apply-one-step.md`.

## Phase 6: Review Loop

- Load and follow `references/apply-review-loop.md` exactly

## Phase 7: Mark Task Complete

- Only after Phase 6 finishes successfully, or when Phase 4/5
  skipped review because `$did_commit` is false. Set
  **`completed_at`** through `complete-step`. A step is complete
  after its todo transaction commits.

- For `general` in either apply entrypoint, use the pre-execution SHA
  as `$acceptance_head` after a clean skip. After a commit, compare the
  full HEAD in the bound worktree with the step's recorded commit or
  its completed review batch's verified `fixed_commit_sha`. Stop on
  a mismatch. Use the matched full HEAD as `$acceptance_head` and verify
  every criterion against the actual final deliverables. Reuse prior
  evidence only if it covers those deliverables at the same SHA.
  Reinspect any external files before relying on them. On resume, do
  not rerun implementation or create another commit. Leave the step
  unfinished if evidence is unavailable or a check fails.
- For `general` only, validate the handoff using the selected SHA and
  successful evidence:

  ```bash
  $spex_skill_dir/scripts/spex apply-helper verify-handoff \
    --name "$spec_name" --id "$current_task_id" --head "$acceptance_head" <<'EOF'
  <JSON array of acceptance evidence>
  EOF
  ```

  Stop on failure. Keep the validated `acceptance_evidence` and
  `commit_title` from stdout. The title is empty after a clean skip.

- For `software`, skip `verify-handoff` and call the software
  `complete-step` form below directly; there is no handoff stdout to
  keep.

- For general tasks, pass the validated evidence and title. Include
  verified output paths and actual checks in the completion summary.

  ```bash
  $spex_skill_dir/scripts/spex apply-helper complete-step \
    --name "$spec_name" --id "$current_task_id" --commit-title "$commit_title" \
    --acceptance-evidence-stdin <<'EOF'
  <validated JSON array of acceptance evidence>
  EOF
  ```

- For software tasks, refresh `$commit_title` if needed (from todo
  or `git log -1 --pretty="%h: %s"`) when `$did_commit` is true.
  Otherwise omit `--commit-title`.

  ```bash
  $spex_skill_dir/scripts/spex apply-helper complete-step \
    --name "$spec_name" --id "$current_task_id" --commit-title "$commit_title"
  ```

- The helper starts, updates and commits the todo transaction and
  runs post-action only after this call commits the last unfinished step.
  An owned apply records the todo and hook phases separately. If the
  response is interrupted after todo persistence, follow
  [Resume an interrupted apply](#resume-an-interrupted-apply).
- Exit 0: read JSON `completion`, `remaining` and `finalization`.
  Bind `$remaining` only for `completion=completed` with a matching
  pair: positive `remaining` and `finalization=not_needed`, or zero
  `remaining` and `finalization=succeeded`. Display the helper output
  and continue in the caller. For `already_completed`, report the
  duplicate and stop. If its finalization is `unknown`, give the
  recovery below. On any unexpected result, stop with status unknown.
- Nonzero exit: report stderr and STOP the current invocation, including
  any `--all` loop. Follow the helper's recovery diagnostic exactly;
  do not infer rollback from a lock alone. Exit 3 means commit failed.
  Exit 4 means rollback failed. Exit 5 means completion persisted but
  finalization failed. For interruption or an unknown result, inspect
  the current todo and lock before reporting what persisted. Never
  retry finalization automatically.

### Release successful apply ownership

After a successful step, release ownership before the summary if using
`apply-one-step` or if the spec has no remaining tasks. In `apply` with
unfinished tasks, keep the same owner and return to Phase 3.

```bash
SPEX_SPEC_SESSION="$apply_owner" $spex_skill_dir/scripts/spex apply-helper finish-session --name "$spec_name"
```

On failure, report stderr and preserve the current state. Start a new
session for each subsequent spec in `--all`.

### Recover a completion or finalization

- If the helper reports an open transaction, let its owner resolve it.
  When the intended completion is present, the owner may run
  `spex todo-helper transaction commit <spec-name>` if directed by
  the diagnostic. After success, check
  `spex todo-helper show <spec-name> --undone`. That command has no
  `--json` flag: JSON is the default output; add `--format markdown`
  for text. If steps remain, resume through the normal entrypoint.
  If none remain, offer standalone post-action as below. If rollback is
  chosen per the diagnostic, resume with the restored todo; Phase 5's
  separately committed title is available for review. On recovery
  command failure, stop and report the remaining backup and exact
  failed command.
- If the todo is committed and finalization failed or is unknown,
  report the full resolved spec name and offer the operator this
  standalone recovery command. Check whether post-action already ran
  before using it. Stop the current invocation.

  ```bash
  $spex_skill_dir/scripts/spex apply-helper post-action --name "$spec_name"
  ```

## Todo status recovery gate

- If `$spec_path/todo.json.lock` exists, stop before building a task
  prompt or treating the spec as complete. Report the backup path.
  Carry forward the original recovery diagnostic across invocations.
  For a commit-only diagnostic, offer only `todo-helper transaction commit`.
- If the diagnostic is unavailable, have the transaction owner verify
  that the backup can safely be restored before offering
  `todo-helper transaction rollback`. A lock alone cannot establish
  that the backup predates the intended edit without missing a
  concurrent completion. The owner may commit when the intended edit
  is present and the current todo is the state to keep.
- Resume only after the owner resolves the transaction. For a Phase 5
  persistence failure, verify the stored title against the existing
  Git commit before resuming.

## Todo status transaction failures

- Execute each command separately. Continue only after a zero exit.
- Start failure: report stderr and follow the Todo status recovery
  gate for an existing backup. Stop before editing.
- Edit failure or abandonment after a successful start and before
  attempting commit: report the error if any, then roll back and stop.

```bash
$spex_skill_dir/scripts/spex todo-helper transaction rollback "$spec_name"
```

- Commit or rollback failure: report stderr, the backup path, and
  the failed command for retry. Leave the backup in place. Retry
  the failed final operation before starting another transaction.
