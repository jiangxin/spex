# Plan Command Common (create / modify)

Shared PLAN-only rules for `/spex create` and `/spex modify`.

## Write whitelist (SCOPE)

- Spec writes are limited to `$spec_path` (`spec.md`, `todo.json`,
  `meta.json`, the `todo.json.lock` backup and its temporary file
  managed by todo-helper, optional `assets/`).
- Create may also write supporting Markdown paths that it will register
  when the prepared spec has `multi_spec=true`.
- The publication helpers also manage `versions/`, `create-pending.json`,
  `.spex.lock`, `.modify-*/`, and legacy `modify-pending.json` and
  `.modify-baseline/` under `$spec_path`,
  including temporary files used for atomic writes.
- For an owned staged modification, write documents and copy assets only
  under the returned candidate path. Use the guarded helpers for
  candidate metadata and todo. Keep the baseline read-only.
- The modify post-action helper may update or restore
  `branch.<spex_branch>.description` in the spec's bound repository's local
  Git configuration. This is the only permitted Git configuration write.
- NO application code. Existing project files outside `$spec_path`
  are outside the write whitelist.
- Implementation later via `/spex apply` or `/spex apply-one-step`.

## Explore whitelist (read-only)

- Allowed: `Glob` / `Grep` / limited `Read`; read-only spex CLI.
- Forbidden: Write / ApplyPatch / tree-changing shell outside
  `$spec_path`; starting todo implementation.

## Clarification gate

- IF authoritative sources conflict, name the sources and the
  conflicting requirement and ask which source or requirement governs.
  Resolve the conflict with the user before preparing or updating the
  spec. Do not reconcile conflicting sources on your own.
- IF a necessary authoritative source is missing, unreadable, or
  incomplete, name the source and ask for the missing information or
  a usable replacement. Recheck any source supplied in the reply.
  Wait until the source issue is resolved before preparing or updating
  the spec.
- IF multiple viable implementation paths affect design -> ask
  at least one question (do not silently pick a path)
- ELSE IF the requirement/request is already specific/unambiguous
  (modify: in current-spec context) -> skip clarification.
  Do not ask just to be thorough; only when the answer would
  materially change the spec
- Also clarify when any apply:
  - scope/boundaries unclear (modify: which sections affected;
    replace vs extend)
  - dependencies on other systems/features unspecified
  - relationship to completed work unclear (modify: preserve vs
    redo)
  - ambiguous terminology with multiple interpretations (modify:
    in context of the existing specification)

## How to clarify

- Ask all questions in one message (not back-and-forth)
- Limit 2–4 questions; prioritize those most affecting design

## Specification coverage

Identify applicable design topics before allocating sections. Cover the
same decisions, rationale, dependencies, constraints, edge cases, failure and
recovery behavior, and observable acceptance in either document layout.
Keep goals, scope, cross-cutting constraints, decision summaries,
open questions, and acceptance in the main document.

Before writing, determine the permitted layout from the saved
`multi_spec` value for create or from the registered artifacts and
format for modify. Changes to `.spex.toml` affect newly created specs only.
Within those constraints, follow any explicit user layout request,
then the selected prompt template's guidance for unspecified layout
decisions. If a requested layout conflicts with the saved constraints,
identify the conflicting path or rule and resolve the layout before
registering it.

New specifications created with `multi_spec=true` record
`"format": 1` in their metadata. Keep the main document at `spec.md`,
place supporting Markdown under `design/`, and place attachments under
`assets/`. Both directories may contain subdirectories. Register every
file under `design/`. Registration and publication enforce this layout
even when version saving is disabled. Specs without a format version
continue to use their registered paths.

Put a stable explicit ID before each referenced heading, for example
`<a id="backfill"></a>`. Use lowercase ASCII IDs with an initial letter
and optional subsequent digits and hyphens. Link from one document to
another relative to the source document. Write task references relative
to the bundle root, for example `[Backfill](design/data.md#backfill)`.

## Self-contained delivery

Apply these rules in both modes, including with custom templates.
Extract the applicable scope, confirmed decisions and rationale, interfaces,
data and operational constraints, failure and recovery behavior, and observable
acceptance from the original sources. Record those facts in the main
specification or registered supporting documents so the repository and spec
bundle suffice to execute the plan.

For a source outside the delivered files, preserve provenance as plain text
with the source name and section. Remove links and instructions that require
author-local absolute paths, untracked files, or other undelivered material.
Link delivered design and assets relative to the source document. Use
`spex-repo:/` for committed repository files and their explicit anchors.

Link each task's design and verification evidence to available sources.
Before finalization, trace the resulting tasks and acceptance criteria against
the delivered bundle and bound Git tree. Resolve missing facts, dependencies,
and links before handing off the plan.

## Out-of-whitelist write → STOP

