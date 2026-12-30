from __future__ import annotations

import itertools
import re
import unicodedata
import urllib.parse
from bisect import bisect_right
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from ingest.fences import FENCE_OPEN_RE, INSIDE, OPENING, OUTSIDE, fence_kinds
from ingest.models import Doc

#: ``<https://x>`` / ``<mailto:a@b>`` - CommonMark autolinks; MDX reads them as JSX tags.
AUTOLINK_RE = re.compile(r"<(?P<url>(?:https?://|mailto:)[^<>\s]+)>")
#: HTML void elements written without ``/>``: ``<img src="a.png">``, ``<br>``. A quoted value
#: may hold ``>`` (``alt="a>b"``), and the tag may span lines (``_close_split_void_tags``).
VOID_TAG_RE = re.compile(
    r"<(?P<tag>img|br|hr|source|input)\b"
    r"(?P<attrs>(?:\"[^\"]*+\"|'[^']*+'|[^<>\"'])*?)(?P<space>\s*)(?<!/)>",
    re.IGNORECASE,
)
#: A web URL and its authority (host, port, user), as ``_bad_url`` reads it. Slashes after
#: ``http://`` are skipped, as ``new URL()`` does (``http:///x`` has host ``x``).
WEB_URL_RE = re.compile(
    r"(?:(?P<scheme>https?://)[/\\]*|www\.)(?P<authority>[^/?#\\]*)", re.IGNORECASE
)
#: A bare URL GFM makes a link of: a domain character first (``http://>`` is no link).
LITERAL_DOMAIN_RE = re.compile(r"(?:https?://|www\.)[A-Za-z0-9]", re.IGNORECASE)
#: What a URL host can't hold (WHATWG "forbidden domain code points"), once ``%`` decoded.
FORBIDDEN_HOST_RE = re.compile(r"[\x00-\x20\x7f#%/:<>?@\[\\\]^|]")
#: A blank line inside a match: a tag cannot span paragraphs.
BLANK_LINE_RE = re.compile(r"\n[ \t]*\r?\n")
#: ``<!-- text -->`` on one line; MDX only accepts ``{/* text */}``.
HTML_COMMENT_RE = re.compile(r"<!--(?P<text>.*?)-->")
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
#: A run of backticks: opens a code span closed by the next run of the same length.
BACKTICKS_RE = re.compile(r"`+")
#: Inline code in a line masked by ``_mask_code_spans``.
CODE_MASK_RE = re.compile("\x1a+")

