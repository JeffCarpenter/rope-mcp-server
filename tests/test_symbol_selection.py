"""Regression tests for selecting the intended definition before Rope edits."""

import json
import re
from pathlib import Path

import pytest

from rope_mcp_server.refactoring import move_symbol, rename_symbol
from rope_mcp_server.rope_utils import close_project


@pytest.fixture
def project(tmp_path):
    yield tmp_path
    close_project(str(tmp_path))


DUPLICATE_DEFINITIONS = [
    pytest.param(
        "def target():\n    return 1\n\ndef target():\n    return 2\n",
        id="functions",
    ),
    pytest.param(
        "class target:\n    value = 1\n\nclass target:\n    value = 2\n",
        id="classes",
    ),
    pytest.param(
        "async def target():\n    return 1\n\nasync def target():\n    return 2\n",
        id="async-functions",
    ),
    pytest.param(
        "def target():\n    return 1\n\nclass target:\n    value = 2\n",
        id="function-and-class",
    ),
]


def _write_project(
    project: Path, source: str, name: str = "target"
) -> dict[Path, bytes]:
    files = {
        project / "source.py": source,
        project / "consumer.py": f"from source import {name}\n\nresult = {name}()\n",
    }
    for path, content in files.items():
        path.write_text(content, encoding="utf-8")
    return {path: path.read_bytes() for path in files}


@pytest.mark.parametrize("source", DUPLICATE_DEFINITIONS)
def test_rename_duplicate_module_definitions_is_rejected_without_changes(project, source):
    before = _write_project(project, source)

    result = json.loads(rename_symbol(str(project), "source.py", "target", "renamed"))

    assert result["success"] is False
    assert "ambiguous" in result["error"]
    assert "line 1" in result["error"]
    assert "line 4" in result["error"]
    assert {path: path.read_bytes() for path in before} == before


@pytest.mark.parametrize("source", DUPLICATE_DEFINITIONS)
@pytest.mark.parametrize("destination_exists", [False, True])
def test_move_duplicate_module_definitions_is_rejected_without_changes(
    project, source, destination_exists
):
    before = _write_project(project, source)
    destination = project / "destination.py"
    if destination_exists:
        destination.write_text("existing = 42\n", encoding="utf-8")
        before[destination] = destination.read_bytes()

    result = json.loads(
        move_symbol(str(project), "source.py", "target", "destination.py")
    )

    assert result["success"] is False
    assert "ambiguous" in result["error"]
    assert {path: path.read_bytes() for path in before} == before
    assert destination.exists() is destination_exists


@pytest.mark.parametrize("operation", ["rename", "move"])
@pytest.mark.parametrize("destination_exists", [False, True])
@pytest.mark.parametrize(
    ("name", "query"),
    [
        pytest.param("℘x", "℘x", id="identifier-start-not-alphanumeric"),
        pytest.param("a⃗", "a⃗", id="combining-mark"),
        pytest.param("K", "K", id="kelvin-source-spelling"),
        pytest.param("K", "K", id="kelvin-normalized-spelling"),
        pytest.param("𝑥", "𝑥", id="mathematical-source-spelling"),
        pytest.param("𝑥", "x", id="mathematical-normalized-spelling"),
    ],
)
def test_unsupported_unicode_identifier_is_rejected_without_changes(
    project, operation, destination_exists, name, query
):
    # The ASCII x also catches Rope mistakenly resolving only ℘x's suffix.
    source = f"def {name}():\n    return 1\n"
    if name == "℘x":
        source += "\ndef x():\n    return 2\n\nfirst = ℘x()\nsecond = x()\n"
    before = _write_project(project, source, name)
    destination = project / "destination.py"
    if destination_exists:
        destination.write_text("existing = 42\n", encoding="utf-8")
        before[destination] = destination.read_bytes()

    if operation == "rename":
        result = json.loads(rename_symbol(str(project), "source.py", query, "renamed"))
    else:
        result = json.loads(
            move_symbol(str(project), "source.py", query, "destination.py")
        )

    assert result["success"] is False
    assert {path: path.read_bytes() for path in before} == before
    assert destination.exists() is destination_exists


