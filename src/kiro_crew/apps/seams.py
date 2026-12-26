"""Registration seams a core feature asks and an app fills, so core never imports an app.

Some core features need something only an app ships. The paid-service consent cards
and the composer's project pill resolve an AWS profile through the account policy an
app provides. A stop of a legacy autonudge loop asks whether
an app reads the stopped row back. The chat create paths accept the slot mode an app's
throwaway worker slots are born with. Core names each such need as a SEAM here and asks
for its provider when it runs. The app registers the provider, and core never imports
the app, so the app can leave this repository without core changing.

Empty by default. A seam that no app filled answers ``None``. Each core caller's own
docstring says what it does then: degrade to a fixed answer, or refuse.

How a provider gets here:

* A builtin app ships a ``seams.py`` at its package root that calls :func:`register`
  when it is imported. The first lookup, or a :func:`release_app` that runs before
  any lookup, imports every such module once, for each name in ``BUILTIN_NAMES``. A
  seam therefore answers the same in the gateway, in a CLI process and in a test,
  whatever was imported first. Core callers that never load the app's backend import
  that module, so it must stay light: heavy imports belong in the provider's methods,
  which run at call time.
* Any other in-process code, such as an installed app's ``on_startup`` hook, calls
  :func:`register` itself. An installed copy of a builtin (an adopted former
  built-in) registers under the builtin's id, and its provider answers whether it
  registered before or after the one-time load. When that copy's modules are
  unloaded (a disable, an update, an uninstall), :func:`release_app` hands each seam
  back to the builtin's provider, which answers as it did before the copy was
  installed.
* A pin row whose builtin's wheel copy a release deleted carries the worker slot mode
  that copy registered, and the same one-time load registers it from the row. No
  provider is carried that way: a provider is code, and the row holds only data.
* The provider code of such a deleted copy comes from its ADOPTED tree instead. For
  each pin row with no wheel copy whose record is adopted under pin trust
  (``builtin_adoption_gate.adopted_under_pin_trust``), the same one-time load imports
  the tree's :data:`ADOPTED_SEAMS_HOOK` under a namespace of its own and calls it with
  a registry that accepts the record's own id alone (:mod:`kiro_crew.apps.adopted_seams`).
  A third-party record is never loaded this way, and neither is a record that fails
  pin trust. Its providers are then the ones :func:`release_app` hands a seam back to.
* An app's own context fills one of :data:`DECLARED_SEAMS` with
  ``ctx.seams.register(seam, provider)`` (:mod:`kiro_crew.apps.seams_sdk`, seam level
  66), which calls :func:`register_from_context` under the context's own app id. That
  path is for a provider that needs the app's context, such as ``ctx.aws_cli``, which
  the one-time load cannot hand a tree. It never replaces a holder, and
  :func:`release_app` removes what it registered.

A provider the one-time load or a builtin's seams module registered answers whether or
not its app is ENABLED. Every core feature above worked with its app switched off,
which is the default, and a seam must not change what they do. A provider an app's
context registered answers only while that app's code is loaded, since the context it
runs through is the loaded app's; when the app is off, the core caller answers as with
no provider.

One provider per seam. A second app that registers a seam another app already holds
is refused, because otherwise the answer would depend on import order. Worker slot
modes are the one seam every app may fill: each app registers its own, under its own
id, through :func:`register_worker_slot_mode`.
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Callable, Protocol, cast

logger = logging.getLogger(__name__)

#: The crew container runtime the remote-crew image is built from. No core caller asks
#: it: the runtime ships with core (:mod:`kiro_crew.crew_image`). The name stays for a
#: host whose adopted app tree still registers it: releases 0.1.2 to 0.1.7 of the AWS
#: Control app do.
SEAM_CREW_RUNTIME = "crew_runtime"
#: Which AWS profile an account-level paid service runs under, and what kind of
#: sign-in a profile uses. Provider: :class:`AwsAccountPolicy`.
SEAM_AWS_ACCOUNT_POLICY = "aws_account_policy"
#: A private directory for a file the AWS CLI must read by name. No core caller asks it:
#: core cuts its own (:mod:`kiro_crew.deploy.transfer_staging`). The name stays for the
#: same releases as :data:`SEAM_CREW_RUNTIME`.
SEAM_TRANSFER_STAGING = "transfer_staging"

#: Whether a stopped legacy autonudge loop is kept as a tombstone row instead of being
#: removed. Provider: :class:`StoppedLoopTombstone`.
SEAM_STOPPED_LOOP_TOMBSTONE = "stopped_loop_tombstone"

#: The seams an app's context may fill (:func:`register_from_context`): each one core
#: declares a provider protocol for, a core caller asks, and a provider needs the app's
#: context to answer. :data:`SEAM_TRANSFER_STAGING` is not one, since nothing asks it,
#: and neither are :data:`SEAM_CREW_RUNTIME` and :data:`SEAM_STOPPED_LOOP_TOMBSTONE`:
#: their providers need no context, so the one-time load's adopted-tree hook fills them,
#: and declaring either would leave it claimable by any in-process app wherever that
#: hook did not run.
DECLARED_SEAMS = frozenset({SEAM_AWS_ACCOUNT_POLICY})

#: The module a builtin app ships at its package root to register its providers.
BUILTIN_SEAMS_MODULE = "seams"
#: The ``module:function`` in an adopted former built-in's tree that registers its
#: providers, called with a registry that takes the record's own id alone.
ADOPTED_SEAMS_HOOK = "backend.seams:register"


class AwsAccountPolicy(Protocol):
    """How the app's account policy picks and describes an AWS profile."""

    async def resolve_consent_target(self) -> tuple[str, str] | None:
        """``(profile, region)`` an account-level paid service would bill, or ``None``."""
        ...

    async def configured_region(self, profile: str) -> str:
        """The region *profile* is configured with, or ``""``."""
        ...

    async def is_sso_profile(self, profile: str) -> bool:
        """Whether *profile*'s sign-in is one that runs out: IAM Identity Center or ``aws login``."""
        ...


