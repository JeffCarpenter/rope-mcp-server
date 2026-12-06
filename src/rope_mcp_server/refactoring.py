"""Core refactoring functions (without MCP decorators)."""

import ast
import io
import json
import os
import re
import shutil
import tokenize
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict
from functools import wraps
from pathlib import Path

from rope.base.exceptions import RefactoringError
from rope.base.project import Project
from rope.base.resources import Resource
from rope.refactor.extract import ExtractMethod
from rope.refactor.inline import InlineVariable
from rope.refactor.move import MoveModule, create_move
from rope.refactor.rename import Rename

from .offset import find_symbol_offset, line_col_to_offset, list_top_level_symbols
from .rope_utils import (
    close_project,
    create_file_if_not_exists,
    get_changed_files,
    get_project,
    get_resource,
    path_in_project,
)


def _json_errors[**P](func: Callable[P, str]) -> Callable[P, str]:
    """Report a refactoring tool's exceptions as a JSON failure result.

    RefactoringError means Rope refused the change; ValueError means bad input
    and its message is shown as is. Anything else is reported as unexpected.
    """

    @wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> str:
        try:
            return func(*args, **kwargs)
        except RefactoringError as e:
            return json.dumps({"success": False, "error": f"Refactoring error: {e}"})
        except ValueError as e:
            return json.dumps({"success": False, "error": str(e)})
        except Exception as e:  # noqa: BLE001 - Preserve the tool's JSON error contract.
            return json.dumps({"success": False, "error": f"Unexpected error: {e}"})

    return wrapper


def _project_rel(project_path: str, path: str) -> str:
    """Return path relative to the project with "/" separators.

    The project root itself is "". Raises ValueError if the path lies outside
    the project.
    """
    _, rel = path_in_project(project_path, path)
    return "" if rel == "." else rel.replace(os.sep, "/")


def _path_to_import(path: str) -> str:
    """Convert a relative file/folder path to a dotted import path.

    "app/views/foo_extra.py" -> "app.views.foo_extra"; "app/views/foo/" -> "app.views.foo"
    """
    normalized = path.replace("\\", "/").strip("/").removesuffix(".py")
    return normalized.replace("/", ".")


def _iter_project_python_files(project_root: Path) -> Iterator[Path]:
    """Yield .py files under project_root, skipping hidden dirs and __pycache__."""
    for dirpath, dirnames, filenames in os.walk(project_root):
        dirnames[:] = [
            d for d in dirnames if not d.startswith(".") and d != "__pycache__"
        ]
        for filename in filenames:
            if filename.endswith(".py"):
                yield Path(dirpath) / filename


def _import_regex(dotted: str, allow_submodules: bool) -> re.Pattern[str]:
    """Match `from X`/`import X` statements for exactly the module X.

    With allow_submodules, `X.sub` also matches; otherwise only X itself.
    """
    tail = r"(?![\w])" if allow_submodules else r"(?![\w.])"
    return re.compile(rf"^\s*(?:from|import)\s+{re.escape(dotted)}{tail}", re.MULTILINE)


def _find_conflicting_files(
    project_path: str,
    module_path: str,
    dest_folder: str,
) -> list[tuple[str, str]]:
    """Find files that import from BOTH the dest package AND the module being moved.

    These files cause Rope to crash with a syntax error during move operations.

    Args:
        project_path: Root directory of the project
        module_path: Path to module being moved (e.g., "app/views/foo_extra.py")
        dest_folder: Destination folder (e.g., "app/views/foo")

    Returns:
        List of (file_path, content) tuples for conflicting files
    """
    project_root = Path(project_path)
    module_rel = Path(module_path)

    # Whole-name matches only: "app.views.foo" must not match "app.views.foo_extra"
    dest_pattern = _import_regex(_path_to_import(dest_folder), allow_submodules=True)
    module_pattern = _import_regex(_path_to_import(module_path), allow_submodules=False)

    conflicting_files = []

    for py_file in _iter_project_python_files(project_root):
        rel = py_file.relative_to(project_root)
        # Skip the module being moved itself
        if rel == module_rel:
            continue

        try:
            content = py_file.read_text()
        except (OSError, UnicodeDecodeError):
            continue

        if dest_pattern.search(content) and module_pattern.search(content):
            conflicting_files.append((str(rel), content))

    return conflicting_files


