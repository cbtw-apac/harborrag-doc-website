import time
from pathlib import Path

import pytest

from ingest.mdx import (
    find_mdx_unsafe,
    html_comments_to_mdx,
    mdx_safe_line,
    mdx_sanitize,
    rewrite_autolinks,
    self_close_void_tags,
)
from ingest.models import Doc


def _doc(body: str) -> Doc:
    return Doc(Path("README.md"), Path("project/overview.md"), title="", body=body, frontmatter={})


def test_rewrite_autolinks_http_and_mailto():
    # From HarborRAG packages/harborrag/README.md.
    line = "- Documentation: <https://cbtw-apac.github.io/HarborRAG/>"

    assert rewrite_autolinks(line) == (
        "- Documentation: [https://cbtw-apac.github.io/HarborRAG/]"
        "(https://cbtw-apac.github.io/HarborRAG/)"
    )
    assert rewrite_autolinks("<mailto:a@b.c>") == "[a@b.c](mailto:a@b.c)"


def test_rewrite_autolinks_leaves_html_tags_alone():
    for line in ("<details>", "<summary><strong>x</strong></summary>"):
        assert rewrite_autolinks(line) == line


def test_self_close_void_tags():
    # From HarborRAG README.md:3-5.
    source = '<source media="(prefers-color-scheme: dark)" srcset="logo-dark.png">'
    img = '<img src="logo-light.png" alt="HarborRAG" width="360">'

    assert self_close_void_tags(source) == (
        '<source media="(prefers-color-scheme: dark)" srcset="logo-dark.png" />'
    )
    assert self_close_void_tags(img) == '<img src="logo-light.png" alt="HarborRAG" width="360" />'
    assert self_close_void_tags("<br>") == "<br />"
    assert self_close_void_tags("<img src='a' />") == "<img src='a' />"
    assert self_close_void_tags("<br/>") == "<br/>"


def test_html_comments_to_mdx():
    assert html_comments_to_mdx("<!-- branding-compat -->") == "{/* branding-compat */}"
    assert html_comments_to_mdx("<!-- a */ b -->") == "{/* a * / b */}"


def test_mdx_safe_line_skips_inline_code():
    line = "Use `<https://x>` or <https://y>"

    assert mdx_safe_line(line) == "Use `<https://x>` or [https://y](https://y)"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # An escaped backtick opens no code span: the comment is prose.
        ("\\` <!-- c --> ``\n", "\\` {/* c */} ``\n"),
        # The first "`" closes the span from line 1, so the autolink is prose.
        ("`a\nx` <https://a.b> `y\n", "`a\nx` [https://a.b](https://a.b) `y\n"),
        # Void tags: a quoted ">", a tag over lines (its line break kept), not in code or
        # across a blank line.
        ('<img alt="a>b">\n', '<img alt="a>b" />\n'),
        ('<img\n  src="a.png">\n', '<img\n  src="a.png" />\n'),
        ('`<img\nsrc="a">`\n', '`<img\nsrc="a">`\n'),
        ('<img\n\nsrc="a">\n', '<img\n\nsrc="a">\n'),
        # A tag "closed" by a blockquote marker on the next line is left as is.
        ("<img\n> x\n", "<img\n> x\n"),
        # Code on one line is kept; code across lines is rewritten like prose.
        ("`a <https://x>` and `b\n<br> c`\n", "`a <https://x>` and `b\n<br /> c`\n"),
    ],
)
def test_mdx_sanitize_finds_code_spans_like_the_check(body, expected):
    assert mdx_sanitize(_doc(body)).body == expected


@pytest.mark.parametrize(
    "body",
    [
        "\\<img x\n```sh\na > b\n```\n",  # an escaped "<" starts no tag
        "\\<img x\nb > c\n",
        "<img\n```sh\na > b\n```\n",  # a fence between "<img" and ">"
    ],
)
def test_mdx_sanitize_closes_no_void_tag_across_text_or_a_fence(body):
    assert mdx_sanitize(_doc(body)).body == body


def test_mdx_sanitize_is_fast_on_long_documents():
    body = "see `a` <br> `b\nc` <br>\n<img\n src='a'>\n\n" * 4000
    start = time.perf_counter()
    mdx_sanitize(_doc(body))
    assert time.perf_counter() - start < 2.0