class StoppedLoopTombstone(Protocol):
    """Which chat slots keep a stopped legacy loop for the app that drives them."""

    def keeps_stopped_loop(self, slot_key: str, app_id: str) -> bool:
        """Whether a stop of the legacy loop bound to *slot_key* leaves its row behind.

        *app_id* is the slot's persisted app provenance, which a person cannot choose,
        so a slot a person named the same way is never the app's. ``True`` deactivates
        the loop with ``AUTONUDGE_STOP_REASON``, which the app reads as a deliberate
        finish. ``False`` removes it, as for every other legacy loop.
        """
        ...


class _ContextEntry(tuple[str, object]):
    """A :data:`_providers` entry an app's context registered (:func:`register_from_context`).

    The same ``(app id, provider)`` pair as every entry, marked by its type so
    :func:`register` refuses to replace it and :func:`release_app` removes it.
    """


#: Guards :data:`_providers`. Never held across an import: a seams module being
#: imported on another thread takes it in :func:`register` while it holds that
#: module's import lock.
_lock = threading.Lock()
#: seam -> (app id, provider).
_providers: dict[str, tuple[str, object]] = {}
#: seam -> the (app id, provider) entry a builtin's seams module registered while the
#: one-time load imported it, kept so :func:`release_app` can hand the seam back.
_builtin_providers: dict[str, tuple[str, object]] = {}
#: app id -> the worker slot mode it registered, in registration order.
_worker_slot_modes: dict[str, str] = {}
#: Serializes the one-time import of the builtin seams modules. :func:`register`
#: never takes it, so a provider module can register while it is held. A seams
#: module must therefore only register while it is imported, never look a seam up.
_load_lock = threading.Lock()
_builtins_loaded = False
#: The thread running that import, so a lookup it makes re-entrantly returns at once.
_loading_thread: int | None = None


def register(seam: str, app_id: str, provider: object) -> None:
    """Make *provider* the answer to *seam*, on behalf of the app *app_id*.

    The same app registering again replaces its own provider, so a module that is
    imported twice does not fail. A different app is refused, and so is anyone while
    an app's context holds the seam (:func:`register_from_context`), the same app
    included. The builtin load never replaces a provider already registered under its
    id: it only keeps its own for :func:`release_app`.
    """
    from_builtin_load = _loading_thread == threading.get_ident()
    with _lock:
        held = _providers.get(seam)
        if held is not None and held[0] != app_id:
            raise ValueError(
                f"seam {seam!r} is already provided by app {held[0]!r}; "
                f"app {app_id!r} cannot provide it too"
            )
        if isinstance(held, _ContextEntry):
            raise ValueError(
                f"seam {seam!r} is held by app {held[0]!r}'s context; "
                "it cannot be replaced while that app is loaded"
            )
        entry = (app_id, provider)
        if from_builtin_load:
            _builtin_providers[seam] = entry
            if held is not None:
                return
        _providers[seam] = entry


