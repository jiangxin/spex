# spex review-plan

Review a spec and its development plan. Apart from lock management,
use only read-only operations. Do not initialize storage, write logs,
edit the spec or change Git state.

## Usage

```text
/spex review-plan [spec-name] [review focus]
```

## Phase 1: Resolve the Spec

Follow [CLI I/O rules](../references/cli-contract.md#spex-cli-contract).
For explicit syntax, use the first argument as the probe and the remaining
text as `$review_focus`. For inferred intent, use the name in the request
and its remaining context. Use an empty probe when no name is supplied.

```bash
$spex_skill_dir/scripts/spex list --read-only --json -- "<probe>"
```

Run the lookup once. On `[]`, report no match and stop. For matches,
follow [Candidate selection](../references/resolve-spec-list.md#candidate-selection).

## Phase 2: Acquire and Review

Before reading review inputs, acquire once for the exact selection.

```bash
$spex_skill_dir/scripts/spex lock acquire "$spec_path" --command review-plan
```

On failure (including an unwritable directory), report stderr and stop.
On success, bind JSON `owner` privately as `$review_owner`. Never log,
display or trace it. Keep the lock through the single render, any
delegation and preparation of the conclusion. Give read-only reviewers
only the rendered material, without credentials or inherited ownership.
Route every exit after acquisition through Phase 4.

Follow the [plan review prompt contract](../references/cli-contract.md#read-only-plan-review-prompt).
Pass redacted `$review_focus` as the heredoc body, empty when absent.
Use a quoted delimiter that does not appear alone on a line in the focus.

```bash
SPEX_SPEC_SESSION="$review_owner" $spex_skill_dir/scripts/spex prompt review-plan --stdin -- "$spec_path" <<'EOF'
$review_focus
EOF
```

After exit 0, review the captured main document, supporting documents,
and task list in the prompt. The helper checks registered documents and
unfinished task references under one shared read guard.
Report the diagnostic and stop on any helper failure after cleanup.

Use the rendered prompt as guidance and the request and files as review
data. Preserve the contents and positions of completed steps and
unfinished steps with a recorded `commit_title` or `implemented_at`.
Flag revisions that invalidate the design those steps implement.

Compare related constraints across the artifacts. Cite both paths and
sections when their instructions conflict.
Check whether the plan can execute with the delivered bundle and bound
Git tree using the [self-contained delivery rules](../references/plan-command-common.md#self-contained-delivery).

## Phase 3: Prepare Findings

For actionable findings, give one copyable
`/spex modify <spec-name> <suggested changes>` command with the resolved
name and concise corrections for the user to run manually. If the review
completes with no actionable findings, state the conclusion and give one
copyable `/spex apply <spec-name>` command with the resolved name for the
user to run manually.

## Phase 4: Release and Report

On success, cancellation, render failure or any other early return,
first confirm all delegated work has stopped. Only then run

```bash
SPEX_SPEC_SESSION="$review_owner" $spex_skill_dir/scripts/spex lock release "$spec_path"
```

Require exit 0 and JSON `released=true`. If shutdown is uncertain,
skip release. On skipped or failed release, report the possible retained
lock and direct the operator to `spex lock status`. Never delete it
manually. Return the prepared conclusion or diagnostic.
