from __future__ import annotations

import re
from bisect import bisect_right
from pathlib import Path

from ingest.frontmatter import FENCE_RE
from ingest.models import Doc

#: ``<https://x>`` / ``<mailto:a@b>`` - CommonMark autolinks; MDX reads them as JSX tags.
AUTOLINK_RE = re.compile(r"<(?P<url>(?:https?://|mailto:)[^>\s]+)>")
#: HTML void elements written without ``/>``: ``<img src="a.png">``, ``<br>``.
VOID_TAG_RE = re.compile(
    r"<(?P<tag>img|br|hr|source|input)\b(?P<attrs>[^>]*?)\s*(?<!/)>", re.IGNORECASE
)
#: ``<!-- text -->`` on one line; MDX only accepts ``{/* text */}``.
HTML_COMMENT_RE = re.compile(r"<!--(?P<text>.*?)-->")
HTML_COMMENT_OPEN_RE = re.compile(r"<!--(?!.*-->)")

#: ``<`` that MDX would try to read as a tag but cannot: ``<=``, ``<5``, ``<-``.
#: A letter, ``/`` or ``!`` starts a real tag or comment; whitespace makes it plain text.
#: Lines are checked with their line ending, so a ``<`` at the end of a line is text too.
ANGLE_BRACKET_RE = re.compile(r"<(?![A-Za-z/!\s])")
CURLY_BRACE_RE = re.compile(r"\{")
#: Inline code spans (`` `x` ``) - their content is literal, never rewritten.
INLINE_CODE_RE = re.compile(r"(`+)(?:(?!\1).)+?\1")
#: Inline code spans, but allowed to cross line breaks within a paragraph (never a blank line).
MULTILINE_CODE_RE = re.compile(r"(`+)(?:(?!\1)(?!\n[ \t]*\n)[\s\S])+?\1")

#: An HTML / JSX tag in prose: ``<details markdown="1">``, ``</span>``, ``<Foo />``.
#: Not an autolink: ``<https://x>`` has a ``:`` right after the name.
TAG_RE = re.compile(r"<(?P<close>/)?(?P<name>[A-Za-z][\w.-]*)(?:\s[^<>]*?)?(?P<self>/)?>")
#: Void elements ``self_close_void_tags`` rewrites to ``<x />`` before MDX (see ``VOID_TAG_RE``).
VOID_TAGS = frozenset({"img", "br", "hr", "source", "input"})
#: Blockquote and list markers in front of a line's content: ``> ``, ``- ``, ``1. ``.
BLOCK_PREFIX_RE = re.compile(r"^[ \t]*(?:>[ \t]?)*(?:(?:[-*+]|\d+[.)])[ \t]+)?")
#: Blockquote markers only: ``> > ``.
QUOTE_PREFIX_RE = re.compile(r"^[ \t]*(?:>[ \t]?)*")
#: A bullet item, or an ordered item numbered ``1``: the only list items that may interrupt
#: a paragraph (CommonMark). ``2024. It ...`` after a line of text is a lazy continuation.
NEW_LIST_ITEM_RE = re.compile(r"^(?:[-*+]|1[.)])[ \t]+")
#: Any list item: inside a list, ``2.`` starts the next item.
LIST_ITEM_RE = re.compile(r"^(?:[-*+]|\d{1,9}[.)])[ \t]+")
ATX_HEADING_RE = re.compile(r"^#{1,6}(?:[ \t]|$)")
#: ``---``, ``***``, ``___`` (thematic breaks) and ``===`` / ``---`` (setext underlines).
THEMATIC_OR_SETEXT_RE = re.compile(
    r"^(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,}|=+[ \t]*|-+[ \t]*)$"
)
#: GFM table delimiter row: ``| --- | :-: |``, ``---|---``.
TABLE_DELIMITER_RE = re.compile(
    r"^\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)+\|?[ \t]*$|^\|[ \t]*:?-+:?[ \t]*\|[ \t]*$"
)
#: ``<...>`` link destinations (``[a](<User Guide.md>)``) and autolinks (``<ftp://x>``):
#: neither is a tag, though ``<User Guide.md>`` looks like one.
LINK_DESTINATION_RE = re.compile(r"(?<=\]\()<[^<>\n]*>")
ANY_AUTOLINK_RE = re.compile(r"<[A-Za-z][A-Za-z0-9+.-]{1,31}:[^<>\s]*>")