@contextmanager
def _hide_conflicting_files(
    project_path: str,
    conflicting_files: list[tuple[str, str]],
) -> Iterator[list[str]]:
    """Temporarily hide files that cause Rope to crash.

    Renames files to .py._rope_hidden, yields control, then restores them.

    Args:
        project_path: Root directory of the project
        conflicting_files: List of (file_path, content) tuples

    Yields:
        List of hidden file paths (relative)
    """
    project_root = Path(project_path)
    hidden_suffix = "._rope_hidden"
    hidden_paths = []

    try:
        # Hide the files
        for rel_path, _ in conflicting_files:
            original = project_root / rel_path
            hidden = project_root / (rel_path + hidden_suffix)
            if original.exists():
                original.rename(hidden)
                hidden_paths.append(rel_path)

        yield hidden_paths

    finally:
        # Restore the files
        for rel_path in hidden_paths:
            hidden = project_root / (rel_path + hidden_suffix)
            original = project_root / rel_path
            if hidden.exists():
                hidden.rename(original)


def _relative_import_rewrites(
    file_rel_path: str,
    module_path: str,
    dest_folder: str,
    new_name: str,
) -> dict[str, str]:
    """Map old relative module references to new ones for one importing file.

    Only rewrites references whose meaning is known from the file's location:
    files inside the destination package and files beside the original module.
    """
    old_name = Path(module_path).stem
    file_pkg = _path_to_import(os.path.dirname(file_rel_path))
    dest_pkg = _path_to_import(dest_folder)
    module_pkg = _path_to_import(os.path.dirname(module_path))

    rewrites: dict[str, str] = {}
    if file_pkg == dest_pkg:
        rewrites[f".{old_name}"] = f".{new_name}"
        if module_pkg == dest_pkg.rpartition(".")[0]:
            rewrites[f"..{old_name}"] = f".{new_name}"
    elif file_pkg == module_pkg:
        prefix = f"{module_pkg}." if module_pkg else ""
        if dest_pkg.startswith(prefix) and dest_pkg != module_pkg:
            rewrites[f".{old_name}"] = f".{dest_pkg[len(prefix):]}.{new_name}"
    return rewrites


def _fix_imports_in_file(
    file_path: Path,
    old_import: str,
    new_import: str,
    relative_rewrites: dict[str, str] | None = None,
) -> bool:
    """Fix imports in a single file after move operation.

    Handles both absolute and relative imports. Read/write errors propagate.

    Args:
        file_path: Path to the file to fix
        old_import: Old import path (e.g., "app.views.foo_extra")
        new_import: New import path (e.g., "app.views.foo.extra")
        relative_rewrites: Old-to-new relative module references
            (e.g., {".foo_extra": ".extra"}), see _relative_import_rewrites

    Returns:
        True if file was modified, False otherwise
    """
    content = file_path.read_text()
    original_content = content

    # Fix absolute imports, matching the whole module name only
    # "from app.views.foo_extra import X" -> "from app.views.foo.extra import X"
    # "import app.views.foo_extra" -> "import app.views.foo.extra"
    content = re.sub(
        rf"\b(from|import)(\s+){re.escape(old_import)}(?![\w.])",
        lambda m: f"{m.group(1)}{m.group(2)}{new_import}",
        content,
    )
    # Fix qualified uses after "import app.views.foo_extra", e.g. app.views.foo_extra.X
    content = re.sub(
        rf"(?<![\w.]){re.escape(old_import)}(?=\.\w)",
        lambda m: new_import,
        content,
    )

    # Fix relative imports, e.g. "from .foo_extra import X" -> "from .extra import X"
    for old_rel, new_rel in (relative_rewrites or {}).items():
        def replace_relative(match: re.Match[str], replacement: str = new_rel) -> str:
            return f"from{match.group(1)}{replacement}"

        content = re.sub(
            rf"\bfrom(\s+){re.escape(old_rel)}(?=\s+import\b)",
            replace_relative,
            content,
        )

    if content != original_content:
        file_path.write_text(content)
        return True
    return False