@pytest.mark.parametrize("name", ["café", "Δοκιμή", "函数"])
def test_rename_unicode_identifier_updates_definition_calls_and_imports(project, name):
    source = f"# π 雪 🐍\ndef {name}():\n    return 42\n\nvalue = {name}()\n"
    _write_project(project, source, name)

    result = json.loads(rename_symbol(str(project), "source.py", name, "renamed"))

    assert result["success"] is True
    assert set(result["changed_files"]) == {"source.py", "consumer.py"}
    assert (project / "source.py").read_text(encoding="utf-8") == source.replace(
        name, "renamed"
    )
    assert (project / "consumer.py").read_text(encoding="utf-8") == (
        "from source import renamed\n\nresult = renamed()\n"
    )


@pytest.mark.parametrize("name", ["café", "Δοκιμή", "函数"])
def test_move_unicode_identifier_updates_definition_calls_and_imports(project, name):
    source = f"# π 雪 🐍\ndef {name}():\n    return 42\n\nvalue = {name}()\n"
    _write_project(project, source, name)

    result = json.loads(
        move_symbol(str(project), "source.py", name, "destination.py")
    )

    assert result["success"] is True
    assert set(result["changed_files"]) == {
        "source.py",
        "consumer.py",
        "destination.py",
    }
    assert f"def {name}():\n    return 42\n" in (
        project / "destination.py"
    ).read_text(encoding="utf-8")
    changed_source = (project / "source.py").read_text(encoding="utf-8")
    assert f"def {name}" not in changed_source
    assert f"from destination import {name}" in changed_source
    assert f"value = {name}()" in changed_source
    consumer_lines = (project / "consumer.py").read_text(encoding="utf-8").splitlines()
    assert [line for line in consumer_lines if line] == [
        f"from destination import {name}",
        f"result = {name}()",
    ]


@pytest.mark.parametrize("operation", ["rename", "move"])
def test_qualified_name_is_rejected_without_falling_back_to_leaf(project, operation):
    source = (
        "class A:\n    def target(self):\n        return 1\n\n"
        "def target():\n    return 2\n"
    )
    before = _write_project(project, source)

    if operation == "rename":
        result = json.loads(
            rename_symbol(str(project), "source.py", "A.target", "renamed")
        )
    else:
        result = json.loads(
            move_symbol(str(project), "source.py", "A.target", "destination.py")
        )

    assert result["success"] is False
    assert {path: path.read_bytes() for path in before} == before
    assert not (project / "destination.py").exists()


@pytest.mark.parametrize("operation", ["rename", "move"])
def test_unique_direct_module_definition_is_preferred_over_method(project, operation):
    source = (
        "class A:\n    def target(self):\n        return 1\n\n"
        "def target():\n    return 2\n\n"
        "module_value = target()\nmethod_value = A().target()\n"
    )
    _write_project(project, source)

    if operation == "rename":
        result = json.loads(
            rename_symbol(str(project), "source.py", "target", "renamed")
        )
    else:
        result = json.loads(
            move_symbol(str(project), "source.py", "target", "destination.py")
        )

    assert result["success"] is True
    changed_source = (project / "source.py").read_text(encoding="utf-8")
    assert "    def target(self):\n        return 1\n" in changed_source
    assert "method_value = A().target()" in changed_source
    if operation == "rename":
        assert "def renamed():\n    return 2\n" in changed_source
        assert "module_value = renamed()" in changed_source
    else:
        assert "from destination import target" in changed_source
        assert "def target():\n    return 2\n" in (
            project / "destination.py"
        ).read_text(encoding="utf-8")


def test_rename_unique_method_updates_only_its_references(project):
    source = (
        "class A:\n    def target(self):\n        return 1\n\n"
        "value = A().target()\n"
    )
    (project / "source.py").write_text(source, encoding="utf-8")

    result = json.loads(rename_symbol(str(project), "source.py", "target", "renamed"))

    assert result["success"] is True
    assert (project / "source.py").read_text(encoding="utf-8") == source.replace(
        "target", "renamed"
    )


def test_rename_ambiguous_methods_is_rejected_without_changes(project):
    source = (
        "class A:\n    def target(self):\n        return 1\n\n"
        "class B:\n    def target(self):\n        return 2\n\n"
        "first = A().target()\nsecond = B().target()\n"
    )
    path = project / "source.py"
    path.write_text(source, encoding="utf-8")
    before = path.read_bytes()

    result = json.loads(rename_symbol(str(project), "source.py", "target", "renamed"))

    assert result["success"] is False
    assert "ambiguous" in result["error"]
    assert path.read_bytes() == before


