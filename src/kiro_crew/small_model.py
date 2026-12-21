"""One shared "small model" that every feature wanting a cheaper model asks for.

:func:`resolve_small_model` walks one order, highest first, on the ACTIVE harness
(the configured background backend, :func:`active_harness`):

1. the user's pick for that harness, ``agent.role_models.small_<harness>``;
2. the harness's own default: :data:`~kiro_crew.agent_parts.spec_build._BACKGROUND_CC_MODEL`
   on Claude Code, which cannot resolve ``auto``, else ``auto``;
3. the chat's model, LAST: the caller's own, else the configured chat default.

A step is skipped when the harness cannot run its model: the harness's live list
does not carry it, or a call already refused it (*refused*, which a caller fills
from :func:`model_refused` after a send failed on ``model_unavailable`` or a model
the account is not entitled to). With no list known nothing is skipped before the
send, the same rule ``model_scope.pin_applies`` keeps.

Nothing is stored: each call reads the list the harness last advertised, so a
gateway restart or a harness switch is answered from the list in force then. The
one thing kept is which fallback was last logged per harness, so a fallback warns
once per change, not once per call.

No model id is named here. The one allowed literal stays where it is (see
``docs/system-specs/common/model-selection.md``, "The one allowed concrete fallback").
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from kiro_crew import model_registry
from kiro_crew.config.sections import small_role
from kiro_crew.config.sections_agent_fields import normalize_agent_model

logger = logging.getLogger(__name__)

#: Where a :class:`SmallModelChoice` came from.
SOURCE_PIN = "pin"
SOURCE_DEFAULT = "default"
SOURCE_CHAT = "chat"

#: The harness default on every harness but Claude Code.
AUTO = "auto"


@dataclass(frozen=True)
class SmallModelChoice:
    """What :func:`resolve_small_model` answered, and why.

    *model* ``""`` means the backend's own default (the chat's model was empty).
    *fell_back_from* is the user's pick when the harness cannot run it, else ``""``.
    """

    model: str
    source: str
    harness: str
    fell_back_from: str = ""


# Per harness, the (pick, answer) last logged as a fallback. Only for the log.
_WARNED: dict[str, tuple[str, str]] = {}
_LOCK = threading.Lock()


def active_harness(cfg: Any) -> str:
    """The harness background work runs on: ``agent.acp_backend`` as a background
    backend policy answers it (``background_backend_for``)."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.background_backend import background_backend_for

    agent = getattr(cfg, "agent", None)
    configured = getattr(agent, "acp_backend", "")
    if not isinstance(configured, str):
        configured = ""
    return background_backend_for(agent, configured) or ACP_BACKEND_KAS


def _namespace(harness: str) -> str:
    from kiro_crew.agent_sdk.backends import model_registry_namespace

    return model_registry_namespace(harness)


def _harness_default(harness: str) -> str:
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE

    if harness == ACP_BACKEND_CLAUDE:
        from kiro_crew.agent import _BACKGROUND_CC_MODEL

        return _BACKGROUND_CC_MODEL
    return AUTO


def _runnable(model: str, harness: str, served: Sequence[str], refused: set[str]) -> str:
    """*model* as the harness spells it when it may run there, else ``""``."""
    from kiro_crew.acp.runtime_models import resolve_pin_spelling_on

    if not model or model.lower() in refused:
        return ""
    if not served:
        return model
    spelled = resolve_pin_spelling_on(model, served, backend=harness)
    if not spelled:
        # The wire also folds an id onto an advertised version-less family alias
        # (Claude Code lists ``sonnet``, not ``claude-sonnet-4.6``): judge by it too.
        wire = model_registry.resolve_wire_model_id(model, _namespace(harness))
        spelled = next((m for m in served if m.lower() == wire.lower()), "")
    return "" if not spelled or spelled.lower() in refused else spelled


def _user_pick(cfg: Any, harness: str) -> str:
    from kiro_crew.model_scope import pin_applies

    roles = getattr(getattr(cfg, "agent", None), "role_models", None) or {}
    pick = normalize_agent_model(roles.get(small_role(harness), ""))
    return pick if pick and pin_applies(pick, _namespace(harness)) else ""


def _chat_model(cfg: Any, chat_model: str, harness: str) -> str:
    """The caller's chat model, else ``agent.model`` scoped to *harness*.

    In memory only (callers run on the event loop): ``""`` lets the backend pick.
    """
    if chat_model and chat_model.strip():
        return chat_model.strip()
    from kiro_crew.model_scope import scoped_pin

    configured = getattr(getattr(cfg, "agent", None), "model", "")
    model = normalize_agent_model(configured) if isinstance(configured, str) else ""
    return scoped_pin(model, _namespace(harness), source="agent.model") if model else ""


