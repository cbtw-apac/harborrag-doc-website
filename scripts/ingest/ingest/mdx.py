from __future__ import annotations

import re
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
#: Lines that always start a new paragraph: list items and ATX headings.
NEW_BLOCK_RE = re.compile(r"^[ \t]*(?:>[ \t]?)*(?:(?:[-*+]|\d+[.)])[ \t]+|#{1,6}(?:[ \t]|$))")
ATX_HEADING_RE = re.compile(r"^[ \t]*(?:>[ \t]?)*#{1,6}(?:[ \t]|$)")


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


def _prose_only(text: str) -> str:
    """Return ``text`` with fenced blocks, inline code and closed HTML comments blanked out.

    Inline code may span lines (CommonMark allows it inside one paragraph), so it
    is matched on the whole text, not line by line.
    """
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

    prose = MULTILINE_CODE_RE.sub(_blank, "".join(lines))

    return HTML_COMMENT_RE.sub(_blank, prose)


def _is_tag_only(line: str) -> bool:
    """``True`` for a line made only of tags (after ``>`` / list markers), like ``<details>``.

    MDX reads such a line as a block (flow) element, which may be closed in a
    later paragraph; a tag on a line that also has text is inline and is not.
    """
    content = BLOCK_PREFIX_RE.sub("", line, count=1)
    return bool(TAG_RE.search(content)) and not TAG_RE.sub("", content).strip()


def _unclosed_tags(lines: list[str]) -> list[tuple[int, str]]:
    """Return ``(line_number, reason)`` for inline tags MDX cannot close.

    MDX ends an inline element at the end of its paragraph, so ``<details>``
    opened on a line with text must be closed in the same paragraph:

        <details markdown="1"><summary>Moved</summary>   <- error here

        ...
        </details>

    A paragraph ends at a blank line, a tag-only line, a list item or a heading
    (a heading is a paragraph of its own). Void elements and ``<Foo />`` need no
    closing tag. A closing tag with no opening tag in its paragraph is an error too.
    """
    failures: list[tuple[int, str]] = []
    open_tags: list[tuple[str, int]] = []

    def _end_paragraph() -> None:
        failures.extend(
            (line_no, f"unclosed '<{name}>' in paragraph") for name, line_no in open_tags
        )
        open_tags.clear()

    for line_number, line in enumerate(lines, start=1):
        if not line.strip() or _is_tag_only(line):
            _end_paragraph()
            continue
        if NEW_BLOCK_RE.match(line):
            _end_paragraph()

        for tag in TAG_RE.finditer(line):
            name = tag["name"]
            if tag["self"] or name.lower() in VOID_TAGS:
                continue
            if not tag["close"]:
                open_tags.append((name, line_number))
            elif any(open_name == name for open_name, _ in open_tags):
                while open_tags.pop()[0] != name:
                    pass
            else:
                failures.append((line_number, f"unexpected '</{name}>' in prose"))

        if ATX_HEADING_RE.match(line):
            _end_paragraph()

    _end_paragraph()
    return failures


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

    failures.extend(_unclosed_tags(lines))
    failures.sort(key=lambda failure: failure[0])  # stable: per-line order is kept

    return [f"{path}:{line_number}: {reason}" for line_number, reason in failures]
