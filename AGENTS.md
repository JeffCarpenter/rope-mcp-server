# Repository Guidelines

## Project Structure

`src/rope_mcp_server/` contains the Python package. Register MCP tools in
`server.py` and keep their implementations in `refactoring.py` so tests can
call them directly. Use `offset.py` for AST-based symbol lookup and source
positions, and `rope_utils.py` for Rope project caching and path validation.
Update `README.md` and `docs/rope-feature-coverage.org` when a change affects
tool usage or limitations.

## Development Commands

Run these commands from the repository root with Python 3.12 or newer:

- `uv sync` installs runtime and development dependencies from `uv.lock`.
- `uv run pytest tests/ -v` runs the full test suite.
- `uv run python -m rope_mcp_server.server` starts the local MCP server.
- `uv build` builds the wheel and source distribution, as in the PyPI release
  workflow. The Arch `PKGBUILD` runs the tests against an installed wheel rather
  than importing from the checkout.

## Style and Tool Behavior

Use four-space indentation, `snake_case` for functions and modules, and
`PascalCase` for classes. Follow existing type annotations on tool entry points.
Preserve the JSON response contract, including `success` and `error` on failure.
Use `path_in_project` to validate input paths before touching files; reject paths
and symlinks that resolve outside the requested project.

## Testing

Put focused regression tests in `tests/test_refactoring.py` and name them
`test_*`. Add smoke coverage in `tests/test_mcp_smoke.py` for every registered
tool. The smoke suite copies `tests/fixtures/rope_mcp_smoke/` to a temporary
project, calls the tools through an in-process MCP client, and checks rewritten
files and runtime behavior in a fresh Python process. Add fixture cases there
when needed rather than letting tests modify the checked-in copy.

## Contributions

Open an issue first to discuss the proposed change, as the README requests.
Follow recent commit subjects: use a prefix such as `fix:`, `test:`, `build:`,
or `docs:` followed by a short, imperative summary.
