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
#: A line that is exactly one comment: ``html_comments_to_mdx`` makes it ``{/* x */}`` on a
#: line of its own, which MDX reads as a block, so it ends the paragraph (two do not).
ONE_COMMENT_LINE_RE = re.compile(r"^<!--(?:(?!-->).)*-->$")

#: ``<`` that MDX would try to read as a tag but cannot: ``<=``, ``<5``, ``<-``.
#: A letter, ``/`` or ``!`` starts a real tag or comment; a space or a tab makes it plain
#: text (NBSP does not). A bare ``<`` at the end of a line is checked per paragraph
#: (``EOL_ANGLE_RE``).
ANGLE_BRACKET_RE = re.compile(r"<(?=[^A-Za-z/! \t\r\n])")
#: A bare ``<`` right before the line break: text if the paragraph goes on in the next
#: line, an error if the paragraph (or the file) ends there. ``a < `` (spaces after it) is
#: text, except where MDX trims them first: the end of a heading or a table cell.
EOL_ANGLE_RE = re.compile(r"<\r?\n?\Z")
CURLY_BRACE_RE = re.compile(r"\{")
#: Inline code spans (`` `x` ``) - their content is literal, never rewritten.
INLINE_CODE_RE = re.compile(r"(`+)(?:(?!\1).)+?\1")
#: Inline code spans, but allowed to cross line breaks within a paragraph (never a blank line).
MULTILINE_CODE_RE = re.compile(r"(`+)(?:(?!\1)(?!\n[ \t]*\n)[\s\S])+?\1")

#: An HTML / JSX tag in prose: ``<details markdown="1">``, ``</span>``, ``<Foo />``.
#: Not an autolink: ``<https://x>`` has a ``:`` right after the name.
TAG_RE = re.compile(r"<(?P<close>/)?(?P<name>[A-Za-z][\w.:-]*)(?:\s[^<>]*?)?(?P<self>/)?>")
#: ``<`` that starts a tag, a closing tag or ``<!...>``; MDX fails unless a whole tag follows.
TAG_START_RE = re.compile(r"<(?=[A-Za-z/!])")
#: ``\<``, ``\{``, ``\\``: backslash escapes (CommonMark), plain text in MDX.
BACKSLASH_ESCAPE_RE = re.compile(r"\\[!-/:-@\[-`{-~]")
#: Void elements ``self_close_void_tags`` rewrites to ``<x />`` before MDX (see ``VOID_TAG_RE``).
VOID_TAGS = frozenset({"img", "br", "hr", "source", "input"})
#: Blockquote and list markers in front of a line's content: ``> ``, ``- ``, ``1. ``.
BLOCK_PREFIX_RE = re.compile(r"^[ \t]*(?:>[ \t]?)*(?:(?:[-*+]|\d+[.)])[ \t]+)*")
#: Whitespace for block structure: CommonMark counts spaces and tabs (and the line ending),
#: not NBSP or U+2028, which are text: ``str.strip()`` would drop them too.
MD_WHITESPACE = " \t\r\n"
#: A line and its ``\n``. ``str.splitlines`` also splits on ``\r``, ``\f``, U+2028 ...,
#: which ``_blank`` turns into spaces: both texts must split the same way.
LINE_RE = re.compile(r"[^\n]*\n|[^\n]+\Z")
#: Blockquote markers only: ``> > ``.
QUOTE_PREFIX_RE = re.compile(r"^[ \t]*(?:>[ \t]?)*")
#: A bullet item, or an ordered item numbered ``1``: the only list items that may interrupt
#: a paragraph (CommonMark). ``2024. It ...`` after a line of text is a lazy continuation.
NEW_LIST_ITEM_RE = re.compile(r"^(?:[-*+]|1[.)])[ \t]+")
#: A line indented after its ``>`` markers, if any: content under a list item.
INDENTED_RE = re.compile(r"^(?:[ \t]*>[ \t]?)*+[ \t]")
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
#: ``<...>`` link destinations (``[a](<User Guide.md>)``): not a tag, though
#: ``<User Guide.md>`` looks like one.
LINK_DESTINATION_RE = re.compile(r"(?<=\]\()<[^<>\n]*>")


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


#: What inline code, backslash escapes and closed comments are masked with in
#: ``_prose_only``. Not spaces: MDX reads them as text, so ``a <`x``` fails, and ``< `x```
#: or ``< \\\\`` at the end of a line is not a ``<`` with nothing after it.
TEXT_MASK = "\x1a"
COMMENT_MASK = "\x1b"


