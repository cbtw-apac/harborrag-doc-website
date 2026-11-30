"""Heading anchors of a page, computed the way Docusaurus does.

Docusaurus gives every heading an id with ``github-slugger`` and, with
``onBrokenAnchors: 'throw'``, fails the build when a link points to an id that
is not on the target page. ``page_anchors`` reproduces those ids so
``links.py`` can reject a broken ``#anchor`` before anything is written.
"""

from __future__ import annotations

import html
import re
import unicodedata

from ingest.frontmatter import H1_RE

#: ATX heading ``## Text`` (up to 3 leading spaces, optional closing ``#``s).
HEADING_RE = re.compile(r"^ {0,3}(?P<hashes>#{1,6})[ \t]+(?P<text>.*?)(?:[ \t]+#+)?[ \t]*$")
#: Blockquote markers before a heading: ``> ## Text``, ``> > ## Text``.
BLOCKQUOTE_RE = re.compile(r"^(?: {0,3}>[ \t]?)+")
#: Docusaurus explicit id: ``## Text {#custom-id}``.
EXPLICIT_ID_RE = re.compile(r"\s*\{#(?P<id>[^}\s]+)\}\s*$")
#: ``<a id="x">`` / ``<span id='x'>`` in raw HTML.
HTML_ID_RE = re.compile(r"""<[A-Za-z][^>]*?\sid=(?P<q>["'])(?P<id>[^"']+)(?P=q)""")

#: Opening fence: 3+ backticks or tildes; a backtick fence's info string has no backtick.
FENCE_OPEN_RE = re.compile(r"^ {0,3}(?P<fence>`{3,}(?!.*`)|~{3,})")
#: Closing fence: only the fence characters, optionally followed by spaces.
FENCE_CLOSE_RE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})[ \t]*$")

#: Inline code span: the same run of backticks opens and closes it.
CODE_SPAN_RE = re.compile(r"(?<!`)(?P<ticks>`+)(?!`)(?P<code>.+?)(?<!`)(?P=ticks)(?!`)")
#: ``<https://...>`` / ``<mailto:...>`` autolinks: their text is the URL.
AUTOLINK_RE = re.compile(r"<(?P<url>[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*)>")
#: An HTML / JSX tag; its text children are kept, the tag itself is not.
TAG_RE = re.compile(r"</?[A-Za-z][^>]*>")


def slugify(text: str) -> str:
    """``github-slugger``'s ``slug()``: lowercase, drop punctuation/symbols, spaces -> ``-``.

    Kept: letters, marks, numbers, connector punctuation (``_``), ``-`` and space.
    ``Policy and audit status`` -> ``policy-and-audit-status``
    ``What's new in 2.0?``      -> ``whats-new-in-20``
    """
    kept = (
        ch
        for ch in text.lower()
        if ch in " -" or unicodedata.category(ch)[0] in "LMN" or unicodedata.category(ch) == "Pc"
    )
    return "".join(kept).replace(" ", "-")


def _plain(text: str) -> str:
    """Text of a heading segment outside code spans (``mdast-util-to-string`` style)."""
    text = AUTOLINK_RE.sub(r"\g<url>", text)
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)  # image -> alt
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)  # link -> text
    text = TAG_RE.sub("", text)  # inline HTML / JSX tags
    text = re.sub(r"(\*\*|__)(.+?)\1", r"\2", text)  # **strong** / __strong__
    text = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"\1", text)  # *em*
    text = re.sub(r"(?<!\w)_(?!\s)(.+?)(?<!\s)_(?!\w)", r"\1", text)  # _em_
    text = re.sub(r"~~(.+?)~~", r"\1", text)
    text = re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", text)  # backslash escapes
    return html.unescape(text)  # &amp; -> &


def heading_text(raw: str) -> str:
    """Plain text of a heading as Docusaurus sees it (``mdast-util-to-string``).

    Code spans are kept verbatim: their content is literal text, so a
    placeholder like ``<model>`` inside backticks is part of the id, while the
    same ``<model>`` outside backticks is a tag and drops out.
    ``harborrag chat `<model>``` -> ``harborrag chat <model>``
    Inner whitespace is kept as is (two spaces give ``--`` in the slug).
    """
    parts = []
    last = 0
    for span in CODE_SPAN_RE.finditer(raw):
        parts.append(_plain(raw[last : span.start()]))
        code = span["code"]
        # CommonMark: one leading + trailing space is stripped when both are there.
        if len(code) > 2 and code.startswith(" ") and code.endswith(" ") and code.strip():
            code = code[1:-1]
        parts.append(code)
        last = span.end()
    parts.append(_plain(raw[last:]))

    return "".join(parts).strip()


def page_anchors(body: str) -> set[str]:
    """Return every anchor id a page body will have once built by Docusaurus.

    - ATX headings (also inside ``>`` blockquotes) outside fenced code blocks,
      slugged like ``github-slugger``, duplicates suffixed ``-1``, ``-2`` ...
      in document order;
    - a fence only closes on the same character, at least as long, with
      nothing after it, so a ```` ```` ```` block can show a ```` ``` ```` example;
    - ``{#custom-id}`` replaces the slug of its heading;
    - the first ``# H1`` is skipped: ``frontmatter.extract_title`` moves it into
      the ``title`` front matter, and the page title has no anchor;
    - ``id="..."`` of raw HTML elements.

    Not covered: setext headings (``Title\\n=====``) - not used in HarborRAG docs.
    """
    anchors: set[str] = set()
    occurrences: dict[str, int] = {}
    fence = ""  # the opening fence while inside a code block, "" outside
    title_skipped = False

    for line in body.splitlines():
        if fence:
            close = FENCE_CLOSE_RE.match(line)
            if close and close["fence"][0] == fence[0] and len(close["fence"]) >= len(fence):
                fence = ""
            continue

        opening = FENCE_OPEN_RE.match(line)
        if opening:
            fence = opening["fence"]
            continue

        anchors.update(m["id"] for m in HTML_ID_RE.finditer(line))

        if not title_skipped and H1_RE.match(line):
            title_skipped = True
            continue

        heading = HEADING_RE.match(BLOCKQUOTE_RE.sub("", line))
        if heading is None:
            continue

        text = heading["text"]
        explicit = EXPLICIT_ID_RE.search(text)
        if explicit:
            anchors.add(explicit["id"])
            continue

        # Same loop as github-slugger's BananaSlug.slug().
        original = slug = slugify(heading_text(text))
        while slug in occurrences:
            occurrences[original] += 1
            slug = f"{original}-{occurrences[original]}"
        occurrences[slug] = 0
        anchors.add(slug)

    return anchors
