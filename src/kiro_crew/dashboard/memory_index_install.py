"""Install the memory index's dependency the first time the index is turned on.

``memory.index.mode`` set to ``shadow`` or ``on`` with the ``local`` backend needs
usearch (the ``memory-index`` extra), which is no core dependency: its wheels need
glibc 2.28+ on Linux. Turning the index on from Settings -> Advanced, the CLI or
``config.json`` reaches the gateway through the live config watcher. A sandboxed
child downloads the pinned wheel into a staging area (the network fetch stays
confined), then the gateway verifies it against the checked-in hash table and
unpacks it into its own prefix, in the background -- the same download, verify and
promote split Enable uses for ``faiss-cpu`` (``memory_embeddings``,
``provisioning_wheels``). Gateway start does the same for an index already on.

Recall never waits for it: until the install lands, recall reads every memory, as
it does with the index off. Once it lands, :func:`store_index.note_backend_installed`
lets each store's index open again instead of keeping its failed open.

When the install cannot run, the bell says why and where to go: Settings ->
Advanced, where turning Memory Index Mode off and on again tries once more. One
attempt per switch-on: a failure is not retried on every config reload.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import logging
import os
from typing import Any

from kiro_crew.apps.registry import minimal_env
from kiro_crew.dashboard.handlers.memory import (
    _ensure_pip_available,
    _pip_env,
    _redact_pip_stderr,
)
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.memory_index import store_index
from kiro_crew.platform_compat import is_bundled_interpreter, isolated_python_argv, kill_and_reap
from kiro_crew.sandbox import (
    SandboxUnavailableError,
    cgroup_scope_argv,
    create_subprocess_limited,
    wrap_argv,
    wrap_argv_async,
)

logger = logging.getLogger(__name__)

EXTRA = "memory-index"
#: The module the ``local`` backend imports (``memory_index.local._usearch``).
MODULE = "usearch"
BACKEND = "local"
INSTALL_TIMEOUT_SECS = 300.0

NOTE_KIND = "agent"
NOTE_CHANNEL = "system.memory"
NOTE_URL = "/settings/advanced"
NOTE_TITLE = "The memory index couldn't install"

#: How many times a config read found the index off; :data:`_tried_since` is its
#: value at the last attempt, so one attempt is made per switch-on.
_switched_off = 0
_tried_since: int | None = None
_lock = LoopBoundLock()
#: Strong references to the scheduled runs: the loop holds tasks weakly.
_TASKS: "set[asyncio.Task[None]]" = set()


def _index_section(config: Any) -> Any:
    return getattr(getattr(config, "memory", None), "index", None)


def wanted(config: Any) -> bool:
    """Whether *config* turns on an index whose backend needs usearch."""
    section = _index_section(config)
    return getattr(section, "mode", "off") != "off" and getattr(section, "backend", "") == BACKEND


def _installed() -> bool:
    importlib.invalidate_caches()
    return importlib.util.find_spec(MODULE) is not None


async def _pip_install() -> str:
    """Install the extra's requirement. ``""`` on success, else why it did not."""
    if is_bundled_interpreter():
        # A pip install would write into the signed app bundle and be lost on update.
        return "the desktop app can't add packages to itself"
    pip_ok, pip_err = await _ensure_pip_available()
    if not pip_ok:
        return pip_err
    from kiro_crew.provisioning_wheels import (
        USEARCH_DISTS,
        USEARCH_DOWNLOAD,
        PromoteError,
        pip_download_args,
        promote_staged_wheels,
        reset_staging_dir,
    )
    from kiro_crew.sandbox_site_prefix import gateway_site_dir, provisioning_staging_dir

    staging = provisioning_staging_dir("usearch")
    try:
        await asyncio.to_thread(reset_staging_dir, staging)
    except OSError as exc:
        return f"could not prepare the download area: {exc}"
    try:
        argv, cleanup = await wrap_argv_async(
            isolated_python_argv("-m", "pip", *pip_download_args(staging, *USEARCH_DOWNLOAD)),
            mode="standard",
            _prepare=wrap_argv,
        )
    except SandboxUnavailableError:
        return "this computer has no sandbox to download packages in"
    try:
        proc = await create_subprocess_limited(
            *cgroup_scope_argv(argv),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # The same allowlist as the faiss-cpu download: no channel tokens or
            # owner id reach a child that runs packaging code.
            env=await asyncio.to_thread(_pip_env, minimal_env()),
        )
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=INSTALL_TIMEOUT_SECS)
        except asyncio.TimeoutError:
            await kill_and_reap(proc)
            return "the download took too long"
        except asyncio.CancelledError:
            await kill_and_reap(proc)
            raise
        if proc.returncode != 0:
            reason = _redact_pip_stderr(stderr)
            logger.warning("memory index: usearch download failed: %s", reason)
            if "No matching distribution" in reason:
                return "usearch has no package for this computer"
            tail = reason.strip().splitlines()[-1:] or ["pip could not download usearch"]
            return tail[0][:200]
    finally:
        if cleanup:
            try:
                os.unlink(cleanup)
            except OSError:
                pass
    # Gateway-side (unsandboxed): verify the staged wheels against the pinned hash
    # table and unpack it into the gateway-owned prefix. The sandboxed child only
    # downloaded; the gateway is the legitimate writer of the directory it imports from.
    try:
        await asyncio.to_thread(
            promote_staged_wheels, staging, gateway_site_dir(), expected_dist=USEARCH_DISTS
        )
    except PromoteError as exc:
        logger.warning("memory index: usearch not promoted: %s", exc)
        return str(exc)[:200]
    await asyncio.to_thread(importlib.invalidate_caches)
    return ""