def list_symbols(project_path: str, file_path: str) -> str:
    """List all top-level symbols in a Python file.

    Args:
        project_path: Root directory of the Python project
        file_path: File path relative to project_path

    Returns:
        JSON with symbols: [{"name": "Foo", "type": "class", "line": 5, "byte_offset": 42}, ...]
        Offsets and columns count characters; byte_offset is a legacy field name.
    """
    try:
        project = get_project(project_path)
        resource = get_resource(project, file_path)
        content = resource.read()

        symbols = list_top_level_symbols(content)
        return json.dumps(
            {"success": True, "symbols": [asdict(s) for s in symbols]},
            indent=2,
        )
    except Exception as e:  # noqa: BLE001 - Preserve the tool's JSON error contract.
        return json.dumps({"success": False, "error": str(e)})


def _validate_rope_selection(
    project: Project, selected_resource: Resource, symbol_name: str
) -> None:
    """Refuse spellings and source positions Rope can confuse or silently miss.

    Rope 1.14 uses alphanumeric/underscore word boundaries, rather than
    Python's identifier rules, and does not normalize NFKC-equivalent names.
    Check project NAME tokens because either problem can occur in references
    outside the selected file. Also guard literal prefixes and f-string
    positions that Rope miscalculates using line-relative UTF-8 AST columns.
    """
    name = unicodedata.normalize("NFKC", symbol_name)
    if not all(char.isalnum() or char == "_" for char in name):
        raise ValueError(f"Rope cannot safely refactor Unicode identifier '{symbol_name}'")
    word = re.compile(rf"\b{re.escape(name)}\b")
    resources = {selected_resource, *project.get_python_files()}
    for resource in sorted(resources, key=lambda item: item.path):
        content = resource.read()
        lines = content.split("\n")
        fstrings: list[tuple[int, int]] = []
        tokens = tokenize.generate_tokens(io.StringIO(content).readline)
        for token in tokens:
            if token.type == tokenize.FSTRING_START:
                fstrings.append(token.start)
            elif token.type == tokenize.FSTRING_END:
                fstrings.pop()
            if token.type in (tokenize.STRING, tokenize.FSTRING_START):
                prefix = re.split("[\"']", token.string, maxsplit=1)[0]
                if prefix == name:
                    raise ValueError(
                        f"Rope cannot safely refactor '{symbol_name}': matching "
                        f"string prefix at {resource.path}:{token.start[0]}"
                    )
            if token.type != tokenize.NAME:
                continue
            if token.string == name:
                if fstrings:
                    line, col = fstrings[0]
                    if (
                        line != token.end[0]
                        or not lines[line - 1][col : token.end[1]].isascii()
                    ):
                        raise ValueError(
                            f"Rope cannot safely refactor '{symbol_name}' in a "
                            f"Unicode or multiline f-string at {resource.path}:{line}"
                        )
                continue
            if (
                unicodedata.normalize("NFKC", token.string) == name
                or word.search(token.string)
            ):
                raise ValueError(
                    f"Rope cannot safely refactor '{symbol_name}': identifier "
                    f"'{token.string}' at {resource.path}:{token.start[0]} "
                    "has an incompatible Unicode spelling"
                )


@_json_errors
def move_symbol(
    project_path: str,
    source_file: str,
    symbol_name: str,
    dest_file: str,
) -> str:
    """Move a class or function to another file.

    Updates all imports across the project automatically.

    Args:
        project_path: Root directory of the Python project
        source_file: Source file path relative to project_path
        symbol_name: Unqualified name of a unique direct module-body definition
        dest_file: Destination file path (created if doesn't exist)

    Returns:
        JSON with success status and list of changed files
    """
    project = get_project(project_path)
    resource = get_resource(project, source_file)
    content = resource.read()

    # Find symbol offset (top-level only: a method would yield a MoveMethod)
    offset = find_symbol_offset(content, symbol_name, top_level_only=True)
    _validate_rope_selection(project, resource, symbol_name)

    # Resolve the move before creating a destination; Rope may refuse the target.
    mover = create_move(project, resource, offset)

    # Create destination file if it doesn't exist
    dest_resource = create_file_if_not_exists(project, dest_file)

    # Perform the move
    changes = mover.get_changes(dest_resource)
    project.do(changes)

    changed_files = get_changed_files(changes)
    return json.dumps(
        {"success": True, "changed_files": changed_files},
        indent=2,
    )


