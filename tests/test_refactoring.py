"""Tests for Rope MCP Server refactoring tools."""

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar

import pytest

from rope_mcp_server.offset import find_symbol_offset, list_top_level_symbols
from rope_mcp_server.refactoring import (
    convert_module_to_init,
    convert_module_to_package,
    extract_method,
    inline_variable,
    list_symbols,
    move_and_rename_module,
    move_module,
    move_symbol,
    rename_symbol,
)
from rope_mcp_server.rope_utils import close_all_projects, get_project


@pytest.fixture
def temp_project():
    """Create a temporary Python project."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)
        # Close projects BEFORE temp dir is deleted
        close_all_projects()


class TestOffset:
    """Tests for offset calculation."""

    def test_find_class_offset(self):
        content = "class Foo:\n    pass\n"
        offset = find_symbol_offset(content, "Foo", "class")
        assert content[offset : offset + 3] == "Foo"

    def test_find_function_offset(self):
        content = "def bar():\n    pass\n"
        offset = find_symbol_offset(content, "bar", "function")
        assert content[offset : offset + 3] == "bar"

    def test_find_async_function_offset(self):
        content = "async def baz():\n    pass\n"
        offset = find_symbol_offset(content, "baz", "function")
        assert content[offset : offset + 3] == "baz"

    def test_symbol_not_found(self):
        content = "class Foo:\n    pass\n"
        with pytest.raises(ValueError, match="not found"):
            find_symbol_offset(content, "Bar")

    def test_list_top_level_symbols(self):
        content = """
class MyClass:
    pass

def my_function():
    pass

MY_VAR = 42
"""
        symbols = list_top_level_symbols(content)
        names = [s.name for s in symbols]
        assert "MyClass" in names
        assert "my_function" in names
        assert "MY_VAR" in names


class TestListSymbols:
    """Tests for list_symbols tool."""

    def test_list_symbols_basic(self, temp_project):
        source = temp_project / "source.py"
        source.write_text(
            """
class Foo:
    pass

def bar():
    pass

CONSTANT = 123
"""
        )

        result = json.loads(list_symbols(str(temp_project), "source.py"))
        assert result["success"] is True
        names = [s["name"] for s in result["symbols"]]
        assert "Foo" in names
        assert "bar" in names
        assert "CONSTANT" in names

    def test_list_symbols_file_not_found(self, temp_project):
        result = json.loads(list_symbols(str(temp_project), "nonexistent.py"))
        assert result["success"] is False
        assert "error" in result


class TestMoveSymbol:
    """Tests for move_symbol tool."""

    def test_move_class(self, temp_project):
        source = temp_project / "source.py"
        source.write_text(
            """class Foo:
    pass


def bar():
    return Foo()
"""
        )

        result = json.loads(
            move_symbol(str(temp_project), "source.py", "Foo", "models.py")
        )
        assert result["success"] is True
        assert "models.py" in result["changed_files"]

        # Check that class was moved
        dest = temp_project / "models.py"
        assert dest.exists()
        assert "class Foo" in dest.read_text()

        # Check that import was updated in source using 'from-global' style
        source_content = source.read_text()
        assert "class Foo" not in source_content
        assert "from models import Foo" in source_content

    def test_move_function(self, temp_project):
        source = temp_project / "source.py"
        source.write_text(
            """def helper():
    return 42


def main():
    return helper()
"""
        )

        result = json.loads(
            move_symbol(str(temp_project), "source.py", "helper", "utils.py")
        )
        assert result["success"] is True

        # Check that function was moved
        dest = temp_project / "utils.py"
        assert dest.exists()
        assert "def helper" in dest.read_text()

    def test_move_symbol_not_found(self, temp_project):
        source = temp_project / "source.py"
        source.write_text("class Foo:\n    pass\n")

        result = json.loads(
            move_symbol(str(temp_project), "source.py", "NonExistent", "dest.py")
        )
        assert result["success"] is False
        assert "not found" in result["error"]


class TestRenameSymbol:
    """Tests for rename_symbol tool."""

    def test_rename_class(self, temp_project):
        source = temp_project / "source.py"
        source.write_text(
            """class OldName:
    pass


instance = OldName()
"""
        )

        result = json.loads(
            rename_symbol(str(temp_project), "source.py", "OldName", "NewName")
        )
        assert result["success"] is True

        content = source.read_text()
        assert "class NewName" in content
        assert "instance = NewName()" in content
        assert "OldName" not in content

    def test_rename_function(self, temp_project):
        source = temp_project / "source.py"
        source.write_text(
            """def old_func():
    pass


old_func()
"""
        )

        result = json.loads(
            rename_symbol(str(temp_project), "source.py", "old_func", "new_func")
        )
        assert result["success"] is True

        content = source.read_text()
        assert "def new_func" in content
        assert "new_func()" in content
        assert "old_func" not in content

    def test_rename_across_files(self, temp_project):
        module_a = temp_project / "module_a.py"
        module_a.write_text(
            """class SharedClass:
    pass