def test_move_method_is_rejected_before_creating_destination(project):
    source = "class A:\n    def target(self):\n        return 1\n"
    path = project / "source.py"
    path.write_text(source, encoding="utf-8")
    before = path.read_bytes()

    result = json.loads(
        move_symbol(str(project), "source.py", "target", "destination.py")
    )

    assert result["success"] is False
    assert path.read_bytes() == before
    assert not (project / "destination.py").exists()


@pytest.mark.parametrize("operation", ["rename", "move"])
@pytest.mark.parametrize(
    ("declaration", "name"),
    [
        pytest.param("def \\\n target():", "target", id="continued-function-name"),
        pytest.param("async \\\n def target():", "target", id="continued-async-def"),
        pytest.param("class \\\n target:", "target", id="continued-class-name"),
        pytest.param("async   def f():", "f", id="multiple-spaces-before-def"),
        pytest.param("async\t\tdef f():", "f", id="tabs-before-def"),
    ],
)
def test_unusual_definition_layout_selects_name_token(project, operation, declaration, name):
    source = f"# π 雪 🐍\n{declaration}\n    pass\n\nvalue = {name}()\n"
    _write_project(project, source, name)

    if operation == "rename":
        result = json.loads(rename_symbol(str(project), "source.py", name, "renamed"))
    else:
        result = json.loads(
            move_symbol(str(project), "source.py", name, "destination.py")
        )

    assert result["success"] is True
    changed_source = (project / "source.py").read_text(encoding="utf-8")
    if operation == "rename":
        assert changed_source == re.sub(rf"\b{re.escape(name)}\b", "renamed", source)
        assert (project / "consumer.py").read_text(encoding="utf-8") == (
            "from source import renamed\n\nresult = renamed()\n"
        )
    else:
        assert declaration not in changed_source
        assert declaration in (project / "destination.py").read_text(encoding="utf-8")
        assert f"from destination import {name}" in changed_source
        assert f"from destination import {name}" in (
            project / "consumer.py"
        ).read_text(encoding="utf-8")


@pytest.mark.parametrize("operation", ["rename", "move"])
@pytest.mark.parametrize("direct_first", [False, True])
@pytest.mark.parametrize(
    "conditional",
    [
        pytest.param(
            "if True:\n    def target():\n        return 1\n", id="if-suite"
        ),
        pytest.param(
            "try:\n    def target():\n        return 1\nexcept Exception:\n    pass\n",
            id="try-suite",
        ),
    ],
)
def test_same_module_scope_definitions_are_ambiguous_through_control_flow(
    project, operation, direct_first, conditional
):
    direct = "def target():\n    return 2\n"
    source = direct + "\n" + conditional if direct_first else conditional + "\n" + direct
    before = _write_project(project, source)

    if operation == "rename":
        result = json.loads(
            rename_symbol(str(project), "source.py", "target", "renamed")
        )
    else:
        result = json.loads(
            move_symbol(str(project), "source.py", "target", "destination.py")
        )

    assert result["success"] is False
    assert "ambiguous" in result["error"]
    assert {path: path.read_bytes() for path in before} == before
    assert not (project / "destination.py").exists()


@pytest.mark.parametrize("operation", ["rename", "move"])
@pytest.mark.parametrize(("name", "alias"), [("K", "K"), ("café", "café")])
def test_normalized_identifier_alias_in_importer_is_rejected_without_changes(
    project, operation, name, alias
):
    before = _write_project(project, f"def {name}():\n    return 42\n", name)
    consumer = project / "consumer.py"
    consumer.write_text(
        f"from source import {alias}\n\nresult = {alias}()\n", encoding="utf-8"
    )
    before[consumer] = consumer.read_bytes()

    if operation == "rename":
        result = json.loads(rename_symbol(str(project), "source.py", name, "renamed"))
    else:
        result = json.loads(
            move_symbol(str(project), "source.py", name, "destination.py")
        )

    assert result["success"] is False
    assert {path: path.read_bytes() for path in before} == before
    assert not (project / "destination.py").exists()


