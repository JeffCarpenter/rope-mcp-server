"""AST-based offset calculation for finding symbols in Python files."""

import ast
import io
import tokenize
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal


@dataclass
class SymbolInfo:
    """Information about a Python symbol."""

    name: str
    type: Literal["class", "function", "variable"]
    line: int
    col_offset: int
    byte_offset: int  # Legacy JSON field name; Rope uses character offsets.


_Definition = ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef


def _line_starts(lines: list[str]) -> list[int]:
    starts = [0]
    for line in lines[:-1]:
        starts.append(starts[-1] + len(line) + 1)
    return starts


def _definition_positions(
    content: str, lines: list[str]
) -> dict[tuple[int, int], tuple[int, int]]:
    """Map each definition's AST location to its name token's position."""
    tokens = tokenize.generate_tokens(io.StringIO(content).readline)
    positions = {}
    for token in tokens:
        if token.type != tokenize.NAME or token.string not in {"async", "class", "def"}:
            continue
        line, col = token.start
        if token.string == "async" and next(tokens).string != "def":
            continue
        ast_col = len(lines[line - 1][:col].encode("utf-8"))
        positions[line, ast_col] = next(tokens).start
    return positions


def find_symbol_offset(
    content: str,
    symbol_name: str,
    symbol_type: Literal["class", "function", "any"] = "any",
    top_level_only: bool = False,
) -> int:
    """Return the character offset of the name token in a definition.

    Prefer a unique top-level definition over nested definitions. Raise
    ValueError if there is no eligible definition or the match is ambiguous.
    """
    tree = ast.parse(content)
    wanted = {
        "any": (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef),
        "class": (ast.ClassDef,),
        "function": (ast.FunctionDef, ast.AsyncFunctionDef),
    }.get(symbol_type, ())

    def matching(nodes: Iterable[ast.AST]) -> list[_Definition]:
        return [
            node for node in nodes
            if isinstance(node, _Definition)
            and isinstance(node, wanted)
            and node.name == symbol_name
        ]

    matches = matching(tree.body)
    if not matches and not top_level_only:
        matches = matching(ast.walk(tree))
    if not matches:
        raise ValueError(f"Symbol '{symbol_name}' of type '{symbol_type}' not found")
    if len(matches) > 1:
        locations = ", ".join(f"line {node.lineno}" for node in matches)
        raise ValueError(f"Symbol '{symbol_name}' is ambiguous: defined at {locations}")

    node = matches[0]
    lines = content.split("\n")
    line, col = _definition_positions(content, lines)[node.lineno, node.col_offset]
    return _line_starts(lines)[line - 1] + col


def list_top_level_symbols(content: str) -> list[SymbolInfo]:
    """List classes, functions, and simple module-level assignments."""
    tree = ast.parse(content)
    lines = content.split("\n")
    starts = _line_starts(lines)
    definitions = _definition_positions(content, lines)
    symbols = []

    def add_variable(target: ast.Name) -> None:
        line = target.lineno
        # AST columns are measured in UTF-8 bytes; Rope uses characters.
        col = len(lines[line - 1].encode("utf-8")[:target.col_offset].decode("utf-8"))
        symbols.append(SymbolInfo(target.id, "variable", line, col, starts[line - 1] + col))

    for node in tree.body:
        if isinstance(node, _Definition):
            line, col = definitions[node.lineno, node.col_offset]
            kind = "class" if isinstance(node, ast.ClassDef) else "function"
            symbols.append(SymbolInfo(node.name, kind, line, col, starts[line - 1] + col))
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    add_variable(target)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            add_variable(node.target)

    return symbols


def find_assignment_offset(content: str, name: str, line: int) -> int:
    """Select a simple assignment that Rope can remove without deleting other code."""
    lines = content.split("\n")
    if not 1 <= line <= len(lines):
        raise ValueError(f"Line {line} is out of range")

    for node in ast.walk(ast.parse(content)):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target = node.target
        else:
            continue
        if node.lineno != line:
            continue
        if not isinstance(target, ast.Name) or target.id != name:
            continue
        prefix = lines[line - 1].encode("utf-8")[:node.col_offset].decode("utf-8")
        assert node.end_lineno is not None and node.end_col_offset is not None
        suffix = lines[node.end_lineno - 1].encode("utf-8")[node.end_col_offset:].decode("utf-8")
        suffix = suffix.partition("#")[0].strip()
        if prefix.strip() or suffix:
            raise ValueError("The assignment must be on its own logical line")
        col = len(lines[target.lineno - 1].encode("utf-8")[:target.col_offset].decode("utf-8"))
        return _line_starts(lines)[target.lineno - 1] + col
    raise ValueError(f"No simple assignment to '{name}' found on line {line}")


def line_col_to_offset(content: str, line: int, col: int) -> int:
    """Convert a 1-based line and a 0-based column to a character offset."""
    lines = content.split("\n")
    if line < 1 or line > len(lines):
        raise ValueError(f"Line {line} is out of range (1-{len(lines)})")
    if col < 0 or col > len(lines[line - 1]):
        raise ValueError(
            f"Column {col} is out of range for line {line} (0-{len(lines[line - 1])})"
        )
    return _line_starts(lines)[line - 1] + col