def test_mdx_sanitize_skips_fenced_blocks():
    doc = _doc("See <https://a>\n\n```html\n<img src='x'>\n```\n")

    assert mdx_sanitize(doc) is doc
    assert doc.body == "See [https://a](https://a)\n\n```html\n<img src='x'>\n```\n"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Set ${VAR} here\n", ["README.md:1: stray '{' in prose"]),
        ("{VAR} at start\n", ["README.md:1: stray '{' in prose"]),
        ("Run `x` with {VAR}\n", ["README.md:1: stray '{' in prose"]),
        ("if a <= b\n", ["README.md:1: unexpected '<' in prose"]),
        ("x <5 y\n", ["README.md:1: unexpected '<' in prose"]),
        ("a <- b\n", ["README.md:1: unexpected '<' in prose"]),
        ("text <!-- open\n", ["README.md:1: unclosed HTML comment"]),
        ("<!-- open\n", ["README.md:1: unclosed HTML comment"]),
        ("ok\n\nsee {x}\n", ["README.md:3: stray '{' in prose"]),
        # One failure per reason per line, however many times it occurs.
        (
            "`a` <= `b` <= `c` {x} {y}\n",
            [
                "README.md:1: unexpected '<' in prose",
                "README.md:1: stray '{' in prose",
            ],
        ),
        # A backtick left open at a blank line does not hide the next paragraph.
        ("a `b\n\nsee {x}\n", ["README.md:3: stray '{' in prose"]),
        # A "<" at the very end of the file has nothing after it: MDX fails.
        ("a <", ["README.md:1: unexpected '<' in prose"]),
        # Inline tags must close in their paragraph (HarborRAG dev/v2.0.0 @ 74cec917,
        # docs/users/detailed-guides/mcp-server/setup-and-integration.md:96).
        (
            '<details markdown="1"><summary>Moved</summary>\n\n### H\n\n</details>\n',
            [
                "README.md:1: unclosed '<details>' in paragraph",
                "README.md:5: unexpected '</details>' in prose",
            ],
        ),
        (
            "<details><summary>A</summary>\nB\n</details>\n",
            [
                "README.md:1: unclosed '<details>' in paragraph",
                "README.md:3: unexpected '</details>' in prose",
            ],
        ),
        (
            "x <span>a\n\nb</span> y\n",
            [
                "README.md:1: unclosed '<span>' in paragraph",
                "README.md:3: unexpected '</span>' in prose",
            ],
        ),
        # A list item, a heading and a tag-only line each end the paragraph.
        (
            "- a <span>b\n- c</span>\n",
            [
                "README.md:1: unclosed '<span>' in paragraph",
                "README.md:2: unexpected '</span>' in prose",
            ],
        ),
        ("## A <span>b\nc\n", ["README.md:1: unclosed '<span>' in paragraph"]),
        (
            "x <span>a\n<b>\nc\n",
            ["README.md:1: unclosed '<span>' in paragraph", "README.md:2: unclosed '<b>' block"],
        ),
        ("</div> text\n", ["README.md:1: unexpected '</div>' in prose"]),
        # Only the void tags self_close_void_tags rewrites are exempt.
        ("a <wbr> b\n", ["README.md:1: unclosed '<wbr>' in paragraph"]),
        # A "<" left at the end of a paragraph (or the file) has nothing to read as a tag.
        ("a <\n", ["README.md:1: unexpected '<' in prose"]),
        ("a <\n\nb\n", ["README.md:1: unexpected '<' in prose"]),
        ("- a <\n- b\n", ["README.md:1: unexpected '<' in prose"]),
        ("# a <\n", ["README.md:1: unexpected '<' in prose"]),
        ("a <= b <\n", ["README.md:1: unexpected '<' in prose"]),
        # A closing void tag is stray: only the opening tag needs no closing one.
        ("a </br> b\n", ["README.md:1: unexpected '</br>' in prose"]),
        # A change of blockquote depth ends the paragraph.
        (
            "a <span>b\n> c</span>\n",
            [
                "README.md:1: unclosed '<span>' in paragraph",
                "README.md:2: unexpected '</span>' in prose",
            ],
        ),
        # An indented paragraph under a list item is in the list: "2." starts the next item.
        (
            "1. a\n\n   b <span>c\n2. d</span>\n",
            [
                "README.md:3: unclosed '<span>' in paragraph",
                "README.md:4: unexpected '</span>' in prose",
            ],
        ),
        # Lines split on "\n" only: a form feed or U+2028 does not shift line numbers.
        ("a\u2028b {x}\n", ["README.md:1: stray '{' in prose"]),
        # Found by comparing with the MDX compiler (@mdx-js/mdx 3.1.1, as the site locks).
        # A tag-only line opens a block that must close in the same block.
        ("<details>\n\nx\n", ["README.md:1: unclosed '<details>' block"]),
        ("</b>\n", ["README.md:1: unexpected '</b>' in prose"]),
        ("- <div>\n\n  x\n\n</div>\n", ["README.md:1: unclosed '<div>' block"]),
        ("> <div>\n>\n> x\n\n</div>\n", ["README.md:1: unclosed '<div>' block"]),
        ("<a>\n<b>\n</a>\n", ["README.md:2: unclosed '<b>' before '</a>'"]),
        # A "<" that does not start a whole tag: MDX reads on and fails.
        ("x <a\n", ["README.md:1: unexpected '<' in prose"]),
        ("a <b c\n\nd\n", ["README.md:1: unexpected '<' in prose"]),
        ("<!DOCTYPE html>\n", ["README.md:1: unexpected '<' in prose"]),
        # JSX attribute values must be quoted or {...}: MDX rejects `align=center`.
        ("<p align=center>x</p>\n", ["README.md:1: unquoted attribute value in '<p>'"]),
        ('<img width=300 src="a.png">\n', ["README.md:1: unquoted attribute value in '<img>'"]),
        ("<p align=center>\n\nx\n\n</p>\n", ["README.md:1: unquoted attribute value in '<p>'"]),
        ("<a\nhref=x>y</a>\n", ["README.md:1: unquoted attribute value in '<a>'"]),
        ("<p a=>x</p>\n", ["README.md:1: invalid attribute in '<p>'"]),
        # A braced value may nest one level; the "{" itself is still reported, as everywhere.
        ("<div style={{ color: 'red' }}>x</div>\n", ["README.md:1: stray '{' in prose"]),
        # Stricter than MDX on purpose: every attribute needs whitespace before it.
        ('<p a="1"b="2">y</p>\n', ["README.md:1: invalid attribute in '<p>'"]),
        # A code span ends with its paragraph, so an unclosed backtick hides no tag after it.
        ("- a `b\n- c <span>`\n", ["README.md:2: unclosed '<span>' in paragraph"]),
        ("1. a `b\n2. c <span>`\n", ["README.md:2: unclosed '<span>' in paragraph"]),
        ("# a `b\n<span>`\n", ["README.md:2: unclosed '<span>' in paragraph"]),
        ("a `b\n> c <span>`\n", ["README.md:2: unclosed '<span>' in paragraph"]),
        ("> a `b\n>> c <span>`\n", ["README.md:2: unclosed '<span>' in paragraph"]),
        ("a `b\n---\nc <span>`\n", ["README.md:3: unclosed '<span>' in paragraph"]),
        ("a `b\n<div>\nc`\n", ["README.md:2: unclosed '<div>' block"]),
        # Not a link reference definition (text after the target): ``<a b>`` is a tag.
        ("[x]: <a b> junk\n", ["README.md:1: unclosed '<a>' in paragraph"]),
        # The target of a definition is not a tag, so it closes nothing.
        ("[x]: <a b>\n![i](a*.png) </a>\n", ["README.md:2: unexpected '</a>' in prose"]),
        # ``=====`` leaving the blockquote is lazy text: the code span runs on past it.
        ("> `a ` `\n=====\n[`<x>`](y)\n", ["README.md:3: unclosed '<x>' in paragraph"]),
        # An autolink holds no "<".
        (
            "see <https://x<b>y> z\n",
            ["README.md:1: unclosed '<b>' in paragraph", "README.md:1: unexpected '<' in prose"],
        ),
        # A line without ">" (blank or not) ends the blockquote: a new one opens after it.
        ("> <div>\n\n> </div>\n", ["README.md:1: unclosed '<div>' block"]),
        ("> <div>\nx\n> </div>\n", ["README.md:1: unclosed '<div>' block"]),
        # A fence closes only with the same character: ``~~~`` is code in a ``` block.
        ("```\n~~~\n```\nx <b\n", ["README.md:4: unexpected '<' in prose"]),
        ("[x]: <a b>\r\n</a>\r\n", ["README.md:2: unexpected '</a>' in prose"]),
        # A bare URL ends before trailing "]" and "*": this "*" closes the emphasis.
        ("*x <b>https://x/*]</b>\n", ["README.md:1: '<b>' crosses emphasis ('*' or '_')"]),
        # A code span opened in an admonition title ends with its line.
        (":::note[`a]\n<b> c` d\n:::\n", ["README.md:2: unclosed '<b>' in paragraph"]),
        # A heading id is an expression: the site sets future.v4, so Docusaurus doesn't escape it.
        ("## Title {#custom-id}\n", ["README.md:1: stray '{' in prose"]),
        # ``=====`` with no paragraph above is text, so no definition can follow it.
        ("=====\n[x]: <a b>\n", ["README.md:2: unclosed '<a>' in paragraph"]),
        # A closing # sequence is not content: the heading ends with "<".
        ("# a < #\n", ["README.md:1: unexpected '<' in prose"]),
        # A heading in a list item is one line too.
        ("- # a <\nb\n", ["README.md:1: unexpected '<' in prose"]),
        # A comment on a tag-only line keeps it a block: the code span ends before it.
        ("a `b\n<br> <!-- c -->\nq <x ` z\n", ["README.md:3: unexpected '<' in prose"]),
        # Link URLs Docusaurus cannot parse (``new URL()``): bare, in a link, in an autolink.
        ("see https://x.y> z\n", ["README.md:1: URL Docusaurus cannot parse: 'https://x.y>'"]),
        (
            "[a](https://x.y:99999)\n",
            ["README.md:1: URL Docusaurus cannot parse: 'https://x.y:99999'"],
        ),
        ("<https://x|y>\n", ["README.md:1: URL Docusaurus cannot parse: 'https://x|y'"]),
        # No host (extra slashes are skipped: ``http:///x`` has host ``x``).
        ("[a](https://)\n", ["README.md:1: URL Docusaurus cannot parse: 'https://'"]),
        ("<https://u@>\n", ["README.md:1: URL Docusaurus cannot parse: 'https://u@'"]),
        # A fence left open in a blockquote ends with it.
        ("> ```\n> x\n\n<b\n", ["README.md:4: unexpected '<' in prose"]),
        # A leaf directive (``::name``) is a block: the paragraph before it ends.
        (
            "a <b>\n::e\n</b>\n",
            ["README.md:1: unclosed '<b>' in paragraph", "README.md:3: unexpected '</b>' in prose"],
        ),
        ("- ::e\n<\n=\n", ["README.md:2: unexpected '<' in prose"]),
        # Spaces or a CRLF after a directive: still one.
        (
            "a <b>\n:::note \n</b>\n:::\n",
            ["README.md:1: unclosed '<b>' in paragraph", "README.md:3: unexpected '</b>' in prose"],
        ),
        (
            "a <b>\r\n::e \r\n</b>\r\n",
            ["README.md:1: unclosed '<b>' in paragraph", "README.md:3: unexpected '</b>' in prose"],
        ),
        # "2024." after text starts no list, so "```js" is no fence.
        ("Text\n2024. ```js\n      x <b\n", ["README.md:3: unexpected '<' in prose"]),
        # Leaving a blockquote, any number starts a list: the code span ends.
        ("><summary>s</summary>\n4. `<\n4. `\n", ["README.md:2: unexpected '<' in prose"]),
        # A fence on a list marker ends with its item.
        ("- ```\nx <b\n", ["README.md:2: unexpected '<' in prose"]),
        # A tag-only line closes in the same list item, not a sibling or a nested one.
        ("- <b>\n- </b>\n", ["README.md:1: unclosed '<b>' block"]),
        ("- <b>\n-\n  </b>\n", ["README.md:1: unclosed '<b>' block"]),
        ("- a\n  - <b>\n  </b>\n", ["README.md:2: unclosed '<b>' block"]),
        ("1. <b>\n2. </b>\n", ["README.md:1: unclosed '<b>' block"]),
        ("- <b>\n  x\n- y\n  </b>\n", ["README.md:1: unclosed '<b>' block"]),
        # An escaped backtick opens no code span.
        ("\\` <=\n`code`\n", ["README.md:1: unexpected '<' in prose"]),
        ("\\`\n<b> |\n`code`\n", ["README.md:2: unclosed '<b>' in paragraph"]),
        # An unclosed comment starting a line ends the paragraph, and the code span.
        ("`a\n<!-- `\n", ["README.md:2: unclosed HTML comment"]),
        ("`a\n<b y\nc`\n", ["README.md:2: unexpected '<' in prose"]),
        ("`a\n<5 b`\n", ["README.md:2: unexpected '<' in prose"]),
        ("x `a\n<-> y` z\n", ["README.md:2: unexpected '<' in prose"]),
        (
            '`a\n<p a="1"> <x y\n`\n',
            ["README.md:2: unclosed '<p>' in paragraph", "README.md:2: unexpected '<' in prose"],
        ),
        (
            "`a\n<p align=center> <`x`\n",
            [
                "README.md:2: unexpected '<' in prose",
                "README.md:2: unquoted attribute value in '<p>'",
                "README.md:2: unclosed '<p>' in paragraph",
            ],
        ),
        # A tag must open and close inside the same emphasis (or outside any).
        # A Docusaurus admonition fence (":::note", ":::") ends the paragraph before it.
        ("a <\n:::note\n", ["README.md:1: unexpected '<' in prose"]),
        (
            "a <span>\n:::tip\nb</span>\n:::\n",
            [
                "README.md:1: unclosed '<span>' in paragraph",
                "README.md:3: unexpected '</span>' in prose",
            ],
        ),
        # A line leaving a blockquote with "2." starts a list, not a lazy continuation.
        (
            "> a <span>b\n2. c</span>\n",
            [
                "README.md:1: unclosed '<span>' in paragraph",
                "README.md:2: unexpected '</span>' in prose",
            ],
        ),
        ("> a `b\n3) c <i>`\n", ["README.md:2: unclosed '<i>' in paragraph"]),
        # Indented to the item's content ("- a" -> 2 columns), a line is in the list item.
        ("<div>\n- a\n  </div>\n", ["README.md:1: unclosed '<div>' block"]),
        # A line of exactly one comment ends a code span's paragraph: the tag after it counts.
        ("a `b\n<!-- note -->\n<b>c `\n", ["README.md:3: unclosed '<b>' in paragraph"]),
        # A bare URL is plain text to emphasis: its "*" still pairs (MDX fails on this).
        (
            "<kbd>https://x/*</kbd> matches foo*\n",
            ["README.md:1: '<kbd>' crosses emphasis ('*' or '_')"],
        ),
        ("<kbd>[a](x)*</kbd> b*\n", ["README.md:1: '<kbd>' crosses emphasis ('*' or '_')"]),
        # A tag must open and close on the same side of a link; a link's target is no tag.
        ("[<b>a](x)</b>\n", ["README.md:1: '<b>' crosses a link ('[...](...)')"]),
        ("<b>[a</b>](x)\n", ["README.md:1: '<b>' crosses a link ('[...](...)')"]),
        ("[a](a<b>)</b>\n", ["README.md:1: unexpected '</b>' in prose"]),
        ("<b>[a](</b>)\n", ["README.md:1: unclosed '<b>' in paragraph"]),
        # A link may not contain a link: the outer brackets are text, <e f> a tag.
        ("[a [b](c) d](<e f>)\n", ["README.md:1: unclosed '<e>' in paragraph"]),
        # A block tag must close in the admonition it opened in (or outside all).
        ("<div>\n\n:::note\n</div>\n:::\n", ["README.md:1: unclosed '<div>' block"]),
        (":::note\n<div>\n:::\n</div>\n", ["README.md:2: unclosed '<div>' block"]),
        (":::note\n<div>\n:::\n:::tip\n</div>\n:::\n", ["README.md:2: unclosed '<div>' block"]),
        ("https://x/a\\<b> c\n", ["README.md:1: unclosed '<b>' in paragraph"]),
        ("*a <b>x*</b>\n", ["README.md:1: '<b>' crosses emphasis ('*' or '_')"]),
        ("<b>*x</b>*\n", ["README.md:1: '<b>' crosses emphasis ('*' or '_')"]),
        ("**a <b>x**</b>\n", ["README.md:1: '<b>' crosses emphasis ('*' or '_')"]),
        ("_a <b>x_</b>\n", ["README.md:1: '<b>' crosses emphasis ('*' or '_')"]),
        ("a*b <b>c*d</b>\n", ["README.md:1: '<b>' crosses emphasis ('*' or '_')"]),
        ("*a **b <i>c** d</i>*\n", ["README.md:1: '<i>' crosses emphasis ('*' or '_')"]),
        ("x *a\n<b>y* z</b>\n", ["README.md:2: '<b>' crosses emphasis ('*' or '_')"]),
        ('*a <b title="*">x*</b>\n', ["README.md:1: '<b>' crosses emphasis ('*' or '_')"]),
        # Review #41 (round 3): NBSP and U+2028 are text, not whitespace, after "<".
        ("a <\u00a0\n", ["README.md:1: unexpected '<' in prose"]),
        ("a <\u00a0b\n", ["README.md:1: unexpected '<' in prose"]),
        ("a <\r\n", ["README.md:1: unexpected '<' in prose"]),
        # MDX trims a heading and a table cell, so "<" before trailing spaces ends them.
        ("# a < \n", ["README.md:1: unexpected '<' in prose"]),
        ("| a < | b |\n|---|---|\n", ["README.md:1: unexpected '<' in prose"]),
        # A tag followed by NBSP is not alone on its line: it is inline.
        (
            "<div>\u00a0\n\nx\n\n</div>\n",
            [
                "README.md:1: unclosed '<div>' in paragraph",
                "README.md:5: unexpected '</div>' in prose",
            ],
        ),
        # Inline code right after "<" is not whitespace: MDX fails on it.
        ("a <`x` b\n", ["README.md:1: unexpected '<' in prose"]),
        ("a <<!-- c --> b\n", ["README.md:1: unexpected '<' in prose"]),
        # A tag with inline code on its line is inline, so it must close in the paragraph.
        (
            "<details> `x`\n\ny\n\n</details>\n",
            [
                "README.md:1: unclosed '<details>' in paragraph",
                "README.md:5: unexpected '</details>' in prose",
            ],
        ),
        # Nested list markers on one line: "- * <span>" is a tag-only line in a list item.
        (
            "- * <span>\n</span> y\n",
            ["README.md:1: unclosed '<span>' block", "README.md:2: unexpected '</span>' in prose"],
        ),
        # Each table cell is checked on its own.
        (
            "| <b>x | y</b> |\n|---|---|\n",
            ["README.md:1: unclosed '<b>' in paragraph", "README.md:1: unexpected '</b>' in prose"],
        ),
        (
            "<b>x | y</b>\n|---|---|\n",
            ["README.md:1: unclosed '<b>' in paragraph", "README.md:1: unexpected '</b>' in prose"],
        ),
        ("| a <\n|---|\n", ["README.md:1: unexpected '<' in prose"]),
        # A line of exactly one comment becomes "{/* x */}" alone: a block, ending the paragraph.
        (
            "x <span>a\n<!-- note -->\nb</span>\n",
            [
                "README.md:1: unclosed '<span>' in paragraph",
                "README.md:3: unexpected '</span>' in prose",
            ],
        ),
        # Only http(s) and mailto autolinks are rewritten; MDX rejects the others.
        ("Mirror: <ftp://example.com/x>\n", ["README.md:1: unexpected '<' in prose"]),
        ("Mail <a@b.c>\n", ["README.md:1: unexpected '<' in prose"]),
        # An escaped backslash does not escape the "<" after it.
        ("\\\\<5\n", ["README.md:1: unexpected '<' in prose"]),
        # a closing tag must not hide tags left open inside it.
        ("x <b><i>y</b>\n", ["README.md:1: unclosed '<i>' before '</b>'"]),
        (
            "x <b>a <i>b\nc <span>d</b>\n",
            [
                "README.md:1: unclosed '<i>' before '</b>'",
                "README.md:2: unclosed '<span>' before '</b>'",
            ],
        ),
        # an item numbered 1 (or a bullet) still interrupts a paragraph.
        (
            "x <span>a\n1. b</span>\n",
            [
                "README.md:1: unclosed '<span>' in paragraph",
                "README.md:2: unexpected '</span>' in prose",
            ],
        ),
        # inside a list, the next item ends the paragraph whatever its number.
        (
            "1. a <span>b\n2. c</span>\n",
            [
                "README.md:1: unclosed '<span>' in paragraph",
                "README.md:2: unexpected '</span>' in prose",
            ],
        ),
        # a lone ">" is a blank line inside a blockquote.
        (
            "> x <span>a\n>\n> b</span>\n",
            [
                "README.md:1: unclosed '<span>' in paragraph",
                "README.md:3: unexpected '</span>' in prose",
            ],
        ),
        # thematic breaks, setext underlines and table rows end a paragraph.
        (
            "x <span>a\n***\nb</span>\n",
            [
                "README.md:1: unclosed '<span>' in paragraph",
                "README.md:3: unexpected '</span>' in prose",
            ],
        ),
        (
            "x <span>a\n===\nb</span>\n",
            [
                "README.md:1: unclosed '<span>' in paragraph",
                "README.md:3: unexpected '</span>' in prose",
            ],
        ),
        (
            "| a <span>b |\n| --- |\n| c</span> |\n",
            [
                "README.md:1: unclosed '<span>' in paragraph",
                "README.md:3: unexpected '</span>' in prose",
            ],
        ),
        # a tag-shaped link target does not hide a real unclosed tag.
        ("[a](<User Guide.md>) <span>b\n\nc\n", ["README.md:1: unclosed '<span>' in paragraph"]),
    ],
)
def test_find_mdx_unsafe_reports_unsafe_prose(text, expected):
    assert find_mdx_unsafe(Path("README.md"), text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Use `{x}` and `a <= b`\n",
        "```bash\necho ${VAR} <!--\n```\n",
        "<details>\n<summary>More</summary>\n</details>\n",
        "See <https://x> or <mailto:a@b.c>\n",
        "<!-- x -->\n",
        "a <!-- {x} --> b\n",
        '<img src="a.png">\n',
        # MDX reads ``<`` followed by whitespace as text (HarborRAG harborrag-memory README).
        "Ties break toward the narrower scope (`SESSION` < `USER` < `PROJECT`).\n",
        # Inline code spanning two lines (HarborRAG docs/users/cli-reference/README.md).
        '`--json` returns `{"ok", "data": {"checks": [...],\n"diagnostics": {...}}, "error"}`.\n',
        "``a ` {b}``\n",
        # "<" at the end of a line is followed by the line ending, which MDX reads as
        # whitespace (HarborRAG dev/v2.0.0 @ 74cec917, connector-config.md:352).
        "defaults < YAML settings < referenced environment <\ncode overrides.\n",
        "- x <\n  y\n",
        # Tags that close in their paragraph, or sit on a line of their own.
        '<details markdown="1">\n<summary id="s">Moved</summary>\n\n### H\n\n</details>\n',
        "<details><summary>A</summary>B</details>\n",
        "x <span>a\nb</span> y\n",
        "<div><span>\n\nx\n\n</span></div>\n",
        "- <details>\n\n  x\n\n  </details>\n",
        "> <div>\n>\n> x\n>\n> </div>\n",
        '- <a name="c" id="c"></a>[C](c.md#c)\n',
        "a <Foo /> b <br> c\n",
        # "\r", "\f" or U+2028 inside inline code must not break the line bookkeeping.
        "x `a\x0cb` <span>c</span>\n",
        "x `a\rb` y\n`c\u2028d`\n",
        # A backslash escape is plain text in MDX.
        "a \\< b \\<5 c \\<\n",
        # Block tags closing in the same block, and JSX namespaces.
        "<div>\n- a\n</div>\n",
        "<details>\n<summary>S</summary>\n\nx\n\n</details>\n",
        "x <svg:rect /> y\n",
        # A line with fewer ">" is a lazy continuation of the quoted paragraph.
        "> a <span>b\nc</span>\n",
        "> > a <span>b\n> c</span>\n",
        "> a <\nc\n",
        # Code or a comment after "<" at the end of a line is something after it.
        "< `<x>`\n",
        "a < <!-- c -->\n",
        "a < `x`\n",
        "a < \\\\\n",
        "a < <https://x.y>\n",
        # Review #41 (round 3): only a bare "<" before the line break ends a paragraph badly.
        "a < \n",
        "a <\t\n",
        "a < ",
        "a <  \n\nb\n",
        "- a < \n- b\n",
        "a < \n===\n",
        # Indentation is list content only inside a list.
        "  <div>\n\nx\n\n</div>\n",
        " <details>\n\nx\n\n</details>\n",
        "<div>\n\nx\n\n  </div>\n",
        "  a <span>b\n2. c</span>\n",
        "- a\n\n  <div>\n\n  x\n\n  </div>\n",
        # Quoted, braced or valueless attributes; ">" inside a quoted value.
        "<p align=\"center\">x</p> <p align='center'>y</p>\n",
        '<input disabled> <p data-x="1" hidden>x</p>\n',
        '<p align = "c">x</p> <p a="x>y">z</p>\n',
        # A code span may cross lines of one paragraph: lazy or indented lines, "2." outside a list.
        "> a `b\nc <span>`\n",
        "a `b\n  c <span>` d\n",
        "a `b\n2. c <span>`\n",
        "- a `b\n  c <x>` d\n",
        "x ``a` <span>b`` c\n",
        " `a\n2. x <span>`\n",
        "x `a\n<b>x</b> y` z\n",
        "`a\n< b`\n",
        "`a\n<!-- c --> b`\n",
        " `a\n<https://x.y> <`\n",
        # Not emphasis: spaced "*", intraword "_", escaped "*"; tags inside or outside it.
        "2 * 3 <b>x * 4</b>\n",
        "snake_case <b>x_y</b> a_b_c\n",
        "\\*a <b>x*</b>\n",
        "* a <b>x * y</b>\n",
        "*a <b>x</b>* **a <b>x</b> y** <b>*a*</b> *<b>a</b>*\n",
        "foo*bar* <b>z</b> **a* <b>x</b> *(a)* <b>y</b>\n",
        "*a `*` <b>x</b>*\n",
        # A link destination is not scanned for emphasis, and its text is on its own.
        "<kbd>[glob](https://x/*)</kbd> matches foo*\n",
        '<kbd>[a](x(*))</kbd> b* <kbd>[a](<x*>)</kbd> c* <kbd>[a](x "t*")</kbd> d*\n',
        "<kbd>![i](a*.png)</kbd> b* <kbd>[*a](x)</kbd> c* <kbd>[[a]](x*)</kbd> d*\n",
        "*a <kbd>[b](x)</kbd> c*\n",
        # Only real links have a target; an autolink literal's inner "*" and "_" are its own,
        # and it takes in a backslash at its end. None after an unclosed "[".
        "<b>[a](x)</b>\n",
        "](<b></b> <b>](</b>\n",
        "https://x/a*b <b>c*</b>\n",
        "https://x/a\\* <b>b*</b>\n",
        "[x https://x/a\\* <b>b*</b>\n",
        "see https://x/a_b_c and <b>x_y</b>\n",
        # Links and images nest: every target is masked, at any depth.
        "[![x](<a b.png>)](y)\n",
        "[![Diagram](<images/My Diagram.png>)](<images/My Diagram.png>)\n",
        "[a [b [c]]](<x y.md>)\n",
        "[a [b](<c d>) e](f)\n",
        # CRLF line endings inside a link target.
        "see [a](\r\n<b c>) d\r\n",
        # A block tag closed in the same admonition, or around a whole one.
        ":::note\n<div>\n\nx\n\n</div>\n:::\n",
        "<div>\n:::note\nx\n:::\n</div>\n",
        # Inside an admonition; a lone ":::" with no open admonition is plain text.
        ":::note\n\na <b>x</b>\n\n:::\n",
        "<\n:::\n",
        # Indented less than the item's content, a line is not in the list item.
        "<div>\n- a\n </div>\n",
        "<div>\n- a\n\n </div>\n",
        "<div>\n1. a\n  </div>\n",
        "::::tip\n:::note\nx\n:::\na <\nb\n::::\n",
        # A line of only NBSP or U+2028 is not blank: the paragraph goes on.
        "x <span>a\n\u00a0\nb</span>\n",
        "x <span>a\n\u2028\nb</span>\n",
        # A comment on a tag-only line keeps it a block.
        "<details> <!-- c -->\n\nx\n\n</details>\n",
        "- - <b>x</b>\n",
        "| a <b>x</b> | c |\n|---|---|\n",
        # "<...>" link destinations and autolinks are not tags.
        "See the [guide](<User Guide.md>) first.\n",
        # an opening tag wrapped across lines is one tag.
        'x <a\nhref="y">z</a>\n',
        '> x <span\n> class="k">a</span>\n',
        # a line of only inline code or a comment does not end a paragraph.
        "x <span>a\n`code`\nb</span>\n",
        "x <span>a\n<!-- a --> <!-- b -->\nb</span>\n",
        # only items numbered 1 interrupt a paragraph; "2024." continues it.
        "Released <span>in\n2024. It</span> ships.\n",
        # Tables: tags closed within a row are fine.
        "| <span>a</span> | b |\n| --- | --- |\n| c | <b>d</b> |\n",
        # ``===`` or ``--`` leaving a blockquote or list item continues the paragraph.
        "> a <b>\n===\nc</b>\n",
        "- a <b>\n--\nc</b>\n",
        "- a\n  - b <b>\n  ==\n  c</b>\n",
        # An escaped "<" starts no autolink.
        "a \\<https://x.y> <b>c</b>\n",
        # The same blockquote: a lone ">", or a lazy line inside a paragraph.
        "> <div>\n>\n> </div>\n",
        "> <div>\n> x\ny\n> </div>\n",
        # A fence holding shorter fences, or fences of the other character.
        "````md\n<b\n```\n<i\n```\n````\n",
        "```js\n~~~\n</>\n",
        # A bare URL ends before a trailing entity: the "*" after it closes the emphasis.
        "*see https://x/a&amp;* <b>c</b>\n",
        # A bare URL after an escaped "[": its "*" is no emphasis.
        "x \\[https://x/a*b <b>c*</b>\n",
        # A fence less indented than the list ends it: the tag after it is in the document.
        "- a\n\n```\nx\n```\n  <div>\nx\n</div>\n",
        # A tab after a list marker runs to the next tab stop.
        "-\t<div>\n\n\tx\n\n\t</div>\n",
        "1.\t<div>\n\n\tx\n\n\t</div>\n",
        # "2024." after text cannot start a list: the code span goes on.
        "Text\n2024. It `a\n2. <b> x`\n",
        # ``:::note Title`` is a line of text on this site (future.v4), not an admonition.
        ":::note `a\n<b> c` d\n:::\n",
        # A link definition in a list item or a blockquote, or with its title on the next line.
        "- [x]: <a b>\n",
        "> [x]: <a b>\n",
        '[x]: <a b>\n"t"\n',
        # A list marker has at most 9 digits: this is text, not a heading in an item.
        "1234567890. # a <\nb\n",
        # Web URLs Docusaurus parses.
        "see https://x.y:8080/a and [b](https://u@x.y/p)\n",
        "[a](http:///x) and <https:///x>\n",
        # Void tags the sanitizer closes: a quoted ">", or a tag over lines.
        '<img alt="a>b" src="x.png">\n',
        '<img\n  src="a.png">\n',
        # A fence in a blockquote.
        "> ```\n> <b\n> ```\n",
        # A fence on a list marker.
        "- ```\n  <b\n  ```\n",
        # An empty item and a blank line end the list: the fence after it runs to the end.
        "-\n\n\t```\n<\n",
        # Not a bare URL: no domain after //.
        "see http://> z\n",
        # A deeper "> " inside a fenced block is code.
        "```\n> ```\n<b\n```\n",
        # Link reference definitions: a target in <> is no tag.
        "[x]: <a b>\r\n",
        "[x]: <a b>\n",
        '[x]: <a b> "t"\n[y]: https://e.com\ntext <b>x</b>\n',
        # An escaped backtick ending the text.
        "a \\`",
        # A nested item in between: the tag still closes in its own item.
        "- <b>\n  - x\n  </b>\n",
        "- <details>\n  <summary>s</summary>\n\n  x\n  </details>\n- b\n",
        # An escaped backslash: the backtick opens a code span.
        "\\\\` <=\n`code`\n",
    ],
)
def test_find_mdx_unsafe_accepts_safe_prose(text):
    assert find_mdx_unsafe(Path("README.md"), text) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # A long placeholder in angle brackets: many words, no valid attributes.
        (
            "<placeholder for the authentication token value, see below>\n",
            [
                "README.md:1: invalid attribute in '<placeholder>'",
                "README.md:1: unclosed '<placeholder>' block",
            ],
        ),
        (
            "<p " + "a" * 5000 + "!>\n",
            ["README.md:1: invalid attribute in '<p>'", "README.md:1: unclosed '<p>' block"],
        ),
        (
            "<a " + "b=" * 2000 + ">\n",
            [
                "README.md:1: unquoted attribute value in '<a>'",
                "README.md:1: unclosed '<a>' block",
            ],
        ),
        # Many unclosed comment openings on one line.
        ("<!--" * 10000 + "\n", ["README.md:1: unclosed HTML comment"]),
        # Many code spans in a document with many admonitions.
        ("x `a` " * 8000 + "\n\n" + ":::note\nx\n:::\n" * 2000, []),
        # A URL with a very long port.
        (
            "see https://x.y:" + "9" * 8000 + " z\n",
            ["README.md:1: URL Docusaurus cannot parse: 'https://x.y:" + "9" * 8000 + "'"],
        ),
        # Many void tags split over lines.
        ('<img\n src="a">\n' * 4000, []),
    ],
    ids=[
        "placeholder",
        "long-attribute-name",
        "repeated-equals",
        "unclosed-comments",
        "spans-and-admonitions",
        "long-port",
        "split-void-tags",
    ],
)
def test_find_mdx_unsafe_is_fast_on_long_lines(text, expected):
    """Long, broken lines fail quickly with path:line instead of stalling ingest."""
    start = time.perf_counter()
    assert find_mdx_unsafe(Path("README.md"), text) == expected
    assert time.perf_counter() - start < 1.0
