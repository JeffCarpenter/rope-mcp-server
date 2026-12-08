"""Core refactoring functions (without MCP decorators)."""

import ast
import io
import json
import keyword
import os
import re
import shutil
import tokenize
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from dataclasses import asdict
from functools import wraps
from pathlib import Path
from typing import ParamSpec

from rope.base.change import (
    Change,
    ChangeContents,
    ChangeSet,
    CreateFile,
    CreateFolder,
    MoveResource,
)
from rope.base.exceptions import RefactoringError
from rope.base.project import Project
from rope.refactor.extract import ExtractMethod
from rope.refactor.inline import InlineVariable
from rope.refactor.move import MoveModule, create_move
from rope.refactor.rename import Rename

from .offset import (
    find_assignment_offset,
    find_symbol_offset,
    line_col_to_offset,
    list_top_level_symbols,
)
from .rope_utils import (
    close_project,
    get_changed_files,
    get_file_resource,
    get_project,
    get_resource,
    path_in_project,
)

P = ParamSpec("P")


def _json_errors(func: Callable[P, str]) -> Callable[P, str]:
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
        except Exception as e:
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
            path = Path(dirpath) / filename
            if path.suffix == ".py" and not path.is_symlink() and path.is_file():
                yield path


def _require_identifier(name: str) -> None:
    if not name.isidentifier() or keyword.iskeyword(name):
        raise ValueError(f"'{name}' is not a valid Python identifier")


def _require_vacant(project_path: str, path: str) -> None:
    full, _ = path_in_project(project_path, path)
    if full.exists() or full.is_symlink():
        raise ValueError(f"Destination '{path}' already exists")


def _validate_change(project: Project, change: Change) -> None:
    if isinstance(change, ChangeSet):
        for child in change.changes:
            _validate_change(project, child)
        return
    for resource in change.get_changed_resources():
        path_in_project(project.address, resource.path)
    if isinstance(change, ChangeContents) and change.resource.name.endswith(".py"):
        ast.parse(change.new_contents, filename=change.resource.path)
    if isinstance(change, MoveResource) and change.resource.path != change.new_resource.path:
        _require_vacant(project.address, change.new_resource.path)


def _apply_changes(project: Project, changes: Change) -> None:
    _validate_change(project, changes)
    project.do(changes)


@contextmanager
def _apply_first(project: Project, changes: Change) -> Generator[None]:
    """Undo a completed Rope step if a later step fails."""
    _apply_changes(project, changes)
    try:
        yield
    except Exception:
        if changes in project.history.undo_list:
            project.history.undo(changes, drop=True)
        else:
            changes.undo()  # Rope does not record changes to ignored files.
        raise


class _MoveModule(MoveModule):
    """Preserve an existing package import when Rope already added its submodule."""

    def __init__(self, project, resource):
        super().__init__(project, resource)
        add_imports = self.tools.add_imports

        def add_missing_imports(pymodule, new_imports):
            # Rope may replace `import pkg` with `import pkg.child`
            # even when the preceding occurrence rewrite already imported child.
            imported = {
                (name.name, name.asname)
                for stmt in pymodule.get_ast().body
                if isinstance(stmt, ast.Import)
                for name in stmt.names
            }
            missing = [
                info for info in new_imports
                if not set(info.names_and_aliases).issubset(imported)
            ]
            return add_imports(pymodule, missing) if missing else pymodule.source_code

        self.tools.add_imports = add_missing_imports


def list_symbols(project_path: str, file_path: str) -> str:
    """List all top-level symbols in a Python file.

    Args:
        project_path: Root directory of the Python project
        file_path: File path relative to project_path

    Returns:
        JSON with symbols: [{"name": "Foo", "type": "class", "line": 5, "byte_offset": 42}, ...]
    """
    try:
        project = get_project(project_path)
        resource = get_file_resource(project, file_path)
        content = resource.read()

        symbols = list_top_level_symbols(content)
        return json.dumps(
            {"success": True, "symbols": [asdict(s) for s in symbols]},
            indent=2,
        )
    except Exception as e:
        return json.dumps({"success": False, "error": str(e)})


