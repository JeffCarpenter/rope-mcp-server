"""AST-based offset calculation for finding symbols in Python files."""

import ast
import io
import tokenize
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal


@dataclass
class SymbolInfo:
    """A symbol's name and character coordinates (``byte_offset`` is legacy)."""

    name: str
    type: Literal["class", "function", "variable"]
    line: int
    col_offset: int
    byte_offset: int


def _line_col_to_offset(content: str, line: int, col: int) -> int:
    """Convert a 1-based line and 0-based character column to a character offset.

    Args:
        content: File content
        line: 1-based line number
        col: 0-based column offset

    Returns:
        Character offset into the content
    """
    lines = content.split("\n")
    offset = sum(len(line) + 1 for line in lines[: line - 1])
    return offset + col


def _line_starts(content: str) -> list[int]:
    """Return the character offset at which each line starts."""
    starts = [0]
    for line in content.split("\n")[:-1]:
        starts.append(starts[-1] + len(line) + 1)
    return starts


_DefNode = ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef


def _definition_name_positions(content: str) -> dict[tuple[int, int], tuple[int, int]]:
    """Map AST definition starts to the name token's (line, character column).

    AST columns count UTF-8 bytes and AST names are NFKC-normalized. Token
    positions locate the original spelling, even after a line continuation.
    Call only after parsing the source so each definition has a name token.
    """
    lines = content.split("\n")
    positions = {}
    tokens = tokenize.generate_tokens(io.StringIO(content).readline)
    for token in tokens:
        if token.type != tokenize.NAME:
            continue
        start = token.start
        if token.string == "async":
            token = next(tokens)
        if token.type == tokenize.NAME and token.string in ("class", "def"):
            name = next(tokens)
            line, col = start
            utf8_col = len(lines[line - 1][:col].encode("utf-8"))
            positions[line, utf8_col] = name.start
    return positions


def _scope_definitions(node: ast.AST) -> Iterator[_DefNode]:
    """Find definitions in one scope, including control-flow suites."""
    pending = list(reversed(list(ast.iter_child_nodes(node))))
    while pending:
        child = pending.pop()
        if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            yield child
        else:
            pending.extend(reversed(list(ast.iter_child_nodes(child))))


def find_symbol_offset(
    content: str,
    symbol_name: str,
    symbol_type: Literal["class", "function", "any"] = "any",
    top_level_only: bool = False,
) -> int:
    """Find the character offset of a definition's name in Python source code.

    The offset points to the start of the symbol name (not the 'def'/'class' keyword).
    A direct module-level definition is preferred, but multiple definitions
    in that module scope are ambiguous (including control-flow suites).
    Otherwise a nested definition is only used when it is the unique match.
    Names are unqualified and compared using Python's NFKC normalization.

    Args:
        content: Python source code
        symbol_name: Name of the symbol to find
        symbol_type: Type filter - "class", "function", or "any"
        top_level_only: Only select direct module-body definitions

    Returns:
        Character offset pointing to the symbol name

    Raises:
        ValueError: If symbol not found or the name is ambiguous
    """
    tree = ast.parse(content)
    normalized_name = unicodedata.normalize("NFKC", symbol_name)
    starts = _line_starts(content)

    wanted: tuple[type, ...] = ()
    if symbol_type in ("class", "any"):
        wanted += (ast.ClassDef,)
    if symbol_type in ("function", "any"):
        wanted += (ast.FunctionDef, ast.AsyncFunctionDef)

    matches: list[_DefNode] = [
        node
        for node in tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and isinstance(node, wanted)
        and node.name == normalized_name
    ]
    if matches:
        # A conditional definition shares the module binding. A type filter
        # must not hide a redefinition as a different kind of definition.
        matches = [
            node for node in _scope_definitions(tree) if node.name == normalized_name
        ]
    elif not top_level_only:
        matches = [
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and isinstance(node, wanted)
            and node.name == normalized_name
        ]

    if len(matches) > 1:
        locations = ", ".join(f"line {node.lineno}" for node in matches)
        raise ValueError(f"Symbol '{symbol_name}' is ambiguous: defined at {locations}")
    if len(matches) == 1:
        node = matches[0]
        line, col = _definition_name_positions(content)[node.lineno, node.col_offset]
        return starts[line - 1] + col

    raise ValueError(f"Symbol '{symbol_name}' of type '{symbol_type}' not found")


def list_top_level_symbols(content: str) -> list[SymbolInfo]:
    """List all top-level symbols in Python source code.

    Returns classes, functions, and module-level variable assignments.

    Args:
        content: Python source code

    Returns:
        List of SymbolInfo objects
    """
    tree = ast.parse(content)
    lines = content.split("\n")
    starts = _line_starts(content)
    name_positions = _definition_name_positions(content)
    symbols = []

    def char_col(lineno: int, utf8_col: int) -> int:
        # ast col_offset values are UTF-8 byte offsets; convert to characters.
        return len(lines[lineno - 1].encode("utf-8")[:utf8_col].decode("utf-8"))

    def add_variable(target: ast.Name) -> None:
        col = char_col(target.lineno, target.col_offset)
        symbols.append(
            SymbolInfo(
                name=target.id,
                type="variable",
                line=target.lineno,
                col_offset=col,
                byte_offset=starts[target.lineno - 1] + col,
            )
        )

    for node in ast.iter_child_nodes(tree):
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            line, name_col = name_positions[node.lineno, node.col_offset]
            symbols.append(
                SymbolInfo(
                    name=node.name,
                    type="class" if isinstance(node, ast.ClassDef) else "function",
                    line=line,
                    col_offset=name_col,
                    byte_offset=starts[line - 1] + name_col,
                )
            )

        elif isinstance(node, ast.Assign):
            # Module-level variable assignments
            for target in node.targets:
                if isinstance(target, ast.Name):
                    add_variable(target)

        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            # Annotated assignments like: foo: int = 5
            add_variable(node.target)

    return symbols


def line_col_to_offset(content: str, line: int, col: int) -> int:
    """Public wrapper for line/column to offset conversion.

    Args:
        content: File content
        line: 1-based line number
        col: 0-based character column

    Returns:
        Character offset into the content

    Raises:
        ValueError: If the line or column is outside the content
    """
    lines = content.split("\n")
    if line < 1 or line > len(lines):
        raise ValueError(f"Line {line} is out of range (1-{len(lines)})")
    if col < 0 or col > len(lines[line - 1]):
        raise ValueError(
            f"Column {col} is out of range for line {line} (0-{len(lines[line - 1])})"
        )
    return _line_col_to_offset(content, line, col)
