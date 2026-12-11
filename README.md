# rope-mcp-server

A Model Context Protocol (MCP) server that provides Python refactoring capabilities powered by the [Rope](https://github.com/python-rope/rope) library. Enables AI agents like Claude to perform safe, project-wide refactoring operations.

## Features

- **Move Symbol** - Move classes and functions between files with automatic import updates
- **Move Module** - Move entire modules or packages to different folders
- **Move and Rename Module** - Move module to folder and rename (e.g., `foo_extra.py` → `foo/extra.py`)
- **Convert Module to Init** - Transform `foo.py` into `foo/__init__.py` (no import changes!)
- **Convert Module to Package** - Transform `foo.py` into `foo/foo.py` with import updates
- **Rename Symbol** - Rename functions, methods, and classes across entire projects
- **Extract Method** - Extract code blocks into new methods
- **Inline Variable** - Inline variables at all usage sites
- **List Symbols** - Discover top-level symbols in Python files

Rope-backed refactorings update affected imports and references throughout your codebase.
See [Rope feature coverage](docs/rope-feature-coverage.org) for the full tool inventory, limitations, and unexposed capabilities.

## Installation

### Quick Start with Claude Code (recommended)

```bash
# Global installation (all projects)
claude mcp add rope-refactor uvx rope-mcp-server -s user

# Or for current project only
claude mcp add rope-refactor uvx rope-mcp-server -s local
```

### From PyPI

```bash
pip install rope-mcp-server
```

## Usage with Claude Code

```bash
claude mcp add rope-refactor uvx rope-mcp-server -s user
claude mcp list  # verify
```

That's it.

## Available Tools

### `list_symbols`

List all top-level symbols (classes, functions, variables) in a Python file.

```
project_path: /path/to/your/project
file_path: src/models.py
```

### `move_symbol`

Move a class or function to another file. Automatically updates all imports.

```
project_path: /path/to/your/project
source_file: src/models.py
symbol_name: UserModel
dest_file: src/users/models.py
```

### `move_module`

Move a module or package to another folder and update imports Rope can resolve. An existing destination file or package is not overwritten.

```
project_path: /path/to/your/project
module_path: src/utils.py
dest_folder: src/lib
```

### `convert_module_to_init` (recommended)

Convert a module file into a package by moving it to `__init__.py`. Imports of the module stay unchanged. Relative imports inside the converted file are adjusted, while the file's encoding and line endings are preserved.

This is the **recommended** way to convert a module to a package. After conversion, you can use `move_module` to move related files (like `foo_mixins.py`) into the new package.

```
project_path: /path/to/your/project
module_path: app/views/customer_order.py
```

**Before:**
```
app/views/customer_order.py
app/views/customer_order_mixins.py
```

**After running `convert_module_to_init`:**
```
app/views/customer_order/__init__.py  (was customer_order.py)
app/views/customer_order_mixins.py    (move this next with move_module)
```

Import `from app.views.customer_order import X` stays **unchanged**!

### `move_and_rename_module`

Move a module to a folder and optionally rename it. Perfect for moving related files (like `_mixins.py`, `_extra.py`) into a package created with `convert_module_to_init`.

**Auto-detection:** If the module name starts with the destination folder name + underscore, it strips that prefix automatically.

The tool refuses to overwrite an existing destination. If the rename fails after the move, it rolls back the move and its import edits.

```
project_path: /path/to/your/project
module_path: app/views/customer_order_mixins.py
dest_folder: app/views/customer_order
new_name: mixins  # Optional - auto-detected from prefix
```

**Before:**
```
app/views/customer_order/__init__.py
app/views/customer_order_mixins.py
```
Import: `from app.views.customer_order_mixins import MyMixin`

**After:**
```
app/views/customer_order/__init__.py
app/views/customer_order/mixins.py
```
Import: `from app.views.customer_order.mixins import MyMixin`

### `convert_module_to_package`

Convert a module file into a package with the same name. Transforms `foo.py` into `foo/foo.py` while updating all imports project-wide.

Use this when you want the original module content in a submodule, not in `__init__.py`.

```
project_path: /path/to/your/project
module_path: app/views/service_contractor.py
```

**Before:**
```
app/views/service_contractor.py
```
Import: `from app.views.service_contractor import MyClass`

**After:**
```
app/views/service_contractor/
├── __init__.py
└── service_contractor.py
```
Import: `from app.views.service_contractor.service_contractor import MyClass`

### `rename_symbol`

Rename a class or function and update references Rope can resolve. The tool refuses ambiguous definitions and names already bound in the definition's scope.

```
project_path: /path/to/your/project
file_path: src/utils.py
symbol_name: old_function_name
new_name: new_function_name
```

### `extract_method`

Extract a code region into a new method.

```
project_path: /path/to/your/project
file_path: src/service.py
start_line: 15
start_col: 4
end_line: 20
end_col: 30
new_name: extracted_helper
```

### `inline_variable`

Inline a variable assigned once by a simple assignment on its own line. Only inline expressions that are safe to evaluate at each usage site: inlining can change when and how often an expression runs.

```
project_path: /path/to/your/project
file_path: src/handler.py
variable_name: temp_result
line: 42
```

### `close_rope_project`

Close a cached Rope project to free memory. The server asks Rope to check for external changes before reusing a project, so ordinary edits do not require closing it. If refactoring results appear stale, call this tool to clear the cache; the next refactoring opens a fresh project.

```
project_path: /path/to/your/project
```

## Development

`uv sync` uses the local Rope fork in `../rope` as an editable dependency.
Keep that checkout alongside this repository. Published wheels still declare
`rope>=1.14.0` without the local override.

```bash
# Install dependencies
uv sync

# Run tests
uv run pytest tests/ -v

# Run server locally
uv run python -m rope_mcp_server.server
```

## How it works

This server exposes the [Rope](https://github.com/python-rope/rope) refactoring library through the [Model Context Protocol](https://modelcontextprotocol.io/). Refactorings edit the working tree without staging changes. The server caches projects in memory and does not use `.ropeproject` config or history.

## Limitations

- Only Python code is supported. `move_symbol` moves top-level classes and functions, not methods between classes.
- Project-wide scans skip symlinks. Dynamic imports, string references, and references Rope cannot resolve may need manual updates. Review the diff and run your project's tests after refactoring.
- Symbol columns and offsets count characters in Rope's decoded source, not bytes. The `list_symbols` response retains the legacy field name `byte_offset`.
- Large projects may have slower initial indexing.

## License

MIT

## Contributing

Contributions welcome! Please open an issue first to discuss what you would like to change.
