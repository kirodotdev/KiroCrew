"""Running an app's own lifecycle scripts (``onEnable`` / ``onDisable`` / ``onUninstall``).

``setup.onInstall`` is run by the install transaction in ``registry_pipeline/install.py``,
not here, and ``setup.onUpdate`` is declared but dispatched by nothing (see the
declared-not-wired paragraph in ``docs/system-specs/modules/app-kit-platform.md``).

Extracted out of ``apps/routes.py`` so that ``apps/teardown.py`` can run
``setup.onDisable`` as part of the ONE shared teardown. ``routes.py`` imports
``teardown.py``, so ``teardown`` importing the runner back from ``routes`` would be a
cycle — and the alternative, a function-local import inside ``teardown``, both hides
the dependency from ``patch`` and breaks the repo's top-level-imports rule. This
module sits below both: it imports only ``execution`` / ``manager`` / ``registry`` /
``sandbox`` / ``platform_compat``, none of which import ``teardown``.

Why ``teardown`` needs it at all: ``onDisable`` is the ONLY thing that can stop
whatever the app's ``onEnable`` started out-of-band (a detached helper the gateway
never tracked). Leaving it in the disable handler alone meant **revoking trust was
weaker than merely disabling** — the exact inversion the shared teardown exists to
prevent.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.apps.execution import app_execution_denied
from kiro_crew.apps.manager import apps_dir
from kiro_crew.apps.registry import (
    NATIVE_WINDOWS_HOOK_REFUSAL,
    NO_BASH_HOOK_REFUSAL,
    hook_bash,
    minimal_env,
)
from kiro_crew.apps.registry_pipeline.checkout import _kill_process_group
from kiro_crew.apps.registry_pipeline.subprocess_env import isolated_user_config
from kiro_crew.sandbox import (
    app_backend_secret_mask_targets,
    cgroup_scope_argv,
    create_subprocess_limited,
    wrap_argv,
    wrap_argv_async,
)

logger = logging.getLogger(__name__)

#: Seconds a timed-out lifecycle script gets between the graceful SIGTERM and
#: the SIGKILL escalation, so an install/uninstall hook's cleanup trap can run
#: without the timeout path being able to hang on a trap that never exits.
#: Mirrors the app-build grace in ``registry._KILL_GRACE_PERIOD``.
_TERM_GRACE_SECS = 5


async def run_lifecycle_script(
    app_name: str,
    script: str,
    *,
    timeout: int = 30,
    extra_env: dict[str, str] | None = None,
    action: str = "lifecycle_script",
    writes_app: bool = True,
) -> dict[str, Any]:
    """Run a lifecycle script (onEnable/onDisable/onUninstall) in the app directory.

    ``writes_app=False`` (a client app's launch hook) keeps the app folder sealed and
    the user's own config, so the hook finds and uses what the user installed.
    Returns dict with ``output`` (str) and ``failed`` (bool).
    """
    app_root = apps_dir() / app_name
    # Off-loop: a granted app's admission reads its installed row (``get_app``).
    denied = await asyncio.to_thread(
        app_execution_denied,
        app_name,
        action=action,
        app_root=app_root,
        caller="dashboard",
    )
    if denied:
        logger.warning("Refusing app %s lifecycle action %s: %s", app_name, action, denied)
        return {"output": denied, "failed": True, "denied": True}

    # Both checks in one worker call: a stalled app filesystem must not stall the loop.
    is_dir, is_link = await asyncio.to_thread(
        lambda: (app_root.is_dir(), platform_compat.is_link_or_junction(app_root))
    )
    if not is_dir:
        return {"output": f"app directory not found: {app_root}", "failed": True}
    # A linked app folder would hand this script the write carve-out for its target.
    if is_link:
        return {"output": f"app directory is a link: {app_root}", "failed": True}

    # Native-Windows policy: these lifecycle hooks are a POSIX-only capability.
    # ``run_lifecycle_script`` runs ``onEnable`` / ``onDisable`` / ``onUninstall``
    # through ``bash -c`` (:func:`hook_bash`, ``set -euo pipefail`` prepended), and
    # native Windows has no ``/bin/bash``. Refuse before any spawn with a clear reason —
    # the same shape as ``backend.py`` refusing an exec (shell launcher) backend
    # on native Windows — rather than letting the spawn fail opaquely and read as
    # the app's own script breaking. The reason reaches the user through the
    # enable response's existing ``script_output`` field; the enable route's
    # rollback rule is unchanged. (``onInstall`` runs in the install transaction
    # in ``registry_pipeline/install.py``, a separate spawn site that applies the
    # same refusal through ``_install_script_platform_refusal``.) On Linux and
    # macOS nothing changes.
    if script and not platform_compat.IS_POSIX:
        logger.warning(
            "App %s lifecycle action %s not run: lifecycle hooks are not "
            "supported on native Windows",
            app_name,
            action,
        )
        return {"output": NATIVE_WINDOWS_HOOK_REFUSAL, "failed": True}

    bash = await asyncio.to_thread(hook_bash)
    if bash is None:
        logger.warning("App %s lifecycle action %s not run: no bash found", app_name, action)
        return {"output": NO_BASH_HOOK_REFUSAL, "failed": True}

    safe_script = f"set -euo pipefail\n{script}"
    base_cmd = [bash, "-c", safe_script]
    # The script is app-authored text: it must not read the gateway's secret files.
    sandboxed_cmd, cleanup = await wrap_argv_async(
        base_cmd,
        mode="standard",
        _prepare=wrap_argv,
        extra_hidden_dirs=await asyncio.to_thread(app_backend_secret_mask_targets),
        # The one app folder this script writes (``node_modules``, ``.venv``); every
        # app's folder is read-only to a sandboxed spawn (``sandbox_app_seal``).
        extra_writable_dirs=(str(app_root),) if writes_app else (),
    )
    sandboxed_cmd = cgroup_scope_argv(sandboxed_cmd)  # cgroup DoS ceiling
    env = minimal_env(NONINTERACTIVE="1")
    if extra_env:
        env.update(extra_env)
    # The script writes its app folder: it reads no user config a sandboxed shell wrote.
    # Made and removed off the loop: the script can fill the fresh caches.
    try:
        user_cfg, cfg_env = await asyncio.to_thread(_enter_user_config, str(app_root), writes_app)
    except OSError as exc:
        # Same contract as a failed spawn below: callers roll back on ``failed``.
        _unlink_quietly(cleanup)
        logger.warning("App %s lifecycle action %s could not start", app_name, action)
        return {"output": f"script could not be started: {exc}", "failed": True}
    env.update(cfg_env)
    try:
        # Process-group isolation for timeout tree-kill. Pass both flags explicitly
        # (NOT **dict unpack — breaks mypy's Popen overload resolution on the build
        # fleet): start_new_session=True is a no-op on Windows, creationflags is 0
        # (no-op) on POSIX. (App lifecycle scripts are bash; on Windows without bash
        # they fail gracefully rather than crash here.)
        try:
            proc = await create_subprocess_limited(
                *sandboxed_cmd,
                cwd=str(app_root),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
                start_new_session=platform_compat.IS_POSIX,
                creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
            )
        except OSError as exc:
            # A spawn that fails (no shell, EAGAIN, ENOMEM) is a failed script, not an
            # exception: every caller already handles ``failed`` -- enable rolls back,
            # an update notes it, uninstall and teardown carry on -- while a raise here
            # left an enable half-done and an uninstall stopped after its crons went.
            logger.warning("App %s lifecycle action %s could not start", app_name, action)
            return {"output": f"script could not be started: {exc}", "failed": True}
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            output = (stdout or b"").decode(errors="replace").strip()
            lines = output.split("\n")
            output = "\n".join(lines[-20:])
        except asyncio.TimeoutError:
            # SIGTERM first so a cleanup trap can run, then SIGKILL what is left.
            await _kill_process_group(proc, grace=_TERM_GRACE_SECS)
            return {"output": f"script timed out after {timeout}s", "failed": True}
        except asyncio.CancelledError:
            # The script runs in its own session, so once this coroutine stops
            # awaiting it nothing else will stop it: no timeout is left.
            # kill_and_reap shields the kill, so a repeated cancel cannot skip it.
            if proc.returncode is None:
                await platform_compat.kill_and_reap(proc)
            raise
    finally:
        # A cancel here still lets the worker thread finish the removal.
        await asyncio.to_thread(user_cfg.close)
        _unlink_quietly(cleanup)

    failed = bool(proc.returncode and proc.returncode != 0)
    return {"output": output, "failed": failed}


def _enter_user_config(
    app_root: str, writes_app: bool = True
) -> tuple[contextlib.ExitStack, dict[str, str]]:
    """Enter :func:`isolated_user_config` and return the stack that removes it."""
    stack = contextlib.ExitStack()
    if not writes_app:
        return stack, {}
    try:
        return stack, stack.enter_context(isolated_user_config(app_root))
    except BaseException:
        stack.close()
        raise


def _unlink_quietly(path: str | None) -> None:
    if path:
        try:
            os.unlink(path)
        except OSError:
            pass