@_json_errors
def move_symbol(
    project_path: str,
    source_file: str,
    symbol_name: str,
    dest_file: str,
) -> str:
    """Move a top-level class or function to another file.

    Updates imports that Rope can resolve across the project.

    Args:
        project_path: Root directory of the Python project
        source_file: Source file path relative to project_path
        symbol_name: Name of the class or function to move
        dest_file: Destination file path (created if doesn't exist)

    Returns:
        JSON with success status and list of changed files
    """
    project = get_project(project_path)
    resource = get_file_resource(project, source_file)
    content = resource.read()

    # Find symbol offset (top-level only: a method would yield a MoveMethod)
    offset = find_symbol_offset(content, symbol_name, top_level_only=True)

    dest_path = _project_rel(project.address, dest_file)
    if not dest_path.endswith(".py"):
        raise ValueError("The destination must be a .py file")
    dest_resource = project.get_file(dest_path)
    if resource == dest_resource:
        raise ValueError("The source and destination must be different files")

    mover = create_move(project, resource, offset)
    if dest_resource.exists():
        dest_resource = get_file_resource(project, dest_file)
        if symbol_name in project.get_pymodule(dest_resource).get_scope().get_names():
            raise ValueError(f"'{symbol_name}' is already defined or imported in '{dest_path}'")
        changes = mover.get_changes(dest_resource)
        _apply_changes(project, changes)
    else:
        _require_vacant(project.address, dest_path)
        with _apply_first(project, CreateFile(dest_resource.parent, dest_resource.name)):
            changes = mover.get_changes(dest_resource)
            _apply_changes(project, changes)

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
        symbol_name: Current name of the symbol
        new_name: New name for the symbol

    Returns:
        JSON with success status and list of changed files
    """
    project = get_project(project_path)
    resource = get_file_resource(project, file_path)
    content = resource.read()

    # Find symbol offset
    offset = find_symbol_offset(content, symbol_name)

    _require_identifier(new_name)
    renamer = Rename(project, resource, offset)
    if new_name == symbol_name:
        return json.dumps({"success": True, "changed_files": []}, indent=2)
    scope = renamer.old_pyname.get_object().parent.get_scope()
    if new_name in scope.get_names():
        raise ValueError(f"'{new_name}' is already defined or imported in this scope")
    changes = renamer.get_changes(new_name)
    _apply_changes(project, changes)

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
    resource = get_file_resource(project, file_path)
    content = resource.read()

    _require_identifier(new_name)
    start_offset = line_col_to_offset(content, start_line, start_col)
    end_offset = line_col_to_offset(content, end_line, end_col)
    if start_offset >= end_offset:
        raise ValueError("The extraction end must follow its start")

    extractor = ExtractMethod(project, resource, start_offset, end_offset)
    changes = extractor.get_changes(new_name)
    _apply_changes(project, changes)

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
    """Inline a variable assigned once, on a line of its own.

    Use only when evaluating the assigned expression at its usage sites is safe.

    Args:
        project_path: Root directory of the Python project
        file_path: File path relative to project_path
        variable_name: Name of the variable to inline
        line: Line number where variable is defined (1-based)

    Returns:
        JSON with success status and list of changed files
    """
    project = get_project(project_path)
    resource = get_file_resource(project, file_path)
    content = resource.read()

    offset = find_assignment_offset(content, variable_name, line)

    inliner = InlineVariable(project, resource, offset)
    changes = inliner.get_changes()
    _apply_changes(project, changes)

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

    Updates imports that Rope can resolve across the project.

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
    if not resource.is_folder() and not resource.name.endswith(".py"):
        raise ValueError("The source must be a .py file or a Python package")
    mover = _MoveModule(project, resource)
    if mover.source.parent == dest_resource:
        return json.dumps({"success": True, "changed_files": []}, indent=2)
    changes = mover.get_changes(dest_resource)
    _apply_changes(project, changes)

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

    module_path = _project_rel(project_path, module_path)
    dest_folder = _project_rel(project_path, dest_folder)
    module_name = Path(module_path).stem
    if module_name == "__init__":
        raise ValueError("Use move_module to move a package by its __init__.py")

    if new_name is None:
        folder_name = Path(dest_folder).name
        new_name = module_name.removeprefix(f"{folder_name}_") if folder_name else module_name
    _require_identifier(new_name)

    moved_path = os.path.join(dest_folder, f"{module_name}.py")
    final_path = os.path.join(dest_folder, f"{new_name}.py")
    if final_path != module_path:
        _require_vacant(project_path, final_path)

    project = get_project(project_path)
    resource = get_resource(project, module_path)
    dest_resource = get_resource(project, dest_folder)
    if resource.is_folder() or not resource.name.endswith(".py"):
        raise ValueError("The source must be a .py file")
    if not dest_resource.is_folder():
        raise ValueError("The destination must be a folder")

    changed = set()
    if moved_path == module_path:
        if new_name != module_name:
            changes = Rename(project, resource, None).get_changes(new_name)
            _apply_changes(project, changes)
            changed.update(get_changed_files(changes))
    else:
        _require_vacant(project_path, moved_path)
        move = _MoveModule(project, resource).get_changes(dest_resource)
        with _apply_first(project, move):
            changed.update(get_changed_files(move))
            if new_name != module_name:
                moved = project.get_file(moved_path)
                rename = Rename(project, moved, None).get_changes(new_name)
                _apply_changes(project, rename)
                changed.update(get_changed_files(rename))
                changed.discard(moved_path)
                changed.add(final_path)
    if final_path != module_path:
        changed.discard(module_path)

    return json.dumps(
        {"success": True, "changed_files": sorted(changed), "new_path": final_path},
        indent=2,
    )


def _deepen_relative_imports(source: str) -> str:
    """Add one leading dot to relative imports without changing other text."""
    tree = ast.parse(source)
    starts = [0, *(match.end() for match in re.finditer(r"\r\n|\r|\n", source))]
    insertions = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level > 0:
            start = starts[node.lineno - 1]
            line = source[start:starts[node.lineno] if node.lineno < len(starts) else None]
            col = len(line.encode("utf-8")[:node.col_offset].decode("utf-8"))
            offset = start + col
            match = re.match(r"from(?:[ \t\f]|\\(?:\r\n|\r|\n))*\.", source[offset:])
            if match is None:
                raise ValueError(f"Cannot locate relative import on line {node.lineno}")
            insertions.append(offset + match.end())

    for offset in sorted(insertions, reverse=True):
        source = source[:offset] + "." + source[offset:]
    return source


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
        if not full_module.is_file():
            raise ValueError(f"Module '{module_path}' does not exist or is not a file")
        if full_module.is_symlink() or full_module.name == "__init__.py":
            raise ValueError("Expected a regular module, not a symlink or package initializer")

        rel_pkg_dir = Path(rel_module).with_suffix("").as_posix()
        _require_vacant(project_path, rel_pkg_dir)
        pkg_dir = full_module.with_suffix("")
        init_path = pkg_dir / "__init__.py"
        rel_init_path = (Path(rel_pkg_dir) / init_path.name).as_posix()

        original = full_module.read_bytes()
        encoding, _ = tokenize.detect_encoding(io.BytesIO(original).readline)
        source = original.decode(encoding)
        new_source = _deepen_relative_imports(source)
        payload = new_source.encode(encoding) if new_source != source else original

        pkg_dir.mkdir()
        try:
            if new_source == source:
                full_module.rename(init_path)
            else:
                # Do not remove the original until the new source is on disk.
                with init_path.open("xb") as target:
                    target.write(payload)
                shutil.copymode(full_module, init_path)
                full_module.unlink()
        except OSError:
            init_path.unlink(missing_ok=True)
            pkg_dir.rmdir()
            raise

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
    except Exception as e:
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

    _require_identifier(module_name)
    if module_name == "__init__":
        raise ValueError("Expected a regular module, not a package initializer")
    _require_vacant(project_path, final_pkg_path)
    _require_vacant(project_path, temp_pkg_path)

    module_resource = get_resource(project, module_path)
    if module_resource.is_folder():
        raise ValueError("The source must be a .py file")

    temp_pkg = project.get_folder(temp_pkg_path)
    create_package = ChangeSet("Create temporary package")
    create_package.add_change(CreateFolder(temp_pkg.parent, temp_pkg.name))
    create_package.add_change(CreateFile(temp_pkg, "__init__.py"))
    with _apply_first(project, create_package):
        move_changes = _MoveModule(project, module_resource).get_changes(temp_pkg)
        with _apply_first(project, move_changes):
            rename_changes = Rename(project, temp_pkg, None).get_changes(module_name)
            _apply_changes(project, rename_changes)

    all_changed_files = set(get_changed_files(move_changes))

    all_changed_files.update(get_changed_files(rename_changes))

    # Update paths in changed_files to reflect final state
    # (a set: the temp and final package paths collapse to the same entry)
    final_changed_files = {
        final_pkg_path + f[len(temp_pkg_path):]
        if f == temp_pkg_path or f.startswith(temp_pkg_path + "/") else f
        for f in all_changed_files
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
    except Exception as e:
        return json.dumps({"success": False, "error": str(e)})