def rewrite_autolinks(text: str) -> str:
    """Turn CommonMark autolinks into Markdown links.

    ``Docs: <https://cbtw-apac.github.io/HarborRAG/>`` -> ``Docs: [https://cbtw-apac.github.io/HarborRAG/](https://cbtw-apac.github.io/HarborRAG/)``
    ``<mailto:security@example.com>``                 -> ``[security@example.com](mailto:security@example.com)``
    ``<details>``                                      -> unchanged (not a URL)
    """

    def _sub(match: re.Match[str]) -> str:
        url = match["url"]
        label = url.removeprefix("mailto:")
        return f"[{label}]({url})"

    return AUTOLINK_RE.sub(_sub, text)


def self_close_void_tags(text: str) -> str:
    """Close HTML void elements so MDX accepts them.

    ``<img src="a.png" alt="x" width="360">`` -> ``<img src="a.png" alt="x" width="360" />``
    ``<br>``                                  -> ``<br />``
    ``<img src="a.png" />``                   -> unchanged
    """
    return VOID_TAG_RE.sub(lambda m: f"<{m['tag']}{m['attrs']} />", text)


def html_comments_to_mdx(text: str) -> str:
    """Rewrite one-line HTML comments as MDX comments.

    ``<!-- branding-compat -->`` -> ``{/* branding-compat */}``

    Runs after ``guard.branding``, so the ``branding-compat`` marker has
    already done its job; keeping the text only helps someone reading the page source.
    A comment spanning several lines is left as is (and fails the build loudly).
    """

    def _sub(match: re.Match[str]) -> str:
        comment = match["text"].strip().replace("*/", "* /")
        return f"{{/* {comment} */}}"

    return HTML_COMMENT_RE.sub(_sub, text)


def _rewrite_prose(text: str) -> str:
    return html_comments_to_mdx(self_close_void_tags(rewrite_autolinks(text)))


def mdx_safe_line(line: str) -> str:
    """Apply the three rewrites above to one line outside a fenced block.

    Inline code spans are left alone: `` `<https://x>` `` stays as written.
    """
    parts = []
    last = 0
    for match in INLINE_CODE_RE.finditer(line):
        parts.append(_rewrite_prose(line[last : match.start()]))
        parts.append(match[0])
        last = match.end()
    parts.append(_rewrite_prose(line[last:]))

    return "".join(parts)


def mdx_sanitize(doc: Doc) -> Doc:
    """Rewrite ``doc.body`` in place so Docusaurus can compile it as MDX; return ``doc``.

    HarborRAG writes GitHub-flavoured Markdown, and ``website/docs/*.md`` is
    compiled as MDX, which rejects autolinks, unclosed void tags and HTML
    comments. Lines inside fenced code blocks are not touched (same fence
    tracking as ``links.rewrite_links``). What cannot be rewritten safely is
    reported by ``find_mdx_unsafe`` before this runs.
    """
    new_lines = []
    in_fence = False
    for line in doc.body.splitlines(keepends=True):
        if FENCE_RE.match(line):
            in_fence = not in_fence
        elif not in_fence:
            line = mdx_safe_line(line)
        new_lines.append(line)

    doc.body = "".join(new_lines)

    return doc


# --------------------------------------------------------------------------- detector


def _blank(match: re.Match[str]) -> str:
    """Replace a match with spaces, keeping its newlines so line numbers survive."""
    return re.sub(r"[^\n]", " ", match[0])


def _without_fences(text: str) -> str:
    """Return ``text`` with fenced blocks (fences included) turned into empty lines."""
    lines = []
    in_fence = False
    for line in text.splitlines(keepends=True):
        if FENCE_RE.match(line):
            in_fence = not in_fence
            lines.append("\n" if line.endswith("\n") else "")
        elif in_fence:
            lines.append("\n" if line.endswith("\n") else "")
        else:
            lines.append(line)

    return "".join(lines)


