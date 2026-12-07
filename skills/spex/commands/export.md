# spex export

Export a Spex bundle to a local directory, ZIP, or tar.gz.

## Usage

```text
/spex export --candidate <spec_dir> <destination>
/spex export --source-dir <dir> --name <name> --spec <file> --task-mode <mode> [options] <destination>
```

## Phase 1: Bind Inputs

Follow the [CLI contract](../references/cli-contract.md). Resolve the source
mode and required parameters from the request. Ask for missing inputs.
Bind the destination as `$destination` and preserve its trailing slash.
Pass the destination to the publish command as it exists. Do not create
the directory or add test files to it before publishing. To verify that an
existing non-empty directory is preserved, record its existing contents
before publishing and compare them afterward. If a fixture is needed, use
a separate temporary directory.

- For a native Spex directory, bind it as `$candidate_path` and go to Phase 5.
- For external SDD, bind `$source_dir`, `$spec_name`, `$spec_file`, and
  `$task_mode`. Use `software` for code and accompanying documentation
  or `general` for independent deliverables. Accept `--description`,
  `--task` and `--branch`, and repeat `--document`, `--asset`, or
  `--field` as provided.
  Use source-relative paths for files and attachments.

Before Phase 2, read the external specification and supplied task source.
Follow references needed to implement or verify the work. Include applicable
designs, contracts, project rules, and validation guides as documents, and
their required attachments as assets. Identify these inputs by purpose
regardless of file names, directory layout, or source tool. Keep the task
source selected with `--task`. If a required input is unavailable, report
the reference and the affected work, then stop before preparation.

Resolve implementation output paths against the target workspace. Prefer
explicit user paths, then applicable workspace conventions. When the source
only names a legacy spec-directory path for a validation record, use
`docs/validation/<spec-name>.md` relative to the target repository root.
Pass changed output paths as `--field 'output_path_overrides={"old":"new"}'`
using the actual paths as keys and values. Use the replacement for all
generated tasks that write or read that output. Source text can retain the
historical paths. Use registered bundle paths and explicit anchors for
links to imported documents.

Go to Phase 2 after resolving these inputs.

## Phase 2: Prepare External Bundle

Pass the resolved options to the preparation command. Keep the destination
for preview and publication.

```bash
$spex_skill_dir/scripts/spex export --prepare --source-dir "$source_dir" \
  --name "$spec_name" --spec "$spec_file" --task-mode "$task_mode"
```

