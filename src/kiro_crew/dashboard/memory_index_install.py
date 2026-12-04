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

The index is on by default, so this runs on every install, including the ones where
it cannot work: no network, a proxy set only in the environment, a read-only or
managed interpreter, the desktop app's bundle, a platform with no usearch wheel.
None of those is something the person can fix from the dashboard, so a failure says
nothing to them: it is one WARNING in the gateway log with the reason, and recall
keeps reading every memory, which is what it did before the index existed.
``kirocrew doctor`` names the missing extra. One attempt per switch-on and per
gateway start: a failure is not retried on every config reload, and turning Memory
Index Mode off and on again tries once more.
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

#: Set to "1" by the test harness, so no test gateway installs usearch into the
#: interpreter running the tests (``testing.harness.harness_environment``).
SKIP_INSTALL_ENV = "KIROCREW_SKIP_MEMORY_INDEX_INSTALL"

EXTRA = "memory-index"
#: The module the ``local`` backend imports (``memory_index.local._usearch``).
MODULE = "usearch"
BACKEND = "local"
INSTALL_TIMEOUT_SECS = 300.0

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
            return _failure_reason(_redact_pip_stderr(stderr))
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


def _failure_reason(stderr: str) -> str:
    """One line saying why pip did not install usearch, from its redacted *stderr*.

    A quiet pip says "No matching distribution" both when no wheel fits this computer
    and when it could not reach the package index at all, so that reason names both.
    pip's own ``[notice]`` lines (a newer pip exists) are never the reason.
    """
    if "No matching distribution" in stderr:
        return "pip found no usearch it could install (no network, or no wheel for this computer)"
    lines = [
        line.strip()
        for line in stderr.splitlines()
        if line.strip() and not line.lstrip().startswith("[notice]")
    ]
    return (lines[-1] if lines else "pip could not install usearch")[:200]


async def ensure(state: Any, config: Any) -> None:
    """Install usearch once when *config* turns the index on and it is missing.

    Never raises and never notifies: a failure is one WARNING in the gateway log,
    and recall keeps reading every memory. *state* is the caller's dashboard state,
    kept so the call shape matches the other background installs.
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
        if os.environ.get(SKIP_INSTALL_ENV) == "1":
            logger.info("memory index: usearch install skipped (%s=1)", SKIP_INSTALL_ENV)
            return
        logger.info("memory index: installing usearch for the local backend")
        try:
            reason = await _pip_install()
        except asyncio.CancelledError:
            _tried_since = None
            raise
        except Exception as exc:  # noqa: BLE001 - the install must not take a config apply down
            logger.debug("memory index: usearch install raised", exc_info=True)
            reason = f"{type(exc).__name__}: {exc}"
        if not reason and not await asyncio.to_thread(_installed):
            reason = "usearch installed but does not load"
        if not reason:
            store_index.note_backend_installed()
            logger.info("memory index: installed usearch; the index builds on the next recall")
            return
        logger.warning(
            "memory index: usearch did not install (%s); recall reads every memory",
            reason.strip().rstrip("."),
        )


def schedule(state: Any, config: Any) -> "asyncio.Task[None]":
    """Run :func:`ensure` in the background, so a config apply never waits on pip.

    Call on the loop: at gateway start and on each change under ``memory.index``.
    """
    task = asyncio.create_task(ensure(state, config), name="memory-index-install")
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return task