@_json_errors
def rename_symbol(
    project_path: str,
    file_path: str,
    symbol_name: str,
    new_name: str,
) -> str:
    """Rename a symbol including all references and imports across the project.

    Args:
        project_path: Root directory of the Python project
        file_path: File containing the symbol (relative to project_path)
        symbol_name: Unqualified definition name; ambiguous matches are rejected
        new_name: New name for the symbol

    Returns:
        JSON with success status and list of changed files
    """
    project = get_project(project_path)
    resource = get_resource(project, file_path)
    content = resource.read()

    # Find symbol offset
    offset = find_symbol_offset(content, symbol_name)
    _validate_rope_selection(project, resource, symbol_name)

    # Perform the rename
    renamer = Rename(project, resource, offset)
    changes = renamer.get_changes(new_name)
    project.do(changes)

    changed_files = get_changed_files(changes)
    return json.dumps(
        {"success": True, "changed_files": changed_files},
        indent=2,
    )


@_json_errors
def extract_method(
    project_path: str,
    file_path: str,
    start_line: int,
    start_col: int,
    end_line: int,
    end_col: int,
    new_name: str,
) -> str:
    """Extract a code region as a new method.

    Args:
        project_path: Root directory of the Python project
        file_path: File path relative to project_path
        start_line: Start line (1-based)
        start_col: Start column (0-based)
        end_line: End line (1-based)
        end_col: End column (0-based)
        new_name: Name for the extracted method

    Returns:
        JSON with success status and list of changed files
    """
    project = get_project(project_path)
    resource = get_resource(project, file_path)
    content = resource.read()

    # Convert line/col to character offsets for Rope
    start_offset = line_col_to_offset(content, start_line, start_col)
    end_offset = line_col_to_offset(content, end_line, end_col)

    # Perform extraction
    extractor = ExtractMethod(project, resource, start_offset, end_offset)
    changes = extractor.get_changes(new_name)
    project.do(changes)

    changed_files = get_changed_files(changes)
    return json.dumps(
        {"success": True, "changed_files": changed_files},
        indent=2,
    )


@_json_errors
def inline_variable(
    project_path: str,
    file_path: str,
    variable_name: str,
    line: int,
) -> str:
    """Inline a variable at all usage sites.

    Args:
        project_path: Root directory of the Python project
        file_path: File path relative to project_path
        variable_name: Name of the variable to inline
        line: Line number where variable is defined (1-based)

    Returns:
        JSON with success status and list of changed files
    """
    project = get_project(project_path)
    resource = get_resource(project, file_path)
    content = resource.read()

    # Find the variable on the specified line
    lines = content.split("\n")
    if line < 1 or line > len(lines):
        raise ValueError(f"Line {line} is out of range")

    line_content = lines[line - 1]
    match = re.search(rf"(?<![\w.]){re.escape(variable_name)}(?!\w)", line_content)
    if match is None:
        raise ValueError(f"Variable '{variable_name}' not found on line {line}")
    col = match.start()

    offset = line_col_to_offset(content, line, col)

    # Perform inlining
    inliner = InlineVariable(project, resource, offset)
    changes = inliner.get_changes()
    project.do(changes)

    changed_files = get_changed_files(changes)
    return json.dumps(
        {"success": True, "changed_files": changed_files},
        indent=2,
    )


@_json_errors
def move_module(
    project_path: str,
    module_path: str,
    dest_folder: str,
) -> str:
    """Move a module or package to another folder.

    Updates all imports across the project automatically.

    Args:
        project_path: Root directory of the Python project
        module_path: Path to module file or package folder (relative to project_path)
        dest_folder: Destination folder path (relative to project_path)

    Returns:
        JSON with success status and list of changed files
    """
    project = get_project(project_path)
    resource = get_resource(project, module_path)

    # Get destination folder resource
    dest_resource = get_resource(project, dest_folder)

    # Perform the move
    mover = MoveModule(project, resource)
    changes = mover.get_changes(dest_resource)
    project.do(changes)

    changed_files = get_changed_files(changes)
    return json.dumps(
        {"success": True, "changed_files": changed_files},
        indent=2,
    )