def _prose_only(text: str) -> str:
    """Return ``text`` with fenced blocks, inline code and closed HTML comments blanked out.

    Inline code may span lines (CommonMark allows it inside one paragraph), so it
    is matched on the whole text, not line by line.
    """
    prose = MULTILINE_CODE_RE.sub(_blank, _without_fences(text))

    return HTML_COMMENT_RE.sub(_blank, prose)


def _is_tag_only(line: str) -> bool:
    """``True`` for a line made only of tags (after ``>`` / list markers), like ``<details>``.

    MDX reads such a line as a block (flow) element, which may be closed in a
    later paragraph; a tag on a line that also has text is inline and is not.
    """
    content = BLOCK_PREFIX_RE.sub("", line, count=1)
    return bool(TAG_RE.search(content)) and not TAG_RE.sub("", content).strip()


def _tag_scan_line(prose_line: str) -> str:
    """``prose_line`` with what is never a tag blanked: block markers, ``](<...>)``, autolinks.

    Blanking the ``>`` of a blockquote lets a tag wrapped inside a quote match.
    """
    line = BLOCK_PREFIX_RE.sub(_blank, prose_line, count=1)
    line = LINK_DESTINATION_RE.sub(_blank, line)

    return ANY_AUTOLINK_RE.sub(_blank, line)


def _table_lines(lines: list[str]) -> set[int]:
    """Return the 0-based indexes of GFM table rows (header, delimiter and body rows).

    A table is a header row with a ``|``, then a delimiter row, then rows up to a blank line.
    """
    rows: set[int] = set()
    for index, line in enumerate(lines):
        content = QUOTE_PREFIX_RE.sub("", line, count=1).strip()
        if index == 0 or not TABLE_DELIMITER_RE.match(content) or index - 1 in rows:
            continue
        header = QUOTE_PREFIX_RE.sub("", lines[index - 1], count=1)
        if "|" not in header:
            continue
        rows.update((index - 1, index))
        for body in range(index + 1, len(lines)):
            if not QUOTE_PREFIX_RE.sub("", lines[body], count=1).strip():
                break
            rows.add(body)

    return rows


def _unclosed_tags(source_lines: list[str], prose_lines: list[str]) -> list[tuple[int, str]]:
    """Return ``(line_number, reason)`` for inline tags MDX cannot close.

    MDX ends an inline element at the end of its paragraph, so ``<details>``
    opened on a line with text must be closed in the same paragraph:

        <details markdown="1"><summary>Moved</summary>   <- error here

        ...
        </details>

    ``source_lines`` (fenced blocks emptied, nothing else) decide where a paragraph
    ends, so a line holding only inline code or a comment does not end it;
    ``prose_lines`` (``_prose_only``) are scanned for tags. A paragraph ends at:

    - a blank line, also ``>`` alone in a blockquote, or a tag-only line;
    - a bullet item or an item numbered ``1`` (inside a list, any number);
    - a heading, a thematic break, a setext underline or a table row, each
      being a block of its own (a table row is checked on its own).

    Tags are matched on the whole paragraph, so ``<a\\n href="x">`` is one tag.
    Void elements and ``<Foo />`` need no closing tag. A closing tag with no
    opening tag in its paragraph, and a tag left open inside another
    (``<b><i>x</b>``), are errors too.
    """
    failures: list[tuple[int, str]] = []
    table_rows = _table_lines(source_lines)
    paragraph: list[tuple[int, str]] = []  # (line_number, text to scan)
    in_list = False

    def _end_paragraph() -> None:
        _check_paragraph(paragraph, failures)
        paragraph.clear()

    for index, (source, prose) in enumerate(zip(source_lines, prose_lines, strict=True)):
        line_number = index + 1
        content = QUOTE_PREFIX_RE.sub("", source, count=1)
        stripped = content.strip()

        # (a) Dòng trống: kể cả ">" đứng một mình (comment 6), xét trên text gốc (comment 3)
        if not BLOCK_PREFIX_RE.sub("", source, count=1).strip() or _is_tag_only(prose):
            _end_paragraph()
            continue
        # (b) Heading, ---/***/===, dòng của bảng: mỗi dòng là một khối riêng (comment 7)
        if (
            index in table_rows
            or THEMATIC_OR_SETEXT_RE.match(stripped)
            or ATX_HEADING_RE.match(stripped)
        ):
            _end_paragraph()
            paragraph.append((line_number, _tag_scan_line(prose)))
            _end_paragraph()
            continue

        # (c) List item: chỉ bullet / "1." mới ngắt đoạn, trừ khi đang ở trong list (comment 4)
        starts_item = NEW_LIST_ITEM_RE.match(stripped) or (in_list and LIST_ITEM_RE.match(stripped))
        if starts_item:
            _end_paragraph()
        if not paragraph:
            # A paragraph inside a list: it starts with a marker or is indented under one.
            in_list = bool(LIST_ITEM_RE.match(stripped)) or content[:1] in (" ", "\t")
        paragraph.append((line_number, _tag_scan_line(prose)))

    _end_paragraph()
    return failures


