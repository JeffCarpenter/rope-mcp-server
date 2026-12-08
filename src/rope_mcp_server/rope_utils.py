"""Rope utility functions for project caching and change handling."""

import atexit
import os
from pathlib import Path

from rope.base.fscommands import FileSystemCommands
from rope.base.prefs import ImportPrefs
from rope.base.project import Project
from rope.base.resources import File, Resource

_project_cache: dict[str, Project] = {}


class _WorkingTreeProject(Project):
    def is_ignored(self, resource):
        # Do not follow linked files or directories during project-wide scans.
        return resource.pathlib.is_symlink() or super().is_ignored(resource)


def get_project(path: str) -> Project:
    """Get a cached Rope project without executable config or VCS side effects."""
    root = Path(path).resolve()
    if not root.is_dir():
        raise ValueError(f"Project root '{path}' is not an existing directory")
    resolved_path = str(root)
    if resolved_path not in _project_cache:
        project = _WorkingTreeProject(
            resolved_path, ropefolder=None, fscommands=FileSystemCommands()
        )
        # Use 'from module import symbol' style instead of 'import module'
        project.prefs.imports = ImportPrefs(preferred_import_style="from-global")
        _project_cache[resolved_path] = project
        return project
    project = _project_cache[resolved_path]
    # Files may have been edited outside Rope since the last call. Without this,
    # Rope keeps using stale cached modules and misses references.
    project.validate()
    return project


def close_project(path: str) -> None:
    """Close and remove a project from the cache.

    Args:
        path: Root directory of the Python project
    """
    resolved_path = str(Path(path).resolve())
    if resolved_path in _project_cache:
        try:
            _project_cache[resolved_path].close()
        except FileNotFoundError:
            # .ropeproject folder may have been deleted already, that's fine
            pass
        del _project_cache[resolved_path]


def close_all_projects() -> None:
    """Close all cached projects."""
    for project in _project_cache.values():
        try:
            project.close()
        except FileNotFoundError:
            # .ropeproject folder may have been deleted already, that's fine
            pass
    _project_cache.clear()


# Release cached Rope projects when the server process exits.
atexit.register(close_all_projects)


def get_changed_files(changes) -> list[str]:
    """Extract list of changed file paths from Rope ChangeSet.

    Args:
        changes: Rope ChangeSet object

    Returns:
        List of relative file paths that were changed
    """
    return sorted(
        change.path
        for change in changes.get_changed_resources()
        if isinstance(change, Resource)
    )


def path_in_project(project_path: str, path: str) -> tuple[Path, str]:
    """Return (absolute path, path relative to project) for a path in the project.

    Accepts relative or absolute paths. Raises ValueError if the path, or the
    file it points to through symlinks, lies outside the project. The relative
    path is "." for the project root itself.
    """
    root = Path(os.path.abspath(project_path))
    full = Path(os.path.normpath(root / path))
    real_root = root.resolve()
    real_full = full.resolve()
    if not real_full.is_relative_to(real_root):
        raise ValueError(f"Path '{path}' is outside the project '{project_path}'")
    if full.is_relative_to(root):
        return full, os.path.relpath(full, root)
    # Absolute path through another spelling of the root (e.g. a symlinked root)
    return real_full, os.path.relpath(real_full, real_root)


def _rope_name(project: Project, path: str) -> str:
    """Convert a user path to Rope's resource name, refusing paths outside the project.

    Rope joins names onto the project root without checking them, so "../x.py"
    would reach outside the project and "/abs/x.py" would be misread as relative.
    """
    _, rel = path_in_project(project.address, path)
    return "" if rel == "." else rel.replace(os.sep, "/")


def get_resource(project: Project, file_path: str) -> Resource:
    """Get a Rope Resource for a file path.

    Args:
        project: Rope Project instance
        file_path: Path relative to project root, or absolute inside it

    Returns:
        Rope Resource object

    Raises:
        ValueError: If the path lies outside the project
    """
    return project.get_resource(_rope_name(project, file_path))


def get_file_resource(project: Project, file_path: str) -> File:
    """Get an existing file resource, rejecting directories."""
    resource = get_resource(project, file_path)
    if not isinstance(resource, File):
        raise IsADirectoryError(f"'{file_path}' is not a file")
    return resource
