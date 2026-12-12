"""The gateway's own install: where its package is and its locked frontend build (seam level 72).

An app backend that drives the Kiro Crew install it runs under (it rebuilds the dashboard
of a checkout it manages, or tells which checkout holds the running code) otherwise reads
two private facts: the package's ``__file__`` and the program that builds and stages a
checkout's frontend under the gateway's staging lock. The operator's ``kirocrew`` CLI needs
no name here: ``isolated_python_argv("-P", "-m", "kiro_crew", *args)`` (level 22) is
already the argv the gateway gives its own CLI children.

Each name answers with a path or a list and starts nothing. An argv runs only through a
spawn the caller makes, under that spawn's own sandbox (``run_sandboxed_async`` and the
other spawn names) or a grant the caller already holds, and no environment comes with it:
the caller builds the child's (``minimal_env``). So neither adds reach: the build is the
gateway's own ``frontend.build_and_stage``, which the caller's own child could import, and
the directory is the one this process imported its code from.
"""

from __future__ import annotations

import os
from pathlib import Path

import kiro_crew
from kiro_crew import platform_compat, provider_check_settings

__all__ = ["frontend_build_argv", "running_package_dir"]

#: What the frontend build child runs: the gateway's ``frontend.build_and_stage`` on the
#: checkout, ``npm`` and ``git`` its argv names, exiting 0 only when the new bundle is
#: staged. A fixed literal: the three paths reach the child as ``sys.argv`` entries, never
#: as program text.
_FRONTEND_BUILD_PROGRAM = (
    "import sys;from kiro_crew.frontend import build_and_stage;"
    "sys.exit(0 if build_and_stage(sys.argv[1], npm=sys.argv[2], git=sys.argv[3]) else 1)"
)


def frontend_build_argv(
    repo: str | os.PathLike[str],
    *,
    npm: str | os.PathLike[str],
    git: str | os.PathLike[str],
) -> list[str]:
    """The argv of a child that builds and stages the checkout *repo*'s frontend (seam level 72).

    The child is this gateway's own interpreter running ``kiro_crew.frontend.build_and_stage``
    on *repo*: ``npm run build`` in ``<repo>/website``, then the new bundle staged into
    ``<repo>/src/kiro_crew/static/dist``, both inside the one cross-process staging lock
    (``<repo>/src/kiro_crew/static/.dist.staging.lock``) that every build and stage the
    gateway starts holds, so a peer staging the same checkout never copies half of each
    build. It exits 0 when the new bundle is staged and 1 otherwise, with the reason on its
    output. The program is the gateway's, imported from this interpreter, so a checkout at
    an older revision builds the same way.

    *npm* is the ``npm`` to run (``find_node_tool("npm")``) and *git* the git the
    build-source stamp runs (``trusted_git_bin()``), so the child searches no ``PATH`` for
    either. Each of the three must be a ``str`` or ``os.PathLike`` (``TypeError``
    otherwise) that names one place whatever the working directory and current drive:
    absolute, on Windows with a drive or a share, and holding no NUL (``ValueError``
    otherwise). No file is read: a missing ``npm`` or a folder that is no checkout is the
    child's own failure.

    It builds a list and starts nothing, and it carries no environment: run it through a
    spawn of your own (``run_sandboxed_async``) with the environment you build, under that
    spawn's sandbox. The build, the checkout's ``npm`` scripts included, reaches what that
    sandbox lets it reach.
    """
    paths = [
        _fully_qualified(value, what)
        for what, value in (("repo", repo), ("npm", npm), ("git", git))
    ]
    return list(platform_compat.isolated_python_argv("-P", "-c", _FRONTEND_BUILD_PROGRAM, *paths))


def running_package_dir() -> Path:
    """The directory of the ``kiro_crew`` package this process loaded, resolved (seam level 72).

    ``Path(kiro_crew.__file__).resolve().parent``: for a checkout installed editable it is
    ``<checkout>/src/kiro_crew``, so its parents name the checkout whose code is running; for
    a wheel it is the package folder in the interpreter's ``site-packages``. It answers about
    this process's own import, never another interpreter's (``installed_package_origin``
    asks a venv's interpreter where it would import the package from). A path only: it
    resolves the links in that path and opens or starts nothing.
    """
    return Path(kiro_crew.__file__).resolve().parent


def _fully_qualified(value: object, what: str) -> str:
    """*value* as the path string a child receives, or the refusal of the argv builder."""
    if not isinstance(value, (str, os.PathLike)):
        raise TypeError(f"{what} must be a str or os.PathLike path, not {type(value).__name__}")
    path = os.fspath(value)
    if not isinstance(path, str):
        raise TypeError(f"{what} must name a str path, not {type(path).__name__}")
    if "\x00" in path or not provider_check_settings.is_fully_qualified(path):
        raise ValueError(f"{what} must be an absolute path that holds no NUL")
    return path