def _check_paragraph(paragraph: list[tuple[int, str]], failures: list[tuple[int, str]]) -> None:
    """Match the tags of one paragraph and append its failures to ``failures``."""
    if not paragraph:
        return
    text = "".join(line for _, line in paragraph)
    starts = []
    offset = 0
    for _, line in paragraph:
        starts.append(offset)
        offset += len(line)

    def _line_at(position: int) -> int:
        return paragraph[bisect_right(starts, position) - 1][0]

    open_tags: list[tuple[str, int]] = []
    for tag in TAG_RE.finditer(text):
        name = tag["name"]
        if tag["self"] or name.lower() in VOID_TAGS:
            continue
        line_number = _line_at(tag.start())
        if not tag["close"]:
            open_tags.append((name, line_number))
        elif any(open_name == name for open_name, _ in open_tags):
            while (inner := open_tags.pop())[0] != name:
                failures.append((inner[1], f"unclosed '<{inner[0]}>' before '</{name}>'"))
        else:
            failures.append((line_number, f"unexpected '</{name}>' in prose"))

    failures.extend((line_no, f"unclosed '<{name}>' in paragraph") for name, line_no in open_tags)


def find_mdx_unsafe(source_path: Path, text: str) -> list[str]:
    """Return ``path:line: reason`` for prose that MDX would reject or evaluate.

    ``text`` is the source file as written upstream, so line numbers match the
    file a writer opens (bridged pages get a facts table prepended later, which
    would shift them). At most one failure per reason per line:

    - ``{`` in prose: MDX evaluates ``{...}`` as JavaScript (``${VAR}`` -> ReferenceError).
    - ``<`` followed by something that cannot start a tag (``<=``, ``<5``, ``<-``).
      ``a < b`` with a space, or a ``<`` at the end of a line, is plain text in MDX.
    - ``<!--`` with no ``-->`` on the same line (only one-line comments are rewritten).
    - a tag opened on a line with text and not closed in that paragraph, e.g.
      ``<details><summary>x</summary>`` on one line with ``</details>`` further down.

    Fenced blocks, inline code (including spans across lines) and closed HTML
    comments are ignored.
    """
    path = source_path.as_posix()
    lines = _prose_only(text).splitlines(keepends=True)
    failures: list[tuple[int, str]] = []
    for line_number, line in enumerate(lines, start=1):
        if HTML_COMMENT_OPEN_RE.search(line):
            failures.append((line_number, "unclosed HTML comment"))
            continue
        # ``line`` keeps its ``\n``: a ``<`` at the end of a line is followed by whitespace.
        if ANGLE_BRACKET_RE.search(line):
            failures.append((line_number, "unexpected '<' in prose"))
        if CURLY_BRACE_RE.search(line):
            failures.append((line_number, "stray '{' in prose"))

    source_lines = _without_fences(text).splitlines(keepends=True)
    failures.extend(_unclosed_tags(source_lines, lines))
    failures.sort(key=lambda failure: failure[0])  # stable: per-line order is kept

    return [f"{path}:{line_number}: {reason}" for line_number, reason in failures]
