"""Exercise all registered Rope tools through an in-process MCP client."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastmcp import Client

from rope_mcp_server.rope_utils import close_project, get_project
from rope_mcp_server.server import mcp


@pytest.fixture
def smoke_project(tmp_path):
    fixture = Path(__file__).with_name("fixtures") / "rope_mcp_smoke"
    project = shutil.copytree(fixture, tmp_path / "project")
    try:
        yield project
    finally:
        close_project(str(project))


async def _call(client, project, tool, **arguments):
    response = await client.call_tool(
        tool, {"project_path": str(project), **arguments}
    )
    result = json.loads(response.data)
    assert result["success"], result
    return result


def _assert_in_fresh_python(project, runtime_check):
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            f"import sys; sys.path.insert(0, sys.argv[1]); {runtime_check}",
            str(project),
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


async def test_list_symbols(smoke_project):
    async with Client(mcp) as client:
        result = await _call(
            client, smoke_project, "list_symbols", file_path="symbols.py"
        )
    assert {(symbol["name"], symbol["type"]) for symbol in result["symbols"]} == {
        ("DEFAULT_SEED", "variable"),
        ("Meter", "class"),
        ("double", "function"),
    }


async def test_close_rope_project(smoke_project):
    path = str(smoke_project)
    original = get_project(path)

    async with Client(mcp) as client:
        await _call(client, smoke_project, "close_rope_project")

    assert get_project(path) is not original


async def test_rename_symbol_refreshes_cached_project(smoke_project):
    path = str(smoke_project)
    original = get_project(path)
    existing = smoke_project / "label_client.py"
    added = smoke_project / "extra_label_client.py"

    async with Client(mcp) as client:
        # An unrelated project-wide rename populates the file and module caches.
        await _call(
            client,
            smoke_project,
            "rename_symbol",
            file_path="symbols.py",
            symbol_name="double",
            new_name="double_value",
        )

        with existing.open("a", encoding="utf-8") as stream:
            stream.write("\n\ndef run_after_edit():\n    return label(7)\n")
        added.write_text(
            "from labels import label\n\n\ndef run():\n    return label(9)\n",
            encoding="utf-8",
        )

        result = await _call(
            client,
            smoke_project,
            "rename_symbol",
            file_path="labels.py",
            symbol_name="label",
            new_name="format_label",
        )

    assert get_project(path) is original
    assert "return format_label(7)" in existing.read_text(encoding="utf-8")
    assert "return format_label(9)" in added.read_text(encoding="utf-8")
    assert set(result["changed_files"]) == {"labels.py", existing.name, added.name}
    _assert_in_fresh_python(
        smoke_project,
        'import label_client, extra_label_client; '
        'assert label_client.run() == "label:4"; '
        'assert label_client.run_after_edit() == "label:7"; '
        'assert extra_label_client.run() == "label:9"',
    )


_REFACTORING_CASES = [
    pytest.param(
        "rename_symbol",
        {
            "file_path": "labels.py",
            "symbol_name": "label",
            "new_name": "format_label",
        },
        {
            "labels.py": "def format_label(",
            "label_client.py": "from labels import format_label",
        },
        {
            "labels.py": "def label(",
            "label_client.py": "from labels import label\n",
        },
        (),
        'import label_client; assert label_client.run() == "label:4"',
        id="rename_symbol",
    ),
    pytest.param(
        "move_symbol",
        {
            "source_file": "math_ops.py",
            "symbol_name": "triple",
            "dest_file": "new_math.py",
        },
        {
            "new_math.py": "def triple(",
            "move_client.py": "from new_math import triple",
        },
        {
            "math_ops.py": "def triple(",
            "move_client.py": "from math_ops import",
        },
        (),
        "import move_client; assert move_client.run() == 15",
        id="move_symbol",
    ),
    pytest.param(
        "extract_method",
        {
            "file_path": "extract_case.py",
            "start_line": 2,
            "start_col": 4,
            "end_line": 3,
            "end_col": 26,
            "new_name": "compute_adjusted",
        },
        {"extract_case.py": "adjusted = compute_adjusted(value)"},
        {},
        (),
        "import extract_case; assert extract_case.total(4) == 11",
        id="extract_method",
    ),
    pytest.param(
        "inline_variable",
        {"file_path": "inline_case.py", "variable_name": "delta", "line": 2},
        {"inline_case.py": "return value + 7"},
        {"inline_case.py": "delta"},
        (),
        "import inline_case; assert inline_case.offset(4) == 11",
        id="inline_variable",
    ),
    pytest.param(
        "move_module",
        {"module_path": "move_source.py", "dest_folder": "storage"},
        {"module_client.py": "from storage.move_source import answer"},
        {},
        ("move_source.py",),
        "import module_client; assert module_client.run() == 17",
        id="move_module",
    ),
    pytest.param(
        "move_and_rename_module",
        {"module_path": "stats_summary.py", "dest_folder": "stats"},
        {"stats_client.py": "import stats\nimport stats.summary\n"},
        {"stats_client.py": "stats_summary"},
        ("stats_summary.py",),
        'import stats_client; assert stats_client.run() == "stats:ready"',
        id="move_and_rename_module",
    ),
    pytest.param(
        "convert_module_to_init",
        {"module_path": "outer/initializer.py"},
        {"outer/initializer/__init__.py": "from ..helper import scale"},
        {},
        ("outer/initializer.py",),
        "import init_client; assert init_client.run() == 30",
        id="convert_module_to_init",
    ),
    pytest.param(
        "convert_module_to_package",
        {"module_path": "leaf.py"},
        {"leaf_client.py": "from leaf.leaf import result"},
        {},
        ("leaf.py",),
        'import leaf_client; assert leaf_client.run() == "leaf"',
        id="convert_module_to_package",
    ),
]


async def test_every_registered_tool_is_smoke_tested():
    async with Client(mcp) as client:
        registered = {tool.name for tool in await client.list_tools()}
    covered = {"list_symbols", "close_rope_project"} | {
        case.values[0] for case in _REFACTORING_CASES
    }
    assert registered == covered


@pytest.mark.parametrize(
    "tool, arguments, expected_source, absent_source, removed_files, runtime_check",
    _REFACTORING_CASES,
)
async def test_refactoring(
    smoke_project,
    tool,
    arguments,
    expected_source,
    absent_source,
    removed_files,
    runtime_check,
):
    async with Client(mcp) as client:
        await _call(client, smoke_project, tool, **arguments)

    for path, snippet in expected_source.items():
        assert snippet in (smoke_project / path).read_text(encoding="utf-8"), path
    for path, snippet in absent_source.items():
        assert snippet not in (smoke_project / path).read_text(encoding="utf-8"), path
    for path in removed_files:
        assert not (smoke_project / path).exists(), path

    _assert_in_fresh_python(smoke_project, runtime_check)
