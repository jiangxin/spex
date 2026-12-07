"""Read Markdown destinations and explicitly anchored design sections."""

from __future__ import annotations

import re
import string
from dataclasses import dataclass

from spec_artifacts import ArtifactError

_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_CODE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)", re.DOTALL)
_COMMENT_OR_CODE = re.compile(_CODE.pattern + r"|<!--")
_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+|$)")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_ANCHOR = re.compile(r"""^ {0,3}<a\s+id=(["'])([a-z][a-z0-9-]*)\1></a>\s*$""")
_ANCHOR_START = re.compile(r"^ {0,3}<a\s+id\s*=", re.IGNORECASE)
_ANGLE_DESTINATION = re.compile(r"<([^<>\n]*)>")
_TITLE = re.compile(r"""(?:"(?:\\.|[^"\n\\])*"|'(?:\\.|[^'\n\\])*'|\((?:\\.|[^()\n\\])*\))""")
_SPACE = re.compile(r"\s*")
_INLINE_END = re.compile(rf"(?:\s+{_TITLE.pattern})?\s*\)")
_REFERENCE = re.compile(r"^ {0,3}\[([^\]\n]+)\]:[ \t]*(.*)$")
_LIST_ITEM = re.compile(r"^( *)(?:[-+*]|\d{1,9}[.)]) {1,4}(?=\S)")
_LABEL = re.compile(r"(!?)\[((?:\\.|[^\[\]\\]|\[[^\[\]]*\])*)\](?:\[([^\[\]]*)\])?")
_ESCAPED = re.compile(rf"\\([{re.escape(string.punctuation)}])")
_HTML = re.compile(
    r"<(?P<tag>[a-z][\w-]*)\b[^<>]*>.*?</(?P=tag)\s*>|<[^<>\n]+>",
    re.IGNORECASE | re.DOTALL,
)
_TREE = re.compile(r"^\s*(?:[│├└─]|\|[ \t]|\|--|\`--|\+--)")
_DOCUMENT_PATH = re.compile(
    r"(?<![\w./%:@\\#?=\-])(?:[\w.%/-]+/)?[\w.%\-]+\.md"
    r"(?![\w/%:@\\#?=\-]|\.[\w.])", re.IGNORECASE,
)


def _mask_code(match: re.Match) -> str:
    return re.sub(r"[^\n]", " ", match[0])


@dataclass(frozen=True)
class MarkdownLink:
    destination: str
    image: bool


def _without_comments(line: str, in_comment: bool) -> tuple[str, bool]:
    visible = ""
    while line:
        if in_comment:
            discarded, end, line = line.partition("-->")
            visible += " " * (len(discarded) + len(end))
            in_comment = not end
            continue
        token = _COMMENT_OR_CODE.search(line)
        if not token:
            return visible + line, False
        visible += line[:token.start()]
        in_comment = token[0] == "<!--"
        visible += _mask_code(token)
        line = line[token.end():]
    return visible, in_comment


def _visible_markdown(text: str) -> list[str]:
    lines = []
    fence = ""
    in_comment = False
    list_indent = 0
    source_lines = text.splitlines()
    if source_lines[:1] == ["---"] and "---" in source_lines[1:]:
        lines = [""] * (source_lines.index("---", 1) + 1)
    for line in source_lines[len(lines):]:
        if not fence and not in_comment and line.strip():
            item = _LIST_ITEM.match(line)
            if item and len(item[1]) <= list_indent + 3:
                list_indent = item.end()
            elif len(line) - len(line.lstrip(" ")) < list_indent:
                list_indent = 0
        block_line = line[list_indent:] if line.startswith(" " * list_indent) else line
        match = _FENCE.match(block_line) if not in_comment else None
        if fence:
            if match and match[1].startswith(fence) and not match[2].strip():
                fence = ""
            lines.append("")
        elif match:
            fence = match[1]
            lines.append("")
        elif re.match(r"^(?: {4}| {0,3}\t)", block_line):
            lines.append("")
        else:
            visible, in_comment = _without_comments(line, in_comment)
            lines.append(visible)
    masked = _CODE.sub(_mask_code, "\n".join(lines))
    return masked.split("\n")


def _key(value: str) -> str:
    return " ".join(value.split()).casefold()


def _escaped(text: str, index: int) -> bool:
    start = index
    while index and text[index - 1] == "\\":
        index -= 1
    return (start - index) % 2 == 1


def _destination(text: str, start: int) -> tuple[str, int] | None:
    if text[start:start + 1] == "<":
        angle = _ANGLE_DESTINATION.match(text, start)
        return (angle[1], angle.end()) if angle else None
    end = start
    depth = 0
    while end < len(text) and not text[end].isspace():
        char = text[end]
        if char == "\\" and end + 1 < len(text) and text[end + 1] in string.punctuation:
            end += 2
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            if depth == 0:
                break
            depth -= 1
        end += 1
    return (text[start:end], end) if not depth else None


def _inline_link(text: str, start: int) -> tuple[str, int] | None:
    if text[start:start + 1] != "(":
        return None
    start = _SPACE.match(text, start + 1).end()
    parsed = _destination(text, start)
    if parsed is None:
        return None
    destination, end = parsed
    closing = _INLINE_END.match(text, end)
    return (destination, closing.end()) if closing else None


def rewrite_markdown_destinations(text: str, replace, *, prose_reference=None) -> str:
    """Rewrite destinations in visible inline links and reference definitions."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    original = text.splitlines(keepends=True)
    lines = _visible_markdown(text)
    offsets = [0]
    for line in original:
        offsets.append(offsets[-1] + len(line))
    masked = "\n".join(line.ljust(len(raw.rstrip("\r\n")))
                       for line, raw in zip(lines, original))
    spans = {}
    protected = set()
    for index, line in enumerate(lines):
        match = _REFERENCE.match(line)
        if not match:
            continue
        row = index if match[2] else index + 1
        if row >= len(lines):
            continue
        start = match.start(2) if match[2] else len(lines[row]) - len(lines[row].lstrip())
        parsed = _destination(lines[row], start)
        if parsed and parsed[0]:
            tail = lines[row][parsed[1]:]
            if not tail.strip() or _TITLE.fullmatch(tail.strip()):
                spans[offsets[row] + start + (lines[row][start] == "<")] = parsed[0]
                protected.update((index, row))
    spans.update(_inline_destination_spans(masked))
    edits = {
        offset: (len(destination), value)
        for offset, destination in spans.items()
        if (value := replace(_ESCAPED.sub(r"\1", destination))) is not None
    }
    if prose_reference is not None:
        prose = masked
        link_spans = []
        for match in _LABEL.finditer(prose):
            inline = _inline_link(prose, match.end()) if match[3] is None else None
            link_spans.append((match.start(), inline[1] if inline else match.end()))
        for start, end in reversed(link_spans):
            prose = prose[:start] + re.sub(r"[^\n]", " ", prose[start:end]) + prose[end:]
        prose = _HTML.sub(_mask_code, prose)
        for index, line in enumerate(prose.split("\n")):
            if index in protected or _TREE.match(line):
                continue
            for match in _DOCUMENT_PATH.finditer(line):
                value = prose_reference(match[0])
                if value is not None:
                    edits[offsets[index] + match.start()] = (len(match[0]), value)
    for offset, (length, value) in sorted(edits.items(), reverse=True):
        text = text[:offset] + value + text[offset + length:]
    return text


def _inline_destination_spans(text: str, offset: int = 0):
    for match in _LABEL.finditer(text):
        end = match.end()
        if _escaped(text, match.start()):
            continue
        parsed = _inline_link(text, end) if match[3] is None else None
        if parsed and parsed[0]:
            start = _SPACE.match(text, end + 1).end()
            yield offset + start + (text[start] == "<"), parsed[0]
        if "[" in match[2]:
            yield from _inline_destination_spans(match[2], offset + match.start(2))


def _iter_links(text: str, definitions: dict[str, str]):
    position = 0
    while match := _LABEL.search(text, position):
        position = match.end()
        if _escaped(text, match.start()):
            continue
        image, label, reference = match.groups()
        inline = _inline_link(text, position) if reference is None else None
        if inline is not None:
            destination, position = inline
        else:
            destination = definitions.get(_key(reference or label))
        if destination is not None:
            yield MarkdownLink(_ESCAPED.sub(r"\1", destination), bool(image))
        if "[" in label:
            yield from _iter_links(label, definitions)


def _link_body_and_definitions(text: str) -> tuple[str, dict[str, str]]:
    definitions = {}
    body = _visible_markdown(text)
    for index, line in enumerate(body):
        match = _REFERENCE.match(line)
        if not match:
            continue
        destination_line = index if match[2] else index + 1
        if destination_line >= len(body):
            continue
        value = match[2] or body[destination_line].lstrip()
        parsed = _destination(value, 0)
        if not parsed or not value:
            continue
        destination, end = parsed
        tail = value[end:]
        if tail.strip() and (not tail[0].isspace() or not _TITLE.fullmatch(tail.strip())):
            continue
        definitions.setdefault(_key(match[1]), destination)
        body[index] = body[destination_line] = ""
    return "\n".join(body), definitions


def markdown_links(text: str, *, definition_source: str | None = None) -> list[MarkdownLink]:
    """Return links in source order, with definitions from the containing document if supplied."""
    body, definitions = _link_body_and_definitions(text)
    if definition_source is not None:
        _, definitions = _link_body_and_definitions(definition_source)
    return list(_iter_links(body, definitions))


def _heading_level(lines: list[str], index: int) -> int:
    atx = _HEADING.match(lines[index])
    if atx:
        return len(atx[1])
    if lines[index].strip() and not _ANCHOR_START.match(lines[index]) and index + 1 < len(lines):
        setext = _SETEXT.match(lines[index + 1])
        if setext:
            return 1 if setext[1].startswith("=") else 2
    return 0


def first_markdown_title(text: str) -> str | None:
    """Return the first visible level-one heading."""
    original = text.splitlines()
    visible = _visible_markdown(text)
    for index, line in enumerate(visible):
        if _heading_level(visible, index) != 1:
            continue
        heading = original[index].strip()
        if _HEADING.match(line):
            heading = re.sub(r"[ \t]+#+[ \t]*$", "", heading[1:]).strip()
        if heading:
            return heading
    return None


def ensure_markdown_anchor(text: str, source: str) -> str:
    """Give an unanchored imported document a stable task-reference target."""
    if markdown_sections(text, source):
        return text
    visible = _visible_markdown(text)
    original = text.splitlines(keepends=True)
    for index in range(len(visible)):
        if _heading_level(visible, index):
            original.insert(index, '<a id="source"></a>\n')
            return "".join(original)
    return text.rstrip("\n") + '\n\n<a id="source"></a>\n## Source\n'


def anchor_imported_sections(text: str, source: str) -> str:
    """Give each imported heading an explicit task-reference target."""
    text = ensure_markdown_anchor(text, source)
    used = set(markdown_sections(text, source))
    visible = _visible_markdown(text)
    output = []
    previous = ""
    for index, line in enumerate(text.splitlines(keepends=True)):
        if _heading_level(visible, index) and not _ANCHOR.fullmatch(previous):
            anchor = f"spex-section-{index + 1}"
            while anchor in used:
                anchor += "-section"
            used.add(anchor)
            output.append(f'<a id="{anchor}"></a>\n')
        output.append(line)
        if visible[index].strip():
            previous = visible[index]
    return "".join(output)


def markdown_sections(text: str, source: str) -> dict[str, str]:
    """Map explicit anchors to original Markdown through their heading subtree."""
    lines = _visible_markdown(text)
    original = text.splitlines(keepends=True)
    headings = [(index, level) for index in range(len(lines))
                if (level := _heading_level(lines, index))]
    sections = {}
    for index, line in enumerate(lines):
        if not _ANCHOR_START.match(line):
            continue
        anchor = _ANCHOR.fullmatch(line)
        if not anchor:
            raise ArtifactError(f"{source}:{index + 1}: invalid explicit anchor")
        key = anchor[2]
        if key in sections:
            raise ArtifactError(f"{source}:{index + 1}: duplicate explicit anchor #{key}")
        start = next((i for i in range(index + 1, len(lines)) if lines[i].strip()), len(lines))
        level = _heading_level(lines, start) if start < len(lines) else 0
        if not level:
            raise ArtifactError(f"{source}:{index + 1}: anchor #{key} must precede a heading")
        end = next((i for i, other in headings if i > start and other <= level), len(lines))
        previous = next((i for i in range(end - 1, start, -1) if lines[i].strip()), start)
        if end < len(lines) and _ANCHOR.match(lines[previous]):
            end = previous
        sections[key] = "".join(original[start:end]).rstrip()
    return sections