"""
        )

        module_b = temp_project / "module_b.py"
        module_b.write_text(
            """from module_a import SharedClass

instance = SharedClass()
"""
        )

        result = json.loads(
            rename_symbol(str(temp_project), "module_a.py", "SharedClass", "RenamedClass")
        )
        assert result["success"] is True

        # Both files should be changed
        assert "module_a.py" in result["changed_files"]
        assert "module_b.py" in result["changed_files"]

        # Verify content
        assert "class RenamedClass" in module_a.read_text()
        assert "from module_a import RenamedClass" in module_b.read_text()
        assert "instance = RenamedClass()" in module_b.read_text()


class TestExtractMethod:
    """Tests for extract_method tool."""

    def test_extract_simple_code(self, temp_project):
        source = temp_project / "source.py"
        source.write_text(
            """def main():
    x = 1
    y = 2
    result = x + y
    return result
"""
        )

        # Extract "result = x + y" (line 4)
        result = json.loads(
            extract_method(
                str(temp_project),
                "source.py",
                start_line=4,
                start_col=4,
                end_line=4,
                end_col=18,
                new_name="compute_sum",
            )
        )
        assert result["success"] is True

        content = source.read_text()
        assert "def compute_sum" in content


class TestInlineVariable:
    """Tests for inline_variable tool."""

    def test_inline_simple_variable(self, temp_project):
        source = temp_project / "source.py"
        source.write_text(
            """def main():
    temp = 42
    return temp + temp
"""
        )

        result = json.loads(
            inline_variable(str(temp_project), "source.py", "temp", line=2)
        )
        assert result["success"] is True

        content = source.read_text()
        assert "temp = 42" not in content
        assert "return 42 + 42" in content


class TestMoveModule:
    """Tests for move_module tool."""

    def test_move_module_to_folder(self, temp_project):
        # Create source module
        source = temp_project / "utils.py"
        source.write_text(
            """def helper():
    return 42
"""
        )

        # Create destination folder
        dest_folder = temp_project / "lib"
        dest_folder.mkdir()
        (dest_folder / "__init__.py").write_text("")

        # Create a file that imports from utils
        main = temp_project / "main.py"
        main.write_text(
            """from utils import helper

result = helper()
"""
        )

        result = json.loads(
            move_module(str(temp_project), "utils.py", "lib")
        )
        assert result["success"] is True

        # Check module was moved
        assert not source.exists()
        assert (dest_folder / "utils.py").exists()
        assert "def helper" in (dest_folder / "utils.py").read_text()

        # Check import was updated
        main_content = main.read_text()
        assert "from lib.utils import helper" in main_content

    def test_move_package_to_folder(self, temp_project):
        # Create source package
        pkg = temp_project / "mypackage"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("from .core import MyClass\n")
        (pkg / "core.py").write_text(
            """class MyClass:
    pass
"""
        )

        # Create destination folder
        dest_folder = temp_project / "lib"
        dest_folder.mkdir()
        (dest_folder / "__init__.py").write_text("")

        # Create a file that imports from the package
        main = temp_project / "main.py"
        main.write_text(
            """from mypackage import MyClass

obj = MyClass()
"""
        )

        result = json.loads(
            move_module(str(temp_project), "mypackage", "lib")
        )
        assert result["success"] is True

        # Check package was moved
        assert not pkg.exists()
        assert (dest_folder / "mypackage").exists()
        assert (dest_folder / "mypackage" / "__init__.py").exists()
        assert (dest_folder / "mypackage" / "core.py").exists()

        # Check import was updated
        main_content = main.read_text()
        assert "from lib.mypackage import MyClass" in main_content


class TestConvertModuleToPackage:
    """Tests for convert_module_to_package tool."""

    def test_convert_simple_module(self, temp_project):
        # Create module
        (temp_project / "utils.py").write_text(
            """def helper():
    return 42
"""
        )

        # Create file that imports from module
        (temp_project / "main.py").write_text(
            """from utils import helper

result = helper()
"""
        )

        result = json.loads(
            convert_module_to_package(str(temp_project), "utils.py")
        )
        assert result["success"] is True
        assert result["new_module_path"] == "utils/utils.py"

        # Check structure
        assert not (temp_project / "utils.py").exists()
        assert (temp_project / "utils").is_dir()
        assert (temp_project / "utils" / "__init__.py").exists()
        assert (temp_project / "utils" / "utils.py").exists()
        assert "def helper" in (temp_project / "utils" / "utils.py").read_text()

        # Check import was updated
        main_content = (temp_project / "main.py").read_text()
        assert "from utils.utils import helper" in main_content

    def test_convert_nested_module(self, temp_project):
        # Create Django-like structure
        views = temp_project / "app" / "views"
        views.mkdir(parents=True)
        (temp_project / "app" / "__init__.py").write_text("")
        (views / "__init__.py").write_text("")
        (views / "service_contractor.py").write_text(
            """class ServiceContractorListView:
    pass

