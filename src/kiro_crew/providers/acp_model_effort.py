"""Choose the model and reasoning effort an ``AcpProvider`` session runs at.

The advertised-model revalidation the picker reads, the live model switch, the
reasoning-effort vocabulary, resolution, live push, rollback and clear, and the
claude harness's per-session ``ultracode`` and ``fast`` (Fast mode) switches beside it,
with its one-way Auto mode switch out of Claude's ``auto`` mode.

Each function here whose first parameter is ``self`` is an ``AcpProvider`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_effort_per_model``, ``_picker_probe_at``, ``_started_effort``,
``_turn_effort_client``, ``_turn_effort_restore``, ``_unbound_effort``, ``_unbound_effort_drop_logged``.

Instance fields read: ``_client``, ``_effort_defaults``, ``_effort_overlay_too_large``, ``_inherited_effort``.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from typing import TYPE_CHECKING, Any

from kiro_crew.acp._dispatch import redact_text
from kiro_crew.acp.client import (
    DEFAULT_MODEL,
    AcpClient,
    ClaudeAcpClient,
    advertised_model_ids,
    catalog_row_would_drop,
)
from kiro_crew.acp.command_refused import AcpCommandRefused
from kiro_crew.acp.kas_start_late_answer import AcpAnswerSuperseded
from kiro_crew.acp.launch_tuning import switch_launch_model, switch_launch_tuning
from kiro_crew.acp.session_handle import (
    _READ_PATH_PROBE_DEADLINE_SECS,
    _READ_PATH_REPROBE_MIN_INTERVAL_SECS,
    EntitlementRevalidating,
)
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION,
    ACP_BACKENDS_EFFORT_OVERLAY,
    ACP_BACKENDS_KIRO_FAMILY,
    ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS,
    MODEL_CONFIG_ID,
    effort_config_option_clear_value,
    effort_config_option_id,
    effort_config_option_value,
)
from kiro_crew.acp_backends import POLICY_ID_BY_BACKEND
from kiro_crew.agent_sdk.backends import (
    ACP_BACKENDS_CONTEXT_TIER_AT_LAUNCH,
    ACP_BACKENDS_DEFAULT_PSEUDO_MODEL,
    ACP_BACKENDS_EFFORT_AT_LAUNCH,
    ACP_BACKENDS_FAST_MODE_CONFIG_OPTION,
    ACP_BACKENDS_ULTRACODE_CONFIG_OPTION,
    FAST_MODE_CONFIG_OPTION_ID,
    ULTRACODE_CONFIG_OPTION_ID,
    effort_refused_by_model,
    launch_context_tier,
    launch_effort_supported,
)
from kiro_crew.agent_sdk.drivers.acp import apply_effort_config_option
from kiro_crew.effort import (
    EFFORT_LEVELS,
    model_effort_known,
    model_supports_effort,
    resolve_effort_for_model,
)
from kiro_crew.providers.acp_cli_overlay import _clear_cli_overlay_effort
from kiro_crew.providers.base import LLMProvider
from kiro_crew.workspace_cli_settings import CLI_SETTINGS_LOCK_ACTION_TIMEOUT_SECS

if TYPE_CHECKING:
    from kiro_crew.providers.acp import AcpProvider

#: The provider's own logger, so these records carry the provider's name.
logger = logging.getLogger("kiro_crew.providers.acp")

#: How long a cancel waits for the effort write after a landed model switch. A
#: write still running at the end of this wait is cancelled.
_EFFORT_WRITE_CANCEL_WAIT_SECS = 30.0


def changes_context_tier(self: AcpProvider, model_id: str) -> bool:
    """Whether this pick needs a tier relaunch; snapshot before attempting it.

    A failed replacement can leave its launched tier recorded while the prior
    pick is restored, so reading this after the switch loses its rollback rule.
    """
    client = self._client
    return (
        isinstance(client, AcpClient)
        and client.backend in ACP_BACKENDS_CONTEXT_TIER_AT_LAUNCH
        and launch_context_tier(client.backend, model_id) != client._launched_long_context
    )


async def maybe_refresh_available_models(
    self: AcpProvider, catalog_ids: list[str]
) -> list[dict[str, str]]:
    """Revalidate the advertised-model snapshot on the picker read path.

    The dashboard model list (`/api/models`) narrows the catalog through this
    provider's snapshot. On the kiro shared-runtime path `self._client` is an
    `AcpSessionProvider`, and this forwards to it: the read deadline raises
    :class:`~kiro_crew.acp.session_handle.EntitlementRevalidating` while the probe
    keeps running, and a probe failure returns the current snapshot (fail open).

    On the DEDICATED transport `self._client` is a plain kiro `AcpClient` whose
    snapshot is one unconfirmed `session/new` answer a startup race can leave at
    the free tier. When it would drop a catalog row (:func:`catalog_row_would_drop`),
    it is re-asked through
    :meth:`~kiro_crew.acp.client.AcpClient.refresh_available_models`, which uses a
    throwaway probe process, never this session's stream. Anything else is returned
    unchanged, so this never worsens the picker.
    """
    if isinstance(self._client, LLMProvider):
        return await self._client.maybe_refresh_available_models(catalog_ids)
    snapshot = self.available_models()
    client = self._client
    if not (
        isinstance(client, AcpClient)
        and getattr(client, "_is_kiro", False)
        and getattr(client, "_session_id", "")
    ):
        return snapshot
    advertised = advertised_model_ids(snapshot)
    if not any(catalog_row_would_drop(cid, advertised) for cid in catalog_ids):
        return snapshot
    # `_picker_probe_at` rate-limits the next poll whether or not the last probe
    # confirmed: a failed probe never sets `_available_models_probe_confirmed`, and
    # this transport has no runtime probe TTL, so keying on that flag would spawn a
    # kiro-cli + MCP-fleet probe on every 8s poll. While a probe is in flight, skip
    # the interval and await that same shielded probe instead of serving the stale
    # list as a live answer.
    now = time.monotonic()
    last = getattr(self, "_picker_probe_at", 0.0)
    inflight = getattr(client, "_entitlement_probe_inflight", None)
    probe_in_flight = inflight is not None and not inflight.done()
    recently_probed = last > 0.0 and now - last < _READ_PATH_REPROBE_MIN_INTERVAL_SECS
    if not probe_in_flight and recently_probed:
        return snapshot
    self._picker_probe_at = now
    try:
        # The shield leaves the client's single-flight probe running past the
        # deadline, so a stalled probe cannot hold a picker poll or pin-save for
        # its full ~270s timeout. On a miss, signal revalidation in flight (the
        # frontend keeps its last-good list) rather than serve the snapshot as live.
        fresh = await asyncio.wait_for(
            asyncio.shield(client.refresh_available_models()),
            timeout=_READ_PATH_PROBE_DEADLINE_SECS,
        )
    except (TimeoutError, asyncio.TimeoutError):
        raise EntitlementRevalidating from None
    except Exception:
        logger.debug("dedicated-transport picker revalidation failed", exc_info=True)
        return snapshot
    return fresh or snapshot


async def _bind_unbound_effort(self: AcpProvider) -> None:
    """Key a level requested with nothing pinned to the model now serving.

    Runs on every (re)start once the session is ready and before the
    initial effort push, because only then has the backend named the model
    it chose. The requested level replaces one already stored for that
    model: a live change on this provider moves the requested level with
    it, so a stored level that differs can only be one a previous run left
    in the workspace overlay, and keeping it would run the session at a
    level the caller did not ask for. The kiro family reads effort from
    the spawn-time overlay, which could not be keyed before the spawn, so
    a level the overlay does not already hold is pushed live there through
    :meth:`change_effort`, which also writes the overlay for the next
    spawn. A level the serving model does not take is logged and left
    unapplied.
    """
    level = self._unbound_effort
    if not level:
        return
    pinned = self._client._model
    if pinned and pinned != DEFAULT_MODEL:
        return
    # Positive membership first: only a launch-effort client carries ``_launch_effort``,
    # so no other harness's start reads it (harness-parity H14).
    if (
        self._client.backend in ACP_BACKENDS_EFFORT_AT_LAUNCH
        and self._client._launch_effort == level
    ):
        # A launch-effort harness (Strands) already started on it (``--effort``):
        # applied, whatever model the CLI picked, so there is nothing to bind or drop.
        return
    model = self.served_model
    if not model and _on_default_pseudo_model(self):
        # A build that reports no id still serves its pseudo-model, and the live
        # path keys a level on the client's sentinel there, so the start does too.
        model = self._effort_model
    if model:
        stored = self._effort_per_model.get(model)

        def _restore_stored() -> None:
            if stored is None:
                self._effort_per_model.pop(model, None)
            else:
                self._effort_per_model[model] = stored

        self._effort_per_model[model] = level
        if self._resolve_effort():
            # A stored level is the one the overlay gave the spawn, unless the
            # write was refused for size and the file does not hold it.
            if (
                stored != level or self._effort_overlay_too_large
            ) and self._client.backend in ACP_BACKENDS_KIRO_FAMILY:
                # change_effort stores the level itself once the overlay
                # write and the live push have both landed, and rolls back
                # to the entry it found when either fails. That entry must
                # be the level this session was spawned with (the overlay's,
                # or none), so a push kiro-cli refuses leaves the map and
                # the overlay naming the level the session actually runs.
                if self._effort_overlay_too_large:
                    self._effort_per_model.pop(model, None)
                else:
                    _restore_stored()
                try:
                    await self.change_effort(level)
                except Exception:
                    logger.warning(
                        "ACP unpinned effort apply failed (backend=%s model=%s effort=%s)",
                        self._client.backend,
                        model,
                        level,
                        exc_info=True,
                    )
            return
        _restore_stored()
    # Once per provider: a pooled or restarted session repeats the same fact.
    if self._unbound_effort_drop_logged:
        return
    self._unbound_effort_drop_logged = True
    logger.warning(
        "reasoning effort '%s' will not be applied (session %s) — model '%s' "
        "does not support effort configuration",
        level,
        self._owning_session_key() or "?",
        model or "auto",
    )


def _advertised_effort_levels(self: AcpProvider) -> list[str] | None:
    """The vocabulary this harness is the authority on, or None.

    A member of ``ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION`` advertises the
    effort option itself, so the option it last served answers both which
    levels exist and whether any do. That is the ``session/new`` option, or,
    where the harness rebuilds it per model (goose), the one in the latest
    ``config_option_update`` or ``session/set_config_option`` result.
    ``None`` -- every other harness -- means the model registry answers, which
    is right where the level rides the model.
    """
    if self._client.backend not in ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION:
        return None
    return self._client.get_valid_effort_levels()


def accepts_effort_level(self: AcpProvider, level: str) -> bool:
    """False when this session's advertised vocabulary has no spelling of *level*.

    Only a harness in ``ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION`` can answer
    False, and only once it has advertised a non-empty option: there a Crew
    level the harness has no value for -- after its own spelling is applied --
    is HIDDEN rather than mapped onto a neighbour, so a write of it is refused
    before it reaches the session. Everywhere else the model registry and the
    step-down in :meth:`_set_effort_config_option` stay the authority, and this
    answers True.
    """
    advertised = self._advertised_effort_levels()
    if not advertised:
        return True
    return effort_config_option_value(self._client.backend, level, advertised) in advertised


def effort_left_unapplied(self: AcpProvider, stored: str) -> tuple[str, str] | None:
    """``(stored, running)`` when this session does not offer *stored*, else ``None``.

    Only a harness that advertises its own vocabulary can answer, because only
    there :meth:`accepts_effort_level` can say False: a level with no spelling in
    the session's option is hidden, never mapped onto a neighbour, so the session
    runs another level while the slot keeps the pick for a model that offers it.

    *running* is what the effort option's ``currentValue`` names, which is what
    the harness reports it runs (pi clamps a level to the new model's ceiling
    itself, ``test/fixtures/acp_frames/pi/effort-live.jsonl``). Without one it
    is the level this session resolves, and ``""`` when neither names a level:
    the model runs its own, which has no name here.
    """
    if not stored or self.accepts_effort_level(stored):
        return None
    advertised = self._advertised_effort_levels() or []
    option_id = effort_config_option_id(self._client.backend)
    current: object = None
    for opt in self._client.acp_config_options:
        if isinstance(opt, dict) and opt.get("id") == option_id:
            current = opt.get("currentValue")
            break
    if isinstance(current, str) and current in advertised:
        return stored, current
    return stored, self._resolve_effort() or ""


def harness_default_effort(self: AcpProvider) -> str | None:
    """The level Default runs on this session when the harness chose it itself, or None.

    The level its effort option reported for this model when the session started
    (``_started_effort``), which a live clear puts back. None while a level is
    inherited (Default runs that one), on another model than the session started on,
    or when the harness chose none of its own.
    """
    model, level = self._started_effort
    if not level or self._inherited_effort or model != self._effort_model:
        return None
    return level


def _running_effort(provider: AcpProvider, option_id: str) -> str:
    """The advertised level the effort option *option_id*'s ``currentValue`` names, or ``""``."""
    for opt in provider._client.acp_config_options:
        if isinstance(opt, dict) and opt.get("id") == option_id:
            current = opt.get("currentValue")
            offered = [entry.get("value") for entry in _dict_items(opt.get("options"))]
            return current if isinstance(current, str) and current in offered else ""
    return ""


