"""Load the seam providers of a former built-in from its adopted tree, under pin trust.

A built-in's wheel copy registered the providers core's seams ask
(:mod:`kiro_crew.apps.seams`) from a ``seams.py`` core imported in every process,
whether or not the app was enabled. Once a release deletes that copy, the same code
lives only in the record the host adopted from the app's repository, and the record's
own ``on_startup`` registers it only in a gateway where the app is enabled. So the
seams' one-time load asks this module for each pin row whose wheel copy is gone.

What it loads, and when, is fixed by core, never by the tree:

* only a name the wheel pins, whose active record is adopted under pin trust
  (``builtin_adoption_gate.adopted_under_pin_trust``: adopted from the pin's
  repository, under the operator's execution grant bound to that repository and
  covering the installed code), and which the central execution decision admits
  (``execution.app_execution_denied``, which writes its own admission row). A
  third-party record, a record installed from another source under the same name,
  and a record whose grant lapsed are never loaded;
* only :data:`seams.ADOPTED_SEAMS_HOOK` from that record's own tree
  (``manager.app_dir``), a regular file contained in the tree once resolved;
* under a namespace of its own (:func:`namespace_root`), separate from the one the
  gateway loads the app's hooks under, so the unload that follows a disable, an
  update or an uninstall (``module_loader.unload_app_modules``) never removes the
  modules these providers import at call time, and ``seams.release_app`` can hand a
  seam back to them;
* with a registry that accepts a registration under the record's own name alone
  (:class:`OwnIdRegistry`), so a tree cannot fill a seam on another app's behalf.

The hook runs once per process, at the first seam lookup, and its providers answer for
the life of the process. Nothing here names an app.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import inspect
import logging
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

logger = logging.getLogger(__name__)


def namespace_root(name: str) -> str:
    """The synthetic top-level package the adopted providers of *name* load under.

    Under the module loader's own synthetic prefix, so the unload's sweep of modules an
    app loaded under real names never takes it, and with a double underscore, which no
    app name can hold (``manifest_names.KEBAB_RE``), so it is never an app's own root.
    """
    from kiro_crew.apps.module_loader import _app_namespace_root

    return _app_namespace_root(_loader_app_name(name))


def _loader_app_name(name: str) -> str:
    """The name the module loader's per-app helpers know *name*'s adopted providers by."""
    return f"_seams_{name}"


class OwnIdRegistry:
    """The seams registry as one adopted tree sees it: its own id, and nothing else.

    Reads of a ``SEAM_*`` name answer the registry's own constant, so a tree written
    against ``kiro_crew.apps.seams`` works unchanged. :meth:`register` refuses, with
    ``ValueError`` as the registry refuses a held seam, any id but the record's name.
    """

    def __init__(self, name: str, registry: ModuleType) -> None:
        self._name = name
        self._registry = registry

    def __getattr__(self, attr: str) -> Any:
        if attr.startswith("SEAM_"):
            return getattr(self._registry, attr)
        raise AttributeError(attr)

    def register(self, seam: str, app_id: str, provider: object) -> None:
        if app_id != self._name:
            raise ValueError(f"the adopted tree of {self._name!r} cannot register as {app_id!r}")
        self._registry.register(seam, app_id, provider)


def _hook_file(tree: Path, dotted: str) -> Path:
    """The hook module's file in *tree*, a regular file contained in it once resolved."""
    path = tree.joinpath(*dotted.split(".")).with_suffix(".py")
    if not path.is_file():
        raise FileNotFoundError(f"no {dotted} module in the adopted tree")
    if not path.resolve().is_relative_to(tree.resolve()):
        raise ImportError(f"the {dotted} module resolves outside the adopted tree")
    return path


def _load_hook(name: str, tree: Path, hook: str) -> Callable[..., Any]:
    """Import *hook*'s module from *tree* under :func:`namespace_root` and return its function."""
    dotted, _, function = hook.partition(":")
    path = _hook_file(tree, dotted)
    root = namespace_root(name)
    segments = dotted.split(".")
    parent, search = root, tree
    for segment in (None, *segments[:-1]):
        if segment is not None:
            parent, search = f"{parent}.{segment}", search / segment
        if parent not in sys.modules:
            package = importlib.util.module_from_spec(
                importlib.machinery.ModuleSpec(parent, None, is_package=True)
            )
            package.__path__ = [str(search)]
            sys.modules[parent] = package
    key = f"{root}.{dotted}"
    spec = importlib.util.spec_from_file_location(key, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {dotted} from the adopted tree")
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    try:
        spec.loader.exec_module(module)
    except (Exception, SystemExit):
        # Left to register_adopted_seams: it rolls the load back, or keeps this module
        # when a provider it registered imports from it at call time.
        raise
    except BaseException:
        sys.modules.pop(key, None)
        raise
    found = getattr(module, function, None)
    if not callable(found):
        raise ImportError(f"{hook} is not a function in the adopted tree")
    return found


def _takes_registry(hook: Callable[..., Any]) -> bool:
    """Whether *hook* accepts the registry as a positional argument.

    A tree adopted at an earlier pin ships ``register()`` with no parameter, which
    registers through ``kiro_crew.apps.seams`` itself; it is called with none.
    """
    parameters = inspect.signature(hook).parameters.values()
    return any(
        p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL) for p in parameters
    )