class ServiceContractorDetailView:
    pass
"""
        )

        # Create URL file that imports
        (temp_project / "app" / "urls.py").write_text(
            """from app.views.service_contractor import ServiceContractorListView, ServiceContractorDetailView

urlpatterns = []
"""
        )

        result = json.loads(
            convert_module_to_package(str(temp_project), "app/views/service_contractor.py")
        )
        assert result["success"] is True
        assert result["new_module_path"] == "app/views/service_contractor/service_contractor.py"

        # Check structure
        assert not (views / "service_contractor.py").exists()
        assert (views / "service_contractor").is_dir()
        assert (views / "service_contractor" / "__init__.py").exists()
        assert (views / "service_contractor" / "service_contractor.py").exists()

        # Check import was updated
        urls_content = (temp_project / "app" / "urls.py").read_text()
        assert "from app.views.service_contractor.service_contractor import" in urls_content
        assert "ServiceContractorListView" in urls_content
        assert "ServiceContractorDetailView" in urls_content

    def test_convert_module_not_py_file(self, temp_project):
        (temp_project / "folder").mkdir()

        result = json.loads(
            convert_module_to_package(str(temp_project), "folder")
        )
        assert result["success"] is False
        assert "must be a .py file" in result["error"]

    def test_convert_module_target_dir_exists(self, temp_project):
        # Create module
        (temp_project / "utils.py").write_text("def helper(): pass\n")

        # Create directory with same name (e.g. from failed previous attempt)
        (temp_project / "utils").mkdir()

        result = json.loads(
            convert_module_to_package(str(temp_project), "utils.py")
        )
        assert result["success"] is False
        assert "already exists" in result["error"]

    def test_convert_module_warns_about_string_refs(self, temp_project):
        # Create module
        (temp_project / "mymodule.py").write_text(
            """class MyClass:
    pass
"""
        )

        # Create test file with mock.patch string reference
        (temp_project / "test_mymodule.py").write_text(
            """from unittest import mock

@mock.patch("mymodule.MyClass")
def test_something():
    pass
"""
        )

        result = json.loads(
            convert_module_to_package(str(temp_project), "mymodule.py")
        )
        assert result["success"] is True

        # Should warn about the string reference in mock.patch
        assert "warning_string_references" in result
        assert len(result["warning_string_references"]) > 0
        assert any("test_mymodule.py" in ref for ref in result["warning_string_references"])


class TestConvertModuleToInit:
    """Tests for convert_module_to_init tool."""

    def test_convert_simple_module(self, temp_project):
        # Create module
        (temp_project / "utils.py").write_text(
            """def helper():
    return 42

class MyClass:
    pass
"""
        )

        # Create file that imports from module
        (temp_project / "main.py").write_text(
            """from utils import helper, MyClass

result = helper()
"""
        )

        result = json.loads(
            convert_module_to_init(str(temp_project), "utils.py")
        )
        assert result["success"] is True
        assert result["new_path"] == "utils/__init__.py"
        assert result["package_dir"] == "utils"

        # Check structure
        assert not (temp_project / "utils.py").exists()
        assert (temp_project / "utils").is_dir()
        assert (temp_project / "utils" / "__init__.py").exists()
        assert "def helper" in (temp_project / "utils" / "__init__.py").read_text()

        # Import should still work (unchanged!)
        main_content = (temp_project / "main.py").read_text()
        assert "from utils import helper, MyClass" in main_content

    def test_convert_nested_module(self, temp_project):
        # Create Django-like structure
        views = temp_project / "app" / "views"
        views.mkdir(parents=True)
        (temp_project / "app" / "__init__.py").write_text("")
        (views / "__init__.py").write_text("")
        (views / "customer_order.py").write_text(
            """class CustomerOrderListView:
    pass

class CustomerOrderDetailView:
    pass
"""
        )

        # Create URL file that imports
        (temp_project / "app" / "urls.py").write_text(
            """from app.views.customer_order import CustomerOrderListView

