"""Source-coordinate and ambiguity invariants, including generated Python names."""

import ast
import unicodedata

import pytest
from hypothesis import given
from hypothesis import strategies as st

from rope_mcp_server.offset import (
    find_symbol_offset,
    line_col_to_offset,
    list_top_level_symbols,
)

IDENTIFIERS = st.text(
    alphabet="abcxyz_éΩλЖ計算K𝑥℘", min_size=1, max_size=12
).map(lambda tail: "name_" + tail)
HEADERS = st.sampled_from(
    ["def ", "class ", "async def ", "async   def ", "def \\\n  ", "class \\\n  ", "async \\\n def \\\n  "]
)


@given(
    name=IDENTIFIERS,
    header=HEADERS,
    prefix=st.text(alphabet="abc éΩ計算🙂", max_size=30),
    newline=st.sampled_from(["\n", "\r\n"]),
)
def test_definition_and_inventory_offsets_point_at_original_spelling(
    name, header, prefix, newline
):
    prefix = f"# {prefix}\n"
    suffix = ":\n    pass\n" if header.startswith("class") else "():\n    pass\n"
    content = (prefix + header + name + suffix).replace("\n", newline)
    expected = len((prefix + header).replace("\n", newline))
    canonical_name = unicodedata.normalize("NFKC", name)

    assert find_symbol_offset(content, name) == expected
    assert find_symbol_offset(content, canonical_name) == expected
    symbol, = list_top_level_symbols(content)
    assert symbol.name == canonical_name
    assert symbol.byte_offset == expected
    assert content[symbol.byte_offset : symbol.byte_offset + len(name)] == name
    assert line_col_to_offset(content, symbol.line, symbol.col_offset) == expected


@given(name=IDENTIFIERS, count=st.integers(min_value=2, max_value=5))
def test_duplicate_module_definitions_are_always_ambiguous(name, count):
    content = (f"def {name}():\n    pass\n\n") * count
    for top_level_only in (False, True):
        with pytest.raises(ValueError, match="ambiguous"):
            find_symbol_offset(content, name, top_level_only=top_level_only)


@given(name=IDENTIFIERS)
def test_same_name_in_distinct_scope_preserves_module_preference(name):
    content = (
        f"class Container:\n    def {name}(self):\n        pass\n\n"
        f"def {name}():\n    pass\n"
    )
    expected = content.rindex("def ") + len("def ")
    assert find_symbol_offset(content, name) == expected
    assert find_symbol_offset(content, name, top_level_only=True) == expected


@given(name=IDENTIFIERS, prefix=st.text(alphabet="éΩ計算🙂", max_size=30))
def test_assignment_inventory_converts_ast_bytes_to_character_columns(name, prefix):
    content = f"{prefix!r}; {name}: int = 1\n"
    assignment = ast.parse(content).body[-1]
    assert isinstance(assignment, ast.AnnAssign)
    node = assignment.target
    expected = len(f"{prefix!r}; ")
    assert node.col_offset == len(content[:expected].encode("utf-8"))
    symbol, = list_top_level_symbols(content)
    assert symbol.col_offset == expected
    assert symbol.byte_offset == expected
    assert line_col_to_offset(content, symbol.line, symbol.col_offset) == expected


@pytest.mark.parametrize("name", ["K", "𝑥", "cafe\u0301", "℘x", "a\u20d7"])
def test_normalized_names_do_not_select_parameters_or_bases(name):
    normalized = unicodedata.normalize("NFKC", name)
    for content, expected in (
        (f"def {name}({normalized}):\n    pass\n", 4),
        (f"class {name}({normalized}):\n    pass\n", 6),
    ):
        assert find_symbol_offset(content, name) == expected
        assert find_symbol_offset(content, normalized) == expected
        symbol, = list_top_level_symbols(content)
        assert symbol.byte_offset == expected


@pytest.mark.parametrize("header", ["def ", "class ", "async   def ", "def \\\n  "])
@pytest.mark.parametrize("name", ["f", "s", "café"])
def test_short_names_and_decorators_select_definition_tokens(header, name):
    suffix = ":\n    pass\n" if header.startswith("class") else "():\n    pass\n"
    prefix = f"@decorate('{name}')\n"
    content = prefix + header + name + suffix
    assert find_symbol_offset(content, name) == len(prefix + header)


@pytest.mark.parametrize("kind", ["function", "class", "any"])
def test_type_filter_cannot_hide_module_redefinition(kind):
    content = "def same():\n    pass\nclass same:\n    pass\n"
    with pytest.raises(ValueError, match="ambiguous"):
        find_symbol_offset(content, "same", symbol_type=kind)


def test_normalization_equivalent_definitions_are_ambiguous():
    content = "def K():\n    pass\ndef K():\n    pass\n"
    with pytest.raises(ValueError, match="ambiguous"):
        find_symbol_offset(content, "K")


def test_module_scope_scan_does_not_recurse_through_deep_expressions():
    content = "def target():\n    return 1\nvalue = " + "+".join(["0"] * 1200)
    assert find_symbol_offset(content, "target") == 4


@pytest.mark.parametrize("symbol_type", ["class", "function", "any"])
def test_missing_and_qualified_names_do_not_fall_back_to_leaf(symbol_type):
    content = "class Container:\n    def target(self):\n        pass\n"
    with pytest.raises(ValueError, match="not found"):
        find_symbol_offset(content, "Container.target", symbol_type=symbol_type)


@given(
    lines=st.lists(st.text(alphabet="abc éΩ計算🙂", max_size=30), min_size=1, max_size=8),
    data=st.data(),
)
def test_line_column_offsets_count_characters(lines, data):
    line = data.draw(st.integers(min_value=1, max_value=len(lines)))
    col = data.draw(st.integers(min_value=0, max_value=len(lines[line - 1])))
    content = "\n".join(lines)
    expected = len("\n".join(lines[:line - 1])) + (line > 1) + col
    assert line_col_to_offset(content, line, col) == expected
