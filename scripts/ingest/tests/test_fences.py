from ingest.fences import in_code_block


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
