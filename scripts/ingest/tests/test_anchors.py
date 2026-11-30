from ingest.anchors import heading_text, page_anchors, slugify


def test_slugify_matches_github_slugger():
    assert slugify("Policy and audit status") == "policy-and-audit-status"
    assert slugify("What's new in 2.0?") == "whats-new-in-20"
    assert slugify("harbor_rag_core / API") == "harbor_rag_core--api"
    assert slugify("Café déjà vu") == "café-déjà-vu"


def test_heading_text_strips_inline_markdown():
    assert heading_text("Use `harborrag` with [MCP](x.md) **now**") == "Use harborrag with MCP now"
    assert heading_text("<a id='x'></a>Install") == "Install"


def test_page_anchors_headings_duplicates_and_title():
    body = (
        "# Title\n\n"
        "## Usage\n\n"
        "```bash\n# not a heading\n```\n\n"
        "### Usage\n\n"
        "## Usage ##\n\n"
        "## Custom {#my-id}\n\n"
        '<a id="manual"></a>\n'
        "# Second H1\n"
    )

    assert page_anchors(body) == {
        "usage",
        "usage-1",
        "usage-2",
        "my-id",
        "manual",
        "second-h1",
    }


# --------------------------------------------------------------------------- mdast toString


def test_heading_text_keeps_placeholders_inside_code_spans():
    # Inside backticks "<model>" is literal text; outside it is a tag.
    assert heading_text("`harborrag chat <model>`") == "harborrag chat <model>"
    assert slugify(heading_text("`harborrag chat <model>`")) == "harborrag-chat-model"
    assert slugify(heading_text("Run `harborrag ingest <path> --dry-run`")) == (
        "run-harborrag-ingest-path---dry-run"
    )
    assert heading_text("Text <span>inside</span> tag") == "Text inside tag"


def test_heading_text_matches_mdast_to_string():
    # Expected ids taken from a real Docusaurus build of these headings.
    cases = {
        "Q&amp;A": "qa",
        "__Bold__ heading": "bold-heading",
        "Two  spaces": "two--spaces",
        "Link <https://example.com> here": "link-httpsexamplecom-here",
        "C++ & C#": "c--c",
        "*em* and _em_ and **strong**": "em-and-em-and-strong",
        "Escaped \\* star": "escaped--star",
        "snake_case_name": "snake_case_name",
    }
    for raw, expected in cases.items():
        assert slugify(heading_text(raw)) == expected, raw


def test_page_anchors_blockquote_heading():
    assert page_anchors("# T\n\n> ## Quoted heading\n") == {"quoted-heading"}


def test_page_anchors_nested_fences():
    body = (
        "# T\n\n"
        "````md\n"
        "```bash\n"
        "# Usage\n"
        "```\n"
        "````\n\n"
        "## Usage\n\n"
        "~~~text\n"
        "```\n"
        "## Not a heading\n"
        "~~~\n\n"
        "## After tilde fence\n"
    )

    # "# Usage" is inside the 4-backtick example and "```" cannot close "~~~".
    assert page_anchors(body) == {"usage", "after-tilde-fence"}
