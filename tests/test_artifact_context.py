"""Verify bounded, escaped design excerpts and legacy prompt compatibility."""

from dataclasses import asdict

import pytest
from artifact_context import build_artifact_context, read_artifact_source
from artifact_links import local_reference
from spec_artifacts import DEFAULT_MAIN, Artifact, ArtifactError


def _write_document(spec_dir, path, body, *, kind="design"):
    doc = spec_dir / path
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(body, encoding="utf-8")
    return asdict(Artifact(path, "supporting", kind, "markdown"))


def test_historical_repository_source_requires_a_commit_pin(tmp_path):
    reference = "spex-repo:/fixture.bin"
    _write_document(tmp_path, "spec.md", f"# Design\n[Fixture]({reference})")

    with pytest.raises(ArtifactError, match="historical snapshot has no pinned Git commit"):
        build_artifact_context(
            tmp_path, [], details="", repository=(tmp_path, None), require_repository_pin=True,
        )
    with pytest.raises(ArtifactError, match="historical snapshot has no pinned Git commit"):
        read_artifact_source(tmp_path, [], reference, worktree=tmp_path, require_pin=True, raw=True)


def test_legacy_details_and_only_main_keep_existing_prompt_layout(tmp_path):
    result = build_artifact_context(tmp_path, [], details="Legacy prose with `verify.md`")
    assert (result.artifact_index, result.artifact_context, result.omitted) == ("", "", ())
    docs = [asdict(DEFAULT_MAIN), _write_document(tmp_path, "guide.md", "# Omit this content")]
    result = build_artifact_context(tmp_path, docs, details="Legacy prose without references")
    assert 'path="guide.md"' in result.artifact_index
    assert result.artifact_context == ""


def test_alternate_main_path_appears_even_without_supporting_documents(tmp_path):
    manifest = [{**asdict(DEFAULT_MAIN), "path": "main.md"}]
    result = build_artifact_context(tmp_path, manifest)
    assert 'path="main.md" role="main"' in result.artifact_index
    assert result.artifact_context == ""


def test_scopes_to_anchors_in_root_and_supporting_documents(tmp_path):
    _write_document(tmp_path, "plans/start.md", '<a id="scope"></a>\n# Scope\nOnly current.')
    small = _write_document(tmp_path, "a.md", '<a id="part"></a>\n# 数据\n<unsafe>&\n# Hidden')
    large = _write_document(tmp_path, 'z".md', "Unrelated" * 5000, kind='x"<>')
    main = {**asdict(DEFAULT_MAIN), "path": "plans/start.md"}
    details = "[Main](#scope) [Part](a.md#part) [Repeat](./a.md#part)"
    result = build_artifact_context(tmp_path, [large, small, main], details=details)
    assert result == build_artifact_context(tmp_path, [small, main, large], details=details)
    assert 'path="z&quot;.md"' in result.artifact_index
    assert 'kind="x&quot;&lt;&gt;"' in result.artifact_index
    assert result.artifact_context.count('ref="a.md#part"') == 1
    assert '<artifact ref="plans/start.md#scope">\n# Scope' in result.artifact_context
    assert "&lt;unsafe&gt;&amp;" in result.artifact_context
    assert "Hidden" not in result.artifact_context and "Unrelated" not in result.artifact_context


@pytest.mark.parametrize(("destination", "reason"), [
    ("missing.md#scope", "target document is not registered"),
    ("%73pec.md#absent", "missing explicit anchor #absent"),
    ("../spec.md", "path escapes the specification bundle"),
    ("///spec.md", "expected a bundle-relative path"),
    ("spex-repo:/docs/design.md", "expected a bundle-relative path"),
])
def test_reference_errors_name_step_and_original_destination(tmp_path, destination, reason):
    _write_document(tmp_path, "spec.md", "# Main")
    with pytest.raises(ArtifactError) as failure:
        build_artifact_context(tmp_path, [], details=f"[Design]({destination})", source="step-2")
    assert str(failure.value).startswith(f"step-2: {destination!r}:")
    assert reason in str(failure.value)


def test_utf8_budget_preserves_omitted_paths_and_section_ids(tmp_path):
    large = _write_document(tmp_path, "guide.md", '<a id="bulk"></a>\n# Bulk\n' + "内容" * 500)
    small = _write_document(tmp_path, "notes.md", "# Short")
    docs = [asdict(DEFAULT_MAIN), large, small]
    details = "[Part](guide.md#bulk) [Notes](notes.md)"
    result = build_artifact_context(tmp_path, docs, details=details, max_bytes=390)
    assert len((result.artifact_index + result.artifact_context).encode("utf-8")) <= 390
    assert result.omitted == ("guide.md#bulk",)
    assert '<omitted ref="guide.md#bulk">Read this source' in result.artifact_context
    assert "# Short" in result.artifact_context
    planning = build_artifact_context(tmp_path, docs, max_bytes=390)
    assert planning.omitted == ("guide.md",)
    assert '<omitted ref="guide.md">' in planning.artifact_context
    with pytest.raises(ArtifactError, match="artifact index exceeds prompt budget: .*guide.md"):
        build_artifact_context(tmp_path, docs, max_bytes=10)


def test_omitted_reference_round_trips_paths_with_uri_delimiters(tmp_path):
    path = "design/guide#old?100%.md"
    ref = "design/guide%23old%3F100%25.md#scope"
    guide = _write_document(tmp_path, path, '<a id="scope"></a>\n# Scope\n' + "details" * 200)
    result = build_artifact_context(
        tmp_path, [asdict(DEFAULT_MAIN), guide], details=f"[Guide]({ref})", max_bytes=390,
    )
    assert result.omitted == (ref,)
    assert f'<omitted ref="{ref}">' in result.artifact_context
    target, fragment = local_reference(result.omitted[0], spec_dir=tmp_path)
    assert target.as_posix() == path
    assert fragment == "scope"