def _on_default_pseudo_model(provider: AcpProvider) -> bool:
    """True when a ``ACP_BACKENDS_DEFAULT_PSEUDO_MODEL`` session serves no concrete id.

    That is no id or the ``auto`` sentinel, or the head of the advertised list --
    the entry the adapter reports when no model setting applies, by the same rule
    ``AcpClient._reassert_adapter_resolved_model`` reads it.
    """
    if provider._client.backend not in ACP_BACKENDS_DEFAULT_PSEUDO_MODEL:
        return False
    model = provider._effort_model
    if not model or model == DEFAULT_MODEL:
        return True
    advertised = advertised_model_ids(provider.available_models())
    return bool(advertised) and model == advertised[0]


def _effort_option_answers(provider: AcpProvider) -> bool:
    """True when the adapter's effort select, not the registry, says whether a level applies.

    That is a ``ACP_BACKENDS_DEFAULT_PSEUDO_MODEL`` session on its pseudo-model, or on
    a concrete id no registry row, Haiku version or family name knows
    (:func:`model_effort_known`), such as an operator's own model served through
    ``ANTHROPIC_BASE_URL``. The adapter rebuilds that select for the model it serves,
    so it shows Claude Code will send the level, not that the model server uses it.
    """
    if _on_default_pseudo_model(provider):
        return True
    return (
        provider._client.backend in ACP_BACKENDS_DEFAULT_PSEUDO_MODEL
        and model_effort_known(provider._effort_model) is None
    )