@pytest.mark.parametrize("operation", ["rename", "move"])
@pytest.mark.parametrize(("name", "alias"), [("K", "K"), ("café", "café")])
def test_alias_spellings_in_comments_and_strings_do_not_block_refactoring(
    project, operation, name, alias
):
    _write_project(project, f"def {name}():\n    return 42\n", name)
    consumer = project / "consumer.py"
    consumer.write_text(
        f"from source import {name}\n\n# {alias}\nlabel = '{alias}'\nresult = {name}()\n",
        encoding="utf-8",
    )

    if operation == "rename":
        result = json.loads(rename_symbol(str(project), "source.py", name, "renamed"))
    else:
        result = json.loads(
            move_symbol(str(project), "source.py", name, "destination.py")
        )

    assert result["success"] is True
    changed_consumer = consumer.read_text(encoding="utf-8")
    assert f"# {alias}" in changed_consumer
    assert f"label = '{alias}'" in changed_consumer
    expected_import = "from source import renamed" if operation == "rename" else (
        f"from destination import {name}"
    )
    assert expected_import in changed_consumer


@pytest.mark.parametrize("operation", ["rename", "move"])
@pytest.mark.parametrize(("name", "other_name"), [("x", "℘x"), ("a", "a⃗"), ("b", "a·b")])
def test_unicode_identifier_containing_selected_rope_word_is_rejected_without_changes(
    project, operation, name, other_name
):
    source = (
        f"def {name}():\n    return 1\n\n"
        f"def {other_name}():\n    return 2\n\n"
        f"first = {name}()\nsecond = {other_name}()\n"
    )
    before = _write_project(project, source, name)

    if operation == "rename":
        result = json.loads(rename_symbol(str(project), "source.py", name, "renamed"))
    else:
        result = json.loads(
            move_symbol(str(project), "source.py", name, "destination.py")
        )

    assert result["success"] is False
    assert {path: path.read_bytes() for path in before} == before
    assert not (project / "destination.py").exists()


@pytest.mark.parametrize("operation", ["rename", "move"])
@pytest.mark.parametrize(
    ("name", "expression"),
    [
        pytest.param("target", "f'🐱🐱{target()}'", id="two-emoji-prefix"),
        pytest.param("target", "f'🐱🐱🐱{target()}'", id="three-emoji-prefix"),
        pytest.param("target", "f'''a\n{target()}'''", id="multiline-expression"),
        pytest.param("f", "f'no interpolated reference'", id="prefix-matches-name"),
        pytest.param("r", "r'literal'", id="raw-prefix-matches-name"),
        pytest.param("b", "b'literal'", id="bytes-prefix-matches-name"),
        pytest.param("u", "u'literal'", id="unicode-prefix-matches-name"),
        pytest.param("br", "br'literal'", id="raw-bytes-prefix-matches-name"),
    ],
)
def test_unsafe_string_occurrences_are_rejected_without_changes(
    project, operation, name, expression
):
    before = _write_project(project, f"def {name}():\n    return 42\n", name)
    consumer = project / "consumer.py"
    consumer.write_text(
        f"from source import {name}\n\nvalue = {expression}\n", encoding="utf-8"
    )
    before[consumer] = consumer.read_bytes()

    if operation == "rename":
        result = json.loads(rename_symbol(str(project), "source.py", name, "renamed"))
    else:
        result = json.loads(
            move_symbol(str(project), "source.py", name, "destination.py")
        )

    assert result["success"] is False
    assert {path: path.read_bytes() for path in before} == before
    assert not (project / "destination.py").exists()


@pytest.mark.parametrize("operation", ["rename", "move"])
def test_ascii_single_line_fstring_reference_remains_supported(project, operation):
    _write_project(project, "def target():\n    return 42\n")
    consumer = project / "consumer.py"
    consumer.write_text(
        "from source import target\n\nvalue = f'{target()}'\n", encoding="utf-8"
    )

    if operation == "rename":
        result = json.loads(
            rename_symbol(str(project), "source.py", "target", "renamed")
        )
    else:
        result = json.loads(
            move_symbol(str(project), "source.py", "target", "destination.py")
        )

    assert result["success"] is True
    changed_consumer = consumer.read_text(encoding="utf-8")
    if operation == "rename":
        assert "from source import renamed" in changed_consumer
        assert "value = f'{renamed()}'" in changed_consumer
    else:
        assert "from destination import target" in changed_consumer
        assert "value = f'{target()}'" in changed_consumer