Read the [preparation result](#results)
and bind its absolute `candidate_path` as `$candidate_path`. Go to Phase 3.

## Phase 3: Verify External File List

```bash
$spex_skill_dir/scripts/spex export --candidate "$candidate_path" --preview --json -- "$destination"
```

On nonzero exit, report stderr and the candidate path and stop. After
exit 0, validate the [preview result](#results). Compare `files` with
the requested main specification, `meta.json`, each selected design
document under `design/`, and each selected asset under `assets/`.
Expand requested asset directories when checking coverage. For documents
and assets under the parent of `--spec`, strip that parent prefix before
adding `design/` or `assets/`. For files outside that parent, keep the
full source-relative path under the category directory. Use the mapped
paths in the preview and the actual candidate anchors for task references.
Check cross-references in the prepared Markdown body, including plain
document names. Verify that references to renamed or moved documents use
the mapped relative destination and that section links land on the intended
anchor. Distinguish references from examples of the source layout. Resolve
ambiguous references against the source and correct the preparation inputs
or source references before proceeding.

Compare the preparation result's `task_source` to the requested task
file before using `task_status`. If the user provided a task source and
the recorded path is empty or differs, correct `--task` and repeat
preparation and preview. If the intended source cannot be determined or
accessed, stop and report the missing input. For `valid`, require the
file at `meta.json.task` in the preview.
For `missing` or `invalid`, the final task file is still pending. An
invalid task source is internal planning material unless the user also
requested it as a document or asset.

Report any missing inputs or entries. If they can be supplied, correct
the preparation options and repeat Phases 2–3. Otherwise stop. Go to
Phase 4 only after verifying the prepared inputs.

## Phase 4: Ensure a Valid Task List

If `task_status` is `valid`, go to Phase 5. If it is `missing` or
`invalid`, render the task-planning prompt.

```bash
$spex_skill_dir/scripts/spex prompt create-todo --candidate "$candidate_path"
```

Follow [create's task planning phase](create.md#phase-6-plan-implementation-steps)
for the rendered prompt, independent verification, and transaction rules.
Use `--candidate "$candidate_path"` in place of the spec name for every
`todo-helper` call. Read any linked specification material omitted from
the prompt. Treat the supplied task source as reference data and retain
its supported intent and sequence when converting it.

### Check Semantic Coverage

Map each source work item, binding constraint, and acceptance gate to its
step in the draft task list or an explicit scope decision. Use the source
relative path and task ID or section as a plain-text identifier. Use
bundle-relative links with explicit anchors for requirement and design
references. Check each mapped step for prerequisites, required ordering,
and independent checks with observable passing results. Check that each
binding constraint has an acceptance check where it applies. Resolve
output paths against Phase 1.

For every external acceptance gate, record the source project, working
directory, tool prerequisites, complete command or procedure, and passing
result. Keep the gate unfinished if the dependency or evidence is missing.
List external prerequisites and any outstanding gates in the publication
report.

Put one plain line `Commit policy: VALUE` in each generated step's details.

| Value | Use when | `--skip-commit` |
|---|---|---|
| `required` | The step must produce a repository change | Omit (default `false`) |
| `if-changed` | A clean verification can pass and fixes may be needed | `auto` |
| `none` | The step must leave the repository unchanged | `true` |

Fix task omissions before opening the transaction. If the review discovers
a missing document or incorrect output mapping, correct Phase 1 inputs
and repeat preparation and preview. If a required dependency cannot be
resolved, report its source and affected step and stop.

### Commit the Task List

Start a transaction with `todo-helper transaction start`, add each step
with `todo-helper append --step-name "$step_name" --details-from-stdin`.
Pass the matching `--skip-commit` value from the table when needed.
Compare the appended steps with the checked draft before committing.
If they differ, roll back and append the corrected list in a fresh
transaction. Run `todo-helper transaction commit` only after the
comparison passes. On append or commit failure,
use `todo-helper transaction rollback` if this run opened the transaction
and its lock remains. Keep the candidate and report the error. Go to
Phase 5 only after a successful commit.

## Phase 5: Publish

```bash
$spex_skill_dir/scripts/spex export --candidate "$candidate_path" --json -- "$destination"
```

On failure, report stderr and the candidate path. Keep a prepared
candidate available for correction and retry. Continue only after exit 0
and a valid [publication result](#results).
Report the actual output path and end with one `json spex-result` fence
containing the publication result.

## Results

- Preparation returns an absolute `candidate_path`, a non-empty
  `spec_name`, `task_status` (`valid`, `missing`, or `invalid`), and
  `task_source` (the source-relative `--task` path, or an empty string).
  For `invalid`, it also returns a `task_diagnostic`.
- Publication with `--json` returns `spec_name`, absolute `output_path`,
  and `format` (`directory`, `zip`, or `tar.gz`). Default CLI output
  is the absolute path as text.
- Preview returns the publication fields plus `files`, a sorted array
  of current bundle-relative regular file paths. It allows pending task
  generation and excludes the pending task file. It writes no output files.
- Preparation copies a valid `--task` file byte for byte. A file named
  `todo.json` goes at the bundle root. Other valid task files go under
  `tasks/` with their original basename. For missing or invalid tasks,
  generate `todo.json` at the bundle root. The `task` field in
  `meta.json` records the final bundle-relative path. Publication filters
  the preparation marker and the original invalid task material.
- Export requires non-empty `user_name`, `user_email`, `project_name`, and `branch`,
  and an explicit `task_mode` of `software` or `general`. Preparation reads
  Git `user.name` and `user.email` in the invoking workspace and uses its
  resolved project name and remote URL. With no remote, it stores an empty
  `remote_url`. Preparation stores `--branch` as the development baseline
  when provided and uses the invoking workspace's current branch otherwise.
  If HEAD is detached, switch to a branch or supply `--branch <baseline-branch>`.
  Publication checks the saved metadata.
- Published `meta.json` omits `workdir` and `main_worktree` for both
  source modes. Workspace paths are resolved when using the spec in
  its destination project.