def _activation_refusal(name: str) -> str:
    """Why governance or admission keeps *name*'s code from running, or ``""``.

    The same two ceilings boot and enable apply: the governance ``apps`` scope,
    evaluated fail-closed, and the admission policy for a boot, whose kill-switch
    wins in every mode. An adopted record is not a wheel copy, so no built-in
    carve-out applies. A decision that cannot be read refuses. Blocking: it reads the
    policy files.
    """
    from kiro_crew.apps.admission import app_admission_denied
    from kiro_crew.apps.manager import _app_activation_denied, get_app_manifest

    try:
        denied = _app_activation_denied(name, fail_closed=True)
        if not denied:
            denied = app_admission_denied(name, manifest=get_app_manifest(name), action="boot")
    except Exception as exc:  # noqa: BLE001 - an unreadable ceiling is a refusal
        return f"the activation decision could not be read: {type(exc).__name__}"
    return denied or ""


def _audit_refusal(name: str, reason: str) -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="gateway",
            operation="app_seams_load",
            outcome="denied",
            resources=name,
            error=reason,
        )
    except Exception:  # noqa: BLE001 - the refusal stands without its row
        logger.debug("app %s: the seams-load denial row was not written", name, exc_info=True)


def register_adopted_seams(name: str, registry: ModuleType) -> list[str]:
    """Register *name*'s adopted providers on *registry*; what the tree reported back.

    Answers ``[]`` without loading anything when the record is not adopted under pin
    trust, when the central execution decision refuses it, when governance or the
    admission policy refuses its activation (:func:`_activation_refusal`, with a
    denial row), or when its tree has no hook. The hook's own return value, when it is a list of strings, is what it could
    not register, and each is logged. A tree whose import or hook raises or exits raises
    ``ImportError``, for the caller to log, and is rolled back unless a provider was
    registered first.
    """
    from kiro_crew.apps.builtin_adoption_gate import adopted_under_pin_trust
    from kiro_crew.apps.execution import app_execution_denied
    from kiro_crew.apps.manager import app_dir

    if not adopted_under_pin_trust(name):
        return []
    tree = app_dir(name)
    denied = app_execution_denied(name, action="seams_load", app_root=tree, caller="gateway")
    if denied:
        logger.warning("app %s: its seam providers were not loaded: %s", name, denied)
        return []
    refused = _activation_refusal(name)
    if refused:
        logger.warning("app %s: its seam providers were not loaded: %s", name, refused)
        _audit_refusal(name, refused)
        return []
    from kiro_crew.apps.module_loader import _app_module_snapshot, _rollback_app_modules

    try:
        _hook_file(tree, registry.ADOPTED_SEAMS_HOOK.partition(":")[0])
    except FileNotFoundError:
        return []
    before = _app_module_snapshot(_loader_app_name(name))
    registered = dict(registry._builtin_providers)
    try:
        register = _load_hook(name, tree, registry.ADOPTED_SEAMS_HOOK)
        answer = (
            register(OwnIdRegistry(name, registry)) if _takes_registry(register) else register()
        )
    except (Exception, SystemExit) as exc:
        # A module or hook that exits fails this app's load; it does not end the
        # gateway, as in ``module_loader.load_app_module``. KeyboardInterrupt still
        # propagates. The synthetic packages it left behind go with the failed load,
        # unless a provider it registered first still imports from them at call time.
        if registry._builtin_providers == registered:
            _rollback_app_modules(_loader_app_name(name), before)
        # The message names the exception type only: its arguments can hold the
        # bytes a decode read or an exit's own text. An exit carries no cause,
        # since the traceback would print that text as the hook wrote it.
        error = ImportError(f"the seam providers of {name!r} failed to load: {type(exc).__name__}")
        raise error from (None if isinstance(exc, SystemExit) else exc)
    problems = (
        [p for p in answer if isinstance(p, str)] if isinstance(answer, (list, tuple)) else []
    )
    for problem in problems:
        logger.warning("app %s: a seam provider was not registered: %s", name, problem)
    return problems


__all__ = ["OwnIdRegistry", "namespace_root", "register_adopted_seams"]