urlpatterns = []
"""
        )

        result = json.loads(
            convert_module_to_init(str(temp_project), "app/views/customer_order.py")
        )
        assert result["success"] is True
        assert result["new_path"] == "app/views/customer_order/__init__.py"

        # Check structure
        assert not (views / "customer_order.py").exists()
        assert (views / "customer_order").is_dir()
        assert (views / "customer_order" / "__init__.py").exists()

        # Import should still work (unchanged!)
        urls_content = (temp_project / "app" / "urls.py").read_text()
        assert "from app.views.customer_order import CustomerOrderListView" in urls_content

    def test_convert_module_target_dir_exists(self, temp_project):
        (temp_project / "utils.py").write_text("def helper(): pass\n")
        (temp_project / "utils").mkdir()

        result = json.loads(
            convert_module_to_init(str(temp_project), "utils.py")
        )
        assert result["success"] is False
        assert "already exists" in result["error"]

    def test_convert_module_not_found(self, temp_project):
        result = json.loads(
            convert_module_to_init(str(temp_project), "nonexistent.py")
        )
        assert result["success"] is False
        assert "does not exist" in result["error"]

    def test_convert_module_rejects_absolute_path_outside_project(self, tmp_path):
        project = tmp_path / "proj"
        project.mkdir()
        outside = tmp_path / "outside.py"
        outside.write_text("x = 1\n")

        result = json.loads(convert_module_to_init(str(project), str(outside)))

        assert result["success"] is False
        assert "outside the project" in result["error"]
        assert outside.read_text() == "x = 1\n"
        assert not (tmp_path / "outside").exists()

    def test_convert_module_rejects_parent_traversal(self, tmp_path):
        project = tmp_path / "proj"
        project.mkdir()
        outside = tmp_path / "outside.py"
        outside.write_text("x = 1\n")

        result = json.loads(convert_module_to_init(str(project), "../outside.py"))

        assert result["success"] is False
        assert "outside the project" in result["error"]
        assert outside.read_text() == "x = 1\n"
        assert not (tmp_path / "outside").exists()

    def test_convert_module_rejects_symlink_leaving_project(self, tmp_path):
        project = tmp_path / "proj"
        project.mkdir()
        outside = tmp_path / "outside.py"
        outside.write_text("from .a import b\n")
        (project / "link.py").symlink_to(outside)

        result = json.loads(convert_module_to_init(str(project), "link.py"))

        assert result["success"] is False
        assert "outside the project" in result["error"]
        assert outside.read_text() == "from .a import b\n"

    def test_convert_module_accepts_absolute_path_inside_project(self, temp_project):
        (temp_project / "utils.py").write_text("def helper(): pass\n")

        result = json.loads(
            convert_module_to_init(str(temp_project), str(temp_project / "utils.py"))
        )

        assert result["success"] is True, result.get("error")
        assert result["new_path"] == os.path.join("utils", "__init__.py")
        assert (temp_project / "utils" / "__init__.py").exists()


class TestMoveAndRenameModule:
    """Tests for move_and_rename_module tool."""

    def test_move_and_explicit_rename(self, temp_project):
        # Create Django-like structure
        views = temp_project / "app" / "views"
        views.mkdir(parents=True)
        (temp_project / "app" / "__init__.py").write_text("")
        (views / "__init__.py").write_text("")
        (views / "service_contractor_extra.py").write_text(
            """class ServiceContractorExtraView:
    pass
"""
        )

        # Create package to move into
        sc_pkg = views / "service_contractor"
        sc_pkg.mkdir()
        (sc_pkg / "__init__.py").write_text("")

        # Create URL file that imports
        (temp_project / "app" / "urls.py").write_text(
            """from app.views.service_contractor_extra import ServiceContractorExtraView

urlpatterns = []
"""
        )

        result = json.loads(
            move_and_rename_module(
                str(temp_project),
                "app/views/service_contractor_extra.py",
                "app/views/service_contractor",
                new_name="extra"
            )
        )
        assert result["success"] is True

        # Check old file gone
        assert not (views / "service_contractor_extra.py").exists()

        # Check new file exists
        assert (sc_pkg / "extra.py").exists()
        assert "class ServiceContractorExtraView" in (sc_pkg / "extra.py").read_text()

        # Check import was updated
        urls_content = (temp_project / "app" / "urls.py").read_text()
        assert "from app.views.service_contractor.extra import ServiceContractorExtraView" in urls_content

    def test_move_and_autodetect_rename(self, temp_project):
        # Create structure
        views = temp_project / "views"
        views.mkdir()
        (views / "__init__.py").write_text("")
        (views / "customer_order_mixins.py").write_text(
            """class CustomerOrderMixin:
    pass
"""
        )

        # Create package with matching name
        co_pkg = views / "customer_order"
        co_pkg.mkdir()
        (co_pkg / "__init__.py").write_text("")

        # Create file that imports
        (temp_project / "main.py").write_text(
            """from views.customer_order_mixins import CustomerOrderMixin

obj = CustomerOrderMixin()
"""
        )

        # Auto-detect: customer_order_mixins → customer_order/mixins
        result = json.loads(
            move_and_rename_module(
                str(temp_project),
                "views/customer_order_mixins.py",
                "views/customer_order"
                # new_name=None triggers auto-detect
            )
        )
        assert result["success"] is True

        # Check file was moved and renamed
        assert not (views / "customer_order_mixins.py").exists()
        assert (co_pkg / "mixins.py").exists()

        # Check import updated
        main_content = (temp_project / "main.py").read_text()
        assert "from views.customer_order.mixins import CustomerOrderMixin" in main_content

    def test_move_without_rename_no_prefix(self, temp_project):
        # When module name doesn't start with dest folder name, just move
        lib = temp_project / "lib"
        lib.mkdir()
        (lib / "__init__.py").write_text("")

        (temp_project / "helpers.py").write_text(
            """def help_func():
    return 42