def resolve_small_model(
    purpose: str,
    *,
    cfg: Any = None,
    harness: str | None = None,
    chat_model: str = "",
    refused: Iterable[str] = (),
) -> SmallModelChoice:
    """The small model *purpose* should run on. Never raises; no I/O beyond a
    config read when *cfg* is not given.

    *purpose* names the feature asking (``"patrol"``, ``"background"``) for the
    log. *harness* overrides :func:`active_harness` for a caller writing a spec
    for one harness. *chat_model* is the model of the chat the work belongs to.
    *refused* holds models a send already refused (see :func:`model_refused`).
    """
    if cfg is None:
        from kiro_crew.config import live
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = live.current(KiroCrewConfig(), log_prefix="small model")
    harness = harness or active_harness(cfg)
    served = model_registry.advertised_models(_namespace(harness))
    skip = {m.strip().lower() for m in refused if isinstance(m, str) and m.strip()}
    pick = _user_pick(cfg, harness)
    model = _runnable(pick, harness, served, skip)
    if model:
        return _logged(purpose, SmallModelChoice(model, SOURCE_PIN, harness))
    fell_back_from = pick
    model = _runnable(_harness_default(harness), harness, served, skip)
    if model:
        return _logged(purpose, SmallModelChoice(model, SOURCE_DEFAULT, harness, fell_back_from))
    chat = _chat_model(cfg, chat_model, harness)
    return _logged(purpose, SmallModelChoice(chat, SOURCE_CHAT, harness, fell_back_from))


def _logged(purpose: str, choice: SmallModelChoice) -> SmallModelChoice:
    """Log *choice*: a fallback warns once per change per harness, the rest at DEBUG."""
    logger.debug("small model for %s: %s (%s)", purpose, choice.model or "default", choice.source)
    fallback = choice.fell_back_from or (choice.source == SOURCE_CHAT and choice.model)
    key = (choice.fell_back_from, choice.model) if fallback else ("", "")
    with _LOCK:
        changed = _WARNED.get(choice.harness, ("", "")) != key
        _WARNED[choice.harness] = key
    if fallback and changed:
        what = (
            f"the pick {choice.fell_back_from} is not available"
            if choice.fell_back_from
            else "its default model is not available"
        )
        logger.warning(
            "small model on %s: %s; using %s (%s)",
            choice.harness,
            what,
            choice.model or "the backend default",
            choice.source,
        )
    return choice


@dataclass(frozen=True)
class SmallModelFeature:
    """A feature that runs on the small model, as Settings lists it.

    *own_pins* are the config paths of the feature's own model settings, which
    outrank the small model when set (and chosen for the harness). *harness* is
    set for a feature that runs on one harness whatever is active.
    """

    purpose: str
    own_pins: tuple[str, ...] = ()
    harness: str = ""


_BACKGROUND_PIN = "agent.role_models.background"
_WAKE_JUDGE_PIN = "decisions.nudge_wake.llm_model"

#: Every feature that asks :func:`resolve_feature_model`. A new caller adds its row.
FEATURES: tuple[SmallModelFeature, ...] = (
    SmallModelFeature("wake_judge", (_WAKE_JUDGE_PIN, _BACKGROUND_PIN)),
    SmallModelFeature("dashboard_card", (_BACKGROUND_PIN,)),
    SmallModelFeature("claude_code_background", (_BACKGROUND_PIN,), harness="claude"),
)
_FEATURES_BY_PURPOSE = {f.purpose: f for f in FEATURES}


def _config_value(cfg: Any, path: str) -> str:
    """The model id set at *path* in *cfg*, or ``""`` when none.

    The wake judge's own setting also takes free text, so only there a value that
    is not a model id reads as unset; the Background pin keeps every spelling its
    key accepts (provider-qualified ids, ARNs).
    """
    from kiro_crew.decision_model_id import is_model_id

    node: Any = cfg
    for part in path.split("."):
        node = node.get(part) if isinstance(node, dict) else getattr(node, part, None)
        if node is None:
            return ""
    value = normalize_agent_model(node) if isinstance(node, str) else ""
    if path == _WAKE_JUDGE_PIN and not is_model_id(value):
        return ""
    return value


def resolve_feature_model(purpose: str, *, cfg: Any = None) -> SmallModelChoice:
    """The model a listed feature runs on: its own setting, else the small model.

    *purpose* is a :data:`FEATURES` row; an unknown one is the small model alone.
    An own setting chosen for another harness reads as unset (``model_scope``).
    """
    from kiro_crew.model_scope import pin_applies

    if cfg is None:
        from kiro_crew.config import live
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = live.current(KiroCrewConfig(), log_prefix="small model")
    feature = _FEATURES_BY_PURPOSE.get(purpose, SmallModelFeature(purpose))
    harness = feature.harness or active_harness(cfg)
    for path in feature.own_pins:
        pin = _config_value(cfg, path)
        if pin and pin != AUTO and pin_applies(pin, _namespace(harness)):
            return SmallModelChoice(pin, path, harness)
    return resolve_small_model(purpose, cfg=cfg, harness=harness)


def feature_models(cfg: Any) -> list[dict[str, str]]:
    """What each listed feature resolves to now, for Settings."""
    out = []
    for feature in FEATURES:
        choice = resolve_feature_model(feature.purpose, cfg=cfg)
        out.append(
            {
                "purpose": feature.purpose,
                "harness": choice.harness,
                "model": choice.model,
                "source": choice.source,
            }
        )
    return out


def model_refused(exc: BaseException) -> bool:
    """Whether *exc* says the model it was sent to cannot run.

    A model the account is not entitled to, a capacity refusal of that model
    (``model_unavailable``), or an explicit pick the backend refused. The caller
    then passes its model in ``refused`` and asks :func:`resolve_small_model` again.
    """
    from kiro_crew.acp.transport_errors import AcpModelUnavailable

    if isinstance(exc, AcpModelUnavailable):
        return True
    if (
        getattr(exc, "unentitled", False) is True
        or getattr(exc, "model_unavailable", False) is True
    ):
        return True
    rejected = getattr(exc, "rejected_model", None)
    return isinstance(rejected, str) and bool(rejected.strip())
