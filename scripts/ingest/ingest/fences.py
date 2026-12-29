"""Which lines of a Markdown body belong to a fenced code block."""

from __future__ import annotations

import re

#: Opening fence: 3+ backticks or tildes; a backtick fence's info string has no backtick.
#: Any indentation, so a fence inside a list item counts, and after ``>`` in a blockquote.
FENCE_OPEN_RE = re.compile(r"^(?:[ \t]*>[ \t]?)*+[ \t]*(?P<fence>`{3,}(?!.*`)|~{3,})")
#: Closing fence: only the fence characters, optionally followed by spaces.
FENCE_CLOSE_RE = re.compile(r"^(?:[ \t]*>[ \t]?)*+[ \t]*(?P<fence>`{3,}|~{3,})[ \t\r]*$")

#: The blockquote markers starting a line.
QUOTE_RE = re.compile(r"^(?:[ \t]*>[ \t]?)*+")

#: ``fence_kinds`` values.
OUTSIDE, INSIDE, OPENING = 0, 1, 2


def fence_kinds(lines: list[str]) -> list[int]:
    """Return, for each line, ``OPENING`` (an opening fence), ``INSIDE`` (code or the closing
    fence) or ``OUTSIDE``.

    A fence only closes on the same character, at least as long as the opening
    one, with nothing after it (CommonMark). So a ```` ```` ```` block can show a
    ```` ``` ```` example, and ```` ``` ```` cannot close a ``~~~`` block. One left open runs
    to the end, or to the end of its blockquote (a line with fewer ``>``).
    """
    kinds = []
    fence = ""  # the opening fence while inside a code block, "" outside
    depth = 0  # the ">" before the opening fence

    for line in lines:
        if fence and QUOTE_RE.match(line)[0].count(">") < depth:
            fence = ""  # the blockquote ended, and the code block with it
        if fence:
            kinds.append(INSIDE)
            close = FENCE_CLOSE_RE.match(line)
            if close and close["fence"][0] == fence[0] and len(close["fence"]) >= len(fence):
                fence = ""
            continue

        opening = FENCE_OPEN_RE.match(line)
        if opening:
            fence = opening["fence"]
            depth = QUOTE_RE.match(line)[0].count(">")
        kinds.append(OPENING if opening else OUTSIDE)

    return kinds


def in_code_block(lines: list[str]) -> list[bool]:
    """Return, for each line, whether it is part of a fenced code block (fences included)."""
    return [kind != OUTSIDE for kind in fence_kinds(lines)]
