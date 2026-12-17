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
            ["README.md:1: unclosed '<details>' in paragraph"],
        ),
        (
            "<details><summary>A</summary>\nB\n</details>\n",
            ["README.md:1: unclosed '<details>' in paragraph"],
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
        ("x <span>a\n<b>\nc\n", ["README.md:1: unclosed '<span>' in paragraph"]),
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
        # "<...>" link destinations and autolinks are not tags.
        "See the [guide](<User Guide.md>) first.\n",
        "Mirror: <ftp://example.com/x> or <ssh://git@host>\n",
        # an opening tag wrapped across lines is one tag.
        'x <a\nhref="y">z</a>\n',
        '> x <span\n> class="k">a</span>\n',
        # a line of only inline code or a comment does not end a paragraph.
        "x <span>a\n`code`\nb</span>\n",
        "x <span>a\n<!-- note -->\nb</span>\n",
        # only items numbered 1 interrupt a paragraph; "2024." continues it.
        "Released <span>in\n2024. It</span> ships.\n",
        # Tables: tags closed within a row are fine.
        "| <span>a</span> | b |\n| --- | --- |\n| c | <b>d</b> |\n",
    ],
)
def test_find_mdx_unsafe_accepts_safe_prose(text):
    assert find_mdx_unsafe(Path("README.md"), text) == []
