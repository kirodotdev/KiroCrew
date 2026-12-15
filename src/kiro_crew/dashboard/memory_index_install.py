"""Install the memory index's dependency the first time the index is turned on.

``memory.index.mode`` set to ``shadow`` or ``on`` with the ``local`` backend needs
usearch (the ``memory-index`` extra), which is no core dependency: its wheels need
glibc 2.28+ on Linux. Turning the index on from Settings -> Advanced, the CLI or
``config.json`` reaches the gateway through the live config watcher, and the
gateway installs the extra into its own interpreter here, in the background, the
same sandboxed way Enable installs ``faiss-cpu`` (``memory_embeddings``). Gateway
start does the same for an index that was already on.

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
from kiro_crew.dashboard.handlers.memory import _ensure_pip_available, _redact_pip_stderr
from kiro_crew.extras import accelerator_pip_args
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.memory_index import store_index
from kiro_crew.platform.context import redact_log_via_context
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
    try:
        argv, cleanup = await wrap_argv_async(
            isolated_python_argv("-m", "pip", "install", "-q", *accelerator_pip_args(EXTRA)),
            mode="standard",
            _prepare=wrap_argv,
        )
    except SandboxUnavailableError:
        return "this computer has no sandbox to install packages in"
    try:
        proc = await create_subprocess_limited(
            *cgroup_scope_argv(argv),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # The same allowlist as the faiss-cpu install: no channel tokens or
            # owner id reach a child that runs packaging code.
            env=minimal_env(),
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
            return _failure_reason(_pip_verdict(stderr))
        return ""
    finally:
        if cleanup:
            try:
                os.unlink(cleanup)
            except OSError:
                pass


#: How the lines pip prints about its own run start: its warnings (each retry is
#: one) and its notice that a newer pip exists.
_PIP_OWN_LINE_STARTS = ("WARNING:", "[notice]")


def _pip_verdict(stderr: bytes) -> str:
    """*stderr* through ``_redact_pip_stderr``, less pip's own lines when others are left.

    The whole text is redacted before any line is set aside because a credential can
    run across lines: a private key whose header sits on a warning line would reach
    ``_redact_pip_stderr`` as a bare body it cannot recognise. ``_redact_pip_stderr``
    then redacts the kept text again and keeps its first 500 characters. A quiet pip
    that cannot reach the package index prints five ``WARNING: Retrying ...`` lines
    (about 1,400 bytes) before the ``ERROR:`` lines that say why it stopped, so its
    warning and notice lines are set aside before that bound. When no other line is
    left, the text is kept whole.
    """
    text = redact_log_via_context(stderr.decode(errors="replace"))
    lines = text.splitlines(keepends=True)
    kept = [line for line in lines if not line.lstrip().startswith(_PIP_OWN_LINE_STARTS)]
    if any(line.strip() for line in kept):
        text = "".join(kept)
    return _redact_pip_stderr(text.encode())


def _failure_reason(stderr: str) -> str:
    """One line saying why pip did not install usearch, from its redacted *stderr*.

    A quiet pip says "No matching distribution" both when no wheel fits this computer
    and when it could not reach the package index at all, so that reason names both.
    Otherwise it is pip's last ``ERROR:`` line, its verdict, when it printed one.
    pip's own ``[notice]`` lines (a newer pip exists) are never the reason.
    """
    if "No matching distribution" in stderr:
        return "pip found no usearch it could install (no network, or no wheel for this computer)"
    lines = [
        line.strip()
        for line in stderr.splitlines()
        if line.strip() and not line.lstrip().startswith("[notice]")
    ]
    errors = [line for line in lines if line.startswith("ERROR:")]
    return ((errors or lines)[-1] if lines else "pip could not install usearch")[:200]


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