def register_from_context(
    seam: str, app_id: str, provider: object, *, current: Callable[[], bool]
) -> None:
    """Make *provider* the answer to *seam* for *app_id*, from that app's own context.

    ``ctx.seams.register`` (:mod:`kiro_crew.apps.seams_sdk`) is the only caller, and it
    passes the context's own app id, so an app fills a seam under its own id alone.
    Stricter than :func:`register`:

    * *seam* must be one of :data:`DECLARED_SEAMS` (``ValueError`` otherwise, and for a
      ``None`` provider);
    * a seam another holder has is refused with ``PermissionError``, never replaced:
      another app, and the same app's provider that the one-time load or its wheel
      copy's seams module registered. The one-time load runs first, so a provider it
      registers is always found here, whatever order the process ran in. The same
      app's own earlier context registration is replaced, so a retried ``on_startup``
      does not fail;
    * *current* is asked under the registry's lock, so it only reads, and must answer
      ``True``: the context's load has not been unloaded since it was built. The
      unload moves that answer before it calls :func:`release_app`, so a registration
      never outlives the load it was made for (``PermissionError`` otherwise);
    * it is never kept for a hand-back: :func:`release_app` removes it.
    """
    if not isinstance(seam, str) or seam not in DECLARED_SEAMS:
        raise ValueError(
            f"not a seam core declares; an app's context fills one of {sorted(DECLARED_SEAMS)}"
        )
    if provider is None:
        raise ValueError("a seam provider cannot be None")
    _load_builtin_seams()
    with _lock:
        if not current():
            raise PermissionError(f"app {app_id!r} was unloaded since this context was built")
        held = _providers.get(seam)
        if held is not None and not (isinstance(held, _ContextEntry) and held[0] == app_id):
            raise PermissionError(f"seam {seam!r} is already provided by app {held[0]!r}")
        _providers[seam] = _ContextEntry((app_id, provider))


def release_app(app_id: str) -> None:
    """Hand back every seam *app_id*'s installed code holds over a builtin's provider.

    Called when the app's modules are unloaded. An installed copy of a builtin
    registers its providers from ``on_startup`` in place of the ones the builtin's
    seams module registers, and those providers import the copy's modules at call
    time, which an unload has just removed. The builtin's provider answers whether or not
    the app is enabled, so it is restored. A seam no builtin provides is left as it
    is, and so is a builtin's own provider. The builtin load runs first, so a copy
    unloaded before any lookup still has a provider to hand back to.

    A provider *app_id*'s context registered (:func:`register_from_context`) is removed
    outright, since it runs through the context of the load being unloaded, and its
    seam answers ``None``: such a registration is only ever made on a seam nothing
    held, so there is no provider to hand back to.
    """
    _load_builtin_seams()
    with _lock:
        for seam, held in list(_providers.items()):
            if isinstance(held, _ContextEntry):
                if held[0] == app_id:
                    del _providers[seam]
                continue
            builtin = _builtin_providers.get(seam)
            if held[0] == app_id and builtin is not None and held is not builtin:
                _providers[seam] = builtin


def provider(seam: str) -> object | None:
    """The registered provider for *seam*, or ``None`` when no app provides it."""
    _load_builtin_seams()
    with _lock:
        held = _providers.get(seam)
    return held[1] if held is not None else None


def aws_account_policy() -> AwsAccountPolicy | None:
    """The :data:`SEAM_AWS_ACCOUNT_POLICY` provider, or ``None``."""
    return cast("AwsAccountPolicy | None", provider(SEAM_AWS_ACCOUNT_POLICY))


def stopped_loop_tombstone() -> StoppedLoopTombstone | None:
    """The :data:`SEAM_STOPPED_LOOP_TOMBSTONE` provider, or ``None``."""
    return cast("StoppedLoopTombstone | None", provider(SEAM_STOPPED_LOOP_TOMBSTONE))


def register_worker_slot_mode(app_id: str) -> None:
    """Let the chat create paths accept *app_id* as the mode of that app's worker slots.

    A slot's ``mode`` is fixed when it is created, and the chat sidebar lists only
    ``""`` slots, so an app whose throwaway worker slots must stay off the sidebar
    creates them under a mode of its own. Each builtin passes its own id as that mode.
    Registering again is a no-op.
    """
    if not isinstance(app_id, str):
        raise ValueError(f"a worker slot mode must be a str, not {type(app_id).__name__}")
    with _lock:
        _worker_slot_modes[app_id] = app_id


def worker_slot_modes() -> tuple[str, ...]:
    """Every registered worker slot mode, builtins in ``BUILTIN_NAMES`` order.

    Then the modes pin rows froze for builtins whose wheel copy is gone
    (:func:`_register_frozen_worker_slot_modes`), by name. ``dashboard.chat_handlers``
    reads it once, at import, so only a builtin's seams module or a pin row reaches the
    create paths: both are loaded by the first lookup, before any installed app runs.
    Empty when no app registered one.
    """
    _load_builtin_seams()
    with _lock:
        return tuple(_worker_slot_modes.values())