@_json_errors
def move_and_rename_module(
    project_path: str,
    module_path: str,
    dest_folder: str,
    new_name: str | None = None,
) -> str:
    """Move a module to a folder and optionally rename it.

    This is a two-step operation:
    1. Move module to destination folder
    2. Rename the module (if new_name provided or auto-detected)

    Auto-detection: If module is `foo_bar.py` and dest is `foo/`,
    it will automatically strip the `foo_` prefix → `foo/bar.py`

    Includes workaround for Rope bug: Files that import from BOTH the destination
    package AND the module being moved are temporarily hidden during the move,
    then their imports are fixed manually.

    Example:
        move_and_rename_module(
            "views/service_contractor_extra.py",
            "views/service_contractor/",
            new_name="extra"  # or None for auto-detect
        )
        Result: views/service_contractor/extra.py

    Args:
        project_path: Root directory of the Python project
        module_path: Path to module file (relative to project_path)
        dest_folder: Destination folder path (relative to project_path)
        new_name: New name for the module (without .py), or None to auto-detect

    Returns:
        JSON with success status and list of changed files
    """
    if not module_path.endswith('.py'):
        raise ValueError(f"module_path must be a .py file, got: {module_path}")

    # Refuse paths outside the project before hiding any files
    module_path = _project_rel(project_path, module_path)
    dest_folder = _project_rel(project_path, dest_folder)

    module_name = os.path.basename(module_path)[:-3]  # Remove .py
    dest_folder_name = os.path.basename(dest_folder.rstrip('/'))

    # Auto-detect new name by stripping destination folder prefix
    if new_name is None:
        prefix = f"{dest_folder_name}_"
        if module_name.startswith(prefix):
            new_name = module_name[len(prefix):]
        else:
            new_name = module_name  # No rename needed

    # Calculate import paths for later fixing
    old_import = _path_to_import(module_path)

    final_module_path = os.path.join(dest_folder, f"{new_name}.py")
    new_import = _path_to_import(final_module_path)

    # Find files that would cause Rope to crash
    conflicting_files = _find_conflicting_files(project_path, module_path, dest_folder)
    manually_fixed_files = []

    # Hide conflicting files, do the move, then restore and fix
    with _hide_conflicting_files(project_path, conflicting_files):
        # Need to get project AFTER hiding files so Rope doesn't see them
        project = get_project(project_path)

        # Step 1: Move module to destination
        resource = get_resource(project, module_path)
        dest_resource = get_resource(project, dest_folder)

        mover = MoveModule(project, resource)
        move_changes = mover.get_changes(dest_resource)
        project.do(move_changes)

        all_changed_files = set(get_changed_files(move_changes))

        # Step 2: Rename if needed
        moved_module_path = os.path.join(dest_folder, f"{module_name}.py")

        if module_name != new_name:
            moved_resource = get_resource(project, moved_module_path)
            renamer = Rename(project, moved_resource, None)
            rename_changes = renamer.get_changes(new_name)
            project.do(rename_changes)

            all_changed_files.update(get_changed_files(rename_changes))
            # Update the path in changed files
            all_changed_files.discard(moved_module_path)
            all_changed_files.add(final_module_path)

    # After context manager exits, files are restored.
    # Now fix imports in the previously hidden files.
    unfixed_files = []
    for rel_path, _ in conflicting_files:
        file_path = Path(project_path) / rel_path
        rewrites = _relative_import_rewrites(rel_path, module_path, dest_folder, new_name)
        try:
            fixed = _fix_imports_in_file(file_path, old_import, new_import, rewrites)
        except (OSError, UnicodeDecodeError) as e:
            unfixed_files.append(f"{rel_path}: {e}")
            continue
        if fixed:
            manually_fixed_files.append(rel_path)
            all_changed_files.add(rel_path)

    # Remove old module path from changed files
    all_changed_files.discard(module_path)

    result = {
        "success": True,
        "changed_files": sorted(all_changed_files),
        "new_path": final_module_path,
    }

    if unfixed_files:
        result["unfixed_files"] = unfixed_files
    if manually_fixed_files:
        result["manually_fixed_files"] = manually_fixed_files
        result["note"] = (
            "Some files had conflicting imports and were fixed manually. "
            "Please verify the imports are correct."
        )

    return json.dumps(result, indent=2)


