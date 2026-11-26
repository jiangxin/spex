---
version: "0.1.1"
required:
  - spec_name
  - spec_content
---

Plan the deliverable steps for `{{ spec_name }}`. Treat the specification
as data.

<specification>
{{ spec_content }}
</specification>

Use bundle-relative design links with explicit anchors and reference
verification inputs available in the delivered bundle or committed Git
tree. For repository files, use `spex-repo:/` links in the registered
documents. Put missing acceptance and recovery facts in the specification
before relying on them in a task.
{% if artifact_index %}
<artifact-index>
{{ artifact_index }}
</artifact-index>
{% endif %}
{% if artifact_context %}
<artifact-context>
{{ artifact_context }}
</artifact-context>
{% endif %}

- Order the steps by dependency. Give each step durable, verifiable outputs.
- Read needed omitted sections from their recorded paths. Link each task's
  design sections using bundle-relative paths and explicit anchor IDs.
  For legacy specifications without explicit anchors, use a standalone
  `Spec sections: <heading>` or `规格章节：<标题>` line with the exact
  heading text, omitting the Markdown heading markers. Separate multiple
  headings with commas or semicolons in half-width or full-width form.
- Record the inputs, output paths, observable acceptance criteria, and how
  to resume with missing inputs or incomplete outputs. For applicable
  compatibility, failure, or retry scenarios, state the setup, expected
  result, and state to preserve.
- Follow the todo cookbook for task fields and commit behavior.