- Any write **outside the whitelist** -> **immediate STOP**;
  roll back those out-of-scope
  changes if possible; do **not** continue later phases

## Publication and recovery

- Finalization commits any open todo transaction and verifies the resulting
  files. With `save_spec_versions` enabled (the default), it verifies the
  atomically installed snapshot before returning success. The snapshot is
  stored at `versions/1/` for create or the new version number for modify.
  The snapshot keeps the original paths of the metadata, tasks, registered
  Markdown, and every regular file under `assets/`, including unlinked
  attachments. The publication helper verifies paths and contents before
  installing the numbered directory.
  Recovery uses the recorded setting. A post-action
  hook is notification only. Report its warnings without blocking
  publication. Recovery skips notification.
- A fresh modify publication validates unfinished task references against the
  candidate documents and removes legacy `execution_bindings` from the
  published metadata. Recovery of an already recorded publication intent
  preserves the recorded bytes. If they contain the legacy field, the next
  fresh modify publication removes it.
  Completed task references remain available in the task list as historical
  text. Existing revision directories and legacy snapshots remain available.
- If create finalization reports a commit-only recovery command, stop before
  output and preserve any backup. Use only
  `spex todo-helper transaction commit <spec-name>` as directed, even
  when `todo.json.lock` no longer exists. The pending publication record
  retains the recovery state. If installation already succeeded, the
  helper verifies and reuses that revision.
- For other create failures before `create-pending.json` exists, correct
  the error and retry `create-helper finalize`. On interruption, stop
  and inspect the pending record and backup. If the pending record exists,
  use commit-only recovery.

### Interrupted modify

- For staged recovery follow [modify staging](modify-staging.md#recover-an-interrupted-revision).
  The following rules apply only to legacy records after lock cleanup.
- Inspect `modify-pending.json` before starting another modify. An existing
  record blocks `begin-modify`.
- If the record contains `publication`, run
  `spex todo-helper transaction commit <spec-name>` to finish the recorded
  publication. Use this command even if the target revision exists and
  `todo.json.lock` is absent. Follow any recovery error and preserve the
  record.
- If the record lacks `publication`, check the saved request and edited
  files. To keep the changes, resume the interrupted planning phase using
  the existing todo transaction if open. When the edits are ready, run
  `spex create-helper finalize-modify <spec-name>`. A todo commit alone
  cannot publish from this state.
- To abandon a pending modify before its target revision exists and before its
  record has `"committed": true`, use
  `spex create-helper rollback-modify <spec-name>`. It restores the
  frozen live files and task progress, restores any changed branch
  description, and clears the temporary state. Rollback refuses to remove
  an installed revision. With snapshots disabled, Spex records
  `"committed": true` after verifying the live files and before removing
  the rollback baseline. Use commit-only recovery if the target exists
  or the record marks the modification committed.

## Todo transaction failure handling

- Existing backup at entry: report its path and both recovery commands,
  then stop. Only the transaction owner chooses and runs a recovery command.
- Start failure: report stderr, apply the existing-backup rule if
  `$spec_path/todo.json.lock` exists, and stop before editing todo.

Recovery options for the transaction owner. Commit keeps the current list:

```bash
$spex_skill_dir/scripts/spex todo-helper transaction commit "$spec_name"
```

Rollback restores the backup:

```bash
$spex_skill_dir/scripts/spex todo-helper transaction rollback "$spec_name"
```

- After a successful start, roll back if the batch fails or is
  abandoned before attempting commit, including after an
  out-of-whitelist write.

- Commit or rollback failure: report stderr, the backup path, and the
  failed command for retry. Stop with the backup left in place.
- Ordinary todo rollback restores only `todo.json`. For an abandoned
  modification, use the full rollback under
  [Publication and recovery](#publication-and-recovery).

## Output format

- Display a human summary:

```text
**Spec**: `$spec_name`

- Spec: `$spec_path/spec.md`
- Todo: `$spec_path/todo.json`
- Meta: `$spec_path/meta.json`
```

- Append exactly one trailing fenced block with language tag
  `json spex-result` (fields `spec_name` and `spec_path` only):

```json spex-result
{
  "spec_name": "$spec_name",
  "spec_path": "$spec_path"
}
```

- `spec_path` MUST be the absolute spec directory
- Do NOT add other final-phase `json` / `json spex-result` fences
  or extra JSON fields
- Callers that need a machine result MUST parse the **last**
  fenced `json spex-result` block (create also accepts a last
  fenced `json` block for backward-compatible callers)

## Hard STOP — Do NOT Implement

- Hard STOP. Follow the write whitelist. Do NOT write application code
  or begin implementing steps in `todo.json`.
- Sole responsibility: produce or update the spec and its development plan.
- Wait for user review -> `/spex apply` or `/spex apply-one-step`.
