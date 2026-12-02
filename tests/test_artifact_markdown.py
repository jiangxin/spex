"""Verify Markdown references and stable section boundaries."""

import pytest
from artifact_markdown import MarkdownLink, markdown_links, markdown_sections
from spec_artifacts import ArtifactError


def test_links_respect_code_comments_and_reference_definitions():
    document = """---
description: '[ignore](metadata.md)'
---
[Inline](../spec.md#scope) ![Diagram][img] [Sibling][] and [Short].

`[ignore](inline.md)` \\[ignore](escaped.md) `<!-- not a comment`
````md
```
[ignore](fence.md)
````
    [ignore](indented.md)
<!-- [ignore](comment.md)
~~~md
-->
<!-- ` --> [File](<folder/file name.md> "Title") [Nested](paper(v2).md).
[![Preview](image.png)](target.md)

[img]: ../assets/photo.png
[sibling]: sibling.md#description
[Short]: short.md
[unused]: ignored.md
"""
    assert markdown_links(document) == [
        MarkdownLink("../spec.md#scope", False), MarkdownLink("../assets/photo.png", True),
        MarkdownLink("sibling.md#description", False), MarkdownLink("short.md", False),
        MarkdownLink("folder/file name.md", False), MarkdownLink("paper(v2).md", False),
        MarkdownLink("target.md", False), MarkdownLink("image.png", True),
    ]


def test_links_in_list_continuations_and_multiline_definitions():
    document = """1. First paragraph

    [Continuation](docs/(outer(inner)).md)

        [Indended example](ignored.md)

Second paragraph with a [reference][design].

[design]:
   docs/design.md#constraints

    [Indented example](also-ignored.md)
"""
    assert markdown_links(document) == [
        MarkdownLink("docs/(outer(inner)).md", False),
        MarkdownLink("docs/design.md#constraints", False),
    ]


def test_link_titles_do_not_contain_links():
    document = """[![Nested image](image.png)](file.md "Example [b](missing.md)")
[Next](next.md) [Balanced](file.md 'Example [c](missing.md)')
"""
    assert markdown_links(document) == [
        MarkdownLink("file.md", False), MarkdownLink("image.png", True),
        MarkdownLink("next.md", False), MarkdownLink("file.md", False),
    ]


def test_explicit_ids_are_stable_across_repeated_headings_and_boundaries():
    document = """# Root
<a id="first"></a>
## 数据
First.
### Child
Child details.
<a id="second"></a>

## 数据
Second.
# End
"""
    assert markdown_sections(document, "guide.md") == {
        "first": "## 数据\nFirst.\n### Child\nChild details.",
        "second": "## 数据\nSecond.",
    }


@pytest.mark.parametrize(("document", "error"), [
    ('<a id="Bad"></a>\n## Title', "invalid explicit anchor"),
    ("<a id='id'></a>\nText", "anchor #id must precede a heading"),
    ('<a id="id"></a>\n## One\n<a id="id"></a>\n## Two', "duplicate explicit anchor #id"),
])
def test_diagnostics_include_source_for_invalid_anchors(document, error):
    with pytest.raises(ArtifactError, match=rf"guide\.md:\d+: {error}"):
        markdown_sections(document, "guide.md")


def test_setext_headings_and_example_anchors():
    document = """<a id="main"></a>
Title
=====
~~~
<a id="main"></a>
Other
=====
~~~
End
===
"""
    assert markdown_sections(document, "main.md")["main"].endswith("Other\n=====\n~~~")