def _mask_text(match: re.Match[str]) -> str:
    return re.sub(r"[^\n]", TEXT_MASK, match[0])


def _mask_comment(match: re.Match[str]) -> str:
    return re.sub(r"[^\n]", COMMENT_MASK, match[0])


def _split_lines(text: str) -> list[str]:
    """Split ``text`` on ``\\n`` only, keeping the line endings (see ``LINE_RE``)."""
    return LINE_RE.findall(text)


def _without_fences(text: str) -> str:
    """Return ``text`` with fenced blocks (fences included) turned into empty lines."""
    lines = []
    in_fence = False
    for line in _split_lines(text):
        if FENCE_RE.match(line):
            in_fence = not in_fence
            lines.append("\n" if line.endswith("\n") else "")
        elif in_fence:
            lines.append("\n" if line.endswith("\n") else "")
        else:
            lines.append(line)

    return "".join(lines)


def _prose_only(text: str) -> str:
    """Return ``text`` with fenced blocks blanked out, and inline code, backslash escapes
    (``\\<``) and closed HTML comments masked (``TEXT_MASK``, ``COMMENT_MASK``).

    Inline code may span lines (CommonMark allows it inside one paragraph), so it
    is matched on the whole text, not line by line.
    """
    prose = MULTILINE_CODE_RE.sub(_mask_text, _without_fences(text))
    prose = BACKSLASH_ESCAPE_RE.sub(_mask_text, prose)

    return HTML_COMMENT_RE.sub(_mask_comment, prose)


def _is_tag_only(line: str) -> bool:
    """``True`` for a line made only of tags (after ``>`` / list markers), like ``<details>``.

    MDX reads such a line as a block (flow) element, which may be closed in a
    later paragraph; a tag on a line that also has text or inline code is inline and is
    not. A comment (``{/* x */}`` in MDX) does not make the line inline.
    """
    content = BLOCK_PREFIX_RE.sub("", line, count=1).replace(COMMENT_MASK, "")
    return bool(TAG_RE.search(content)) and not TAG_RE.sub("", content).strip(MD_WHITESPACE)


def _tag_scan_line(prose_line: str) -> str:
    """``prose_line`` with what is never a tag blanked: block markers, ``](<...>)`` and the
    ``<!--`` of an unclosed comment (reported on its own). The ``http(s)``/``mailto``
    autolinks ``rewrite_autolinks`` turns into links are masked as text. Other autolinks
    (``<ftp://x>``, ``<a@b.c>``) stay: MDX rejects them, and the scan reports them as a
    stray ``<``.

    Blanking the ``>`` of a blockquote lets a tag wrapped inside a quote match.
    """
    line = BLOCK_PREFIX_RE.sub(_blank, prose_line, count=1)
    line = LINK_DESTINATION_RE.sub(_blank, line)
    line = AUTOLINK_RE.sub(_mask_text, line)

    return HTML_COMMENT_OPEN_RE.sub(_blank, line)


def _table_lines(lines: list[str]) -> set[int]:
    """Return the 0-based indexes of GFM table rows (header, delimiter and body rows).

    A table is a header row with a ``|``, then a delimiter row, then rows up to a blank line.
    """
    rows: set[int] = set()
    for index, line in enumerate(lines):
        content = QUOTE_PREFIX_RE.sub("", line, count=1).strip(MD_WHITESPACE)
        if index == 0 or not TABLE_DELIMITER_RE.match(content) or index - 1 in rows:
            continue
        header = QUOTE_PREFIX_RE.sub("", lines[index - 1], count=1)
        if "|" not in header:
            continue
        rows.update((index - 1, index))
        for body in range(index + 1, len(lines)):
            if not QUOTE_PREFIX_RE.sub("", lines[body], count=1).strip(MD_WHITESPACE):
                break
            rows.add(body)

    return rows


