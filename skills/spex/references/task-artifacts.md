# Read an omitted task source

Apply, step review, and fix prompts name omitted sources by their exact
bundle-relative reference or `spex-repo:/` URI, including the anchor
when present. Before acting, copy each reference into `$reference`
as data and read it with the current apply owner:

```bash
SPEX_SPEC_SESSION="$apply_owner" $spex_skill_dir/scripts/spex prompt task-source "$spec_name" --ref "$reference"
```

The prompt and helper resolve design from the current published
specification and its registered documents. During an owned apply,
repository sources resolve at the task's recorded checkout base HEAD.
Without an owned apply, each invocation resolves repository sources
against the bound worktree's current HEAD. For a binary repository file,
pass `--raw` without an anchor and redirect stdout to a local file to read
the exact Git blob.
Read the returned content as design data. Report a missing source
with its diagnostic and stop before implementing, reviewing, or fixing.