def _deepen_relative_imports(source: str) -> str:
    """Add one leading dot to every relative import in source.

    Needed when a module `pkg/foo.py` becomes `pkg/foo/__init__.py`: its package
    changes from `pkg` to `pkg.foo`, so `from .bar import X` must become
    `from ..bar import X` to keep pointing at `pkg.bar`.
    """
    tree = ast.parse(source)
    lines = source.split("\n")
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level > 0:
            line = lines[node.lineno - 1]
            # ast col_offset is a UTF-8 byte offset; convert to characters.
            col = len(line.encode("utf-8")[: node.col_offset].decode("utf-8"))
            lines[node.lineno - 1] = line[:col] + re.sub(
                r"^from(\s+)\.", r"from\1..", line[col:], count=1
            )
    return "\n".join(lines)


def convert_module_to_init(
    project_path: str,
    module_path: str,
) -> str:
    """Convert a module file into a package by moving it to __init__.py.

    Transforms `foo.py` into `foo/__init__.py`. Imports of the module stay the
    same; relative imports inside the module gain one leading dot so they keep
    resolving against the original package.

    Example:
        `views/customer_order.py` becomes `views/customer_order/__init__.py`
        Import `from views.customer_order import X` stays unchanged.

    This is the recommended way to convert a module to a package when you
    want to later split it into multiple files.

    Args:
        project_path: Root directory of the Python project
        module_path: Path to module file (relative to project_path), e.g. "app/views/foo.py"

    Returns:
        JSON with success status and new path
    """
    try:
        # Parse module path
        if not module_path.endswith('.py'):
            raise ValueError(f"module_path must be a .py file, got: {module_path}")

        # Never touch files outside the project (absolute paths, "..", symlinks)
        full_module, rel_module = path_in_project(project_path, module_path)
        module_dir = os.path.dirname(rel_module)
        module_name = os.path.basename(rel_module)[:-3]  # Remove .py

        # Full paths
        full_module_path = str(full_module)
        pkg_dir = str(full_module.parent / module_name)
        init_path = os.path.join(pkg_dir, "__init__.py")

        # Check source exists
        if not os.path.exists(full_module_path):
            raise ValueError(f"Module '{module_path}' does not exist")

        # Check target dir doesn't exist
        if os.path.exists(pkg_dir):
            raise ValueError(
                f"Directory '{module_name}' already exists. "
                "Remove it first or use a clean state."
            )

        with open(full_module_path, encoding="utf-8") as f:
            source = f.read()
        new_source = _deepen_relative_imports(source)

        # Create package directory
        os.makedirs(pkg_dir)

        # Move module to __init__.py
        try:
            shutil.move(full_module_path, init_path)
        except OSError:
            shutil.rmtree(pkg_dir, ignore_errors=True)
            raise
        if new_source != source:
            with open(init_path, "w", encoding="utf-8") as f:
                f.write(new_source)

        # Calculate relative paths for output
        rel_pkg_dir = os.path.join(module_dir, module_name) if module_dir else module_name
        rel_init_path = os.path.join(rel_pkg_dir, "__init__.py")

        return json.dumps(
            {
                "success": True,
                "new_path": rel_init_path,
                "package_dir": rel_pkg_dir,
                "message": (
                    f"Moved {module_path} to {rel_init_path}. "
                    + (
                        "Relative imports inside the module were adjusted."
                        if new_source != source
                        else "No import changes needed!"
                    )
                ),
            },
            indent=2,
        )
    except Exception as e:  # noqa: BLE001 - Preserve the tool's JSON error contract.
        return json.dumps({"success": False, "error": str(e)})