def _unclosed_tags(source_lines: list[str], prose_lines: list[str]) -> list[tuple[int, str]]:
    """Return ``(line_number, reason)`` for tags MDX cannot close.

    MDX ends an inline element at the end of its paragraph, so ``<details>``
    opened on a line with text must be closed in the same paragraph:

        <details markdown="1"><summary>Moved</summary>   <- error here

        ...
        </details>

    ``source_lines`` (fenced blocks emptied, nothing else) decide where a paragraph
    ends, so a line holding only inline code does not end it; ``prose_lines``
    (``_prose_only``) are scanned for tags. A paragraph ends at:

    - a blank line (spaces and tabs only), also ``>`` alone in a blockquote;
    - a tag-only line, or a line of exactly one comment;
    - a bullet item or an item numbered ``1`` (inside a list, any number);
    - a deeper blockquote (a line with fewer ``>`` is a lazy continuation);
    - a heading, a thematic break, a setext underline or a table row, each
      being a block of its own (each table cell is checked on its own).

    Tags are matched on the whole paragraph, so ``<a\\n href="x">`` is one tag.
    Void elements and ``<Foo />`` need no closing tag. A closing tag with no
    opening tag in its paragraph, and a tag left open inside another
    (``<b><i>x</b>``), are errors too. A tag on a tag-only line may close in a
    later paragraph, but in the same block (see ``flow_tags``).
    """
    failures: list[tuple[int, str]] = []
    table_rows = _table_lines(source_lines)
    paragraph: list[tuple[int, str]] = []  # (line_number, text to scan)
    in_list = False
    list_open = False  # a list item was seen, and no unindented block has ended the list
    depth = 0  # blockquote depth of the current paragraph
    # Tags on tag-only lines (``<details>``): (name, line_number, block). MDX lets them span
    # paragraphs, but they must close in the same block: same blockquote depth, and inside
    # or outside a list item alike.
    flow_tags: list[tuple[str, int, tuple[int, bool]]] = []

    def _end_paragraph() -> None:
        _check_paragraph(paragraph, failures)
        paragraph.clear()

    def _list_content(source: str, stripped: str) -> bool:
        """Whether a line starting a block is list content; an unindented one ends the list.

        Indentation counts only after a list item: ``  <div>`` with no list around is not.
        """
        nonlocal list_open
        if LIST_ITEM_RE.match(stripped):
            list_open = True
        elif not INDENTED_RE.match(source):
            list_open = False
        return list_open

    for index, (source, prose) in enumerate(zip(source_lines, prose_lines, strict=True)):
        line_number = index + 1
        quote = QUOTE_PREFIX_RE.match(source)[0]
        stripped = source[len(quote) :].strip(MD_WHITESPACE)

        # A blank line ends the paragraph, and so does a lone ">" in a blockquote. Blank is
        # judged on the source, so a line of only inline code is not blank. A line of exactly
        # one comment ends the paragraph too (see ``ONE_COMMENT_LINE_RE``).
        blank = not BLOCK_PREFIX_RE.sub("", source, count=1).strip(MD_WHITESPACE)
        if blank or ONE_COMMENT_LINE_RE.match(stripped):
            _end_paragraph()
            continue
        if _is_tag_only(prose):
            _end_paragraph()
            block = (quote.count(">"), _list_content(source, stripped))
            _check_flow_tags(line_number, _tag_scan_line(prose), block, flow_tags, failures)
            continue
        # A table cell, a heading, a thematic break and a setext underline are blocks of
        # their own: each is checked alone. MDX trims a cell and a heading, so a "<" before
        # trailing spaces is at their end.
        if index in table_rows:
            _end_paragraph()
            _list_content(source, stripped)
            for cell in _tag_scan_line(prose).split("|"):
                paragraph.append((line_number, cell.rstrip(MD_WHITESPACE)))
                _end_paragraph()
            continue
        if THEMATIC_OR_SETEXT_RE.match(stripped) or ATX_HEADING_RE.match(stripped):
            _end_paragraph()
            _list_content(source, stripped)
            paragraph.append((line_number, _tag_scan_line(prose).rstrip(MD_WHITESPACE)))
            _end_paragraph()
            continue

        # Only a bullet or an item numbered 1 may interrupt a paragraph (CommonMark); inside
        # a list, any number starts the next item. A deeper blockquote starts a new one too;
        # a line with fewer ">" is a lazy continuation of the paragraph, as in MDX.
        starts_item = NEW_LIST_ITEM_RE.match(stripped) or (in_list and LIST_ITEM_RE.match(stripped))
        if starts_item or (paragraph and quote.count(">") > depth):
            _end_paragraph()
        if not paragraph:
            # A paragraph inside a list starts with a marker or is indented under one.
            in_list = _list_content(source, stripped)
            depth = quote.count(">")
        paragraph.append((line_number, _tag_scan_line(prose)))

    _end_paragraph()
    failures.extend((line_no, f"unclosed '<{name}>' block") for name, line_no, _ in flow_tags)
    return failures