#: An HTML / JSX tag in prose: ``<details markdown="1">``, ``</span>``, ``<Foo />``.
#: Not an autolink: ``<https://x>`` has a ``:`` right after the name. A quoted attribute
#: value may hold ``>``: ``<p title="a>b">`` is one tag.
TAG_RE = re.compile(
    r"<(?P<close>/)?(?P<name>[A-Za-z][\w.:-]*)"
    r"(?P<attrs>\s(?:\"[^\"]*\"|'[^']*'|[^<>\"'/]|/(?!>))*)?(?P<self>/)?>"
)
#: A JSX attribute name, and the ``="..."`` / ``='...'`` / ``={...}`` value it may have.
#: Read one at a time by ``_valid_attributes``: a single pattern for the whole list can split
#: a long word into "names" in exponentially many ways (``<placeholder for the ...>``).
ATTR_NAME_RE = re.compile(r"[A-Za-z_:$][\w:.$-]*+")
ATTR_VALUE_RE = re.compile(
    r"[ \t\r\n]*+=[ \t\r\n]*+(?:\"[^\"]*+\"|'[^']*+'|\{(?:[^{}]|\{[^{}]*+\})*+\})"
)
SPACE_RE = re.compile(r"\s*+")
UNQUOTED_VALUE_RE = re.compile(r"=\s*[^\s\"'{]")
#: ``<`` that starts a tag, a closing tag or ``<!...>``; MDX fails unless a whole tag follows.
TAG_START_RE = re.compile(r"<(?=[A-Za-z/!])")
#: ``\<``, ``\{``, ``\\``: backslash escapes (CommonMark), plain text in MDX.
BACKSLASH_ESCAPE_RE = re.compile(r"\\[!-/:-@\[-`{-~]")
#: Void elements ``self_close_void_tags`` rewrites to ``<x />`` before MDX (see ``VOID_TAG_RE``).
VOID_TAGS = frozenset({"img", "br", "hr", "source", "input"})
#: The list markers opening a line (after any ``>``): ``- `` in ``- # Title``.
LIST_MARKERS_RE = re.compile(r"^(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)*+")
#: Blockquote and list markers in front of a line's content: ``> ``, ``- ``, ``1. ``.
BLOCK_PREFIX_RE = re.compile(r"^[ \t]*(?:>[ \t]?)*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)*")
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
#: The indentation after a line's ``>`` markers, if any (group 1).
INDENT_RE = re.compile(r"^(?:[ \t]*>[ \t]?)*+([ \t]*)")
#: A list marker and the spaces after it, from the start of the indentation.
LIST_MARKER_RE = re.compile(r"([ \t]*(?:[-*+]|\d{1,9}[.)]))([ \t]+|$)")
#: Any list item: inside a list, ``2.`` starts the next item.
LIST_ITEM_RE = re.compile(r"^(?:[-*+]|\d{1,9}[.)])[ \t]+")
ATX_HEADING_RE = re.compile(r"^#{1,6}(?:[ \t]|$)")
#: The optional closing sequence of an ATX heading: ``#``s after a space, then nothing.
ATX_CLOSING_RE = re.compile(r"[ \t]+#+\Z")
#: ``---``, ``***``, ``___`` (thematic breaks) and ``===`` / ``---`` (setext underlines).
THEMATIC_OR_SETEXT_RE = re.compile(
    r"^(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,}|=+[ \t]*|-+[ \t]*)$"
)
#: A setext underline that is no thematic break: on a line leaving the blockquote or list
#: item of a paragraph it is a lazy continuation (an underline cannot be lazy), not a block.
LAZY_RE = re.compile(r"^(?:=+|--)[ \t]*$")
#: A Docusaurus admonition fence (remark-directive): ``:::note`` or ``:::note[Title]`` opens a
#: block, ``:::`` closes the open one (at least as many ``:``). Both end the paragraph. The
#: site sets ``future.v4``, so ``:::note Title`` (old title syntax) is a line of text.
DIRECTIVE_OPEN_RE = re.compile(
    r"^(:{3,})[A-Za-z][\w-]*+(?:\[(?:[^\[\]\n]|\[[^\[\]\n]*+\])*+\])?(?:\{[^{}\n]*+\})?$"
)
DIRECTIVE_CLOSE_RE = re.compile(r"^(:{3,})[ \t]*$")
#: A leaf directive (``::name[label]{attrs}``): a block of its own, it ends a paragraph.
LEAF_DIRECTIVE_RE = re.compile(
    r"^::[A-Za-z][\w-]*+(?:\[(?:[^\[\]\n]|\[[^\[\]\n]*+\])*+\])?(?:\{[^{}\n]*+\})?$"
)
#: GFM table delimiter row: ``| --- | :-: |``, ``---|---``.
TABLE_DELIMITER_RE = re.compile(
    r"^\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)+\|?[ \t]*$|^\|[ \t]*:?-+:?[ \t]*\|[ \t]*$"
)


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
    ``<img alt="a>b">``                       -> ``<img alt="a>b" />``
    """
    return VOID_TAG_RE.sub(_close_void_tag, text)


def _changes_container(tag: str) -> bool:
    """Whether a later line of ``tag`` starts with another blockquote depth (``<img`` / ``> x``):
    then the ``>`` may be a blockquote marker, not the end of the tag. Left as is."""
    first, *rest = tag.split("\n")
    depth = QUOTE_PREFIX_RE.match(first)[0].count(">")
    return any(QUOTE_PREFIX_RE.match(line)[0].count(">") != depth for line in rest)


def _close_void_tag(match: re.Match[str]) -> str:
    """``<img src="a.png">`` -> ``<img src="a.png" />``, keeping any line break before ``>``."""
    space = match["space"] if "\n" in match["space"] else " "
    return f"<{match['tag']}{match['attrs']}{space}/>"


def _close_split_void_tags(body: str) -> str:
    """Close the void tags of ``body`` that span lines (``<img`` / ``  src="a.png">``), as
    ``self_close_void_tags`` does on one line, except in code or across a blank line."""
    lines = _split_lines(body)
    blanked, fenced = _blank_fences(lines)
    # Code and escapes (``\\<img``) masked: neither starts a tag.
    prose = BACKSLASH_ESCAPE_RE.sub(_mask_text, _mask_code_spans("".join(blanked)))
    line_starts = list(itertools.accumulate((len(line) for line in lines), initial=0))

    def _sub(match: re.Match[str]) -> str:
        first = bisect_right(line_starts, match.start()) - 1
        last = bisect_right(line_starts, match.end() - 1) - 1
        if (
            "\n" not in match[0]
            or BLANK_LINE_RE.search(match[0])
            or any(fenced[first : last + 1])
            or prose[match.start()] != "<"
            or _changes_container(match[0])
        ):
            return match[0]
        return _close_void_tag(match)

    return VOID_TAG_RE.sub(_sub, body)


def html_comments_to_mdx(text: str) -> str:
    """Rewrite one-line HTML comments as MDX comments.

    ``<!-- branding-compat -->`` -> ``{/* branding-compat */}``

    Runs after ``guard.branding``, so the ``branding-compat`` marker has
    already done its job; keeping the text only helps someone reading the page source.
    A comment spanning several lines is left as is (``find_mdx_unsafe`` reports it).
    """

    def _sub(match: re.Match[str]) -> str:
        comment = match["text"].strip().replace("*/", "* /")
        return f"{{/* {comment} */}}"

    return HTML_COMMENT_RE.sub(_sub, text)


def _rewrite_prose(text: str) -> str:
    return html_comments_to_mdx(self_close_void_tags(rewrite_autolinks(text)))


def _rewrite_outside_code(line: str, masked: str) -> str:
    """Rewrite ``line`` except where ``masked`` (the same line, ``_mask_code_spans``) has code."""
    parts = []
    last = 0
    for match in CODE_MASK_RE.finditer(masked):
        parts.append(_rewrite_prose(line[last : match.start()]))
        parts.append(line[match.start() : match.end()])
        last = match.end()
    parts.append(_rewrite_prose(line[last:]))

    return "".join(parts)


def _code_in_both(masked: str, line: str) -> str:
    """``masked`` with code kept only where ``line`` alone has code too."""
    if TEXT_MASK not in masked:
        return masked
    alone = _mask_code_spans(line)
    return "".join(
        TEXT_MASK if a == TEXT_MASK and b == TEXT_MASK else " " for a, b in zip(masked, alone)
    )


def mdx_safe_line(line: str) -> str:
    """Apply the three rewrites above to one line outside a fenced block.

    Inline code spans are left alone: `` `<https://x>` `` stays as written.
    """
    return _rewrite_outside_code(line, _mask_code_spans(line))


def mdx_sanitize(doc: Doc) -> Doc:
    """Rewrite ``doc.body`` in place so Docusaurus can compile it as MDX; return ``doc``.

    HarborRAG writes GitHub-flavoured Markdown, and ``website/docs/*.md`` is
    compiled as MDX, which rejects autolinks, unclosed void tags and HTML
    comments. Lines inside fenced code blocks are not touched (``_blank_fences``).
    Inline code is left alone where it is code
    both on its line alone and in its paragraph (``_mask_code_spans``, as
    ``find_mdx_unsafe`` reads it): prose is always rewritten, and so is a line of code
    spanning lines, where MDX would still fail on a ``<!--`` or ``<https://`` starting
    the line. What cannot be rewritten safely is reported by ``find_mdx_unsafe`` before
    this runs.
    """
    lines = _split_lines(doc.body)
    # Fenced lines blanked (same length), so code spans are found in the prose only.
    blanked, fenced = _blank_fences(lines)
    prose = "".join(blanked)
    masked = _split_lines(_mask_code_spans(prose))
    body = "".join(
        line if skip else _rewrite_outside_code(line, _code_in_both(mask, line))
        for line, mask, skip in zip(lines, masked, fenced, strict=True)
    )
    doc.body = _close_split_void_tags(body)

    return doc


# --------------------------------------------------------------------------- detector


def _fill(text: str, char: str) -> str:
    """``text`` with every character but ``\n`` replaced by ``char``: line numbers survive."""
    return re.sub(r"[^\n]", char, text)


def _blank(match: re.Match[str]) -> str:
    return _fill(match[0], " ")


#: What inline code, backslash escapes and closed comments are masked with in
#: ``_prose_only``. Not spaces: MDX reads them as text, so ``a <`x``` fails, and ``< `x```
#: or ``< \\\\`` at the end of a line is not a ``<`` with nothing after it.
TEXT_MASK = "\x1a"
COMMENT_MASK = "\x1b"


def _mask_text(match: re.Match[str]) -> str:
    return _fill(match[0], TEXT_MASK)


def _mask_comment(match: re.Match[str]) -> str:
    return _fill(match[0], COMMENT_MASK)


def _split_lines(text: str) -> list[str]:
    """Split ``text`` on ``\\n`` only, keeping the line endings (see ``LINE_RE``)."""
    return LINE_RE.findall(text)


#: What an opening fence becomes in ``_blank_fences``: lists and paragraphs still see a block
#: starting there, at the fence's indentation (``- a``, then a fence, ends the list).
FENCE_MASK = "\x1c"


def _blank_fences(lines: list[str]) -> tuple[list[str], list[bool]]:
    """Return ``lines`` with fenced blocks (fences included, ``fences.fence_kinds``) blanked
    to spaces, same length, an opening fence keeping its indentation and a ``FENCE_MASK``, the
    other lines their ``>`` (a fence in a blockquote stays in it); and per line whether it is
    fenced.
    """
    kinds = fence_kinds(lines)
    blanked = []
    for line, kind in zip(lines, kinds, strict=True):
        if kind == OPENING:
            start = FENCE_OPEN_RE.match(line).start("fence")
            blanked.append(line[:start] + FENCE_MASK + _fill(line[start + 1 :], " "))
        else:
            quote = QUOTE_PREFIX_RE.match(line)[0] if kind == INSIDE else ""
            blanked.append(quote + _fill(line[len(quote) :], " ") if kind == INSIDE else line)

    return blanked, [kind != OUTSIDE for kind in kinds]


def _without_fences(text: str) -> str:
    """Return ``text`` with fenced blocks blanked (``_blank_fences``)."""
    return "".join(_blank_fences(_split_lines(text))[0])


def _indent(line: str) -> int:
    """The indentation of ``line`` after any ``>``, tabs as 4 columns."""
    return len(INDENT_RE.match(line)[1].expandtabs(4))


def _starts_block(line: str, opener_line: str, item_column: int | None) -> bool:
    """Whether ``line`` cannot be part of the paragraph ``opener_line`` is in.

    A code span ends with its paragraph: at a blank line, a heading, a thematic break, an
    admonition fence (``:::note``), a line of exactly one comment, a tag-only line, a line starting with a "<" MDX cannot
    read (``<b y``, ``<5``), a new list item (a bullet or ``1.``; in a list (``item_column``:
    the content column of the opener's item) or on a line leaving a blockquote, any number)
    or a deeper blockquote, and a span opened in a heading ends with its line. A line with
    fewer ``>`` is a lazy continuation, and so is ``2024. It`` outside a list, and ``===``
    or ``--`` leaving a blockquote or a list item (``LAZY_RE``).
    """
    quote = QUOTE_PREFIX_RE.match(line)[0]
    opener_quote = QUOTE_PREFIX_RE.match(opener_line)[0]
    content = line[len(quote) :].strip(MD_WHITESPACE)
    opener = opener_line[len(opener_quote) :]
    leaving_quote = quote.count(">") < opener_quote.count(">")
    in_list = item_column is not None
    leaving = leaving_quote or (in_list and _indent(line) < item_column)
    # MDX reads the tags a line starts with as a block; one it cannot read fails there.
    rest = content
    while (tag := TAG_RE.match(rest)) and not _attribute_failure(tag):
        rest = rest[tag.end() :].lstrip(" \t")
    # Any "<" not followed by whitespace, a closed comment or a readable tag: ``<b y``,
    # ``<5``, ``<!-- x`` (comments and autolinks become ``{/* */}`` and links first).
    broken_tag = (
        re.match(r"<(?![ \t\r\n]|$)", rest)
        and not HTML_COMMENT_RE.match(rest)
        and not AUTOLINK_RE.match(rest)
    )

    return (
        not content
        or content.startswith(FENCE_MASK)
        or bool(LEAF_DIRECTIVE_RE.match(content))
        or bool(ATX_HEADING_RE.match(BLOCK_PREFIX_RE.sub("", opener)))  # a heading is one line
        or quote.count(">") > opener_quote.count(">")
        or bool(ATX_HEADING_RE.match(content))
        or bool(THEMATIC_OR_SETEXT_RE.match(content) and not (leaving and LAZY_RE.match(content)))
        or bool(ONE_COMMENT_LINE_RE.match(content))  # ``{/* x */}`` on its own: a block
        or bool(NEW_LIST_ITEM_RE.match(content))
        or bool((in_list or leaving_quote) and LIST_ITEM_RE.match(content))
        or _is_tag_only(INLINE_CODE_RE.sub(_mask_text, _mask_comments(line)))  # ``<br> <!-- c -->``
        or bool(broken_tag)
    )