def supports_effort(self: AcpProvider) -> bool:
    """True when this session accepts a reasoning-effort level.

    Drives the dashboard effort dropdown, and the single answer the three
    effort verbs below read -- a second copy of this question is how one of
    them comes to offer a control the others refuse.

    WHICH fact answers is per harness. Where the level rides the MODEL --
    kiro-cli refuses it per model, claude-agent-acp rebuilds the option from
    the model's ``supportedEffortLevels`` -- the registry answers. Where the
    harness advertises the option per SESSION
    (``ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION``) the option answers,
    because the registry carries no entry for the operator's own model ids and
    its name heuristic recognises none of them, so it reports "no effort" for
    every ordinary session on such a harness and the control never appears.

    An advertised option offering ``off`` and nothing else answers False: the
    harness is saying the current model takes no level (goose does this per
    model), and every write there reads back as ``off``.

    A session serving its pseudo-model (``ACP_BACKENDS_DEFAULT_PSEUDO_MODEL``)
    has no id the registry can name, so the option the adapter built for the model
    it serves answers there instead. So it does for a concrete id nothing in Crew
    knows; an id the registry or a family name knows keeps that answer.
    """
    if self._client.backend in ACP_BACKENDS_EFFORT_AT_LAUNCH:
        # The CLI takes a level for every model and maps it onto what the model
        # offers itself; Crew's registry knows none of these operator-named ids.
        return True
    if self._client.backend in ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION:
        if not self._client.supports_config_option(effort_config_option_id(self._client.backend)):
            return False
        advertised = self._client.get_valid_effort_levels()
        return not advertised or any(level != "off" for level in advertised)
    if _effort_option_answers(self):
        # The select the adapter built for the model it serves answers; its own
        # ``default`` value is "no override", not a level, so an option offering
        # only that -- or no option reported yet -- answers False.
        if not self._client.supports_config_option(effort_config_option_id(self._client.backend)):
            return False
        return any(level != "default" for level in self._client.get_valid_effort_levels())
    # A pair-id harness takes a level only through its effort option, so a build
    # that advertises none drops every pick (change_effort skips it).
    if self._client.backend in ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS and not (
        self._client.supports_config_option(effort_config_option_id(self._client.backend))
    ):
        return False
    # KAS serves its effort option per model, so a session whose options name none
    # takes no level for the model it runs, whatever the model's name says.
    if self._client.backend == ACP_BACKEND_KAS and not (
        self._client.supports_config_option(effort_config_option_id(ACP_BACKEND_KAS))
    ):
        return False
    return model_supports_effort(self._effort_model)


def _switch_option(
    client: AcpClient, backends: frozenset[str], option_id: str
) -> dict[str, Any] | None:
    """The session's on/off switch *option_id*; ``None`` when it offers none.

    Only a harness in *backends* has its option of that id read. Read live from
    ``configOptions``: the adapter advertises each switch only on a model that supports
    it, so a model switch can add or drop it. Crew opts into no boolean config options,
    so the adapter sends it as an ``on``/``off`` select.
    """
    if client.backend not in backends:
        return None
    for opt in client.acp_config_options:
        if isinstance(opt, dict) and opt.get("id") == option_id:
            return opt
    return None


def _switch_state(client: AcpClient, backends: frozenset[str], option_id: str) -> bool | None:
    """Whether the session's on/off switch *option_id* is on; ``None`` when it offers none."""
    opt = _switch_option(client, backends, option_id)
    return None if opt is None else opt.get("currentValue") == "on"


def ultracode_enabled(self: AcpProvider) -> bool | None:
    """Whether the session's ``ultracode`` switch is on; ``None`` when it offers none."""
    return _switch_state(
        self._client, ACP_BACKENDS_ULTRACODE_CONFIG_OPTION, ULTRACODE_CONFIG_OPTION_ID
    )


async def set_ultracode(self: AcpProvider, enabled: bool) -> bool | None:
    """Write the ``ultracode`` switch and return what the session reads back.

    ``None``, with nothing sent, when the session offers no switch. The reply's
    ``configOptions`` replace the stored ones, so the read-back is the adapter's.
    """
    if self.ultracode_enabled() is None:
        return None
    await self._client.set_config_option(ULTRACODE_CONFIG_OPTION_ID, "on" if enabled else "off")
    return self.ultracode_enabled()


def fast_mode_enabled(self: AcpProvider) -> bool | None:
    """Whether the session's ``fast`` switch (Fast mode) is on; ``None`` when it offers none."""
    return _switch_state(
        self._client, ACP_BACKENDS_FAST_MODE_CONFIG_OPTION, FAST_MODE_CONFIG_OPTION_ID
    )


#: The description claude-agent-acp gives its ``fast`` option while nothing blocks Fast
#: mode (``session-fast-mode.js`` ``FAST_MODE_DESCRIPTION``). A blocked switch carries
#: this text, `` — ``, and the reason.
FAST_MODE_AVAILABLE_DESCRIPTION = "Faster responses on supported models"
#: Bound on the reason ``selection-capabilities`` carries: it fills one hint row.
FAST_MODE_UNAVAILABLE_MAX = 300
#: A description longer than this is read as a reason with no words. Cutting it before
#: the redactor runs could sever a credential into a fragment no pattern matches, and
#: the redactor's scan grows with its input on a read the dashboard polls.
_FAST_MODE_DESCRIPTION_READ_MAX = 4 * FAST_MODE_UNAVAILABLE_MAX
#: What may sit between the available description and the reason.
_FAST_MODE_REASON_SEPARATORS = " \t—–-:;,"


def fast_mode_unavailable_reason(description: object) -> str | None:
    """The reason a ``fast`` option's *description* gives for Fast mode being blocked.

    ``None`` for the adapter's available description (a trailing period aside) and for
    no description. Any other text is a reason: the part after the available
    description when it starts with it, else the whole text, redacted, bounded to
    :data:`FAST_MODE_UNAVAILABLE_MAX` and without a closing period; ``""`` when no
    words are left or the text is over :data:`_FAST_MODE_DESCRIPTION_READ_MAX`. The
    text is the adapter's, never Crew's: a caller shows it as data.
    """
    if not isinstance(description, str):
        return None
    text = description.strip()
    if not text or text.rstrip(".") == FAST_MODE_AVAILABLE_DESCRIPTION:
        return None
    if len(text) > _FAST_MODE_DESCRIPTION_READ_MAX:
        return ""
    if text.startswith(FAST_MODE_AVAILABLE_DESCRIPTION):
        text = text[len(FAST_MODE_AVAILABLE_DESCRIPTION) :].lstrip(_FAST_MODE_REASON_SEPARATORS)
    return redact_text(text)[:FAST_MODE_UNAVAILABLE_MAX].strip().rstrip(".").rstrip()


