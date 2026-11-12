"""AST-based offset calculation for finding symbols in Python files."""

import ast
from dataclasses import dataclass
from typing import List, Literal


@dataclass
class SymbolInfo:
    """Information about a Python symbol."""

    name: str
    type: Literal["class", "function", "variable"]
    line: int
    col_offset: int
    byte_offset: int


def _line_col_to_offset(content: str, line: int, col: int) -> int:
    """Convert 1-based line and 0-based column to byte offset.

    Args:
        content: File content
        line: 1-based line number
        col: 0-based column offset

    Returns:
        Byte offset into the content
    """
    lines = content.split("\n")
    offset = sum(len(line) + 1 for line in lines[: line - 1])
    return offset + col


def _line_starts(content: str) -> List[int]:
    """Return the character offset at which each line starts."""
    starts = [0]
    for line in content.split("\n")[:-1]:
        starts.append(starts[-1] + len(line) + 1)
    return starts


_DefNode = ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef


def _def_name_col(lines: List[str], node: _DefNode) -> int:
    """Return the 0-based column of a class/def name on its definition line.

    The search starts after the 'class'/'def'/'async def' keyword so that short
    names (e.g. ``f`` or ``s``) are not matched inside the keyword itself.
    """
    if isinstance(node, ast.ClassDef):
        keyword = "class"
    elif isinstance(node, ast.AsyncFunctionDef):
        keyword = "async def"
    else:
        keyword = "def"
    line_content = lines[node.lineno - 1]
    keyword_col = line_content.find(keyword.split()[0], node.col_offset)
    search_from = (keyword_col if keyword_col != -1 else node.col_offset) + len(keyword)
    name_col = line_content.find(node.name, search_from)
    if name_col == -1:
        name_col = node.col_offset + len(keyword) + 1
    return name_col


def find_symbol_offset(
    content: str,
    symbol_name: str,
    symbol_type: Literal["class", "function", "any"] = "any",
    top_level_only: bool = False,
) -> int:
    """Find the byte offset of a symbol in Python source code.

    The offset points to the start of the symbol name (not the 'def'/'class' keyword).
    A top-level definition is preferred. A nested definition (e.g. a method) is
    only used when it is the unique match.

    Args:
        content: Python source code
        symbol_name: Name of the symbol to find
        symbol_type: Type filter - "class", "function", or "any"
        top_level_only: Only consider module-level definitions

    Returns:
        Byte offset pointing to the symbol name

    Raises:
        ValueError: If symbol not found or the name is ambiguous
    """
    tree = ast.parse(content)
    lines = content.split("\n")
    starts = _line_starts(content)

    wanted: tuple[type, ...] = ()
    if symbol_type in ("class", "any"):
        wanted += (ast.ClassDef,)
    if symbol_type in ("function", "any"):
        wanted += (ast.FunctionDef, ast.AsyncFunctionDef)

    def offset_of(node: _DefNode) -> int:
        return starts[node.lineno - 1] + _def_name_col(lines, node)

    for node in ast.iter_child_nodes(tree):
        if isinstance(node, wanted) and node.name == symbol_name:
            return offset_of(node)

    if not top_level_only:
        nested = [
            node
            for node in ast.walk(tree)
            if isinstance(node, wanted) and node.name == symbol_name
        ]
        if len(nested) == 1:
            return offset_of(nested[0])
        if len(nested) > 1:
            locations = ", ".join(f"line {n.lineno}" for n in nested)
            raise ValueError(
                f"Symbol '{symbol_name}' is ambiguous: defined at {locations}"
            )

    raise ValueError(f"Symbol '{symbol_name}' of type '{symbol_type}' not found")


def list_top_level_symbols(content: str) -> List[SymbolInfo]:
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
            name_col = _def_name_col(lines, node)
            symbols.append(
                SymbolInfo(
                    name=node.name,
                    type="class" if isinstance(node, ast.ClassDef) else "function",
                    line=node.lineno,
                    col_offset=name_col,
                    byte_offset=starts[node.lineno - 1] + name_col,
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
        col: 0-based column offset

    Returns:
        Byte offset into the content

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