class _Lists:
    """Whether lines are list content, as MDX nests them.

    A list item opens a list; a line belongs to it when indented at least to the content
    of its outermost item (``- a`` -> 2 columns, ``1. a`` -> 3). A block starting less
    indented ends the list: ``  <div>`` after ``- a`` is in the item, `` <div>`` is not.

    ``item`` tells the innermost item a line is in apart from its siblings: a block starting
    less indented than an item's content, or a marker at most that indented, leaves it.
    """

    def __init__(self) -> None:
        self.content_column: int | None = None  # of the outermost open item
        self.items: list[tuple[int, int]] = []  # (content column, number) of each open item
        self.count = 0  # items seen, to number them

    @property
    def open(self) -> bool:
        return self.content_column is not None

    @property
    def column(self) -> int | None:
        """The content column of the innermost open item, ``None`` outside a list."""
        return self.items[-1][0] if self.items else self.content_column

    @property
    def item(self) -> int:
        """The number of the innermost open item, ``-1`` outside a list."""
        return self.items[-1][1] if self.items else -1

    def _leave(self, indent: int) -> None:
        while self.items and self.items[-1][0] > indent:
            self.items.pop()

    def line(self, source: str, new_block: bool) -> bool:
        """Update for ``source``; return whether it is list content.

        ``new_block``: the line starts a block (not a lazy continuation of a paragraph).
        """
        indent = INDENT_RE.match(source)
        rest = source[indent.start(1) :]
        width = len(indent[1].expandtabs(4))
        if marker := LIST_MARKER_RE.match(rest):
            start = len(marker[1].expandtabs(4))
            # A tab after the marker runs to the next tab stop, counted from the line start.
            spaces = len((marker[1] + marker[2]).expandtabs(4)) - start
            column = start + (spaces if 1 <= spaces <= 4 else 1)
            self.content_column = min(column, self.content_column or column)
            self._leave(width)
            self.count += 1
            self.items.append((column, self.count))
            return True
        if self.open and width >= self.content_column:
            if new_block:
                self._leave(width)
            return True
        if new_block:
            self.content_column = None
            self.items.clear()
        return False


def _directive_fences(lines: list[str]) -> tuple[set[int], list[int]]:
    """Admonitions (``DIRECTIVE_OPEN_RE``): the indexes of the lines that open or close one,
    and per line the opening line of the innermost one holding it (``-1`` for none).

    ``:::`` closes only an open admonition; on its own it is plain text. A fence line itself
    is outside the admonition it opens or closes.
    """
    fences: set[int] = set()
    containers: list[int] = []
    open_fences: list[tuple[int, int]] = []  # (colons, opening line) of each open one
    for index, line in enumerate(lines):
        content = QUOTE_PREFIX_RE.sub("", line, count=1).strip(MD_WHITESPACE)
        containers.append(open_fences[-1][1] if open_fences else -1)
        if opener := DIRECTIVE_OPEN_RE.match(content):
            open_fences.append((len(opener[1]), index))
            fences.add(index)
        elif (closer := DIRECTIVE_CLOSE_RE.match(content)) and open_fences:
            if len(closer[1]) >= open_fences[-1][0]:
                open_fences.pop()
                fences.add(index)
                containers[-1] = open_fences[-1][1] if open_fences else -1

    return fences, containers


def _open_lists(lines: list[str]) -> list[int | None]:
    """Per line: the content column of the innermost list item open there, ``None`` outside
    a list (``_Lists``; a block starts after a blank)."""
    lists = _Lists()
    result = []
    after_blank = True
    in_paragraph = False  # the line before is paragraph text
    depth = 0  # its ">"
    for line in lines:
        quotes = QUOTE_PREFIX_RE.match(line)[0].count(">")
        content = QUOTE_PREFIX_RE.sub("", line, count=1).strip(MD_WHITESPACE)
        # An opening fence (``- ```sh`` too) is a block, never text.
        fence = LIST_MARKERS_RE.sub("", content).startswith(FENCE_MASK)
        # Outside a list, only a bullet or "1." may interrupt a paragraph: ``2024. It`` is text
        # (on a line leaving a blockquote, any number starts a list, as in _unclosed_tags).
        text = (
            in_paragraph
            and quotes >= depth
            and not lists.open
            and not NEW_LIST_ITEM_RE.match(content)
        )
        if content and not (text and LIST_ITEM_RE.match(content)):
            lists.line(line, new_block=after_blank or fence)
        result.append(lists.column if lists.open else None)
        after_blank = not content
        if not in_paragraph or quotes >= depth:  # a lazy line keeps its paragraph's depth
            depth = quotes
        in_paragraph = bool(content) and not (
            fence
            or ATX_HEADING_RE.match(content)
            or THEMATIC_OR_SETEXT_RE.match(content)
            or _is_tag_only(content)
            or LEAF_DIRECTIVE_RE.match(LIST_MARKERS_RE.sub("", content))
        )

    return result


