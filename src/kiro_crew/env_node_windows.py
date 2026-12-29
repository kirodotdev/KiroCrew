"""Windows default roots of the Node version managers :mod:`kiro_crew.env` scans.

On Windows fnm, nvm-windows and Volta keep Node under ``%APPDATA%``,
``%LOCALAPPDATA%`` or ``%ProgramFiles%``, and fnm puts ``node.exe`` directly in
``installation\\`` (no ``bin``); the nodejs.org installer puts it in
``%ProgramFiles%\\nodejs``. :mod:`kiro_crew.env` scans these only on
Windows, AFTER its POSIX and macOS lists. Each candidate is still probed (an
executable ``node``, or ``is_dir`` for MCP-binary discovery), so an absent root
drops out. Volta's dirs also go on ``env.augmented_path``: a shim dir appears in
BOTH lists. The installer folder goes there too, as its last extra, behind every
version manager's dirs.
"""

from __future__ import annotations

import os

from kiro_crew import platform_compat

# Per-version roots, globbed like ``env._NODE_MANAGER_GLOBS``.
MANAGER_GLOBS = (
    "{appdata}/fnm/node-versions/*/installation",
    "{appdata}/nvm/*",
)
# Shim / single-dir roots, like ``env._NODE_MANAGER_DIRS``.
MANAGER_DIRS = (
    "{localappdata}/Volta/bin",
    "{programfiles}/Volta",
)
# The nodejs.org installer's machine-wide folder: ranked after every version manager.
INSTALLER_DIRS = ("{programfiles}/nodejs",)
# npm's default global prefix, where ``npm i -g`` writes a package's shims
# (``<name>``, ``<name>.cmd``, ``<name>.ps1``). NOT on ``env.augmented_path``:
# only the self-served harness resolver (``acp.launch._resolve_self_served_bin``)
# searches it, for a row that installs with ``npm i -g``.
NPM_GLOBAL_DIRS = ("{appdata}/npm",)


def roots(home: str, pinned_home: str | None) -> dict[str, str]:
    """The roots :data:`MANAGER_GLOBS`, :data:`MANAGER_DIRS` and :data:`INSTALLER_DIRS` use.

    ``APPDATA`` / ``LOCALAPPDATA`` name the account running this process, so a
    *pinned_home* for another account uses that home's ``AppData`` instead
    (as ``env._windows_toolbox_bin_dir`` does); a relative value is ignored.
    ``ProgramFiles`` is machine-wide; unset or relative stays empty, so its
    entry is skipped rather than formatted into a rootless path.
    """

    def _base(var: str, *fallback: str) -> str:
        value = os.environ.get(var, "") if pinned_home is None else ""
        return value if os.path.isabs(value) else os.path.join(home, *fallback)

    program_files = os.environ.get("ProgramFiles", "")
    return {
        "appdata": _base("APPDATA", "AppData", "Roaming"),
        "localappdata": _base("LOCALAPPDATA", "AppData", "Local"),
        "programfiles": program_files if os.path.isabs(program_files) else "",
    }


def manager_globs(home: str, pinned_home: str | None = None) -> tuple[str, ...]:
    """:data:`MANAGER_GLOBS` formatted for this host; empty off Windows.

    Braces in the formatted roots are escaped, because
    ``env._manager_version_bin_dirs`` calls ``str.format`` on each pattern again.
    """
    if not platform_compat.IS_WINDOWS:
        return ()
    values = roots(home, pinned_home)
    return tuple(g.format(**values).replace("{", "{{").replace("}", "}}") for g in MANAGER_GLOBS)


def manager_dirs(
    home: str, pinned_home: str | None = None, templates: tuple[str, ...] = MANAGER_DIRS
) -> list[str]:
    """*templates* (:data:`MANAGER_DIRS` by default) formatted and normalized for
    this host; empty off Windows.

    Each entry is one absolute dir. A root carrying ``os.pathsep`` or NUL would
    smuggle extra entries onto every PATH built from it, so it is dropped (as
    ``env._validated_bin_dir`` does).
    """
    if not platform_compat.IS_WINDOWS:
        return []
    values = roots(home, pinned_home)
    out: list[str] = []
    for template in templates:
        if any(not v and f"{{{k}}}" in template for k, v in values.items()):
            continue
        entry = os.path.normpath(template.format(**values))
        if os.path.isabs(entry) and os.pathsep not in entry and "\0" not in entry:
            out.append(entry)
    return out


def npm_global_dirs(home: str) -> list[str]:
    """:data:`NPM_GLOBAL_DIRS` for this host's account; empty off Windows.

    The folder npm writes ``npm i -g`` shims into joins the user PATH only for
    new shells, so a gateway started before the install never has it on PATH.
    """
    return manager_dirs(home, None, NPM_GLOBAL_DIRS)
