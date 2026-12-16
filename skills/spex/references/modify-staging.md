# Staged modify editing

## Resolve the main document

Read the baseline main path from the artifact entry with `role: main`.
Use `spec.md` when the manifest is missing, empty, or consists solely of
legacy supporting entries without explicit role or format. Stop if the
resolved document is missing or unreadable, or if an explicit main is
invalid or ambiguous.

## Edit an owned candidate

After acquiring modify ownership, pass `--staged` to `begin-modify`.
Bind the candidate directory from JSON `staging_path` and the
bundle-relative main document from `main_path`. Carry the private lock owner
as `SPEX_SPEC_SESSION` on subsequent helper calls.

Read and edit documents under the candidate path. Keep image links
relative to their source documents and copy images into the candidate's
`assets/`. Follow the shared [coverage rules](plan-command-common.md#specification-coverage)
for all templates.

If the set of documents changes, write the proposed files in the
candidate before registering the complete new list. Send all entries
with `path`, `role`, `kind`, and `format` in the JSON object.

```bash
SPEX_SPEC_SESSION="$modify_owner" $spex_skill_dir/scripts/spex create-helper stage-artifacts "$spec_name" --stdin <<'EOF'
$artifact_manifest_json
EOF
```

Correct a registration failure before planning tasks. The modify prompts
read the candidate main document, supporting artifact context, and todo.
Use the logical spec name for `prompt`, `meta-helper`, and
`todo-helper`. The owner routes their reads and writes to the candidate.

Finalization installs the candidate as the next revision. Follow the shared
[publication rules](plan-command-common.md#publication-and-recovery)
for optional numbered snapshots and notifications.

## Recover an interrupted revision

Reuse the current modify lock. If unlocked, acquire it as in Phase 2.
On conflict inspect `spex lock status "$spec_path"`. Only after verifying
the previous modify agent and all its children stopped, run
`spex lock takeover "$spec_path" --expected "$lock_id" --confirm-stopped`
using the inspected `id`. Bind the new private `owner` as `$modify_owner`.
STOP on failure or another command's lock. With no pending revision,
continue Phase 2. Otherwise inspect the candidate's `transaction.json`
and resume under the lock. Stop on multiple candidates, baseline drift
or unresolved edit backups. Preserve evidence and follow command cleanup.

```bash
SPEX_SPEC_SESSION="$modify_owner" $spex_skill_dir/scripts/spex create-helper resume-modify "$spec_name"
```

- In `stage-copy`, `stage-ready`, or `stage-request-saving`,
  pass `--stdin` with the original redacted request and re-enter Phase 3.
  In `editing`, use the returned candidate paths and continue the
  unfinished planning phase.
- If pre-action started and its success was unrecorded, verify its result
  and possible external effects with the operator. Pass
  `--confirm-hook-succeeded` and `--stdin` with the original redacted
  request after success is verified.
- During publication, resume revalidates the candidate and continues
  from the recorded phase. Verify a started notification externally before
  passing `--confirm-hook-succeeded`. Never replay it. After the
  `published` marker only verify and clean up the published revision.
- To abandon before the numbered snapshot is atomically installed, or before
  the `published` marker when snapshots are disabled, run
  `create-helper rollback-modify "$spec_name"`
  with the same owner. This restores the baseline bundle and branch
  description. Verify any external hook effects separately. Retry an
  interrupted rollback under the current lock. Use `--confirm-hook-no-effect`
  only after verifying the interrupted hook had no effect.
