Rope feature coverage
=====================

This document compares the MCP tools registered in
``src/rope_mcp_server/server.py`` with Rope's documented capabilities.
It describes the current implementation, not a roadmap or a guarantee that
all Rope options are available through MCP.

Summary
-------

The server exposes **10 MCP tools**:

* Eight tools change code or file layout.
* ``list_symbols`` inspects a file using Python's AST, not Rope's semantic APIs.
* ``close_rope_project`` closes a cached Rope project.

These tools cover roughly **five of the 14 refactoring families** listed in
Rope's `library documentation`_: rename, move, extract, inline, and
module-to-package conversion. Several families have only partial coverage.
The conversion tools provide equivalent workflows through filesystem
operations or a combination of Rope move and rename operations; they do not
wrap ``rope.refactor.topackage`` directly.

This is a family-level comparison, not a percentage of Rope's API. Rope warns
that its own refactoring list may be out of date, and a tool count does not
measure the number of distinct capabilities: several tools compose the same
underlying operations.

Exposed tools
-------------

.. list-table:: Current MCP surface
   :header-rows: 1
   :widths: 27 43 30

   * - Tool
     - Available behavior
     - Scope and limitations
   * - ``rename_symbol``
     - Rename a class, function, or method and update references through Rope.
     - Finds a definition by its unqualified name; cannot select variables,
       parameters, or modules.
   * - ``move_symbol``
     - Move a class or function into another file, updating imports through Rope.
     - Accepts a destination file, not the destination attribute required by
       Rope's move-method refactoring.
   * - ``move_module``
     - Move a module or package into another folder, updating imports through
       Rope.
     - No rename argument.
   * - ``move_and_rename_module``
     - Move a Python module and optionally rename it, with prefix-based name
       detection.
     - Composes Rope move and rename operations. Includes a workaround that
       temporarily hides files with conflicting imports, then repairs them.
   * - ``extract_method``
     - Extract a selected code region as a function or method.
     - No extract-variable operation.
   * - ``inline_variable``
     - Inline a variable selected by name and line number.
     - No inline-method or inline-parameter operation.
   * - ``convert_module_to_init``
     - Transform ``foo.py`` into ``foo/__init__.py``, retaining its import path.
     - Uses filesystem operations, not a Rope refactoring.
   * - ``convert_module_to_package``
     - Transform ``foo.py`` into ``foo/foo.py`` with a package
       ``__init__.py``, updating imports through Rope.
     - Composes move and rename operations; may report string references that
       need manual review.
   * - ``list_symbols``
     - List top-level classes, functions, and variable assignments in a file.
     - Uses Python's AST; does not provide semantic references or navigation.
   * - ``close_rope_project``
     - Close a cached Rope project and release resources.
     - Lifecycle management, not a refactoring.

Partial coverage
----------------

Rope's rename API supports more targets than ``rename_symbol`` exposes.
The server's ``find_symbol_offset`` helper in
``src/rope_mcp_server/offset.py`` searches class and function definitions,
including methods and async functions. It does not locate variable or
parameter definitions. It also selects the first matching definition found
by the AST walk, so duplicate names cannot be disambiguated by qualified
name or source position.

There is no standalone module/package rename tool. Module rename is available
as part of ``move_and_rename_module``.

Rope can move methods between classes using a destination attribute. The
server's file-to-file ``move_symbol`` interface does not expose that workflow.
Extraction is limited to functions/methods, and inlining is limited to variables.

Unexposed refactoring families
------------------------------

The remaining nine families in Rope's documented list have no MCP tool:

* ``rope.refactor.restructure``: transform code using structural patterns.
* ``rope.refactor.usefunction``: replace matching code with calls to an
  existing function.
* ``rope.refactor.method_object``: replace a function or method with a
  method object.
* ``rope.refactor.change_signature``: change a function or method signature.
* ``rope.refactor.introduce_factory``: introduce a factory for a class.
* ``rope.refactor.introduce_parameter``: introduce a function parameter.
* ``rope.refactor.encapsulate_field``: generate accessors and update field uses.
* ``rope.refactor.localtofield``: convert a local variable into a field.
* ``rope.refactor.importutils``: organize or manipulate imports as a
  standalone operation.

Automatic import updates during supported refactorings do not constitute an
exposed organize-imports tool.

Unexposed IDE and workflow capabilities
---------------------------------------

The server does not expose Rope's completion, auto-import, definition lookup,
find-occurrences, documentation lookup, or Python-element generation helpers.
``list_symbols`` is a syntactic inventory, not a substitute for those APIs.

Refactoring tools apply changes immediately. There are no MCP tools for
previewing a change set, approving it before application, or invoking Rope's
undo/redo history. Custom filesystem changes and manual import repairs also
should not be assumed to participate in Rope's history.

Sources and maintenance
-----------------------

The tool registrations in ``src/rope_mcp_server/server.py`` define what MCP
clients can call. Implementations live in
``src/rope_mcp_server/refactoring.py``; symbol selection lives in
``src/rope_mcp_server/offset.py``.

Compare those files with the upstream `library documentation`_ and
`feature overview`_ when adding tools or revising this inventory. The upstream
links track Rope's default branch, so check the installed Rope version before
relying on a particular API.

.. _library documentation: https://github.com/python-rope/rope/blob/master/docs/library.rst
.. _feature overview: https://github.com/python-rope/rope/blob/master/docs/rope.rst
