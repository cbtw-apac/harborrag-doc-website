"""Which lines of a Markdown body belong to a fenced code block."""

from __future__ import annotations

import re

#: Opening fence: 3+ backticks or tildes; a backtick fence's info string has no backtick.
FENCE_OPEN_RE = re.compile(r"^ {0,3}(?P<fence>`{3,}(?!.*`)|~{3,})")
#: Closing fence: only the fence characters, optionally followed by spaces.
FENCE_CLOSE_RE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})[ \t]*$")


def in_code_block(lines: list[str]) -> list[bool]:
    """Return, for each line, whether it is part of a fenced code block (fences included).

    A fence only closes on the same character, at least as long as the opening
    one, with nothing after it (CommonMark). So a ```` ```` ```` block can show a
    ```` ``` ```` example, and ```` ``` ```` cannot close a ``~~~`` block.
    """
    mask = []
    fence = ""  # the opening fence while inside a code block, "" outside

    for line in lines:
        if fence:
            mask.append(True)
            close = FENCE_CLOSE_RE.match(line)
            if close and close["fence"][0] == fence[0] and len(close["fence"]) >= len(fence):
                fence = ""
            continue

        opening = FENCE_OPEN_RE.match(line)
        if opening:
            fence = opening["fence"]
        mask.append(bool(opening))

    return mask