async def ensure(state: Any, config: Any) -> None:
    """Install usearch once when *config* turns the index on and it is missing.

    Never raises: a failure rings the bell and recall keeps reading every memory.
    """
    global _switched_off, _tried_since
    if not wanted(config):
        if _tried_since == _switched_off:
            _switched_off += 1  # the next switch-on tries again
        return
    async with _lock:
        if _tried_since == _switched_off:
            return
        _tried_since = _switched_off
        if await asyncio.to_thread(_installed):
            # It may have arrived after an index failed to open (an update, an
            # earlier switch-on in this process): let those opens retry.
            store_index.note_backend_installed()
            return
        logger.info("memory index: installing usearch for the local backend")
        try:
            reason = await _pip_install()
        except asyncio.CancelledError:
            _tried_since = None
            raise
        except Exception as exc:  # noqa: BLE001 - the install must not take a config apply down
            logger.warning("memory index: usearch install failed", exc_info=True)
            reason = f"{type(exc).__name__}: {exc}"
        if not reason and not await asyncio.to_thread(_installed):
            reason = "usearch installed but does not load"
        if not reason:
            store_index.note_backend_installed()
            logger.info("memory index: installed usearch; the index builds on the next recall")
            return
        _ring(state, reason)


def _ring(state: Any, reason: str) -> None:
    reason = reason.strip().rstrip(".")
    body = (
        f"{reason[:1].upper()}{reason[1:]}. Recall reads every memory until it installs. "
        "To try again, turn Memory Index Mode off and on in Settings → Advanced."
    )
    try:
        state.notify(NOTE_KIND, NOTE_TITLE, body, url=NOTE_URL, channel=NOTE_CHANNEL)
    except Exception:  # noqa: BLE001 - the log line below still says it
        logger.warning("memory index: could not ring the install failure", exc_info=True)


def schedule(state: Any, config: Any) -> "asyncio.Task[None]":
    """Run :func:`ensure` in the background, so a config apply never waits on pip.

    Call on the loop: at gateway start and on each change under ``memory.index``.
    """
    task = asyncio.create_task(ensure(state, config), name="memory-index-install")
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return task