def fast_mode_unavailable(self: AcpProvider) -> str | None:
    """Why the session's ``fast`` switch cannot be turned on, as the adapter words it.

    ``None`` when the session offers no switch, the switch reads on, or nothing blocks
    it. claude-agent-acp keeps advertising the switch on a model that supports Fast
    mode even where the account or API provider cannot serve it (the free plan, a
    third-party provider, an environment setting), and says so only by folding the
    reason into the option's description while the switch reads off
    (``session-fast-mode.js`` ``createFastModeConfigOption``):
    :func:`fast_mode_unavailable_reason` reads it back out.
    """
    opt = _switch_option(
        self._client, ACP_BACKENDS_FAST_MODE_CONFIG_OPTION, FAST_MODE_CONFIG_OPTION_ID
    )
    if opt is None or opt.get("currentValue") == "on":
        return None
    return fast_mode_unavailable_reason(opt.get("description"))


async def set_fast_mode(self: AcpProvider, enabled: bool) -> bool | None:
    """Write the ``fast`` switch and return what the session reads back.

    ``None``, with nothing sent, when the session offers no switch. The reply's
    ``configOptions`` replace the stored ones, so the read-back is the adapter's.
    """
    if self.fast_mode_enabled() is None:
        return None
    await self._client.set_config_option(FAST_MODE_CONFIG_OPTION_ID, "on" if enabled else "off")
    return self.fast_mode_enabled()


def auto_mode_enabled(self: AcpProvider) -> bool | None:
    """The claude session's Auto mode switch: on, off, or not offered.

    ``True`` while the session is confirmed in Claude's ``auto`` mode
    (``ClaudeAcpClient.claude_auto_mode_confirmed``); ``False`` once the user turned it
    off in this session, until the session starts again
    (``ClaudeAcpClient.claude_auto_mode_turned_off``); ``None`` otherwise: another
    harness, or a session never in ``auto``.
    """
    client = self._client
    if not isinstance(client, ClaudeAcpClient):
        return None
    if client.claude_auto_mode_confirmed():
        return True
    return False if client.claude_auto_mode_turned_off() else None


async def leave_auto_mode(self: AcpProvider) -> bool | None:
    """Move a session in Claude's ``auto`` mode to ``default`` and read the switch back.

    Answers :func:`auto_mode_enabled` read back: ``False`` once the move is answered,
    and the same, with nothing sent, for a session the user already turned off;
    ``None``, with nothing sent, for one never in ``auto``. Never asks for ``auto`` or
    any other mode that approves calls on its own.
    """
    client = self._client
    if isinstance(client, ClaudeAcpClient) and client.claude_auto_mode_confirmed():
        await client.leave_claude_auto_mode()
    return self.auto_mode_enabled()


def _resolve_effort(self: AcpProvider, *, model: str = "") -> str | None:
    """Resolve effort for the current model via the shared priority chain.

    *model* names the model to key on when it is not the client's yet: a start
    that pushes effort before the session replaces the placeholder client
    (``_apply_initial_effort``'s *client*) passes the model the session runs.

    Both the slot overrides and the workspace defaults key on the model id as
    RECORDED, which on an ``ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS`` harness is the
    advertised suffixed spelling (``openai.gpt-6-astra[max]``). So a default
    stored under the bare ``openai.gpt-6-astra`` does not answer for a session
    that picked the ``[max]`` row, and the row's own effort stands. That is the
    intended precedence -- an explicit pick of one advertised row is more
    specific than a per-model default -- and not an aliasing gap to close.
    ``change_effort`` writes the override under the same recorded spelling
    this reads, so the override path matches by construction.
    """
    # The fold the WRITE path takes, handed in so it runs BEFORE the
    # advertised-list check rather than after it. ``change_effort`` admits any
    # level the dynamic validation set knows, so a stored level a harness spells
    # differently must be checked in that harness's spelling -- a filter that
    # ran first would drop the very level the live push applied.
    advertised = self._advertised_effort_levels()
    levels = advertised
    if advertised is None and _effort_option_answers(self):
        # The registry cannot name the model, so ``supports_effort`` answers
        # whether it takes a level, and Crew's own ladder which levels: the push
        # steps a level the model lacks down onto one it offers.
        levels = list(EFFORT_LEVELS) if self.supports_effort() else []
    return resolve_effort_for_model(
        model or self._effort_model,
        slot_overrides=self._effort_per_model,
        defaults=self._effort_defaults,
        levels=levels,
        normalize=functools.partial(
            effort_config_option_value, self._client.backend, advertised=advertised
        ),
    )


async def _set_effort_config_option(self: AcpProvider, level: str, *, client: Any = None) -> bool:
    """Push an effort level through the shared config-option writer."""
    applied = await apply_effort_config_option(
        self._client if client is None else client,
        level,
        backend=self._client.backend,
        advertised=self._advertised_effort_levels(),
    )
    return applied is True


def _forget_turn_effort(provider: AcpProvider) -> None:
    """Drop the push :func:`apply_turn_effort` left on this process.

    Called once the session's own level is written live over it: the process runs
    the level written, so a person's next turn has nothing to put back, and the level
    read before the push is stale.
    """
    provider._turn_effort_client = None
    provider._turn_effort_restore = ""


