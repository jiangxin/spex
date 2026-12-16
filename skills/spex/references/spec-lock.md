# Specification lock contract

After read-only selection, the main agent runs
`spex lock acquire "$spec_path" --command "$command"` once, using the
exact absolute directory and canonical command (`apply`, `apply-one-step`,
`modify` or `review-plan`). All four conflict, even with themselves.
On conflict stop before reading baselines or running hooks.

Keep the returned `owner` private. Pass it only through `SPEX_SPEC_SESSION`
to authorized helpers. Exclude it from prompts, logs, traces and output.
Keep the lock across waits and delegation. Follow the command's cleanup
on every exit, including cancellation, failure and no work. Require
`spex lock release "$spec_path"` to return `released=true`. If uncertain
about child shutdown or transaction safety, retain and report the lock.

## Interrupted operation

Run `spex lock status "$spec_path"`. An idle result has `locked=false`.
For `locked=true`, inspect `command`, `created_at` and `id`. Status grants
no authority. Only after the operator confirms the previous agent and all
children have stopped, use the observed `id` as `$lock_id` and run
`spex lock takeover "$spec_path" --expected "$lock_id" --confirm-stopped`.
Age, a missing process or lost contact cannot establish shutdown.
On error preserve all evidence for inspection. Never remove a lock manually.

Takeover retains the command and returns a new private owner. Inspect
task, Git and transaction evidence as applicable before continuing the
original command. To switch commands, first complete safe cleanup and
release, then acquire separately.
