"""Verify artifact link validation before a bundle is published."""

import pytest
from artifact_links import validate_document_links
from published_revision import bundle_copy, fingerprint
from repo_artifacts import RepositoryArtifact, parse_repo_reference
from spec_artifacts import DEFAULT_MAIN, Artifact, ArtifactError


def _write(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_traverses_relative_document_images_and_explicit_anchors(tmp_path):
    design = Artifact("design/data.md", "supporting", "design", "markdown")
    operations = Artifact("design/ops.md", "supporting", "design", "markdown")
    _write(tmp_path, "spec.md", '<a id="scope"></a>\n# 范围\n[Data](design/data.md#model)')
    _write(tmp_path, "design/ops.md", '<a id="stop"></a>\n# Conditions')
    _write(tmp_path, "assets/flow chart.png", "image")
    _write(tmp_path, design.path, """<a id="model"></a>
# 数据
[Scope](../spec.md#scope) [Stop](ops.md#stop) [Local](#model)
![Pipeline](../assets/flow%20chart.png)
[External](https://example.invalid/help)
[Scheme-relative](//example.invalid/help)
`[Example](ignored.md)`
""")
    validate_document_links(tmp_path, (DEFAULT_MAIN, design, operations))


@pytest.mark.parametrize(("reference", "reason"), [
    ("missing.md", "cannot read bundle file"),
    ("#ghost", "missing explicit anchor #ghost"),
    ("../file.md", "path escapes the specification bundle"),
    ("%2e%2e/file.md", "ambiguous path component"),
    ("docs%2ffile.md", "ambiguous path component"),
    ("%43%3A/file.md", "ambiguous path component"),
    ("/file.md", "expected a bundle-relative path"),
    ("///file.md", "expected a bundle-relative path"),
    ("//:80/file.md", "expected a bundle-relative path"),
    ("C:/file.md", "expected a bundle-relative path"),
    ("file:///file.md", "expected a bundle-relative path"),
    ("assets/%xx.png", "invalid percent escape"),
    ("versions/v1/report.md", "reserved target path"),
    ("spex-repo:/file.md", "no bound Git checkout"),
])
def test_failures_include_source_and_reference(tmp_path, reference, reason):
    _write(tmp_path, "spec.md", f"[Target]({reference})")
    with pytest.raises(ArtifactError) as failure:
        validate_document_links(tmp_path, (DEFAULT_MAIN,))
    assert str(failure.value).startswith(f"spec.md: {reference!r}:")
    assert reason in str(failure.value)


@pytest.mark.parametrize("reference", ["alias/flow.png", "alias/../assets/flow.png"])
def test_rejects_symlink_components_before_lexical_normalization(tmp_path, reference):
    _write(tmp_path, "assets/flow.png", "image")
    (tmp_path / "alias").symlink_to(tmp_path / "assets")
    _write(tmp_path, "spec.md", f"![Diagram]({reference})")
    with pytest.raises(ArtifactError, match="symbolic link component alias"):
        validate_document_links(tmp_path, (DEFAULT_MAIN,))


def test_validated_local_attachments_survive_revision_copy(tmp_path):
    _write(tmp_path, "meta.json", "{}")
    _write(tmp_path, "todo.json", "[]")
    _write(tmp_path, "assets/fixtures/input.csv", "key,value\nexample,data\n")
    _write(tmp_path, "assets/map.png", "image data")
    _write(tmp_path, "spec.md", "[Fixture](assets/fixtures/input.csv) ![Map](assets/map.png)")
    validate_document_links(tmp_path, (DEFAULT_MAIN,))

    snapshot = tmp_path / "revision"
    bundle_copy(tmp_path, snapshot, fingerprint(tmp_path))

    validate_document_links(snapshot, (DEFAULT_MAIN,))
    for name in ("assets/fixtures/input.csv", "assets/map.png"):
        assert (snapshot / name).read_bytes() == (tmp_path / name).read_bytes()


@pytest.mark.parametrize(("name", "prefix"), [("fixture.csv", ""), ("map.png", "!")])
def test_existing_local_attachment_outside_assets_is_rejected(tmp_path, name, prefix):
    _write(tmp_path, "spec.md", f"{prefix}[Attachment]({name})")
    _write(tmp_path, name, "attachment data")
    diagnostic = f"spec.md: {name!r}: local attachment must be under assets/: {name}"
    with pytest.raises(ArtifactError) as failure:
        validate_document_links(tmp_path, (DEFAULT_MAIN,))
    assert str(failure.value) == diagnostic


def test_repository_links_share_first_resolved_commit(tmp_path, monkeypatch):
    calls = []
    oid = "a" * 40
    anchor = b'<a id="scope"></a>\n# Design'
    checkout = tmp_path / "checkout"
    _write(tmp_path, "spec.md", "[One](spex-repo:/one.md#scope) [Two](spex-repo:/two.md#scope)")

    def resolve(reference, worktree, *, commit_oid):
        assert worktree == checkout
        calls.append((reference, commit_oid))
        path, fragment = parse_repo_reference(reference)
        return RepositoryArtifact(path, fragment, oid, anchor)

    monkeypatch.setattr("artifact_links.resolve_repo_reference", resolve)
    validate_document_links(tmp_path, (DEFAULT_MAIN,), worktree=checkout)
    assert calls == [("spex-repo:/one.md#scope", None), ("spex-repo:/two.md#scope", oid)]
