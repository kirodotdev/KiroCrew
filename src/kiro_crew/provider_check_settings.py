"""The settings the provider-binary provenance check reads, as a child must be told them.

``github_runner.validate_provider_executable`` reads the operator's strict mode and the
agent's roots from the process environment. A child that runs the same check (a spawned
app backend calling the backend SDK's ``vetted_executable``) has another environment,
another working directory and maybe another current drive, so it is sent each setting
resolved here, once, and a path is never read twice against two directories. The path
helpers are shared by every path the gateway sends a spawned backend
(``apps.backend_settings_env``).
"""

from __future__ import annotations

import logging
import ntpath
import os

from kiro_crew import github_runner, platform_compat

#: The operator's strict provider-binary switch, by the name the check reads.
STRICT_PROVIDER_BIN_ENV = github_runner.STRICT_PROVIDER_BIN_ENV

logger = logging.getLogger(__name__)


def provider_check_env() -> dict[str, str]:
    """The settings ``validate_provider_executable`` reads from this process's environment.

    For a child that runs the same check and must judge by this process's settings (a
    spawned app backend calling the backend SDK's ``vetted_executable``), each value
    resolved here, once, so the child never reads one against its own working
    directory or drive: the strict mode as this process resolved it, always ``"1"`` or
    ``"0"`` so a child can tell "relaxed" from "not told"; the project checkout, when
    set, fully qualified (:func:`qualify_path`); and the workspace root this process
    checks against, ``workspace_root()`` exactly as ``github_runner.agent_writable_roots``
    calls it, so a saved root that cannot be created is replaced by the default here, as
    there, and the child is sent the root that is in use. A workspace root that cannot be
    resolved at all is left out, and a child not told one checks strictly. Flags and
    paths, no secret.
    """
    env = {STRICT_PROVIDER_BIN_ENV: "1" if github_runner.strict_provider_bins() else "0"}
    project = os.environ.get("KIROCREW_PROJECT_DIR")
    if project:
        env["KIROCREW_PROJECT_DIR"] = qualify_path(project)
    try:
        from kiro_crew.config.loader import workspace_root

        env["KIROCREW_WORKSPACE"] = str(workspace_root())
    except Exception:  # pragma: no cover - config unavailable in isolation
        logger.debug("workspace root unavailable for a child's provider check", exc_info=True)
    return env


def qualify_path(path: str) -> str:
    """*path* as this process reads it, spelled so no process reads it differently.

    Joined to this process's working directory, so a relative path keeps this
    directory and a Windows drive-less rooted one (``\\x``) keeps this drive, while an
    absolute or UNC path is kept as it is, without reading the working directory. Not
    normalized, so a ``..`` after a linked folder still resolves through the link, and
    a Windows trailing dot or space stays.
    A Windows path that names a drive but no folder on it (``D:x``) goes through
    ``abspath``, which reads that drive's own current folder. The answer is always
    :func:`is_fully_qualified`.
    """
    if is_fully_qualified(path):
        return path
    joined = os.path.join(os.getcwd(), path)
    return joined if is_fully_qualified(joined) else os.path.abspath(joined)


def is_fully_qualified(path: str) -> bool:
    """Whether *path* names one place whatever the working directory and current drive.

    Absolute, and on Windows with a drive letter or a UNC share: ``\\x`` and ``C:x``
    are not, since each is read against the current drive or that drive's folder.
    The Windows test reads ``platform_compat.IS_WINDOWS`` and ``ntpath``, which a
    test can patch, where ``os.name`` cannot be patched safely.
    """
    if not os.path.isabs(path):
        return False
    return not platform_compat.IS_WINDOWS or bool(ntpath.splitdrive(path)[0])
