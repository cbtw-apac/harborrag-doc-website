"""Which lines of a Markdown body belong to a fenced code block."""

from __future__ import annotations

import re

#: Opening fence: 3+ backticks or tildes; a backtick fence's info string has no backtick.
#: Any indentation, after ``>`` in a blockquote, or right after a list marker (``- ```sh``).
FENCE_OPEN_RE = re.compile(
    r"^(?:[ \t]*>[ \t]?)*+(?:[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]+)*+[ \t]*"
    r"(?P<fence>`{3,}(?!.*`)|~{3,})"
)
#: Closing fence: only the fence characters, optionally followed by spaces.
FENCE_CLOSE_RE = re.compile(r"^(?:[ \t]*>[ \t]?)*+[ \t]*(?P<fence>`{3,}|~{3,})[ \t\r]*$")

#: One blockquote marker, with the indentation before it and one space after.
QUOTE_LEVEL_RE = re.compile(r"[ \t]*>[ \t]?")
#: The blockquote markers starting a line.
QUOTE_RE = re.compile(r"^(?:[ \t]*>[ \t]?)*+")
#: List markers starting a line (after any ``>``), with the spaces after each.
LIST_MARKERS_RE = re.compile(r"^(?:[ \t]*(?:[-*+]|\d{1,9}[.)])(?:[ \t]+|$))+")
#: One list marker and the spaces after it.
LIST_MARKER_RE = re.compile(r"([ \t]*(?:[-*+]|\d{1,9}[.)]))([ \t]*)")

#: An ordered item not numbered ``1``: it cannot interrupt a paragraph (``2024. It ...``).
LATER_ITEM_RE = re.compile(r"[ \t]*(?!1[.)])\d{1,9}[.)]")
#: A line that is a block of its own, not paragraph text: a heading, a thematic break, a
#: directive, a tag or comment.
BLOCK_LINE_RE = re.compile(r"#{1,6}(?:[ \t]|$)|<|:{2,}[A-Za-z]|(?:([-*_])[ \t]*)(?:\1[ \t]*){2,}$")
#: A line that may be one, depending on the lines before: a heading underline, a table row,
#: the end of an admonition.
MAYBE_BLOCK_LINE_RE = re.compile(r"(?:=+|--?|:{3,})$|\|")

#: ``fence_kinds`` values.
OUTSIDE, INSIDE, OPENING = 0, 1, 2


def _width(text: str) -> int:
    """Columns ``text`` takes at the start of a line, tabs to the next multiple of 4."""
    return len(text.expandtabs(4))


def _item_column(markers: str) -> int:
    """The content column of the innermost list item ``markers`` opens (``- `` -> 2)."""
    column = 0
    for marker in LIST_MARKER_RE.finditer(markers):
        if not marker[0]:
            break
        start = _width(markers[: marker.end(1)])
        spaces = _width(markers[: marker.end()]) - start
        column = start + (spaces if 1 <= spaces <= 4 else 1)
    return column


def _strip_quotes(line: str, levels: int) -> tuple[str, int]:
    """``line`` without up to ``levels`` blockquote markers, and how many it had."""
    position = 0
    stripped = 0
    while stripped < levels and (marker := QUOTE_LEVEL_RE.match(line, position)):
        position = marker.end()
        stripped += 1
    return line[position:], stripped


class _Paragraph:
    """Whether the last line read is paragraph text outside a list, where a line starting
    with ``2024.`` goes on with the paragraph instead of starting a list. When unsure, not."""

    def __init__(self) -> None:
        self.text = False
        self.blank = True  # the last line is blank
        self.depth = 0  # its ">"
        self.item_column: int | None = None  # content of the outermost list item, None outside

    def goes_on(self, content: str, depth: int) -> bool:
        """Whether ``content`` (a line after its ``depth`` ``>``) goes on with it."""
        return self.text and depth == self.depth and bool(LATER_ITEM_RE.match(content))

    def read(self, content: str, depth: int, fence: bool) -> None:
        """Take in the next line outside a fence, or an opening fence."""
        text = content.strip(" \t\r\n")
        if not text:
            self.text, self.blank, self.depth = False, True, depth
            return
        block = fence or bool(BLOCK_LINE_RE.match(text))
        marker = None if self.goes_on(content, depth) else LIST_MARKERS_RE.match(content)
        indent = _width(content[: len(content) - len(content.lstrip(" \t"))])
        if self.item_column is not None and indent < self.item_column and (block or self.blank):
            self.item_column = None  # the list ended (without a blank, text is a lazy line)
        if marker and self.item_column is None:
            self.item_column = _item_column(LIST_MARKER_RE.match(content)[0])
        if not (self.text and depth < self.depth):  # else a lazy line: still in the quote
            self.depth = depth
        self.text = not (block or MAYBE_BLOCK_LINE_RE.match(text) or self.item_column is not None)
        self.blank = False


def fence_kinds(lines: list[str]) -> list[int]:
    """Return, for each line, ``OPENING`` (an opening fence), ``INSIDE`` (code or the closing
    fence) or ``OUTSIDE``.

    A fence only closes on the same character, at least as long as the opening
    one, with nothing after it (CommonMark). So a ```` ```` ```` block can show a
    ```` ``` ```` example, and ```` ``` ```` cannot close a ``~~~`` block. One left open runs
    to the end, or to the end of its container: its blockquote (a line with fewer ``>``), or
    the list item it opens on (``- ```sh``: a line less indented than the item's content).
    ``2024. ```sh`` after a line of text is text, not a list item with a fence.
    """
    kinds = []
    fence = ""  # the opening fence while inside a code block, "" outside
    depth = 0  # the ">" before the opening fence
    fence_column: int | None = None  # content column of the list item the fence opened
    paragraph = _Paragraph()

    for line in lines:
        quote = QUOTE_RE.match(line)[0]
        if fence:
            # Only the fence's own ">" are markers: a deeper "> x" inside it is code.
            rest, levels = _strip_quotes(line, depth)
            indent = _width(rest[: len(rest) - len(rest.lstrip(" \t"))])
            if levels < depth or (
                fence_column is not None and rest.strip() and indent < fence_column
            ):
                fence = ""  # the blockquote or list item ended, and the code block with it
        if fence:
            kinds.append(INSIDE)
            close = FENCE_CLOSE_RE.match(line)
            if (
                close
                and quote.count(">") == depth  # in a ``` block, "> ```" is code, not a fence
                and close["fence"][0] == fence[0]
                and len(close["fence"]) >= len(fence)
            ):
                fence = ""
            continue

        content, levels = line[len(quote) :], quote.count(">")
        opening = FENCE_OPEN_RE.match(line)
        if opening and paragraph.goes_on(content, levels):
            opening = None
        paragraph.read(content, levels, bool(opening))
        if opening:
            fence = opening["fence"]
            depth = levels
            markers = LIST_MARKERS_RE.match(content)
            fence_column = _item_column(markers[0]) if markers else None
        kinds.append(OPENING if opening else OUTSIDE)

    return kinds


def in_code_block(lines: list[str]) -> list[bool]:
    """Return, for each line, whether it is part of a fenced code block (fences included)."""
    return [kind != OUTSIDE for kind in fence_kinds(lines)]