def _check_flow_tags(
    line_number: int,
    line: str,
    block: tuple[int, bool],
    flow_tags: list[tuple[str, int, tuple[int, bool]]],
    failures: list[tuple[int, str]],
) -> None:
    """Match the tags of a tag-only line against ``flow_tags``; append failures."""
    for tag in TAG_RE.finditer(line):
        name = tag["name"]
        if tag["self"] or (not tag["close"] and name.lower() in VOID_TAGS):
            continue
        if not tag["close"]:
            flow_tags.append((name, line_number, block))
        elif any(open_name == name for open_name, _, _ in flow_tags):
            while (inner := flow_tags.pop())[0] != name:
                failures.append((inner[1], f"unclosed '<{inner[0]}>' before '</{name}>'"))
            if inner[2] != block:  # opened in another block (a list item, a blockquote)
                failures.append((inner[1], f"unclosed '<{name}>' block"))
        else:
            failures.append((line_number, f"unexpected '</{name}>' in prose"))


def _check_paragraph(paragraph: list[tuple[int, str]], failures: list[tuple[int, str]]) -> None:
    """Append the failures of one paragraph to ``failures``.

    Matches its tags, and reports a ``<`` that does not start a whole tag (``x <a``,
    ``<ftp://x>``) or is left at the end of its last line: with no next line in the
    paragraph, MDX reaches the end of the paragraph inside a tag.
    """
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

    tag_starts = set()
    open_tags: list[tuple[str, int]] = []
    for tag in TAG_RE.finditer(text):
        tag_starts.add(tag.start())
        name = tag["name"]
        if tag["self"] or (not tag["close"] and name.lower() in VOID_TAGS):
            continue  # ``<br>`` / ``<Foo />`` need no closing tag; ``</br>`` is still stray
        line_number = _line_at(tag.start())
        if not tag["close"]:
            open_tags.append((name, line_number))
        elif any(open_name == name for open_name, _ in open_tags):
            while (inner := open_tags.pop())[0] != name:
                failures.append((inner[1], f"unclosed '<{inner[0]}>' before '</{name}>'"))
        else:
            failures.append((line_number, f"unexpected '</{name}>' in prose"))

    failures.extend((line_no, f"unclosed '<{name}>' in paragraph") for name, line_no in open_tags)

    for start in TAG_START_RE.finditer(text):
        if start.start() not in tag_starts:  # ``x <a`` at the end, ``<ftp://x>``, ``<!DOCTYPE``
            failures.append((_line_at(start.start()), "unexpected '<' in prose"))

    last_line, last_text = paragraph[-1]
    if EOL_ANGLE_RE.search(last_text):
        failures.append((last_line, "unexpected '<' in prose"))


def find_mdx_unsafe(source_path: Path, text: str) -> list[str]:
    """Return ``path:line: reason`` for prose that MDX would reject or evaluate.

    ``text`` is the source file as written upstream, so line numbers match the
    file a writer opens (bridged pages get a facts table prepended later, which
    would shift them). At most one failure per reason per line:

    - ``{`` in prose: MDX evaluates ``{...}`` as JavaScript (``${VAR}`` -> ReferenceError).
    - a ``<`` that does not start a whole tag: ``<=``, ``<5``, ``x <a``, ``<ftp://x>``,
      ``<!DOCTYPE``, or a bare ``<`` right before the line break where the paragraph ends.
      ``a < b`` and ``a < `` are plain text in MDX, and so is a bare ``<`` at the end of a
      line when the paragraph goes on in the next line.
    - ``<!--`` with no ``-->`` on the same line (only one-line comments are rewritten).
    - a tag opened on a line with text and not closed in that paragraph, e.g.
      ``<details><summary>x</summary>`` on one line with ``</details>`` further down.
    - a tag on a line of its own (``<details>``) not closed in the same block.

    Fenced blocks, inline code (including spans across lines), backslash escapes and
    closed HTML comments are not scanned for these.
    """
    path = source_path.as_posix()
    lines = _split_lines(_prose_only(text))
    failures: list[tuple[int, str]] = []
    for line_number, line in enumerate(lines, start=1):
        if HTML_COMMENT_OPEN_RE.search(line):
            failures.append((line_number, "unclosed HTML comment"))
            continue
        if ANGLE_BRACKET_RE.search(line):
            failures.append((line_number, "unexpected '<' in prose"))
        if CURLY_BRACE_RE.search(line):
            failures.append((line_number, "stray '{' in prose"))

    source_lines = _split_lines(_without_fences(text))
    failures.extend(_unclosed_tags(source_lines, lines))
    failures = list(dict.fromkeys(failures))  # one failure per reason per line
    failures.sort(key=lambda failure: failure[0])  # stable: per-line order is kept

    return [f"{path}:{line_number}: {reason}" for line_number, reason in failures]
