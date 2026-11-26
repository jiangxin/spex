# Spec Assets

Shared image handling for `/spex create` and `/spex modify`.

Put other local attachments under `assets/` as well. Link to registered
documents for Markdown design, and use `spex-repo:/` for repository
references. Execution snapshots retain registered documents and local
attachments in `assets/`. Spex stores immutable execution snapshots in
`.executions/` independently of numbered publication snapshots.

## Discovery

Find pasted images in conversation markers such as
`[Image: source: <path>]` or inline content and resolve their local
paths. Also check explicitly named local images in the requirement or request.
Supported extensions are `.png`, `.jpg`, `.jpeg`, `.gif`, `.svg`,
`.webp`, and `.bmp`. Skip asset work when there are no images.

## Copy + Register

- Copy images with their original filenames into the bundle's `assets/`
  directory. Use `$spec_path` for create and `$staging_path` for modify.
- Link images using a path relative to the document containing the link.
  From a root document use `![description](assets/filename.png)`.
- Register paths relative to that bundle at the time specified below.
  For modify, prefix the command with `SPEX_SPEC_SESSION="$modify_owner"`.

   ```bash
   $spex_skill_dir/scripts/spex meta-helper "$spec_name" prompts \
     --add-images assets/file1.png assets/file2.png
   ```

## Timing Notes

- **create**: copy before or while writing the linked documents.
  Register image paths after saving the documents and before validating
  the artifact manifest.
- **modify**: copy and register after preparing the candidate. Add the links
  when updating the candidate documents.