async def change_effort(self: AcpProvider, level: str) -> bool:
    """Change effort live for the current model. Returns True on success.

    Persists the slot override and (``ACP_BACKENDS_EFFORT_OVERLAY``) rewrites the
    overlay so a later respawn keeps the level, then pushes the change to the running
    session down the channel ``SessionCapabilities`` names: the ``/effort`` slash
    command for ``ACP_BACKENDS_KIRO_SLASH_COMMANDS``, ``session/set_config_option``
    for ``ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION``. Returns False when the current
    model does not support effort, or when this harness is in neither set and
    so has no effort channel at all. A session that advertises the option but
    whose model refuses the write (``effort_refused_by_model``) raises
    ``AcpCommandRefused`` after the stored level and overlay are rolled back.
    """
    model = self._effort_model
    if not self.supports_effort():
        logger.info(
            "change_effort skipped — no effort level applies to this session (backend=%s model=%s)",
            self._client.backend,
            model,
        )
        return False
    if self._client.backend in ACP_BACKENDS_EFFORT_AT_LAUNCH:
        return await _change_launch_effort(self, level)
    # The capability answers, not raw set membership: the capability layer is the
    # one place that names a harness's effort channel.
    via_config_option = self.capabilities.effort_via_config_option
    via_slash_command = self.capabilities.effort_via_slash_command
    if not (via_config_option or via_slash_command):
        # Both channels are opt-in, so a harness in neither has to be reported
        # unsupported here. Guessing one would push into a verb the adapter
        # does not implement and reset the session on a -32601.
        logger.info(
            "change_effort skipped — backend %r implements no effort channel",
            self._client.backend,
        )
        return False
    # An adapter build may advertise no 'effort' config option; attempting to
    # push would fail with 'Unknown config option' and reset the session.
    # Report unsupported so the dashboard leaves the UI as-is.
    _effort_option = effort_config_option_id(self._client.backend)
    if via_config_option and not self._client.supports_config_option(_effort_option):
        logger.info("change_effort skipped — adapter build exposes no %r option", _effort_option)
        return False
    # Accept any level the dynamic validation set knows: ACP backends can report
    # levels beyond the canonical five, and the canonical-only is_valid_effort
    # would raise, which the caller turns into a session reset. The empty string
    # goes through clear_effort(), so it stays invalid here.
    # circular import: chat_persistence → dashboard → session → providers.acp
    from kiro_crew.dashboard.chat_persistence import get_reasoning_effort_values

    if not level or level not in get_reasoning_effort_values():
        raise ValueError(f"invalid effort level {level!r}")
    if not self.accepts_effort_level(level):
        # A level this session's own vocabulary hides is refused before
        # anything persists, so no override re-pushes it on a respawn.
        raise ValueError(
            f"effort level {level!r} is not offered by backend {self._client.backend!r}"
        )
    # Snapshot so a failed live push doesn't leave a poisoned override/
    # overlay that would re-push the rejected level on every respawn.
    _prev = self._effort_per_model.get(model)
    self._effort_per_model[model] = level
    # Off-loop, and with the ACTION ceiling: the FILE is what a respawn
    # reads, so pushing live over a write that did not persist would report
    # a change the next reset undoes. A ceiling far above projection's own
    # critical section makes losing the lock a stuck holder rather than
    # routine contention, and waiting it out on the loop would freeze every
    # session. A write refused for size leaves the file as it was, and it cannot
    # take the level, so the level goes live only and every spawn pushes it again.
    overlay_written = await asyncio.to_thread(
        self._apply_effort_overlay, timeout=CLI_SETTINGS_LOCK_ACTION_TIMEOUT_SECS
    )
    if not overlay_written and not self._effort_overlay_too_large:
        if _prev is None:
            self._effort_per_model.pop(model, None)
        else:
            self._effort_per_model[model] = _prev
        raise RuntimeError(
            f"could not persist effort {level!r} for {model!r}: the workspace "
            "overlay is locked by another writer; try again"
        )
    try:
        if via_config_option:
            await self._set_effort_config_option(level)
        else:
            await self._client.send_command("/effort", args={"level": level})
    except Exception as exc:
        # Roll back to the prior state before propagating to the caller; the
        # file only when this call wrote it.
        if _prev is None:
            self._effort_per_model.pop(model, None)
            if overlay_written and self._client.backend in ACP_BACKENDS_EFFORT_OVERLAY:
                if not await asyncio.to_thread(
                    _clear_cli_overlay_effort, self._client._work_dir, model
                ):
                    # The overlay keeps a level the live push never applied,
                    # and construction re-seeds from it, so the next spawn
                    # adopts a level this rollback reports as undone.
                    self._effort_per_model[model] = level
                    logger.warning(
                        "ACP effort rollback left the overlay set (model=%s effort=%s): "
                        "the workspace overlay lock was busy, so a respawn adopts it",
                        model,
                        level,
                    )
        else:
            self._effort_per_model[model] = _prev
            if overlay_written and not await asyncio.to_thread(self._apply_effort_overlay):
                # Same divergence the branch above guards: the file keeps the
                # level the live push never applied and construction re-seeds
                # from it, so the map follows the file rather than reporting
                # an undo the next spawn contradicts.
                self._effort_per_model[model] = level
                logger.warning(
                    "ACP effort rollback left the overlay set (model=%s effort=%s): "
                    "the workspace overlay lock was busy, so a respawn adopts it",
                    model,
                    level,
                )
        if effort_refused_by_model(self._client.backend, exc):
            # The session advertises the option but its current model takes no
            # level. Rolled back above; raised as a command refusal, because a
            # False return makes the dashboard store the level and reset, and the
            # respawn would re-apply the level this rollback just undid.
            logger.info(
                "change_effort refused — model %s has no effort setting (backend=%s)",
                model,
                self._client.backend,
            )
            raise AcpCommandRefused(str(exc), code=getattr(exc, "code", None)) from exc
        logger.warning(
            "ACP effort live push failed (model=%s effort=%s) — rolled back", model, level
        )
        raise
    _forget_turn_effort(self)
    if self._unbound_effort:
        # Unpinned: the next restart binds the level picked last.
        self._unbound_effort = level
    logger.info(
        "ACP effort live-changed: model=%s effort=%s backend=%s",
        model,
        level,
        # Log the harness by its policy-facing name: ACP_BACKEND_KIRO is the
        # empty string, so the raw value would read as a missing field, and a
        # two-way "claude or kiro" label would name the wrong harness for
        # every backend added after it.
        POLICY_ID_BY_BACKEND.get(self._client.backend, self._client.backend),
    )
    return True


async def reapply_live_effort(self: AcpProvider, level: str) -> bool:
    """Re-apply *level* (empty: the resolved default) to the model just switched to.

    An in-place switch never respawns, so without this the new model runs at its
    own default. False asks the caller for a reset; errors propagate.
    """
    if not self.supports_effort():
        # No effort selector on this model: the level stays persisted for a
        # capable one, the same "persisted no-op" the effort endpoint applies.
        return True
    if level:
        if not self.accepts_effort_level(level):
            # Hidden by this session's own vocabulary: the same persisted
            # no-op, since a cold start drops it too and a reset gains nothing.
            return True
        return bool(await self.change_effort(level))
    # No override: re-resolve so a workspace default reaches the new model. A
    # False here only means there was no default to push, so nothing is stale.
    await self.clear_effort()
    return True


async def apply_turn_effort(self: AcpProvider, level: str) -> bool:
    """Run the next turn at *level* live and store nothing; ``""`` puts the session's own level back.

    For one session whose turns differ in kind: a Bot's thread runs a turn no
    person sent at ``agent.role_efforts.bot_background`` and a person's turn at the
    level the session resolves (``chat_turn.turn_kind_effort``). Neither the slot
    override nor the overlay is written, so a respawn, a reset and the effort
    picker all keep the session's own level. Only the config-option channel takes
    it (KAS and the adapter harnesses), where a level holds until the next write.

    The level put back is the one the session resolves, else the one it inherits,
    else the level its effort option named before the first push: a session that
    runs the model's own level has no other name for it. If the current model does
    not offer it, restore the highest offered Crew level not above it. A push
    is refused when none of the three names a level, since nothing could undo it.
    False when the push or the restore cannot run here; the turn then runs at
    whatever level the session holds.
    """
    client = self._client
    option_id = effort_config_option_id(self._client.backend)
    if (
        not self.capabilities.effort_via_config_option
        or not self.supports_effort()
        or not client.supports_config_option(option_id)
    ):
        return False
    if not level:
        if self._turn_effort_client is not client:
            # Nothing was pushed to this process: a respawn already started on
            # the session's own level.
            return True
        own = self._resolve_effort() or self._inherited_effort or self._turn_effort_restore
        target = own
        if own and not self.accepts_effort_level(own):
            offered = client.get_valid_effort_levels()
            ladder = EFFORT_LEVELS[: EFFORT_LEVELS.index(own) + 1] if own in EFFORT_LEVELS else ()
            target = next((candidate for candidate in reversed(ladder) if candidate in offered), "")
        if not target or not await self._set_effort_config_option(target):
            logger.warning(
                "ACP turn effort not restored: backend=%s model=%s effort=%s target=%s",
                client.backend,
                self._effort_model,
                own,
                target or "none",
            )
            return False
        _forget_turn_effort(self)
        logger.info("ACP turn effort restored: backend=%s effort=%s", client.backend, target)
        return True
    if not self.accepts_effort_level(level):
        return False
    if self._turn_effort_client is not client:
        # Read before the first push on this process: after it, the option names
        # the pushed level.
        self._turn_effort_restore = _running_effort(self, option_id)
        if not (self._resolve_effort() or self._inherited_effort or self._turn_effort_restore):
            logger.info(
                "ACP turn effort %s not applied: backend=%s names no level to put back",
                level,
                client.backend,
            )
            return False
    # A cancelled or unanswered write may already have changed the session.
    self._turn_effort_client = client
    if not await self._set_effort_config_option(level):
        return False
    logger.info("ACP turn effort applied: backend=%s effort=%s", client.backend, level)
    return True


