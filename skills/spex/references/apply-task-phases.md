# Apply Task Phases (Phase 2–7)

Shared Phases 2–7 for both apply commands. Follow the caller's routing.
Load and follow `references/cli-contract.md` exactly.

## Phase 2: Validate Branch

After read-only selection acquire once per spec before reading baselines.
Set `$apply_command` to `apply` or `apply-one-step` for the caller.

```bash
$spex_skill_dir/scripts/spex lock acquire "$spec_path" --command "$apply_command"
```

Stop on conflict without touching the spec. Bind JSON `owner` privately as
`$apply_owner`. Prefix every later spec invocation with
`SPEX_SPEC_SESSION="$apply_owner"`. Pass ownership privately to delegated
implementation, review and fix agents. Never display or trace credentials.
Keep ownership across tasks in apply. Route every exit through [cleanup](#cleanup).

Apply the Todo status recovery gate and [resume](#resume-an-interrupted-apply)
before precheck. For fresh work and verified clean implement routes, run:

```bash
$spex_skill_dir/scripts/spex apply-helper precheck --name "$spec_name" --json
```

- Side effects include preparing `spex/<name>` from `meta.branch` when
  branch management is enabled, recording `spex_branch` in `meta.json`,
  setting the branch description and running the configured pre-action hook.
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

For a retained lock use `spex lock status "$spec_path"`. Only after confirming
the prior executor and children stopped, use
`spex lock takeover "$spec_path" --expected "$lock_id" --confirm-stopped`
with the observed id for the same command. Bind the new owner privately.

```bash
$spex_skill_dir/scripts/spex apply-helper resume "$spec_name"
```

- Check `all_done` at startup, precheck and final exit. True means complete.
  Never start a hook for an empty plan.
- For `resume_phase=pre-action` or `post-action`, run the matching
  `apply-helper pre-action --name "$spec_name"` or
  `apply-helper post-action --name "$spec_name"` only when unstarted.
  If `started`, verify external effects with the operator. Use
  `--confirm-succeeded` for confirmed success or `--retry` only with explicit
  permission and proof of no effect. Otherwise stop. Repeat resume after
  resolution. Skip precheck after resolving pre-action.
- For `pending-commit`, inspect task, worktree, branch, HEAD history,
  index and split scope against `intent`. Only after proving no effect
  and revalidating checks, retry Phase 5 commit-task once with the same
  index and base. Never rebuild intent. Uncertain evidence or exhausted
  retry_count means stop. Verified Git success restores the title.
- For `commit`, `review`, or resolved pre-action bind absolute `coding_path`
  and `spex_root` as above and enter Phase 3. Otherwise run precheck for
  `precheck` or `implement`. On any doubt about partial changes, branch,
  HEAD, ownership or split isolation, stop and report paths and differences.
  Never redispatch work unless verified unimplemented. Use
  `apply-helper abandon "$spec_name"` to check safe cancellation under
  ownership. It preserves progress and refuses unresolved actions.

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
  - `$resume_phase` ← `"resume_phase"` (`implement`, `commit` or `review`)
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
  - IF `$resume_phase` is `review`, verify clean isolation, prior split cleanup
    and review evidence. Never repeat an existing amendment. Then -> `$did_commit` ← `true`
    (commit already happened; durable: non-empty `commit_title`
    and empty `completed_at`); skip Phases 4–5 -> Phase 6. Do
    NOT set `$commit_sha` from `HEAD` here — Phase 6
    **6-entry** resolves it (prefer review file's `commit_sha`)
  - IF `$resume_phase` is `commit`, verify the existing diff, task,
    branch, base, split scope and checks. Reconstruct acceptance evidence
    and the implementation report. Stop if uncertain. Enter Phase 5 only.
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

- Enter after Phase 4 selects a commit or Phase 3 verifies a commit resume.
  For a verified `pending-commit` retry from Phase 2, go directly to
  `commit-task`. Reuse the verified staged tree, base and intent without
  restaging or recording implementation again.
- For fresh execution only, after validation and closing any split transaction, before staging or
  returning to main, require a nonempty `implemented_at` from:

```bash
$spex_skill_dir/scripts/spex apply-helper record-implementation \
  --name "$spec_name" --id "$current_task_id" --head "$base_head"
```

- For general tasks supply the successful acceptance evidence JSON array
  on stdin. Stop on failure or a changed commit decision.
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
  --name "$spec_name" --id "$current_task_id" --head "$base_head" <<'EOF'
<commit message>
EOF
```

- Exit 0: bind `$commit_title` and short `$commit_sha` from JSON
  `commit_title` and `commit_sha`. Set `$did_commit` to `true`.
- The helper saves `commit_title` and clears the Git intent atomically.
  Leave `completed_at` empty. On failure use [resume](#resume-an-interrupted-apply)
  before retrying. Never repeat a successful commit or edit its title manually.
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

ON_FAIL Phases 4–5 **execution** errors only before implementation
is recorded and only for verified task-owned changes. For implemented work or pending intent always use Phase 2
resume and preserve changes.
Intentional Phase 4 STOP is **not** retryable. If a split plan was
saved, follow the split reference's explicit recovery instead of this
retry path. For eligible failures,
report and retry **once** with these preconditions:

1. Run `apply-helper dirty --json --name "$spec_name"` to
   capture current state
2. Choose explicitly between:
   - **(a) default**: keep dirty changes; pass "partial implementation + dirty paths" as context to the retry (`apply`: fresh Phases 4–5 sub-agent; `apply-one-step`: in-session retry — same protocol, no new sub-agent)
   - **(b)**: only with explicit permission and proven task ownership, use `git restore` to a clean tree, then re-run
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
  after the atomic todo write succeeds.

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
    --name "$spec_name" --id "$current_task_id" --head "$acceptance_head" --commit-title "$commit_title" \
    --acceptance-evidence-stdin <<'EOF'
  <validated JSON array of acceptance evidence>
  EOF
  ```

- For software tasks, use the verified full final HEAD as `$acceptance_head`
  after a commit and `$base_head` after a clean skip. Refresh `$commit_title` if needed (from todo
  or `git log -1 --pretty="%h: %s"`) when `$did_commit` is true.
  Otherwise omit `--commit-title`.

  ```bash
  $spex_skill_dir/scripts/spex apply-helper complete-step \
    --name "$spec_name" --id "$current_task_id" --head "$acceptance_head" --commit-title "$commit_title"
  ```

- The helper saves completion and any pending final hook atomically,
  then runs the reserved hook. Accept only `completion=completed` with
  positive `remaining` and `finalization=not_needed` or zero `remaining`
  and `finalization=succeeded`. Bind `$remaining` and continue.
- On failure or unexpected output stop the entire invocation, including
  `--all`. Exit 5 indicates saved completion. Inspect via
  [resume](#resume-an-interrupted-apply), do not infer rollback from a lock alone.
  Never retry finalization automatically.

### Cleanup

Keep the same owner between tasks in apply. After the single step in
apply-one-step, or before leaving each spec in apply, confirm all children
stopped and transactions ended or left detectable recovery evidence.
Before reporting final success require `apply-helper resume "$spec_name"`
to return `all_done=true` when no steps remain. Route pending actions
through recovery first. Release on every normal exit including errors,
no work and cancellation:

```bash
SPEX_SPEC_SESSION="$apply_owner" $spex_skill_dir/scripts/spex lock release "$spec_path"
```

On uncertain cleanup or failed release report the retained lock and stop.
Acquire separately for the next spec in `--all`.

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