"""
        )

        (temp_project / "main.py").write_text(
            """from helpers import help_func

result = help_func()
"""
        )

        result = json.loads(
            move_and_rename_module(
                str(temp_project),
                "helpers.py",
                "lib"
                # new_name=None, but "helpers" doesn't start with "lib_"
            )
        )
        assert result["success"] is True

        # Should just move without rename
        assert not (temp_project / "helpers.py").exists()
        assert (lib / "helpers.py").exists()

        # Import updated
        main_content = (temp_project / "main.py").read_text()
        assert "from lib.helpers import help_func" in main_content

    def test_move_and_rename_not_py_file(self, temp_project):
        (temp_project / "folder").mkdir()

        result = json.loads(
            move_and_rename_module(str(temp_project), "folder", "dest")
        )
        assert result["success"] is False
        # Input errors are reported plainly, not as "Unexpected error: ..."
        assert result["error"] == "module_path must be a .py file, got: folder"

    def test_move_with_conflicting_imports_workaround(self, temp_project):
        """Preserve imports of the destination package while moving a module into it."""
        views = temp_project / "views"
        views.mkdir()
        (views / "__init__.py").write_text("")

        # Create destination package
        sc_pkg = views / "service_contractor"
        sc_pkg.mkdir()
        (sc_pkg / "__init__.py").write_text(
            """class ServiceContractorListView:
    pass
"""
        )

        # Create module to be moved
        (views / "service_contractor_extra.py").write_text(
            """class ServiceContractorExtraView:
    pass
"""
        )

        # This client imports from both the destination package and the module.
        (temp_project / "urls.py").write_text(
            """from views.service_contractor import ServiceContractorListView
from views.service_contractor_extra import ServiceContractorExtraView

urlpatterns = [ServiceContractorListView, ServiceContractorExtraView]
"""
        )

        result = json.loads(
            move_and_rename_module(
                str(temp_project),
                "views/service_contractor_extra.py",
                "views/service_contractor",
                new_name="extra"
            )
        )

        assert result["success"] is True, f"Failed: {result.get('error')}"

        # Module should be moved and renamed
        assert not (views / "service_contractor_extra.py").exists()
        assert (sc_pkg / "extra.py").exists()

        urls_content = (temp_project / "urls.py").read_text()
        assert "from views.service_contractor.extra import ServiceContractorExtraView" in urls_content
        # Original import should still be there
        assert "from views.service_contractor import ServiceContractorListView" in urls_content

        assert "urls.py" in result["changed_files"]

    def test_move_with_conflicting_relative_imports(self, temp_project):
        """Update a valid relative import from the destination into its parent."""
        views = temp_project / "views"
        views.mkdir()
        (views / "__init__.py").write_text("")

        sc_pkg = views / "service_contractor"
        sc_pkg.mkdir()
        (sc_pkg / "__init__.py").write_text(
            """from .base import ServiceContractorBase
from ..service_contractor_extra import ServiceContractorExtraView
"""
        )
        (sc_pkg / "base.py").write_text(
            """class ServiceContractorBase:
    pass
"""
        )

        # Create module to be moved (currently outside the package, will move inside)
        (views / "service_contractor_extra.py").write_text(
            """class ServiceContractorExtraView:
    pass
"""
        )

        # Also create a file with absolute imports for completeness
        (temp_project / "urls.py").write_text(
            """from views.service_contractor import ServiceContractorBase
from views.service_contractor_extra import ServiceContractorExtraView