async def set_model(self: AcpProvider, model: str) -> None:
    """Switch the live session's model, then re-apply the slot's effort to it.

    The effort goes last so it wins over a ``<model>[<effort>]`` pick's own
    level. The target's own override applies as ``reapply_live_effort`` does;
    without one, the level of the model left is pushed live but never stored.

    A cancel after the switch has landed lets the effort write finish before it
    goes on: the session already runs *model*, every caller treats it as switched,
    and nothing would write its effort again. A cancel before the switch lands
    goes on at once, leaving the model and its effort as they were.
    """
    overrides = self._effort_per_model
    carried = overrides.get(self._effort_model, "")
    if self._client.backend in ACP_BACKENDS_EFFORT_AT_LAUNCH:
        # Model and level are both launch arguments: one relaunch carries both, the
        # target's own level when it has one, else the level of the model left.
        await switch_launch_model(
            self._client, model, effort=overrides.get(model) or carried or None
        )
        return
    switched_from = self._client._model
    try:
        await self._client.set_model(model)
    except asyncio.CancelledError:
        # The client records the model once the switch is acknowledged, and can
        # still await its own follow-up work after that.
        if self._client._model != switched_from:
            await _write_effort_through_a_cancel(self, model, carried, cancelled=True)
        raise
    await _write_effort_through_a_cancel(self, model, carried)


async def _write_effort_through_a_cancel(
    provider: AcpProvider, model: str, carried: str, *, cancelled: bool = False
) -> None:
    """Run :func:`_reapply_effort_after_switch`; a cancel waits for it, bounded.

    *cancelled* says the caller already took a cancel, so the bounded wait starts
    at once. A write still running when the wait ends is cancelled: left running,
    it would read the session's replies beside the next prompt.
    """
    write = asyncio.ensure_future(_reapply_effort_after_switch(provider, model, carried))
    if not cancelled:
        try:
            await asyncio.shield(write)
            return
        except asyncio.CancelledError:
            await _finish_or_cancel(write)
            raise
    await _finish_or_cancel(write)


async def _finish_or_cancel(write: asyncio.Future[None]) -> None:
    try:
        await asyncio.wait({write}, timeout=_EFFORT_WRITE_CANCEL_WAIT_SECS)
    finally:
        if not write.done():
            write.cancel()


async def _reapply_effort_after_switch(provider: AcpProvider, model: str, carried: str) -> None:
    """Write the effort for the model just switched to; never raises but for a cancel."""
    overrides = provider._effort_per_model
    try:
        own = overrides.get(provider._client._model) or overrides.get(model, "")
        if own or not carried:
            await provider.reapply_live_effort(own)
        elif provider.supports_effort():
            # Live only: persisting it would overwrite the target's stored state.
            if provider.capabilities.effort_via_config_option:
                if await provider._set_effort_config_option(carried):
                    _forget_turn_effort(provider)
            elif provider.capabilities.effort_via_slash_command:
                await provider._client.send_command("/effort", args={"level": carried})
    except Exception:
        # The model DID switch; failing here would make a fallback walk skip it.
        logger.warning("Effort re-apply after set_model(%s) failed", model, exc_info=True)


async def clear_effort(self: AcpProvider, *, every_model: bool = False) -> bool | None:
    """Clear the slot's effort override for the current model.

    Drops the per-model override (and the kiro overlay entry) so the model
    falls back to its own default. *every_model* says the SLOT's level was
    cleared, as the dashboard's Default pick does: a live clear then drops the
    levels stored for the models the session ran before as well, as the reset
    it stands in for would, so a fallback restore does not re-apply one. Only
    the live clear reads it.

    Returns True ONLY when the default was applied LIVE to the running
    session: kiro family with a resolvable workspace default, KAS with the
    model's own level named and no level inherited, or a harness
    whose effort option takes a clear value (``effort_config_option_clear_value``)
    and advertised the value the clear writes (that one, or the level the session
    started on, :func:`harness_default_effort`), which accepted the write.
    Returns False — signalling the caller to reset the session so a cold
    start re-resolves the true default — in the cases that cannot be reset
    live:
    - the config-option channel has no "reset to default" value (there is no
      level to push; only a respawn drops the override), or the session did
      not advertise the value the clear writes, or refused the write, or a crew/role/chat level is
      inherited (a cold start applies that level, not the harness's own), and
    - kiro with no workspace default (the model's built-in default is only
      re-applied on respawn once the overlay is cleared). KAS, which reads no
      overlay, takes the model's own level live instead when its ``model`` select
      names one and no level is inherited (:func:`_clear_to_engine_default`).
    Without this, the running session would silently keep its prior effort
    while the UI shows "default".
    Returns None when NOTHING changed because the workspace overlay was busy:
    neither the file nor this map, so the caller commits no slot value and
    resets nothing.
    """
    model = self._effort_model
    if self._client.backend in ACP_BACKENDS_EFFORT_AT_LAUNCH:
        # Clears the unbound level itself, and puts it back if the relaunch fails.
        return await _clear_launch_effort(self, model)
    # Cleared to the default: a level held for an unpinned start must not
    # be bound again by the next restart.
    self._unbound_effort = ""
    if not self.supports_effort():
        return False
    cleared = self._effort_per_model.pop(model, None)
    if self._client.backend not in ACP_BACKENDS_KIRO_FAMILY:
        if await _clear_effort_live(self, model, cleared, every_model=every_model):
            _forget_turn_effort(self)
            return True
        # No live "reset to default" — caller must reset the session. Scoped
        # by membership so a harness that reads neither the overlay nor the
        # slash command is not sent down the kiro path below, which would
        # write an overlay it ignores and then push a verb it lacks.
        logger.info(
            "ACP effort cleared (%s); session reset needed for default",
            POLICY_ID_BY_BACKEND.get(self._client.backend, self._client.backend),
        )
        return False
    # kiro family: push a workspace default live, else clear the overlay for
    # the harness that reads it and ask for a reset.
    level = self._resolve_effort()  # workspace default, or None
    if (
        not level
        and self.capabilities.effort_via_config_option
        and await _clear_to_engine_default(self, model, cleared, every_model=every_model)
    ):
        _forget_turn_effort(self)
        return True
    if level:
        # Persist before pushing live, as change_effort does: the FILE is what
        # a respawn reads, so pushing over a write that did not persist reports
        # a default the next spawn replaces with the level just cleared.
        # A write refused for size goes live only, as in change_effort.
        if (
            not await asyncio.to_thread(
                self._apply_effort_overlay, timeout=CLI_SETTINGS_LOCK_ACTION_TIMEOUT_SECS
            )
            and not self._effort_overlay_too_large
        ):
            if cleared is not None:
                self._effort_per_model[model] = cleared
            logger.warning(
                "ACP effort NOT cleared to workspace default %s (model=%s): the "
                "workspace overlay was busy, so nothing was pushed live; clear "
                "again once the concurrent writer finishes",
                level,
                model,
            )
            return None
        # Same channel choice as change_effort: KAS takes the level as a
        # config option, not the kiro-cli slash command.
        if self.capabilities.effort_via_config_option:
            await self._set_effort_config_option(level)
        else:
            await self._client.send_command("/effort", args={"level": level})
        logger.info("ACP effort cleared to workspace default %s (kiro)", level)
        _forget_turn_effort(self)
        return True
    # No default to push live — clear the overlay and let the caller reset
    # so kiro respawns at the model's built-in default. A harness that never
    # reads the file has no entry of its own there, and its cold start reads none.
    if self._client.backend in ACP_BACKENDS_EFFORT_OVERLAY and not await asyncio.to_thread(
        _clear_cli_overlay_effort, self._client._work_dir, model
    ):
        # NOTHING changed, file or map. Either bool would make the handler commit
        # the cleared slot value over an overlay still holding the level; None
        # gets a retryable 409 instead.
        if cleared is not None:
            self._effort_per_model[model] = cleared
        logger.warning(
            "ACP effort NOT cleared (model=%s): the workspace overlay was busy or "
            "unreadable, so the file still holds it and the running session keeps "
            "it; clear again once the concurrent writer finishes",
            model,
        )
        return None
    logger.info("ACP effort cleared (kiro); session reset needed for built-in default")
    return False


