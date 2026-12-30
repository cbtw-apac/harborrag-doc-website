import pytest

from ingest.fences import INSIDE, OPENING, OUTSIDE, fence_kinds, in_code_block


def test_in_code_block_simple_and_unclosed():
    assert in_code_block(["a", "```py", "x", "```", "b"]) == [False, True, True, True, False]
    assert in_code_block(["```", "x"]) == [True, True]


def test_in_code_block_nested_and_mixed_fences():
    lines = ["````md", "```bash", "# x", "```", "````", "p", "~~~", "```", "~~~", "q"]

    assert in_code_block(lines) == [True] * 5 + [False] + [True] * 3 + [False]


def test_in_code_block_closing_fence_must_be_bare_and_long_enough():
    assert in_code_block(["````", "```", "```` x", "````", "z"]) == [True] * 4 + [False]


def test_in_code_block_inline_triple_backticks_is_prose():
    assert in_code_block(["```code``` in prose", "y"]) == [False, False]


def test_in_code_block_indented_fence_in_a_list_item():
    lines = ["- a", "", "    ```sh", "    <b>", "    ```", "- c"]

    assert in_code_block(lines) == [False, False, True, True, True, False]


def test_fence_kinds_marks_opening_fences():
    lines = ["```", "x", "```", "```", "y", "```", "z"]

    assert fence_kinds(lines) == [OPENING, INSIDE, INSIDE, OPENING, INSIDE, INSIDE, OUTSIDE]


def test_in_code_block_fence_in_a_blockquote_ends_with_it():
    lines = ["> ```", "> <b", "> ```", "> ```", "> x", "", "<b"]

    assert in_code_block(lines) == [True, True, True, True, True, False, False]


def test_in_code_block_quote_marker_inside_a_fence_is_code():
    lines = ["```", "> ```", "<b", "```"]

    assert in_code_block(lines) == [True, True, True, True]


def test_in_code_block_fence_on_a_list_marker_ends_with_its_item():
    lines = ["- ```", "  <b", "  ```", "- ```", "x <b"]

    assert in_code_block(lines) == [True, True, True, True, False]


def test_in_code_block_fence_on_a_list_marker_ends_at_a_blockquote():
    lines = ["- ```", "> \t<"]

    assert in_code_block(lines) == [True, False]


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        # Text goes on: "2024." cannot interrupt a paragraph, so there is no fence.
        (["Text", "2024. ```js", "      x"], [False, False, False]),
        (["> Text", "> 2024. ~~~"], [False, False]),
        (["1. a", "", "Text", "2. ```"], [False, False, False, False]),
        # An item: numbered 1, after a blank or a heading, in a list, or leaving a blockquote.
        (["Text", "1. ```js", "   x"], [False, True, True]),
        (["Text", "", "2024. ```js"], [False, False, True]),
        (["# Steps", "2. ```js"], [False, True]),
        (["1. a", "2. ```js", "   x"], [False, True, True]),
        (["1. a", "", "   b", "2. ```js"], [False, False, False, True]),
        (["> Text", "2. ```js"], [False, True]),
    ],
)
def test_in_code_block_fence_on_a_numbered_item(lines, expected):
    assert in_code_block(lines) == expected