@cache
def _closing_run_re(length: int) -> re.Pattern[str]:
    """A run of exactly ``length`` backticks."""
    return re.compile(rf"(?<!`)`{{{length}}}(?!`)")


def _mask_code_spans(text: str) -> str:
    """Mask inline code spans (``TEXT_MASK``), also spans across lines of one paragraph.

    A backtick run is closed by the next run of the same length, unless a line in between
    starts a new block (``_starts_block``): then the run is plain text, so a tag after an
    unclosed backtick in the next list item or heading is still checked. An escaped
    backtick (``\\` ``) opens nothing; the rest of its run may (inside code, ``\\`` is plain).
    """
    lines = _split_lines(text)
    open_lists = _open_lists(lines)
    line_starts = [0]
    for line in lines:
        line_starts.append(line_starts[-1] + len(line))
    # An admonition fence line is a block of its own, its ``[Title]`` too: a span may not
    # run into it or out of it.
    fence_bounds = sorted(
        bound
        for index in _directive_fences(lines)[0]
        for bound in (line_starts[index], line_starts[index + 1] - 1)
    )
    no_closer: set[int] = set()  # run lengths with no closing run left in the text
    parts = []
    done = 0
    position = 0
    while run := BACKTICKS_RE.search(text, position):
        start, end = run.span()
        backslash = start
        while backslash > 0 and text[backslash - 1] == "\\":
            backslash -= 1
        start += (start - backslash) % 2  # an odd number of "\\" escapes the first "`"
        length = end - start
        if not length:  # a lone escaped "`"
            position = end
            continue
        closer = None
        if length not in no_closer:
            closer = _closing_run_re(length).search(text, end)
            if closer is None:
                no_closer.add(length)
        item_column = open_lists[bisect_right(line_starts, start) - 1]
        crosses = closer is not None and (
            _crosses_block(text, start, closer.start(), item_column)
            or _any_between(fence_bounds, start, closer.start())
        )
        if closer is None or crosses:
            position = end  # no closing run in this paragraph: plain backticks
            continue
        parts.append(text[done:start])
        parts.append(_fill(text[start : closer.end()], TEXT_MASK))
        done = position = closer.end()
    parts.append(text[done:])

    return "".join(parts)


def _any_between(sorted_values: list[int], low: int, high: int) -> bool:
    """Whether a value of ``sorted_values`` lies strictly between ``low`` and ``high``."""
    index = bisect_right(sorted_values, low)
    return index < len(sorted_values) and sorted_values[index] < high


def _crosses_block(text: str, start: int, end: int, item_column: int | None) -> bool:
    """Whether ``text[start:end]`` runs into a line that starts a new block."""
    line_start = text.rfind("\n", 0, start) + 1
    opener_line = text[line_start : text.find("\n", start) + 1 or len(text)]
    newline = text.find("\n", start, end)
    while newline != -1:
        next_end = text.find("\n", newline + 1)
        line = text[newline + 1 : next_end + 1 if next_end != -1 else len(text)]
        if _starts_block(line, opener_line, item_column):
            return True
        newline = text.find("\n", newline + 1, end)

    return False


def _prose_only(without_fences: str, *, escapes: bool = True) -> str:
    """Return ``without_fences`` (``_without_fences``) with inline code, backslash escapes
    (``\\<``) and closed HTML comments masked (``TEXT_MASK``, ``COMMENT_MASK``).

    Inline code may span lines of one paragraph, so it is matched on the whole text, not
    line by line (see ``_mask_code_spans``).
    """
    prose = _mask_code_spans(without_fences)
    if escapes:
        prose = BACKSLASH_ESCAPE_RE.sub(_mask_text, prose)

    return _mask_comments(prose)


def _mask_comments(text: str) -> str:
    """Mask each ``<!-- ... -->`` closed on its line (``COMMENT_MASK``), as
    ``HTML_COMMENT_RE`` would match them, in linear time: a regex with ``.*?`` scans to the
    end of the line again for every unclosed ``<!--``.
    """
    parts = []
    done = 0
    position = 0
    while (start := text.find("<!--", position)) != -1:
        line_end = text.find("\n", start)
        line_end = len(text) if line_end == -1 else line_end
        end = text.find("-->", start + 4, line_end)
        if end == -1:  # no "-->" left on this line: no later "<!--" on it closes either
            position = line_end
            continue
        parts += [text[done:start], _fill(text[start : end + 3], COMMENT_MASK)]
        done = position = end + 3
    parts.append(text[done:])

    return "".join(parts)


def _unclosed_comment_starts(line: str) -> list[int]:
    """Where a ``<!--`` has no ``-->`` after it on ``line`` (linear, unlike a lookahead)."""
    last_close = line.rfind("-->")
    return [match.start() for match in re.finditer("<!--", line) if last_close < match.end()]


def _is_tag_only(line: str) -> bool:
    """``True`` for a line made only of tags (after ``>`` / list markers), like ``<details>``.

    MDX reads such a line as a block (flow) element, which may be closed in a
    later paragraph; a tag on a line that also has text or inline code is inline and is
    not. A comment (``{/* x */}`` in MDX) does not make the line inline.
    """
    content = BLOCK_PREFIX_RE.sub("", line, count=1).replace(COMMENT_MASK, "")
    return bool(TAG_RE.search(content)) and not TAG_RE.sub("", content).strip(MD_WHITESPACE)


def _tag_scan_line(prose_line: str) -> str:
    """``prose_line`` with what is never a tag blanked: block markers and the ``<!--`` of an
    unclosed comment (reported on its own). Link destinations are masked per paragraph
    (``_check_paragraph``), as a link's text may span lines. The ``http(s)``/``mailto``
    autolinks ``rewrite_autolinks`` turns into links are masked as text. Other autolinks
    (``<ftp://x>``, ``<a@b.c>``) stay: MDX rejects them, and the scan reports them as a
    stray ``<``.

    Blanking the ``>`` of a blockquote lets a tag wrapped inside a quote match.
    """
    line = BLOCK_PREFIX_RE.sub(_blank, prose_line, count=1)
    line = AUTOLINK_RE.sub(_mask_text, line)
    for start in _unclosed_comment_starts(line):
        line = line[:start] + "    " + line[start + 4 :]

    return line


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