async def forget_effort(self: AcpProvider) -> bool:
    """Drop every level this session stored, and its model's overlay entry, with no live push.

    For a Default the dashboard records while a turn streams: :meth:`clear_effort`
    would send its RPC under the prompt read loop, so this does only the part a
    respawn reads. The running process keeps its level until it respawns; that
    respawn, and a reset successor started from the shared file, then run the
    default instead of the level the slot's earlier pick left there.

    Returns False when the workspace overlay was busy: nothing changed, file or map.
    """
    model = self._effort_model
    if (
        self._client.backend in ACP_BACKENDS_EFFORT_OVERLAY
        and model not in ("", DEFAULT_MODEL)
        and not await asyncio.to_thread(_clear_cli_overlay_effort, self._client._work_dir, model)
    ):
        logger.warning("ACP effort NOT forgotten (model=%s): the workspace overlay was busy", model)
        return False
    self._effort_per_model.clear()
    self._unbound_effort = ""
    return True


async def _clear_effort_live(
    provider: AcpProvider, model: str, cleared: str | None, *, every_model: bool
) -> bool:
    """Write the harness's clear value to its effort option; False when a reset must do it.

    Taken only where ``effort_config_option_clear_value`` names a value, the
    session's effort option advertises it, and no level is inherited: with one,
    a cold start applies that level, so the reset is what lands there. A session
    that started on a level the harness chose itself for this model writes that
    level instead (:func:`harness_default_effort`): claude-agent-acp's
    ``default`` runs the CLI's own default for the model, not a level its settings
    name, so only that level lands where a cold start does. A model the chat
    switched to has no such level and takes the clear value, as the switch itself
    does when no level carries over (:func:`reapply_live_effort`). The value is written
    raw, not through ``_set_effort_config_option``: it is the harness's own value,
    not a Crew level, so the spelling fold and the step-down ladder do not apply
    to it. *every_model* drops the other models' stored levels too, as
    ``clear_effort`` says. A refused write puts back everything taken, so the map
    still says what the session runs if the caller's reset is itself refused.
    """
    backend = provider._client.backend
    value = provider.harness_default_effort() or effort_config_option_clear_value(backend)
    effort_option = effort_config_option_id(backend)
    if (
        value is None
        or provider._inherited_effort
        or provider._resolve_effort()
        or not provider.capabilities.effort_via_config_option
        or not provider._client.supports_config_option(effort_option)
        or value not in provider._client.get_valid_effort_levels()
    ):
        return False
    others = dict(provider._effort_per_model) if every_model else {}
    if every_model:
        provider._effort_per_model.clear()
    try:
        await provider._client.set_config_option(effort_option, value)
    except Exception as exc:
        provider._effort_per_model.update(others)
        if cleared is not None:
            provider._effort_per_model[model] = cleared
        logger.warning(
            "ACP effort clear refused live (%s, model=%s): %s; resetting the session instead",
            POLICY_ID_BY_BACKEND.get(backend, backend),
            model,
            exc,
        )
        return False
    logger.info(
        "ACP effort cleared live (%s): %s=%s",
        POLICY_ID_BY_BACKEND.get(backend, backend),
        effort_option,
        value,
    )
    return True


def launch_effort_level(provider: AcpProvider) -> str:
    """The level a launch-time-effort harness starts with, or ``""`` for the CLI's own.

    The level stored for the model the session runs, else one requested with nothing
    pinned. Only a level picked for the session; an inherited default never reaches
    the argv. The registry's per-model gate in :meth:`_resolve_effort` is not asked:
    it knows none of the operator-named ids such a harness runs, and the CLI maps a
    level onto the model itself.
    """
    return provider._effort_per_model.get(provider._effort_model) or provider._unbound_effort or ""


async def _change_launch_effort(provider: AcpProvider, level: str) -> bool:
    """``change_effort`` for ``ACP_BACKENDS_EFFORT_AT_LAUNCH``: relaunch on *level*."""
    # The cold-start factory judges a level by the same vocabulary, so a level
    # accepted here is the level the next start launches with.
    if not launch_effort_supported(provider._client.backend, level):
        raise ValueError(f"invalid effort level {level!r}")
    model = provider._effort_model
    prev = provider._effort_per_model.get(model)
    provider._effort_per_model[model] = level
    try:
        await switch_launch_tuning(provider._client, effort=level)
    except BaseException:
        if prev is None:
            provider._effort_per_model.pop(model, None)
        else:
            provider._effort_per_model[model] = prev
        raise
    if provider._unbound_effort:
        provider._unbound_effort = level
    return True


async def _clear_launch_effort(provider: AcpProvider, model: str) -> bool:
    """``clear_effort`` for ``ACP_BACKENDS_EFFORT_AT_LAUNCH``: relaunch on the CLI's default.

    A cold start with no slot level passes no ``--effort`` either, so a clear and
    the next cold start run the same level.

    Every model's entry goes, not only *model*'s: the slot holds one level, and a
    model this session left (whose level a switch carried here) must not bring the
    cleared level back when it is picked again, since a cold start would not.
    """
    del model  # every entry is cleared, see above
    cleared = dict(provider._effort_per_model)
    unbound = provider._unbound_effort
    provider._effort_per_model.clear()
    provider._unbound_effort = ""
    try:
        await switch_launch_tuning(provider._client, effort="")
    except BaseException:
        provider._effort_per_model.update(cleared)
        provider._unbound_effort = unbound
        raise
    return True