def _load_builtin_seams() -> None:
    """Import each shipped builtin's ``seams`` module, once per process.

    Found by FILE rather than by import, because asking the import system whether a
    submodule exists imports its package first. A broken provider module is logged
    and skipped, so one app cannot take a core feature down.

    A lookup on another thread waits on :data:`_load_lock` until the import ends, so
    it never sees a half-loaded registry. A lookup from a seams module mid-import, on
    the loading thread itself, returns at once with what is registered so far. The
    adopted trees of deleted copies load after the wheel copies
    (:func:`_load_adopted_seams`), and the worker slot modes pin rows froze for
    deleted copies are registered last.
    """
    global _builtins_loaded, _loading_thread
    if _builtins_loaded or _loading_thread == threading.get_ident():
        return
    with _load_lock:
        if _builtins_loaded:
            return
        _loading_thread = threading.get_ident()
        try:
            from kiro_crew.apps import builtins as builtins_pkg

            root = Path(builtins_pkg.__file__).resolve().parent
            for name in builtins_pkg.BUILTIN_NAMES:
                if not (root / name / f"{BUILTIN_SEAMS_MODULE}.py").is_file():
                    continue
                module = f"{builtins_pkg.__name__}.{name}.{BUILTIN_SEAMS_MODULE}"
                try:
                    importlib.import_module(module)
                except Exception:
                    logger.warning("could not load the seam providers in %s", module, exc_info=True)
            _load_adopted_seams(root)
            _register_frozen_worker_slot_modes(root)
        finally:
            _loading_thread = None
            _builtins_loaded = True


def _load_adopted_seams(root: Path) -> None:
    """Register the providers of each deleted copy's tree adopted under pin trust.

    app-kit-platform.md § 33 row 5: a copy whose ``seams.py`` registered providers
    takes them away with it, so its adopted tree registers them here, in every
    process and whether or not the app is enabled, as the wheel copy's did. Only a
    pin row whose package is absent from *root* is asked (a shipped copy
    registers its own), and :mod:`kiro_crew.apps.adopted_seams` loads only the
    pinned record's own hook, from its own tree, after the trust check. Never
    raises: a failure is logged and registers nothing, so the core callers answer as
    with no provider.
    """
    try:
        from kiro_crew.apps.adopted_seams import register_adopted_seams
        from kiro_crew.apps.builtin_adoption_pins import load_adoption_pins

        names = sorted(load_adoption_pins())
    except Exception:
        logger.warning("could not read the adoption pins for seam providers", exc_info=True)
        return
    for name in names:
        if os.path.lexists(root / name.replace("-", "_") / "app.json"):
            continue
        try:
            register_adopted_seams(name, sys.modules[__name__])
        except Exception:
            logger.warning("could not load the seam providers of %s", name, exc_info=True)


def load_adopted_app(name: str) -> None:
    """Register what the one-time load would have, had *name* been adopted before it.

    For a deleted copy's app that is swapped in while the gateway runs, before its code
    starts: the same checks, and :func:`release_app` hands back to these providers too.
    Blocking, and never raises.
    """
    global _loading_thread
    with _load_lock:
        if not _builtins_loaded:
            return  # the load is still to come and finds the adopted tree itself
        _loading_thread = threading.get_ident()
        try:
            from kiro_crew.apps.adopted_seams import register_adopted_seams

            register_adopted_seams(name, sys.modules[__name__])
        except Exception:
            logger.warning("could not load the seam providers of %s", name, exc_info=True)
        finally:
            _loading_thread = None


def _register_frozen_worker_slot_modes(root: Path) -> None:
    """Register the worker slot mode each pin row froze for a builtin whose copy is gone.

    app-kit-platform.md § 33 row 5: a host adopted at a pin whose page creates its worker
    slots under the app's own mode keeps creating them once the release that deleted the
    copy took its seams module away (``builtin_adoption_pins.WORKER_SLOT_MODES_KEY``,
    always the row's own name). A package whose ``app.json`` is still under *root*
    registers its own mode from its seams module, so a frozen value beside it is never
    read. Never raises: a failure is logged and registers nothing, so the create paths
    refuse the mode, as with no frozen value.
    """
    try:
        from kiro_crew.apps.builtin_adoption_pins import (
            WORKER_SLOT_MODES_KEY,
            frozen_limit_input,
            load_adoption_pins,
        )

        for name, pin in sorted(load_adoption_pins().items()):
            modes = frozen_limit_input(pin, WORKER_SLOT_MODES_KEY)
            if not modes or os.path.lexists(root / name.replace("-", "_") / "app.json"):
                continue
            for mode in modes:
                register_worker_slot_mode(mode)
    except Exception:
        logger.warning("could not read the frozen worker slot modes", exc_info=True)