urlpatterns = []
"""
        )

        result = json.loads(
            move_and_rename_module(
                str(temp_project),
                "views/service_contractor_extra.py",
                "views/service_contractor",
                new_name="extra"
            )
        )

        assert result["success"] is True, f"Failed: {result.get('error')}"

        # Module should be moved and renamed
        assert not (views / "service_contractor_extra.py").exists()
        assert (sc_pkg / "extra.py").exists()

        init_content = (sc_pkg / "__init__.py").read_text()
        assert any(
            statement in init_content
            for statement in (
                "from .extra import ServiceContractorExtraView",
                "from views.service_contractor.extra import ServiceContractorExtraView",
            )
        )
        assert "from .base import ServiceContractorBase" in init_content  # unchanged

        # Check that urls.py absolute import was also fixed
        urls_content = (temp_project / "urls.py").read_text()
        assert "from views.service_contractor.extra import ServiceContractorExtraView" in urls_content


class TestRefactoringIntegrity:
    def test_project_open_has_no_rope_metadata(self, temp_project):
        project = get_project(str(temp_project))
        assert project.ropefolder is None
        assert not (temp_project / ".ropeproject").exists()

    @pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
    def test_move_does_not_change_git_index(self, temp_project):
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}

        def git(*args):
            return subprocess.run(
                ["git", "-C", str(temp_project), *args],
                check=True,
                capture_output=True,
                timeout=10,
                env=env,
            ).stdout

        source = temp_project / "helper.py"
        source.write_text("VALUE = 1\n")
        package = temp_project / "pkg"
        package.mkdir()
        (package / "__init__.py").touch()
        git("init", "--quiet")
        git("add", "helper.py", "pkg/__init__.py")
        before = git("ls-files", "--stage")

        result = json.loads(move_module(str(temp_project), source.name, package.name))

        assert result["success"] is True, result
        assert not source.exists()
        assert (package / source.name).read_text() == "VALUE = 1\n"
        assert git("ls-files", "--stage") == before

    def test_inline_refuses_assignment_sharing_a_line(self, temp_project):
        source = temp_project / "example.py"
        original = 'def run():\n    print("count"); count = 3\n    return count\n'
        source.write_text(original)

        result = json.loads(inline_variable(str(temp_project), source.name, "count", 2))

        assert result["success"] is False
        assert source.read_text() == original

    def test_rename_preserves_existing_binding_in_same_scope(self, temp_project):
        source = temp_project / "example.py"
        original = "def first(): return 1\ndef second(): return 2\n"
        source.write_text(original)

        result = json.loads(rename_symbol(str(temp_project), source.name, "first", "second"))

        assert result["success"] is False
        assert source.read_text() == original

    def test_move_preserves_existing_binding_in_destination(self, temp_project):
        source = temp_project / "example.py"
        source.write_text("def total(): return 1\n")
        target = temp_project / "other.py"
        target.write_text("def total(): return 2\n")

        result = json.loads(move_symbol(str(temp_project), source.name, "total", target.name))

        assert result["success"] is False
        assert source.read_text() == "def total(): return 1\n"
        assert target.read_text() == "def total(): return 2\n"

    def test_failed_package_conversion_restores_files(self, temp_project, monkeypatch):
        source = temp_project / "helper.py"
        source.write_text("VALUE = 1\n")
        client = temp_project / "client.py"
        client.write_text("from helper import VALUE\n")

        def fail_rename(*args, **kwargs):
            raise RuntimeError("injected rename failure")

        monkeypatch.setattr("rope_mcp_server.refactoring.Rename.get_changes", fail_rename)
        result = json.loads(convert_module_to_package(str(temp_project), source.name))

        assert result["success"] is False
        assert "injected rename failure" in result["error"]
        assert source.read_text() == "VALUE = 1\n"
        assert client.read_text() == "from helper import VALUE\n"
        assert sorted(p.name for p in temp_project.glob("helper*")) == [source.name]

    def test_failed_initializer_write_keeps_source(self, temp_project, monkeypatch):
        package = temp_project / "pkg"
        package.mkdir()
        source = package / "helper.py"
        original = "from .sibling import VALUE\n"
        source.write_text(original)

        def fail_copy_mode(*args, **kwargs):
            raise OSError("injected metadata write failure")

        monkeypatch.setattr("rope_mcp_server.refactoring.shutil.copymode", fail_copy_mode)
        result = json.loads(convert_module_to_init(str(temp_project), "pkg/helper.py"))

        assert result["success"] is False
        assert "injected metadata write failure" in result["error"]
        assert source.read_text() == original
        assert not (package / "helper").exists()

    def test_refuses_invalid_rename_without_writing(self, temp_project):
        source = temp_project / "math_ops.py"
        original = "def triple(value):\n    return value * 3\n"
        source.write_text(original)

        result = json.loads(rename_symbol(str(temp_project), source.name, "triple", "two words"))

        assert result["success"] is False
        assert source.read_text() == original

    def test_move_preserves_existing_destination(self, temp_project):
        package = temp_project / "pkg"
        package.mkdir()
        (package / "__init__.py").touch()
        source = temp_project / "helper.py"
        source.write_text("VALUE = 1\n")
        target = package / "helper.py"
        target.write_text("VALUE = 2\n")

        result = json.loads(move_module(str(temp_project), source.name, package.name))

        assert result["success"] is False
        assert source.read_text() == "VALUE = 1\n"
        assert target.read_text() == "VALUE = 2\n"

    def test_failed_second_step_restores_move_and_imports(self, temp_project, monkeypatch):
        package = temp_project / "pkg"
        package.mkdir()
        (package / "__init__.py").touch()
        source = temp_project / "helper.py"
        source.write_text("VALUE = 1\n")
        client = temp_project / "client.py"
        original = "from helper import VALUE\n"
        client.write_text(original)

        def fail_rename(*args, **kwargs):
            raise RuntimeError("injected rename failure")

        monkeypatch.setattr("rope_mcp_server.refactoring.Rename.get_changes", fail_rename)
        result = json.loads(move_and_rename_module(str(temp_project), source.name, package.name, "moved"))

        assert result["success"] is False
        assert "injected rename failure" in result["error"]
        assert source.read_text() == "VALUE = 1\n"
        assert client.read_text() == original
        assert not (package / source.name).exists()

    def test_failed_symbol_move_does_not_create_destination(self, temp_project, monkeypatch):
        source = temp_project / "helper.py"
        source.write_text("def helper():\n    return 1\n")

        def fail_move(*args, **kwargs):
            raise RuntimeError("injected move failure")

        monkeypatch.setattr("rope.refactor.move.MoveGlobal.get_changes", fail_move)
        result = json.loads(move_symbol(str(temp_project), source.name, "helper", "new.py"))

        assert result["success"] is False
        assert not (temp_project / "new.py").exists()

    def test_conflicting_imports_do_not_edit_literals_or_backup_files(self, temp_project):
        package = temp_project / "app" / "pkg"
        package.mkdir(parents=True)
        (package.parent / "__init__.py").touch()
        (package / "__init__.py").write_text("BASE = 10\n")
        (package.parent / "extra.py").write_text("VALUE = 1\n")
        client = temp_project / "client.py"
        statement = 'message = "from app.extra import VALUE"'
        client.write_text(f"import app.pkg\nimport app.extra\n{statement}\nresult = app.pkg.BASE + app.extra.VALUE\n")
        backup = temp_project / "client.py._rope_hidden"
        backup.write_text("unrelated data")

        result = json.loads(move_and_rename_module(str(temp_project), "app/extra.py", "app/pkg", "added"))

        assert result["success"] is True, result
        assert backup.read_text() == "unrelated data"
        assert statement in client.read_text()
        assert "import app.pkg\n" in client.read_text()
        assert "import app.pkg.added\n" in client.read_text()
        assert "app.pkg.BASE + app.pkg.added.VALUE" in client.read_text()

    def test_convert_preserves_encoding_and_all_relative_imports_on_a_line(self, temp_project):
        package = temp_project / "pkg"
        package.mkdir()
        source = package / "helper.py"
        source.write_bytes(b"# coding: latin-1\r\nfrom .a import x; title = 'caf\xe9'; from .b import y\r\n")

        result = json.loads(convert_module_to_init(str(temp_project), "pkg/helper.py"))

        assert result["success"] is True, result
        assert (package / "helper" / "__init__.py").read_bytes() == (
            b"# coding: latin-1\r\nfrom ..a import x; title = 'caf\xe9'; from ..b import y\r\n"
        )

    def test_symbol_position_tracks_legal_definition_spacing(self):
        source = "async   def f(x: float):\n    pass\n"

        offset = find_symbol_offset(source, "f")

        assert source[offset:].startswith("f(x:")
        assert list_top_level_symbols(source)[0].col_offset == offset

    def test_duplicate_top_level_definitions_are_ambiguous(self):
        source = "def f():\n    pass\n\ndef f():\n    pass\n"

        with pytest.raises(ValueError, match="ambiguous"):
            find_symbol_offset(source, "f")


class TestMcpTools:
    """Calls through the registered MCP tools, as a client would make them."""

    async def test_tool_parameters_match_function_signature(self):
        from fastmcp import Client

        from rope_mcp_server.server import mcp

        async with Client(mcp) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
        params = tools["rename_symbol"].inputSchema
        assert set(params["properties"]) == {
            "project_path",
            "file_path",
            "symbol_name",
            "new_name",
        }
        assert set(params["required"]) == set(params["properties"])

    async def test_tool_call_success_and_error(self, temp_project):
        from fastmcp import Client

        from rope_mcp_server.server import mcp

        (temp_project / "a.py").write_text("class Foo:\n    pass\n")

        async with Client(mcp) as client:
            ok = await client.call_tool(
                "rename_symbol",
                {
                    "project_path": str(temp_project),
                    "file_path": "a.py",
                    "symbol_name": "Foo",
                    "new_name": "Bar",
                },
            )
            err = await client.call_tool(
                "move_and_rename_module",
                {
                    "project_path": str(temp_project),
                    "module_path": "a.txt",
                    "dest_folder": "pkg",
                },
            )

        assert json.loads(ok.data) == {"success": True, "changed_files": ["a.py"]}
        assert json.loads(err.data) == {
            "success": False,
            "error": "module_path must be a .py file, got: a.txt",
        }


class TestPathsStayInProject:
    """No tool may read or write a file outside the project directory."""

    @pytest.fixture
    def layout(self, tmp_path):
        """tmp_path/proj is the project; everything else in tmp_path is outside it."""
        project = tmp_path / "proj"
        project.mkdir()
        (project / "a.py").write_text("x = 1\nclass Foo:\n    pass\n")
        (project / "pkg").mkdir()
        (project / "pkg" / "__init__.py").write_text("")
        (tmp_path / "outside.py").write_text("x = 1\nclass Foo:\n    pass\n")
        (tmp_path / "outdir").mkdir()
        (tmp_path / "outdir" / "__init__.py").write_text("")
        (project / "link.py").symlink_to(tmp_path / "outside.py")
        (project / "linkdir").symlink_to(tmp_path / "outdir")
        yield tmp_path, project
        close_all_projects()

    @staticmethod
    def _outside_snapshot(tmp_path):
        return {
            str(p.relative_to(tmp_path)): p.read_bytes()
            for p in sorted(tmp_path.rglob("*"))
            if p.is_file() and not p.is_relative_to(tmp_path / "proj")
        }

    # Each call gets (project, bad path); bad paths are built per kind below.
    SOURCE_CALLS: ClassVar[dict[str, Callable[[str, str], str]]] = {
        "list_symbols": lambda p, bad: list_symbols(p, bad),
        "move_symbol": lambda p, bad: move_symbol(p, bad, "Foo", "dest.py"),
        "rename_symbol": lambda p, bad: rename_symbol(p, bad, "Foo", "Bar"),
        "extract_method": lambda p, bad: extract_method(p, bad, 1, 0, 1, 5, "m"),
        "inline_variable": lambda p, bad: inline_variable(p, bad, "x", 1),
        "move_module": lambda p, bad: move_module(p, bad, "pkg"),
        "move_and_rename_module": lambda p, bad: move_and_rename_module(p, bad, "pkg"),
        "convert_module_to_package": lambda p, bad: convert_module_to_package(p, bad),
        "convert_module_to_init": lambda p, bad: convert_module_to_init(p, bad),
    }
    DEST_CALLS: ClassVar[dict[str, Callable[[str, str], str]]] = {
        "move_symbol": lambda p, bad: move_symbol(p, "a.py", "Foo", bad + "/x.py"),
        "move_module": lambda p, bad: move_module(p, "a.py", bad),
        "move_and_rename_module": lambda p, bad: move_and_rename_module(p, "a.py", bad),
    }

    @pytest.mark.parametrize("kind", ["parent", "absolute", "symlink"])
    @pytest.mark.parametrize("tool", sorted(SOURCE_CALLS))
    def test_source_path_outside_project_is_refused(self, layout, tool, kind):
        tmp_path, project = layout
        bad = {
            "parent": "../outside.py",
            "absolute": str(tmp_path / "outside.py"),
            "symlink": "link.py",
        }[kind]
        before = self._outside_snapshot(tmp_path)

        result = json.loads(self.SOURCE_CALLS[tool](str(project), bad))

        assert result["success"] is False
        assert "outside the project" in result["error"]
        assert self._outside_snapshot(tmp_path) == before

    @pytest.mark.parametrize("kind", ["parent", "absolute", "symlink"])
    @pytest.mark.parametrize("tool", sorted(DEST_CALLS))
    def test_destination_outside_project_is_refused(self, layout, tool, kind):
        tmp_path, project = layout
        bad = {
            "parent": "../outdir",
            "absolute": str(tmp_path / "outdir"),
            "symlink": "linkdir",
        }[kind]
        before = self._outside_snapshot(tmp_path)

        result = json.loads(self.DEST_CALLS[tool](str(project), bad))

        assert result["success"] is False
        assert "outside the project" in result["error"]
        assert self._outside_snapshot(tmp_path) == before
        assert (project / "a.py").exists()

    def test_absolute_path_inside_project_still_works(self, layout):
        _, project = layout

        result = json.loads(rename_symbol(str(project), str(project / "a.py"), "Foo", "Bar"))

        assert result["success"] is True, result.get("error")
        assert "class Bar" in (project / "a.py").read_text()

    @pytest.mark.parametrize("dest", ["", "."])
    @pytest.mark.parametrize("module", ["foo", "_foo"])
    def test_move_and_rename_module_to_project_root(self, temp_project, dest, module):
        (temp_project / "pkg").mkdir()
        (temp_project / "pkg" / "__init__.py").write_text("")
        filename = f"{module}.py"
        (temp_project / "pkg" / filename).write_text("def f():\n    return 1\n")
        (temp_project / "main.py").write_text(f"from pkg.{module} import f\nprint(f())\n")

        result = json.loads(move_and_rename_module(str(temp_project), f"pkg/{filename}", dest))

        assert result["success"] is True, result.get("error")
        assert result["new_path"] == filename
        assert filename in result["changed_files"]
        assert (temp_project / filename).exists()
        assert (temp_project / "main.py").read_text().startswith(f"from {module} import f\n")