@_json_errors
def convert_module_to_package(
    project_path: str,
    module_path: str,
) -> str:
    """Convert a module file into a package with the same name.

    Transforms `foo.py` into `foo/foo.py` while updating all imports project-wide.

    Example:
        `views/service_contractor.py` becomes `views/service_contractor/service_contractor.py`
        All imports like `from views.service_contractor import X`
        become `from views.service_contractor.service_contractor import X`

    This is a two-step process using Rope:
    1. Move module to a temporary package (different name to trigger import updates)
    2. Rename the temporary package to the original module name

    Args:
        project_path: Root directory of the Python project
        module_path: Path to module file (relative to project_path), e.g. "app/views/foo.py"

    Returns:
        JSON with success status and list of changed files
    """
    project = get_project(project_path)

    # Parse module path
    if not module_path.endswith('.py'):
        raise ValueError(f"module_path must be a .py file, got: {module_path}")

    # Refuse paths outside the project before creating anything
    module_path = _project_rel(project_path, module_path)

    module_dir = os.path.dirname(module_path)
    module_name = os.path.basename(module_path)[:-3]  # Remove .py

    # Temporary package name (must be different to trigger import updates)
    temp_pkg_name = f"{module_name}__rope_tmp_pkg__"
    temp_pkg_path = os.path.join(module_dir, temp_pkg_name) if module_dir else temp_pkg_name

    # Final package path
    final_pkg_path = os.path.join(module_dir, module_name) if module_dir else module_name

    # Check if target directory already exists
    full_final_path = os.path.join(project_path, final_pkg_path)
    if os.path.exists(full_final_path):
        raise ValueError(
            f"Directory '{final_pkg_path}' already exists. "
            "Remove it first or use a clean state."
        )

    module_resource = get_resource(project, module_path)

    # Step 1: Create temporary package
    project.root.create_folder(temp_pkg_path)
    moved = False
    try:
        temp_pkg_resource = project.get_resource(temp_pkg_path)
        temp_pkg_resource.create_file('__init__.py')

        # Step 2: Move module to temporary package
        mover = MoveModule(project, module_resource)
        move_changes = mover.get_changes(temp_pkg_resource)
        project.do(move_changes)
        moved = True

        # Step 3: Rename temporary package to final name
        temp_pkg_resource = project.get_resource(temp_pkg_path)
        renamer = Rename(project, temp_pkg_resource, None)
        rename_changes = renamer.get_changes(module_name)
        project.do(rename_changes)
    except Exception:
        # Roll back so the project is not left with a half-done conversion
        if moved:
            project.history.undo()
        if project.root.has_child(temp_pkg_path):
            project.get_resource(temp_pkg_path).remove()
        raise

    all_changed_files = set(get_changed_files(move_changes))

    all_changed_files.update(get_changed_files(rename_changes))

    # Update paths in changed_files to reflect final state
    # (a set: the temp and final package paths collapse to the same entry)
    final_changed_files = {
        f.replace(temp_pkg_name, module_name) for f in all_changed_files
    }
    # Remove the old module.py if it's in the list (it was moved)
    final_changed_files.discard(module_path)

    # Add the final module location
    final_module_path = os.path.join(final_pkg_path, f"{module_name}.py")
    final_changed_files.add(final_module_path)

    # Search for string references that may need manual fixing
    # (e.g., mock.patch, lazy imports, etc.). Matches quoted strings that
    # start with the old dotted path but not the new one ("pkg.foo.foo").
    old_import_path = _path_to_import(module_path)
    string_ref = re.compile(
        rf"""["']{re.escape(old_import_path)}(?!\w)(?!\.{re.escape(module_name)}(?!\w))"""
    )
    project_root = Path(project_path)
    potential_string_refs = []
    for py_file in _iter_project_python_files(project_root):
        try:
            file_lines = py_file.read_text().splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        rel = py_file.relative_to(project_root).as_posix()
        for lineno, text in enumerate(file_lines, start=1):
            if string_ref.search(text):
                potential_string_refs.append(f"{rel}:{lineno}:{text}")

    result = {
        "success": True,
        "changed_files": sorted(final_changed_files),
        "new_module_path": final_module_path,
    }

    if potential_string_refs:
        result["warning_string_references"] = potential_string_refs

    return json.dumps(result, indent=2)


def close_rope_project(project_path: str) -> str:
    """Close a Rope project and release resources.

    Call this when done with refactoring to free memory.

    Args:
        project_path: Root directory of the Python project

    Returns:
        JSON with success status
    """
    try:
        close_project(project_path)
        return json.dumps({"success": True, "message": "Project closed"})
    except Exception as e:  # noqa: BLE001 - Preserve the tool's JSON error contract.
        return json.dumps({"success": False, "error": str(e)})