def _unclosed_tags(
    source_lines: list[str], prose_lines: list[str], raw_lines: list[str]
) -> list[tuple[int, str]]:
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
    - a bullet item or an item numbered ``1`` (inside a list, or on a line leaving a
      blockquote, any number);
    - a deeper blockquote (a line with fewer ``>`` is otherwise a lazy continuation);
    - a heading, a thematic break, a setext underline, an admonition fence (``:::note``)
      or a table row, each being a block of its own (each table cell is checked on its own).

    Tags are matched on the whole paragraph, so ``<a\\n href="x">`` is one tag.
    Void elements and ``<Foo />`` need no closing tag. A closing tag with no
    opening tag in its paragraph, a tag left open inside another (``<b><i>x</b>``),
    a tag crossing emphasis (``*a <b>x*</b>``) and an unquoted attribute value are
    errors too. A tag on a tag-only line may close in a later paragraph, but in the
    same block (see ``flow_tags``).
    """
    failures: list[tuple[int, str]] = []
    table_rows = _table_lines(source_lines)
    directive_fences, admonitions = _directive_fences(source_lines)
    # (line_number, text to scan, the same with backslash escapes kept: ``_check_paragraph``)
    paragraph: list[tuple[int, str, str]] = []
    in_list = False
    lists = _Lists()
    depth = 0  # blockquote depth of the current paragraph
    # Tags on tag-only lines (``<details>``): (name, line_number, block). MDX lets them span
    # paragraphs, but they must close in the same block: the same blockquote (a line without
    # ">" ends one, so ``> <div>``, a blank line, ``> </div>`` are two), the same list item
    # (not a sibling or a nested one), the same admonition (``:::note``), or outside all.
    flow_tags: list[tuple[str, int, tuple[int, int, int]]] = []
    quotes: list[int] = []  # a number for each open blockquote, outermost first
    quote_count = 0

    def _enter_quotes(quote_depth: int) -> None:
        """A line that is no lazy continuation: it ends deeper quotes, opens new ones."""
        nonlocal quote_count
        del quotes[quote_depth:]
        while len(quotes) < quote_depth:
            quote_count += 1
            quotes.append(quote_count)

    def _end_paragraph() -> None:
        _check_paragraph(paragraph, failures)
        paragraph.clear()

    lines = zip(source_lines, prose_lines, raw_lines, strict=True)
    for index, (source, prose, raw) in enumerate(lines):
        line_number = index + 1
        scan, raw_scan = _tag_scan_line(prose), _tag_scan_line(raw)
        quote = QUOTE_PREFIX_RE.match(source)[0]
        stripped = source[len(quote) :].strip(MD_WHITESPACE)

        # A blank line ends the paragraph, and so does a lone ">" in a blockquote. Blank is
        # judged on the source, so a line of only inline code is not blank. A line of exactly
        # one comment ends the paragraph too (see ``ONE_COMMENT_LINE_RE``).
        blank = not BLOCK_PREFIX_RE.sub("", source, count=1).strip(MD_WHITESPACE)
        if blank or ONE_COMMENT_LINE_RE.match(stripped):
            _end_paragraph()
            _enter_quotes(quote.count(">"))
            continue
        # A fenced block (``- ```sh`` too): it ends the list it is less indented than.
        if LIST_MARKERS_RE.sub("", stripped).startswith(FENCE_MASK):
            _end_paragraph()
            lists.line(source, new_block=True)
            _enter_quotes(quote.count(">"))
            continue
        if _is_tag_only(prose):
            _end_paragraph()
            # The block a tag-only line is in: blockquote depth, list item, admonition.
            lists.line(source, new_block=True)
            _enter_quotes(quote.count(">"))
            block = (quotes[-1] if quotes else 0, lists.item, admonitions[index])
            _check_flow_tags(line_number, scan, block, flow_tags, failures)
            continue
        # A table cell, a heading, a thematic break and a setext underline are blocks of
        # their own: each is checked alone. MDX trims a cell and a heading, so a "<" before
        # trailing spaces is at their end.
        if index in table_rows:
            _end_paragraph()
            lists.line(source, new_block=True)
            _enter_quotes(quote.count(">"))
            cell_start = 0
            for cell in scan.split("|"):
                raw_cell = raw_scan[cell_start : cell_start + len(cell)]
                cell_start += len(cell) + 1
                trimmed = cell.rstrip(MD_WHITESPACE)
                paragraph.append((line_number, trimmed, raw_cell[: len(trimmed)]))
                _end_paragraph()
            continue
        # ``===`` or ``--`` with no paragraph to underline, or leaving the blockquote or list
        # item of the paragraph (lazy): text, not a setext underline.
        lazy = LAZY_RE.match(stripped) and (
            not paragraph
            or quote.count(">") < depth
            or (in_list and _indent(source) < lists.column)
        )
        # Only a bullet or an item numbered 1 may interrupt a paragraph (CommonMark); inside
        # a list, or on a line leaving a blockquote, any number starts a list item. A deeper
        # blockquote starts a new paragraph too; a line with fewer ">" is otherwise a lazy
        # continuation of the paragraph, as in MDX.
        any_number = in_list or (paragraph and quote.count(">") < depth)
        starts_item = NEW_LIST_ITEM_RE.match(stripped) or (
            any_number and LIST_ITEM_RE.match(stripped)
        )
        heading = ATX_HEADING_RE.match(stripped) or (
            (starts_item or not paragraph)
            and ATX_HEADING_RE.match(LIST_MARKERS_RE.sub("", stripped))  # ``- # Title``
        )
        # A leaf directive (``::name``, remark-directive) is a block of one line, like a heading.
        leaf = LEAF_DIRECTIVE_RE.match(stripped) or (
            starts_item and LEAF_DIRECTIVE_RE.match(LIST_MARKERS_RE.sub("", stripped))
        )
        if not lazy and (
            THEMATIC_OR_SETEXT_RE.match(stripped) or heading or leaf or index in directive_fences
        ):
            _end_paragraph()
            lists.line(source, new_block=True)
            _enter_quotes(quote.count(">"))
            trimmed = scan.rstrip(MD_WHITESPACE)
            if heading:  # ``# a < #``: the closing "#"s are no content
                trimmed = ATX_CLOSING_RE.sub("", trimmed)
            paragraph.append((line_number, trimmed, raw_scan[: len(trimmed)]))
            _end_paragraph()
            continue

        if starts_item or (paragraph and quote.count(">") > depth):
            _end_paragraph()
        if not paragraph:
            # A paragraph inside a list starts with a marker or is indented under one.
            in_list = lists.line(source, new_block=True)
            depth = quote.count(">")
            _enter_quotes(depth)
        paragraph.append((line_number, scan, raw_scan))

    _end_paragraph()
    failures.extend((line_no, f"unclosed '<{name}>' block") for name, line_no, _ in flow_tags)
    return failures


def _valid_attributes(attrs: str) -> bool:
    """Whether ``attrs`` are valid: names, each with no value or a quoted / braced one, with
    whitespace before every name.

    Linear: one name and value at a time. Stricter than MDX on purpose: MDX also takes
    ``<p a="1"b>``, but requiring a space keeps the rule simple and such markup is a typo.
    """
    position = 0
    while True:
        space = SPACE_RE.match(attrs, position)
        if space.end() == len(attrs):
            return True
        if space.end() == position:  # no whitespace before this name
            return False
        name = ATTR_NAME_RE.match(attrs, space.end())
        if not name:
            return False
        value = ATTR_VALUE_RE.match(attrs, name.end())
        position = value.end() if value else name.end()


def _attribute_failure(tag: re.Match[str]) -> str | None:
    """The failure for a tag whose attributes JSX rejects, else ``None``."""
    attrs = tag["attrs"] or ""
    if _valid_attributes(attrs):
        return None
    if UNQUOTED_VALUE_RE.search(attrs):
        return f"unquoted attribute value in '<{tag['name']}>'"
    return f"invalid attribute in '<{tag['name']}>'"


def _match_tag[T](
    tag: re.Match[str],
    line_number: int,
    open_tags: list[tuple[str, int, T]],
    extra: T,
    failures: list[tuple[int, str]],
) -> tuple[str, int, T] | None:
    """Match ``tag`` against ``open_tags``; append failures; return the opener it closes.

    An opening tag is pushed as ``(name, line_number, extra)``. A closing tag pops up to
    its opener, reporting each tag left open inside it (``<b><i>x</b>``), or is stray.
    Void elements and ``<Foo />`` need no closing tag; ``</br>`` is still stray.
    """
    if failure := _attribute_failure(tag):
        failures.append((line_number, failure))
    name = tag["name"]
    if tag["self"] or (not tag["close"] and name.lower() in VOID_TAGS):
        return None
    if not tag["close"]:
        open_tags.append((name, line_number, extra))
        return None
    if not any(open_name == name for open_name, _, _ in open_tags):
        failures.append((line_number, f"unexpected '</{name}>' in prose"))
        return None
    while (inner := open_tags.pop())[0] != name:
        failures.append((inner[1], f"unclosed '<{inner[0]}>' before '</{name}>'"))
    return inner


def _check_flow_tags(
    line_number: int,
    line: str,
    block: tuple[int, int, int],
    flow_tags: list[tuple[str, int, tuple[int, int, int]]],
    failures: list[tuple[int, str]],
) -> None:
    """Match the tags of a tag-only line against ``flow_tags``; append failures."""
    for tag in TAG_RE.finditer(line):
        opener = _match_tag(tag, line_number, flow_tags, block, failures)
        if opener and opener[2] != block:  # opened in another block (a list item, a quote)
            failures.append((opener[1], f"unclosed '<{opener[0]}>' block"))


#: A link reference definition: ``[label]: <target> "title"`` (or a target without ``<>``).
DEFINITION_RE = re.compile(
    r"[ \t]*+\[(?P<label>[^\[\]\n]*+)\]:[ \t]*+(?:\r?\n)?[ \t]*+"
    r"(?:(?P<pointy><[^<>\r\n]*+>)|[^\s<]\S*+)"
    r"(?:[ \t]++(?:\"[^\"\n]*+\"|'[^'\n]*+'|\([^()\n]*+\)))?[ \t\r]*+(?:\n|\Z)"
)

#: A run of ``*`` or ``_``: may open or close emphasis (``*a*``) or strong (``**a**``).
DELIMITER_RUN_RE = re.compile(r"\*+|_+")
#: A GFM autolink literal (``https://x/a*b``, ``www.x.com``), up to whitespace, ``<`` or
#: ``](``: its ``*`` and ``_`` are part of the URL. Trailing ``?!.,:*_~``, an unbalanced
#: ``)`` or ``&x;`` are not (``_autolink_literal_spans``), so ``https://x/*`` still ends
#: with a delimiter.
AUTOLINK_LITERAL_RE = re.compile(r"(?<![A-Za-z0-9])(?:https?://|www\.)(?:(?!\]\()[^\s<])+")
AUTOLINK_TRAILING_ENTITY_RE = re.compile(r"&[A-Za-z0-9]+;$")
#: What micromark trims off the end of a bare URL (and ``)`` with no ``(`` to match).
AUTOLINK_TRAILING = frozenset("?!.,:;*_~\"']")


@dataclass
class _Delimiter:
    """A run of ``*`` or ``_`` in the delimiter algorithm of ``_emphasis_spans``."""

    char: str
    start: int
    length: int
    left: int  # markers not used yet
    can_open: bool
    can_close: bool
    order: int  # index in the text's runs, kept when others are removed


def _running_max(values) -> list[int]:
    """Each value replaced by the largest so far (to test a position against nested spans)."""
    result = []
    for value in values:
        result.append(max(value, result[-1]) if result else value)
    return result


def _char_kind(char: str) -> str:
    """``"space"``, ``"punct"`` or ``"other"``, as CommonMark's flanking rules see ``char``.

    The masks stand for backticks, ``\\x`` and ``<!-- -->``, so they count as punctuation.
    """
    if not char or char.isspace():
        return "space"
    if char in (TEXT_MASK, COMMENT_MASK) or unicodedata.category(char)[0] in "PS":
        return "punct"
    return "other"


@dataclass
class _Link:
    """An inline link or image: ``[text](target)`` / ``![alt](target)`` (``_find_links``)."""

    start: int  # the "[" (or "!" of an image)
    text_start: int
    text_end: int  # the "]"
    target_start: int  # the "("
    end: int  # after the ")"
    image: bool


def _link_destination(text: str, link: _Link) -> str:
    """The destination of ``link`` in ``text``: ``x`` in ``(x "t")`` or ``(<x>)``, unescaped."""
    target = text[link.target_start + 1 : link.end - 1].lstrip(" \t\r\n")
    if target.startswith("<"):
        destination = target[1 : target.find(">")]
    else:
        destination = re.match(r"[^ \t\r\n]*", target)[0]
    return re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", destination)


def _bad_url(url: str) -> bool:
    """Whether ``new URL(url)`` (as Docusaurus calls it on links) throws, for the common cases.

    Only web URLs (``http(s)://``, ``www.``) are checked, and only their host and port: no
    host (``https://``, ``https://?q``), a character a host can't hold (``https://x.y>``,
    ``https://a|b``), a bad ``%`` escape, a port that isn't a number up to 65535. IPv6 hosts,
    numeric IPv4 ranges and punycode are not checked.
    """
    match = WEB_URL_RE.match(url)
    if not match:
        return False
    authority = match["authority"].rpartition("@")[2]
    if authority.startswith("["):
        return False
    host, _, port = authority.partition(":")
    if match["scheme"] and not host:
        return True
    if port and not re.fullmatch(r"[0-9]+", port):  # ASCII digits only ("²" is a digit too)
        return True
    if len(port.lstrip("0")) > 5 or int(port or 0) > 65535:  # no int() of a huge number
        return True
    if re.search(r"%(?![0-9A-Fa-f]{2})", host):
        return True
    return bool(FORBIDDEN_HOST_RE.search(urllib.parse.unquote(host)))


def _parse_target(text: str, start: int) -> int | None:
    """End of the ``(dest "title")`` at ``text[start] == "("``, or ``None`` if there is none.

    A destination is ``<...>`` (no ``<``, ``>`` or newline inside) or raw: no whitespace,
    parentheses balanced (at most 32 deep, as in CommonMark implementations). A title is
    ``"..."``, ``'...'`` or ``(...)``, after whitespace.
    """
    size = len(text)
    position = start + 1
    while position < size and text[position] in " \t\r\n":
        position += 1
    if position < size and text[position] == "<":
        close = position + 1
        while close < size and text[close] not in "<>\r\n":
            close += 1
        if close >= size or text[close] != ">":
            return None
        position = close + 1
    else:
        depth = 0
        while position < size and text[position] not in " \t\r\n":
            if text[position] == "(":
                depth += 1
                if depth > 32:
                    return None
            elif text[position] == ")":
                if not depth:
                    break
                depth -= 1
            position += 1
        if depth:
            return None
    spaced = position
    while position < size and text[position] in " \t\r\n":
        position += 1
    if position > spaced and position < size and text[position] in "\"'(":
        closer = ")" if text[position] == "(" else text[position]
        close = text.find(closer, position + 1)
        if close == -1:
            return None
        position = close + 1
        while position < size and text[position] in " \t\r\n":
            position += 1
    if position < size and text[position] == ")":
        return position + 1
    return None


def _find_links(text: str, in_tag) -> list[_Link]:
    """The inline links and images of ``text``, sorted by start, as CommonMark finds them.

    Brackets nest to any depth (``[a [b [c]]](x)``, ``[![img](a.png)](b)``); a link may not
    contain a link, so ``[a [b](c) d](e)`` has one link, ``[b](c)``, and the outer brackets
    are text. ``[`` and ``]`` inside a tag (``in_tag``) are not brackets.
    """
    openers: list[list] = []  # [start, text_start, image, active]
    links: list[_Link] = []
    position = 0
    while position < len(text):
        char = text[position]
        if char == "[" and not in_tag(position):
            image = position > 0 and text[position - 1] == "!"
            openers.append([position - image, position + 1, image, True])
        elif char == "]" and openers and not in_tag(position):
            start, text_start, image, active = openers.pop()
            end = None
            if active and text[position + 1 : position + 2] == "(":
                end = _parse_target(text, position + 1)
            if end is not None:
                links.append(_Link(start, text_start, position, position + 1, end, image))
                if not image:  # links may not contain links: earlier "[" are text now
                    for opener in openers:
                        if not opener[2]:
                            opener[3] = False
                position = end
                continue
        position += 1
    return sorted(links, key=lambda link: link.start)


def _autolink_literal_spans(text: str, brackets: str) -> list[tuple[int, int]]:
    """``(start, end)`` of each GFM autolink literal in ``text``, trailing punctuation off.

    As in micromark, there is none after an unclosed ``[`` (``[x https://x/a`` is text).
    ``brackets`` is ``text`` with escapes and code masked, to count the ``[`` and ``]``.
    """
    open_brackets = []  # unclosed "[" count before each position
    depth = 0
    for char in brackets:
        open_brackets.append(depth)
        if char == "[":
            depth += 1
        elif char == "]" and depth:
            depth -= 1
    spans = []
    for match in AUTOLINK_LITERAL_RE.finditer(text):
        # None right after a "[" either, unless it is escaped (``\\[https://x``).
        if open_brackets[match.start()] or brackets[match.start() - 1 : match.start()] == "[":
            continue
        url = match[0]
        while url:
            if entity := AUTOLINK_TRAILING_ENTITY_RE.search(url):
                url = url[: entity.start()]
            elif url[-1] in AUTOLINK_TRAILING or url[-1] == ")" and url.count(")") > url.count("("):
                url = url[:-1]
            else:
                break
        spans.append((match.start(), match.start() + len(url)))
    return spans


def _emphasis_spans(
    text: str,
    skip: list[tuple[int, int]],
    links: list[_Link],
    literals: list[tuple[int, int]],
) -> list[tuple[int, int]]:
    """``(start, end)`` of each emphasis or strong span in ``text``, delimiters included.

    CommonMark's delimiter algorithm ("process emphasis") as micromark (MDX's parser) runs
    it. Runs inside ``skip`` (tags) are not delimiters. Emphasis in a link's text is found
    on its own (``[*a](x) b*`` has none); a link's target and an autolink literal's URL
    are not scanned (``[g](https://x/*)``, ``https://x/*a``). ``2 * 3 * 4`` and
    ``snake_case`` have none.
    """
    link_starts = [link.start for link in links]

    def _inside(start: int, end: int) -> list[tuple[int, int]]:
        """The spans of the links and images within ``text[start:end]`` (nested ones too)."""
        first = bisect_right(link_starts, start - 1)
        last = bisect_right(link_starts, end - 1)
        return [(link.start, link.end) for link in links[first:last]]

    spans = []
    for link in links:
        nested = _inside(link.text_start, link.text_end)
        spans += _delimiter_spans(text, sorted(skip + nested), link.text_start, link.text_end)
    outer_skip = sorted(skip + [(link.start, link.end) for link in links] + literals)
    return spans + _delimiter_spans(text, outer_skip, 0, len(text))


def _delimiter_spans(
    text: str, skip: list[tuple[int, int]], start: int, end: int
) -> list[tuple[int, int]]:
    """The emphasis spans of the delimiter runs in ``text[start:end]`` outside ``skip``."""
    skip_starts = [skip_start for skip_start, _ in skip]  # sorted; spans may nest
    skip_ends = list(_running_max(span[1] for span in skip))
    delimiters: list[_Delimiter] = []
    for run in DELIMITER_RUN_RE.finditer(text, start, end):
        inside = bisect_right(skip_starts, run.start()) - 1
        if inside >= 0 and run.start() < skip_ends[inside]:
            continue
        before = _char_kind(text[run.start() - 1] if run.start() else "")
        after = _char_kind(text[run.end()] if run.end() < len(text) else "")
        left = after != "space" and (after != "punct" or before != "other")
        right = before != "space" and (before != "punct" or after != "other")
        if run[0][0] == "*":
            can_open, can_close = left, right
        else:  # "_" may not open or close inside a word
            can_open = left and (not right or before == "punct")
            can_close = right and (not left or after == "punct")
        length = len(run[0])
        delimiters.append(
            _Delimiter(run[0][0], run.start(), length, length, can_open, can_close, len(delimiters))
        )

    spans = []
    # Lowest ``order`` worth searching for an opener, per (char, closer can open, left % 3):
    # below it, a search already failed ("openers_bottom" in the spec). Keeps this linear.
    bottom: dict[tuple[str, bool, int], int] = {}
    index = 0
    while index < len(delimiters):
        closer = delimiters[index]
        if not closer.can_close:
            index += 1
            continue
        key = (closer.char, closer.can_open, closer.left % 3)
        found = None
        back = index - 1
        while back >= 0 and delimiters[back].order > bottom.get(key, -1):
            opener = delimiters[back]
            # The "multiple of 3" rule: ``*a**b*`` is not ``*a*`` + ``*b*``. As in micromark
            # (MDX's parser), it uses what is left of each run, not its original length.
            both_ways = opener.can_close or closer.can_open
            odd = both_ways and (opener.left + closer.left) % 3 == 0
            if (
                opener.char == closer.char
                and opener.can_open
                and opener.left
                and not (odd and (opener.left % 3 or closer.left % 3))
            ):
                found = back
                break
            back -= 1
        if found is None:
            bottom[key] = delimiters[index - 1].order if index else -1
            if closer.can_open:
                index += 1
            else:
                del delimiters[index]  # neither closes nor may open: done with it
            continue
        opener = delimiters[found]
        use = 2 if opener.left >= 2 and closer.left >= 2 else 1
        opener.left -= use
        used_before = closer.length - closer.left
        spans.append((opener.start + opener.left, closer.start + used_before + use))
        closer.left -= use
        del delimiters[found + 1 : index]  # delimiters between them can no longer match
        index = found + 1
        if not opener.left:
            del delimiters[found]
            index = found
        if not closer.left:
            del delimiters[index]

    return spans


def _innermost_spans(
    positions: list[int], spans: list[tuple[int, int]]
) -> dict[int, tuple[int, int] | None]:
    """The innermost span holding each of the sorted ``positions``, or ``None``.

    Emphasis spans nest, so two positions are in the same emphasis exactly when their
    innermost spans are the same.
    """
    pending = sorted(spans, key=lambda span: (span[0], -span[1]))
    stack: list[tuple[int, int]] = []
    result: dict[int, tuple[int, int] | None] = {}
    index = 0
    for position in positions:
        while index < len(pending) and pending[index][0] <= position:
            while stack and stack[-1][1] <= pending[index][0]:
                stack.pop()
            stack.append(pending[index])
            index += 1
        while stack and stack[-1][1] <= position:
            stack.pop()
        result[position] = stack[-1] if stack else None

    return result


def _check_paragraph(
    paragraph: list[tuple[int, str, str]], failures: list[tuple[int, str]]
) -> None:
    """Append the failures of one paragraph to ``failures``.

    Matches its tags (a tag must open and close in the same emphasis and link text; a
    link's target holds none), and reports a ``<`` that does not start a whole tag
    (``x <a``, ``<ftp://x>``) or is left at the end of its last line: with no next line in
    the paragraph, MDX reaches the end of the paragraph inside a tag.
    """
    if not paragraph:
        return
    text = "".join(line for _, line, _ in paragraph)
    raw = "".join(raw_line for _, _, raw_line in paragraph)  # escapes kept, same length
    # Link reference definitions open a paragraph (``[x]: <a b>``): no tag in a target.
    position = 0
    targets = []
    while (definition := DEFINITION_RE.match(text, position)) and definition["label"].strip():
        if definition["pointy"]:
            targets.append(definition.span("pointy"))
        position = definition.end()
    if targets:
        chars, raw_chars = list(text), list(raw)
        for start, end in targets:
            chars[start:end] = raw_chars[start:end] = TEXT_MASK * (end - start)
        text, raw = "".join(chars), "".join(raw_chars)
    starts = []
    offset = 0
    for _, line, _ in paragraph:
        starts.append(offset)
        offset += len(line)

    def _line_at(position: int) -> int:
        return paragraph[bisect_right(starts, position) - 1][0]

    # Links first: what is in a link's target (``(...)``) is never a tag, so mask it.
    tag_spans = [tag.span() for tag in TAG_RE.finditer(text)]
    tag_starts_sorted = [start for start, _ in tag_spans]

    def _in_tag(position: int) -> bool:
        inside = bisect_right(tag_starts_sorted, position) - 1
        return inside >= 0 and position < tag_spans[inside][1]

    # A "[" or "]" inside a bare URL is part of it (``https://x/*[[``), not a bracket.
    in_url = set()
    for start, end in _autolink_literal_spans(raw, text):
        in_url.update(range(start, end))
    links = _find_links(text, lambda position: position in in_url or _in_tag(position))
    chars, raw_chars = list(text), list(raw)
    for link in links:
        target_start, target_end = link.target_start, link.end
        chars[target_start:target_end] = _fill(text[target_start:target_end], TEXT_MASK)
        raw_chars[target_start:target_end] = chars[target_start:target_end]
    # An autolink literal takes in a backslash at its end (``https://x/a\*``), so the
    # character after it is no longer escaped: unmask it.
    literals = [
        span
        for span in _autolink_literal_spans("".join(raw_chars), "".join(chars))
        if not _in_tag(span[0])
    ]
    # Docusaurus parses every link URL (``new URL()``) and fails the build on one it can't.
    urls = [(link.target_start, _link_destination(raw, link)) for link in links]
    # A bare URL is a link only with a domain after "//" (``http://>`` is text).
    urls += [
        (start, raw[start:end]) for start, end in literals if LITERAL_DOMAIN_RE.match(raw, start)
    ]
    for position, url in urls:
        if _bad_url(url):
            failures.append((_line_at(position), f"URL Docusaurus cannot parse: '{url}'"))
    unescaped_lt = []
    for _, end in literals:
        if end < len(chars) and raw_chars[end - 1] == "\\":
            chars[end] = raw_chars[end]
            if chars[end] == "<":
                unescaped_lt.append(end)
    text = "".join(chars)

    tags = list(TAG_RE.finditer(text))
    tag_starts = {tag.start() for tag in tags}
    positions = [tag.start() for tag in tags]
    # A tag must open and close inside the same emphasis, and the same link text.
    emphasis = _innermost_spans(
        positions, _emphasis_spans(text, [tag.span() for tag in tags], links, literals)
    )
    link_text = _innermost_spans(positions, [(link.text_start, link.text_end) for link in links])

    open_tags: list[tuple[str, int, int]] = []  # (name, line_number, position)
    for tag in tags:
        opener = _match_tag(tag, _line_at(tag.start()), open_tags, tag.start(), failures)
        if opener and emphasis[opener[2]] != emphasis[tag.start()]:  # ``*a <b>x*</b>``
            failures.append((opener[1], f"'<{opener[0]}>' crosses emphasis ('*' or '_')"))
        elif opener and link_text[opener[2]] != link_text[tag.start()]:  # ``[<b>a](x)</b>``
            failures.append((opener[1], f"'<{opener[0]}>' crosses a link ('[...](...)')"))

    failures.extend(
        (line_no, f"unclosed '<{name}>' in paragraph") for name, line_no, _ in open_tags
    )

    for start in TAG_START_RE.finditer(text):
        if start.start() not in tag_starts:  # ``x <a`` at the end, ``<ftp://x>``, ``<!DOCTYPE``
            failures.append((_line_at(start.start()), "unexpected '<' in prose"))
    for position in unescaped_lt:  # ``https://x/a\<``: the "<" is a real one now
        after = text[position + 1 : position + 2]
        at_end = not text[position + 1 :].strip("\r\n")
        if position not in tag_starts and (at_end or after not in (" ", "\t", "\r", "\n")):
            failures.append((_line_at(position), "unexpected '<' in prose"))

    last_line, last_text, _ = paragraph[-1]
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
    - an attribute value that is not quoted or ``{...}`` (``<p align=center>``).
    - a tag that opens and closes on different sides of emphasis (``*a <b>x*</b>``) or of
      a link's text (``[<b>a](x)</b>``).

    Fenced blocks, inline code (including spans across lines), backslash escapes and
    closed HTML comments are not scanned for these.
    """
    path = source_path.as_posix()
    without_fences = _without_fences(text)
    lines = _split_lines(_prose_only(without_fences))
    source_lines = _split_lines(without_fences)
    failures: list[tuple[int, str]] = []
    for line_number, line in enumerate(lines, start=1):
        for autolink in AUTOLINK_RE.finditer(line):  # becomes a link: Docusaurus parses its URL
            if _bad_url(autolink["url"]):
                failures.append((line_number, f"URL Docusaurus cannot parse: '{autolink['url']}'"))
        if _unclosed_comment_starts(line):
            failures.append((line_number, "unclosed HTML comment"))
            continue
        if ANGLE_BRACKET_RE.search(line):
            failures.append((line_number, "unexpected '<' in prose"))
        if CURLY_BRACE_RE.search(line):
            failures.append((line_number, "stray '{' in prose"))

    raw_lines = _split_lines(_prose_only(without_fences, escapes=False))
    failures.extend(_unclosed_tags(source_lines, lines, raw_lines))
    failures = list(dict.fromkeys(failures))  # one failure per reason per line
    failures.sort(key=lambda failure: failure[0])  # stable: per-line order is kept

    return [f"{path}:{line_number}: {reason}" for line_number, reason in failures]