async def _apply_initial_effort(self: AcpProvider, *, client: Any = None) -> None:
    """Apply the resolved effort to a fresh session on the config-option channel.

    *client* is the session handle a KAS start pushes to right after its model
    write is answered, while ``self._client`` is still the placeholder the start
    replaces (``kas_start_pin``); the level is then keyed on the model that
    session runs. ``None`` pushes to ``self._client``, as every later push does.

    claude-agent-acp does NOT read ``CLAUDE_CODE_EFFORT_LEVEL`` from the
    environment — effort only takes hold via settings.json files or a live
    ``session/set_config_option``. So for the claude backend we push the
    resolved level once after the session is ready. Best-effort: a model
    that does not support effort, or an adapter that rejects the value,
    must not break session start.

    Gated on ``ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION``, the set that names the
    CHANNEL, not on ``is_acp_runtime_backend`` (harness-parity H6): codex is on the
    runtime and takes effort no other way. The kiro family reads the spawn-time
    cli.json overlay instead, KAS reads no overlay and is a member, and opencode
    advertises no ``effort`` option. When the write was refused for size the file
    does not hold the level, so it is pushed with ``/effort`` here; a level
    requested with nothing pinned is pushed by ``_bind_unbound_effort`` instead.

    With no level resolved, a session KAS resumed on another level is put back on
    the model's own (:func:`_engine_default_effort`).
    """
    if not self.capabilities.effort_via_config_option:
        pinned = self._client._model
        if (
            self._effort_overlay_too_large
            and self.capabilities.effort_via_slash_command
            and not (self._unbound_effort and pinned in ("", DEFAULT_MODEL))
        ):
            level = self._resolve_effort()
            if level:
                try:
                    await self._client.send_command("/effort", args={"level": level})
                except Exception:
                    logger.warning(
                        "ACP initial effort apply failed (backend=%s model=%s effort=%s)",
                        self._client.backend,
                        self._effort_model,
                        level,
                        exc_info=True,
                    )
        return
    session = self._client if client is None else client
    if client is None and effort_config_option_clear_value(self._client.backend) is not None:
        # Read before this start's first effort write: the level the harness chose
        # itself, which its clear value does not bring back (``_clear_effort_live``).
        self._started_effort = (self._effort_model, self.reported_effort or "")
    level = (
        self._resolve_effort()
        if client is None
        else self._resolve_effort(model=client.served_model)
    )
    # Keyed on the model the level resolves for: the session's own on a KAS start.
    stored = self._effort_per_model.get(
        self._effort_model if client is None else (client.served_model or self._effort_model)
    )
    if stored and (not level or not self.accepts_effort_level(stored)):
        # The slot keeps the level for a model that offers it (``reapply_live_effort``),
        # so this start runs another one. Where the harness advertises its
        # vocabulary, the dashboard reads which through ``effort_left_unapplied``.
        logger.info(
            "ACP stored effort not applied: backend=%s model=%s effort=%s runs=%s "
            "(this model does not offer it)",
            self._client.backend,
            session._model,
            stored,
            level or "the model's own",
        )
    if not level:
        found = _engine_default_effort(session)
        if found is None or found[1]:
            return
        level = found[0]
    try:
        if client is None:
            written = await self._set_effort_config_option(level)
        else:
            written = await self._set_effort_config_option(level, client=client)
    except AcpAnswerSuperseded as exc:
        logger.info("ACP initial effort %s %s; the later write stands", level, exc)
        return
    except Exception:
        logger.warning(
            "ACP initial effort apply failed (backend=%s model=%s effort=%s)",
            self._client.backend,
            session._model,
            level,
            exc_info=True,
        )
        return
    if written:
        logger.info(
            "ACP initial effort applied: backend=%s model=%s effort=%s",
            self._client.backend,
            session._model,
            level,
        )
    else:
        # The session runs at the model's default while the slot keeps the level.
        logger.warning(
            "ACP initial effort not applied: backend=%s model=%s effort=%s "
            "(the session offers no effort option that takes it)",
            self._client.backend,
            session._model,
            level,
        )


def _engine_default_effort(session: Any) -> tuple[str, bool] | None:
    """``(the model's own level, whether the session runs it)``, or None when unnamed.

    KAS keeps a session's ``effortLevel`` in its own record: a live model switch
    keeps it, and ``session/load`` restores it. So a session whose level was
    cleared (a Default pick, a Bot saved back to Default) goes on running the
    old level unless Crew writes the model's own. KAS names that level as the
    ``defaultEffortLevel`` its ``model`` select carries for the session's current
    model (``_meta.kiro``), in ``session/new`` and ``session/load`` answers alike.
    None when the session names no such level, or one its effort select does not
    offer, as every other harness does.
    """
    options = getattr(session, "acp_config_options", None)
    if not isinstance(options, list):
        options = getattr(session, "config_options", None)
    if not isinstance(options, list):
        return None
    # Engine data, read at every start: a shape this does not expect names no level.
    by_id = {
        opt["id"]: opt
        for opt in options
        if isinstance(opt, dict) and isinstance(opt.get("id"), str)
    }
    effort = by_id.get(effort_config_option_id(ACP_BACKEND_KAS)) or {}
    select = by_id.get(MODEL_CONFIG_ID) or {}
    for entry in _dict_items(select.get("options")):
        if entry.get("value") != select.get("currentValue"):
            continue
        meta = entry.get("_meta")
        kiro = meta.get("kiro") if isinstance(meta, dict) else None
        default = kiro.get("defaultEffortLevel") if isinstance(kiro, dict) else None
        offered = [o.get("value") for o in _dict_items(effort.get("options"))]
        if isinstance(default, str) and default in offered:
            return default, effort.get("currentValue") == default
    return None


def _dict_items(value: object) -> list[dict[str, Any]]:
    """The object entries of *value* when it is a list, else none."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


async def _clear_to_engine_default(
    provider: AcpProvider, model: str, cleared: str | None, *, every_model: bool
) -> bool:
    """Put a KAS session on its model's own level live; False when a reset must do it.

    Not taken while a level is inherited: a cold start applies that level, so the
    reset is what lands there, as ``_clear_effort_live`` rules. *every_model* drops
    the other models' stored levels too, and a refused write puts back everything
    taken, as there.
    """
    found = _engine_default_effort(provider._client)
    if found is None or provider._inherited_effort:
        return False
    default, running = found
    others = dict(provider._effort_per_model) if every_model else {}
    if every_model:
        provider._effort_per_model.clear()
    if running:
        return True
    try:
        written = await provider._set_effort_config_option(default)
    except Exception as exc:
        written = False
        logger.warning(
            "ACP effort clear to the model's own %s refused (model=%s): %s; "
            "resetting the session instead",
            default,
            model,
            exc,
        )
    if not written:
        provider._effort_per_model.update(others)
        if cleared is not None:
            provider._effort_per_model[model] = cleared
        return False
    logger.info("ACP effort cleared to the model's own level %s (kas)", default)
    return True
