# Staged modify editing

## Edit an owned candidate

After acquiring modify ownership, pass `--staged` to `begin-modify`.
Bind the candidate directory from JSON `staging_path` and the
bundle-relative main document from `main_path`. Carry the session owner
as `SPEX_SPEC_SESSION` on subsequent helper calls.

If request persistence fails in `stage-request-saving`, retry
`begin-modify --staged --stdin` under the same owner with the original
request. The helper reuses the recorded pre-action result.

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
