"""The session's model.

The advertised model list (parsed from session responses, stored with the session
config and revalidated on the read path), and mode, model and effort selection through
the backend's own verbs, with the served-default backfill. ``apply_configured_model`` is
the one function that puts a session that has just started on its configured model.

Each function here whose first parameter is ``self`` is an ``AcpSessionHandle`` method: the
class binds it by name, so it reads and writes the session's own state on the instance,
and a patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_advertised_models_changed``, ``_available_models``,
``_available_models_captured_at``,
``_available_models_probe_confirmed``, ``_available_models_read_probe_at``,
``_config_options``, ``_kas_auto_fallback``, ``_kas_served_ids``, ``_mode_model_unjudged``,
``_model``, ``_read_refresh_task``, ``_resolved_model_id``, ``active_agent``,
``inherited_model``, ``model_pin_partial``, ``model_pin_refused``.

Instance fields read: ``_engine_fallback``, ``_runtime``, ``_session_id``,
``kas_bundle_engine_version``, ``kas_select_seen``, ``last_prompt_stats``,
``request_vault_identity``, ``served_default_after_pin``.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
from typing import TYPE_CHECKING, Any, cast

from kiro_crew import model_registry, model_scope
from kiro_crew.acp import harness_notices
from kiro_crew.acp._dispatch import set_mode_params, set_model_params
from kiro_crew.acp.client import (
    DEFAULT_MODEL,
    AcpClient,
    AcpError,
    AcpModelUnavailable,
    AcpProcessDied,
    AcpTimeoutError,
    _is_config_value_rejection,
    _jsonrpc_error_code,
    _push_model_via_effort_split,
    advertised_model_ids,
    catalog_row_would_drop,
    model_is_unusable,
    pick_served_default,
    resolve_pin_spelling,
    resolve_pin_spelling_on,
    resolve_usable_model,
)
from kiro_crew.acp.kas_start_late_answer import (
    AcpAnswerSuperseded,
    WriteMark,
    note_config_write,
    wait_past_start,
)
from kiro_crew.acp.session_handle_runtime_contract import (
    AcpRequestTimeout,
    AcpRuntimeDead,
    AcpRuntimeError,
)
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_ADVERTISED_MODEL_SELECTION,
    ACP_BACKENDS_CONFIG_MODEL_SELECT_IS_CANONICAL,
    ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION,
    ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS,
    ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION,
    METHOD_SET_CONFIG_OPTION,
    METHOD_SET_MODE,
    METHOD_SET_MODEL,
    MODEL_CONFIG_ID,
    effort_config_option_id,
    model_registry_namespace,
)
from kiro_crew.agent_sdk.backends import (
    ACP_BACKENDS_ADVERTISED_SHRINK_AT_ONCE,
    effort_config_option_levels,
)
from kiro_crew.agent_sdk.drivers.acp import EntitlementRevalidating
from kiro_crew.agent_sdk.kas_model_catalog import record_catalog, recorded_catalog_snapshot
from kiro_crew.platform.context import redact_log_via_context

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle

#: The session handle's logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.session_handle")


# ── Constants ──

# Read-path entitlement revalidation (see
# ``AcpSessionHandle.maybe_refresh_available_models``). These bound how eagerly
# the dashboard picker re-asks the backend what the account can run; they are a
# scheduling policy, never an entitlement decision.
#
# A session-init snapshot captured within this many seconds of the runtime's
# spawn fell inside the startup window where the degraded (free-tier default)
# answer is resolved, so it is treated as suspect and revalidated.
_READ_PATH_SPAWN_RACE_SECS = 90.0
# A session probes on the read path at most once per this interval, so a hot
# dashboard poll does not re-probe on every runtime-probe TTL expiry forever.
# The interval binds a probe-CONFIRMED snapshot and every non-auto-only
# snapshot; an UNCONFIRMED auto-only snapshot may re-probe (it always earns a
# probe), bounded by the runtime's own single-flight probe TTL — which now
# covers the failure/empty path too, so even a failing probe is re-asked at
# most once per that TTL, not on every read.
_READ_PATH_REPROBE_MIN_INTERVAL_SECS = 300.0
# The picker read path awaits the probe at most this long, then raises
# EntitlementRevalidating so the endpoint returns its degraded (503) response
# and the frontend keeps its last-good list and polls again; the shielded probe
# keeps running and the next read serves its landed result. Kept under the
# remote-hub cold-path budget (DEFAULT_MODELS_CAPABILITY_PROXY_TIMEOUT_SECS in
# instances/constants.py: 5 + 10 + 3 < 20) so proxied /api/models never times
# out mid-revalidation.
_READ_PATH_PROBE_DEADLINE_SECS = 3.0

# How long AcpSessionHandle.set_model waits for a ``session/set_model`` reply.
# kiro-cli 2.28 answers in well under a second (measured: 0.03-0.04s), so this
# bounds only an adapter that never answers; that silence is read as accepted.
_SET_MODEL_REPLY_TIMEOUT = 3.0

# How long ``set_config_option`` waits for its answer, from the send. A start's MCP
# wait that is still running when it passes extends it (``_config_option_answer``).
_CONFIG_OPTION_REPLY_TIMEOUT = 10.0

#: The event ``create_session`` sets when its MCP start wait ends, as the tasks its
#: ``on_mode_set`` starts see it: they copy the context while it is set. A write the
#: wait sends itself (the served-default switch) sees ``None`` and keeps its plain
#: bound, since it could never outlast a wait that is waiting for it.
START_WAIT_END: contextvars.ContextVar[asyncio.Event | None] = contextvars.ContextVar(
    "kas_start_wait_end", default=None
)


def parse_advertised_models(resp: dict[str, Any]) -> list[dict[str, str]]:
    """The normalized advertised-model list from a ``session/new``/``session/load``
    response (``[]`` when the backend advertised nothing).

    Accepts both response shapes: a ``models`` object
    ``{availableModels: [...], currentModelId}`` and a bare list under either
    key. A falsy ``models`` value (``{}``, ``[]``, ``None``) falls through to a
    top-level ``availableModels`` — callers that gate on ``models`` themselves
    should pass a wrapped envelope (e.g. ``{"models": models}``) so the
    fallback cannot source the list from a payload their gate never saw. Normalization matches
    :meth:`AcpSessionHandle._normalize_models`, so a
    probe's answer and a session-init snapshot are directly comparable.
    """
    models = resp.get("models") or resp.get("availableModels")
    if isinstance(models, dict):
        avail = models.get("availableModels", [])
        if isinstance(avail, list):
            return _normalize_models(avail)
        return []
    if isinstance(models, list):
        return _normalize_models(models)
    return []


def _select_options(entries: object) -> list[dict[str, Any]]:
    """Flatten one level of provider GROUPS out of a select's option list.

    ACP lets a select group its options: an entry may carry no ``value`` of its own
    and hold its real choices in a nested ``options`` list instead. A filter that
    keeps only entries with a ``value`` therefore empties on a grouped select, and an
    empty list reads as "this harness advertised no models" -- which for a harness
    whose advertised list is the ONLY vocabulary its ``set_config_option`` accepts
    means no model can ever be offered or resolved. ONE level, deliberately: a group
    holding groups is not a shape any harness here serves, and recursing without
    bound would let a malformed payload spin. Both levels are narrowed against
    non-list wire data, so a malformed group is skipped rather than aborting the list.
    """
    flattened: list[dict[str, Any]] = []
    if not isinstance(entries, list):
        return flattened
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("value"):
            flattened.append(entry)
            continue
        nested = entry.get("options")
        if not isinstance(nested, list):
            continue
        flattened.extend(o for o in nested if isinstance(o, dict) and o.get("value"))
    return flattened


def models_from_config_options(resp: dict[str, Any], backend: str) -> dict[str, Any] | None:
    """A ``models`` envelope synthesized from a ``model`` select, or ``None``.

    Some hosts advertise no ``models`` object at all and put their model list in
    ``configOptions`` instead, as a ``select`` whose ``options`` carry the ids
    ``session/set_config_option`` accepts -- so a caller that reads only ``models``
    records nothing and the picker it feeds is empty. Gated on membership in
    ``ACP_BACKENDS_ADVERTISED_MODEL_SELECTION`` (harness-parity H6): the fold is
    only meaningful where the advertised list IS the vocabulary, and a host outside
    that set keeps whatever the static registry gave it.

    Authored once because both drivers need the same answer -- ``AcpClient`` on the
    per-session path and ``AcpSessionHandle`` on the shared-runtime one -- and a
    second copy is free to disagree about the select's shape.
    """
    if backend not in ACP_BACKENDS_ADVERTISED_MODEL_SELECTION:
        return None
    return model_select_envelope(resp)


def model_select_envelope(resp: dict[str, Any]) -> dict[str, Any] | None:
    """The ``model`` select of a session response as a ``models`` envelope, ungated.

    The shape walk behind :func:`models_from_config_options`, without its
    membership gate, for a caller that asks the select one narrow question rather
    than adopting it as the session's advertised list.
    """
    for opt in resp.get("configOptions") or []:
        if not isinstance(opt, dict) or opt.get("id") != "model" or opt.get("type") != "select":
            continue
        options = _select_options(opt.get("options"))
        if not options:
            return None
        envelope: dict[str, Any] = {
            "availableModels": [
                {
                    "modelId": o["value"],
                    "name": o.get("name") or o["value"],
                    "description": o.get("description") or "",
                }
                for o in options
            ]
        }
        current = opt.get("currentValue")
        if isinstance(current, str) and current:
            envelope["currentModelId"] = current
        return envelope
    return None


def select_lists_only_its_current_model(select: dict[str, Any]) -> bool:
    """Whether a :func:`model_select_envelope` names one model, the one its session runs.

    KAS answers ``session/load`` this way from kiro-cli 3.4 (measured on 3.4.1):
    ``session/new`` lists every model the account is served, a reload of the same
    session lists only its current one, and the engine still accepts a
    ``session/set_config_option`` for a model outside it. Such a select says what
    the session runs, not what the account is served, so it is neither the list a
    pin is judged against nor the account's catalog. An ``auto``-only select is not
    this shape: a ``session/new`` answers it too, and it keeps its own rules.
    """
    ids = [m.get("modelId") for m in select.get("availableModels", [])]
    return len(ids) == 1 and ids[0] != DEFAULT_MODEL and ids[0] == select.get("currentModelId")


def kas_select_refuses_auto(served: list[str]) -> bool:
    """Whether a known KAS ``model`` select's ids (``_kas_served_ids``) leave out ``auto``.

    Known means it names a concrete model, the rule a concrete pin is judged by;
    an empty or ``auto``-only list is not judged. KAS takes ``auto`` on
    ``session/set_config_option`` whatever the account is served, and fails every
    later prompt when the region serves no ``auto``.
    """
    return DEFAULT_MODEL not in served and any(m != DEFAULT_MODEL for m in served)


def kas_model_select_known(handle: AcpSessionHandle) -> bool:
    """Whether *handle*'s own KAS ``model`` select names a concrete model.

    The evidence :meth:`AcpSessionHandle.set_model` judges a concrete pin by: with
    it, a pin the account is not served is refused before the wire; without it,
    the pin is sent unjudged.
    """
    return any(m != DEFAULT_MODEL for m in handle._kas_served_ids)


def kas_auto_judged_ids(handle: AcpSessionHandle) -> list[str]:
    """The model ids a KAS ``set_model("auto")`` on this session is judged by.

    *handle*'s own full select (``_kas_served_ids``) when it names a concrete
    model, else the catalog recorded for the vault identity its request
    went out under, the evidence the pin validators read. ``[]`` when neither is
    known (a reopened chat in a process that has recorded no catalog for this
    account): :func:`kas_select_refuses_auto` then judges nothing.
    """
    if any(m != DEFAULT_MODEL for m in handle._kas_served_ids):
        return handle._kas_served_ids
    rows = recorded_catalog_snapshot(handle.request_vault_identity) or []
    return [row["model_id"] for row in rows if isinstance(row.get("model_id"), str)]


def session_models_envelope(resp: dict[str, Any], backend: str) -> Any:
    """The ``models`` payload of a session response, with the select folded in.

    One home for "where does this host's model list live", so a reader cannot know
    about the ``models`` object and not about the ``configOptions`` select. Returns
    whatever shape the response carried when it carried one, the synthesized
    envelope when it did not and the host advertises a ``model`` select, and the
    original absent value when neither applies -- so a caller's own shape branches
    stay exactly as they were.
    """
    models = resp.get("models") or resp.get("availableModels")
    if (
        backend in ACP_BACKENDS_CONFIG_MODEL_SELECT_IS_CANONICAL
        or models is None
        or models == {}
        or models == []
    ):
        models = models_from_config_options(resp, backend) or models
    return models


def advertised_models_from_session(resp: dict[str, Any], backend: str) -> list[dict[str, str]]:
    """The normalized advertised-model list for a session response, either shape.

    What a caller wants when it needs the LIST and not the envelope -- the
    entitlement probe, which re-asks the question on a throwaway session. Reading
    ``parse_advertised_models`` alone answers ``[]`` for a host whose list is a
    ``configOptions`` select, and an empty probe result is contractually "no
    evidence", so the snapshot it exists to correct would never heal.
    """
    env = session_models_envelope(resp, backend)
    if isinstance(env, dict):
        return parse_advertised_models({"models": env})
    if isinstance(env, list):
        return parse_advertised_models({"availableModels": env})
    return []


# ── Session Configuration ──


async def set_mode(self: AcpSessionHandle, agent_name: str) -> None:
    """Activate an agent via session/set_mode.

    A stored skill-view name maps back to the agent it was built from first,
    so the projection sends that agent's CURRENT view, never the stored one.
    """
    from kiro_crew.acp.skill_projection import RetiredSkillView, resolve_source_agent

    try:
        agent_name = await resolve_source_agent(agent_name)
    except RetiredSkillView as exc:
        raise AcpRuntimeError(str(exc)) from exc
    # send_request only queues the request; it does not await a mode ACK.
    self.active_agent = ""
    take = getattr(self._runtime, "take_switched_model", None)
    if take is not None:
        # Only the agent/switched frame THIS activation sends may be judged.
        take(self._session_id)
    await self._runtime.send_request(
        METHOD_SET_MODE,
        set_mode_params(self._session_id, agent_name),
    )
    if take is not None:
        self._mode_model_unjudged = True


async def _served_default_after_set_mode(self: AcpSessionHandle) -> None:
    """Judge the model a mid-session :meth:`set_mode` put the session on.

    kiro-cli moves the session to the model the switched-to agent's spec
    pins and reports it only in ``_kiro.dev/agent/switched``, which the
    runtime's reader records for this session as it arrives. Runs before
    each turn while a switch is unjudged: a recorded model goes through
    :meth:`ensure_served_default` the way the start paths' activation does,
    so an unserved one is moved to a served model before the prompt and a
    served one is adopted with no extra write. Until the frame has arrived
    nothing is judged and the next turn looks again; a frame without a
    model records nothing, so it changes nothing. The frame is kiro-cli's
    own, so a host that never sends it never has a model to judge.
    """
    take = getattr(self._runtime, "take_switched_model", None)
    activated = take(self._session_id) if take is not None else ""
    if not activated:
        return
    self._mode_model_unjudged = False
    await self.ensure_served_default(activated_model=activated)


def _kas_model_spelling(model_id: str, advertised: list[str]) -> str:
    """The kiro-cli spelling of *model_id* for a KAS session.

    KAS reads models in the ``acp`` namespace (``claude-opus-5.5``). A pin
    stored in another namespace's spelling -- the claude_code id
    ``global.anthropic.claude-opus-5-5[1m]``, from a slot or an agent default
    -- is accepted by KAS's ``model`` option and then fails the turn as an
    improperly formed request. The registry names the kiro-cli id for any
    spelling it knows, so that id is sent instead. An id the session
    advertised verbatim, or one the registry does not know, is left as it is.
    So is a version-less family alias (``opus``): it names no one model, and
    the registry's answer for it would pick a generation for the user.
    """
    if not model_id or model_id in advertised or not any(c.isdigit() for c in model_id):
        return model_id
    return model_registry.acp_id_correction(model_id) or model_id


def fold_on_session_list(model_id: str, backend: str, advertised: list[str]) -> str:
    """*model_id* folded onto the spelling this session's own list advertises."""
    if (
        backend not in ACP_BACKENDS_ADVERTISED_MODEL_SELECTION
        or model_id not in model_registry.SESSION_PICKED_ALIASES
    ):
        return model_id
    return model_registry.resolve_wire_model_id(
        model_id, model_registry_namespace(backend), advertised=advertised
    )


async def set_model(self: AcpSessionHandle, model_id: str, *, inherit: bool = False) -> None:
    """Switch model via session/set_model.

    ``inherit=True`` applies a model the session inherits rather than pins
    (kiro-cli's ``chat.defaultModel`` on an unpinned KAS start): the switch
    lands in ``_resolved_model_id`` and ``inherited_model`` only, and ``_model``
    keeps its unpinned value, so every reader that asks "is this session
    pinned?" still answers no. Any other call clears ``inherited_model``.

    This is the shared-runtime SUBSTITUTE path (background one-liners, tips,
    contradiction sweep, and any caller that did not pre-guard an explicit
    user pick). ``resolve_usable_model`` maps the request to what the account
    can run: a served id is sent; a bare pin a pair-id harness serves only as
    the model half of its advertised ``<model>[<effort>]`` rows is sent as
    that bare id; ``"auto"`` is sent only when the backend
    advertises it (on KAS, which advertises no list, to a session on a concrete
    model unless its known ``model`` select, or the catalog recorded for its
    account, leaves it out: :func:`kas_auto_judged_ids`); and anything else —
    ``"auto"`` on a partition that doesn't serve it, or an unentitled concrete
    id — resolves to ``""``, meaning **inherit the session's backend default**
    (the served model ``session/new`` assigned). So this path never puts an unserved model on
    the wire, exactly like the interactive ``_wire_model_id``
    reset-to-default. Explicit user picks raise instead, upstream in
    ``AcpSessionProvider.set_model`` / ``AcpClient.set_model``; on a harness in
    ``ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION`` the adapter can still refuse a
    pick that passed those guards, and that refusal is recorded in
    ``model_pin_refused`` for the caller to read back
    (``chat_handlers._try_live_model_switch`` does).
    """
    # Each call describes only itself: a refusal recorded by an earlier call
    # must not survive a later one, or a read-after-call reports a pick that
    # landed (or inherited the default) as refused.
    self.model_pin_refused = ""
    self.inherited_model = ""
    if self._runtime.acp_backend == ACP_BACKEND_KAS:
        model_id = _kas_model_spelling(model_id, self._advertised_model_ids())
        # KAS takes any id on ``set_config_option`` and fails every later prompt
        # on one the account is not served, so judge the pin against the
        # ``model`` select here. ``auto`` is judged against the session's full
        # select, else (a reopened chat, whose select names one model) the
        # catalog recorded for this session's account; with neither known it is
        # sent unjudged, as a concrete pin on a reopened chat is.
        # shortcut: a select that lists only ``auto`` is not trusted as the
        # account's list; judge it too once an auto-only account is captured.
        served = self._kas_served_ids
        if model_id == DEFAULT_MODEL and kas_select_refuses_auto(kas_auto_judged_ids(self)):
            logger.warning("KAS model select lists no auto; staying on the session's current model")
            self.model_pin_refused = model_id
            return
        if model_id and model_id != DEFAULT_MODEL and kas_model_select_known(self):
            listed = resolve_pin_spelling(model_id, served)
            if not listed:
                logger.warning(
                    "KAS model %s is not in this session's model select; "
                    "staying on the session's current model",
                    redact_log_via_context(str(model_id)),
                )
                self.model_pin_refused = model_id
                return
            model_id = listed
    # Backend-aware: on a ``<model>[<effort>]`` pair-id harness the advertised
    # list is the picker's vocabulary while the ``model`` config option's is
    # the BARE id, so a bare pin misses the list yet is exactly what the wire
    # takes. Without the backend this layer answers the provider's already
    # resolved pin with a SECOND withhold, and the pin is dropped after all.
    if self._runtime.acp_backend == ACP_BACKEND_KAS and model_id == DEFAULT_MODEL:
        # KAS advertises no list for ``auto`` to be found in, and ``auto`` is what
        # a new KAS session runs, so it is sent once the select allows it, to a
        # session that runs a concrete model. One on ``auto`` or not yet known
        # keeps its default.
        resolved = DEFAULT_MODEL if self.served_model not in ("", DEFAULT_MODEL) else ""
    else:
        advertised = self._advertised_model_ids()
        model_id = fold_on_session_list(model_id, self._runtime.acp_backend, advertised)
        resolved = resolve_usable_model(model_id, advertised, backend=self._runtime.acp_backend)
    if not resolved:
        # Inherit the backend default — nothing to send. For the ephemeral
        # _bg session the current model IS session/new's served default.
        return
    backend = self._runtime.acp_backend
    if backend in ACP_BACKENDS_MODEL_VIA_CONFIG_OPTION:
        # A harness whose adapter judges the model VALUE rather than only the
        # option: the spelling Crew stored may not be the spelling this build
        # serves, so the candidate ladder decides. Non-strict, because this
        # is the substitute path — an exhausted ladder means "stay on the
        # backend default", the same answer an unresolvable id gets above.
        applied = await self._push_model_config_option(resolved, strict=False)
        if not applied:
            self.model_pin_refused = resolved
            return
        # Record the spelling that actually went on the wire, not the one
        # asked for: the context meter looks the window up by this id, and a
        # fallback spelling can carry a different one.
        resolved = applied
    elif backend == ACP_BACKEND_KAS:
        # KAS implements no ``session/set_model``; the model is one of its
        # session config options instead. Same effect, different verb — so
        # the bookkeeping below is shared rather than duplicated.
        #
        # Deliberately NOT folded into the branch above, and KAS is
        # deliberately absent from that membership set: KAS advertises the
        # option and accepts the resolved id, so a ladder here would only add
        # retries after a failure that is already terminal, and it would turn
        # a refusal into a silent stay-on-default where today it raises.
        await self.set_config_option(MODEL_CONFIG_ID, resolved)
    else:
        # Waits for the adapter's answer so an ERROR reply is not dropped by
        # the pre-turn drain while the bookkeeping below records a model the
        # session is not serving. A refusal follows the contract of the
        # config-option branch above: the session stays on what it serves
        # and the refused id is recorded for the caller to read back, so the
        # dashboard answers the pick with a 4xx instead of a reset. Silence is
        # not a refusal: an adapter that never answers this request kept the
        # unawaited behaviour, so a timeout records the switch as before.
        req_id = await self._send_awaited(
            METHOD_SET_MODEL,
            set_model_params(self._session_id, resolved),
        )
        try:
            await self._wait_for_response(req_id, timeout=_SET_MODEL_REPLY_TIMEOUT)
        except AcpTimeoutError:
            logger.info(
                "session/set_model(%s) on %s got no reply within %.0fs; recording it",
                resolved,
                self._session_id,
                _SET_MODEL_REPLY_TIMEOUT,
            )
        except AcpProcessDied:
            raise
        except AcpError as exc:
            logger.warning(
                "session/set_model(%s) on %s was refused: %s",
                resolved,
                self._session_id,
                redact_log_via_context(str(exc)),
            )
            self.model_pin_refused = resolved
            return
    if inherit:
        # The applied spelling (after the KAS fold), never the raw setting.
        self.inherited_model = resolved
    else:
        self._model = resolved
    self.model_pin_refused = ""
    if getattr(self, "_mode_model_unjudged", False):
        # The session runs this model now, not the one an earlier set_mode
        # activation put it on, so that activation's frame is not judged.
        self._mode_model_unjudged = False
        take = getattr(self._runtime, "take_switched_model", None)
        if take is not None:
            take(self._session_id)
    # Parity with AcpClient.set_model: keep _resolved_model_id in sync so
    # _backfill_context_window looks up the NEW model's window after a switch
    # (otherwise the context meter converts pct against the stale session/new
    # model until the next session refresh).
    self._resolved_model_id = resolved
    # The switch is what the session runs next, so the next prompt must
    # not restore the model the last turn's engine hop moved off.
    self._engine_fallback.note_model_set()
    # Also rebase the meter stats themselves — the old model's window and
    # its authoritative usage_update do not describe this session
    # (mirrors AcpClient.set_model).
    win = (
        model_registry.model_window(resolved) if model_registry.has_known_window(resolved) else None
    )
    self.last_prompt_stats.rebase_to_window(win or 0)


async def apply_configured_model(
    handle: AcpSessionHandle,
    configured_model: str,
    *,
    backend: str,
    raise_on_error: bool = False,
) -> float | None:
    """Put a session that has just started on its configured model.

    The ONE place a start applies a model nobody picked for this turn (an agent
    spec, the config default, a role model, a sub-agent's pin, a slot value saved
    before entitlements were known). Both starts end here: a process's own first
    session (``AcpProvider``'s runtime start) and a sub-agent's session on its
    parent's process (``subagent_manager/run_start.py``), so a pin is judged,
    spelled and sent the same way whichever process serves the session. *backend*
    is the harness that process runs, passed by the caller that started it.

    ``""`` and ``auto`` send nothing: the harness picks. Otherwise, in order:

    - a pin another harness's catalog owns is not sent, and the session inherits
      this harness's default (harness ownership and account entitlement are
      separate decisions, so this one is logged at INFO and is no refusal);
    - a pin the session did not advertise is folded onto the spelling it did
      advertise; a pin the fold cannot place earns ONE forced revalidation of the
      list before it is withheld, and a withheld pin is recorded in
      ``model_pin_refused`` for the caller that bills or labels the turn by it;
    - anything else goes to :meth:`AcpSessionHandle.set_model`.

    Returns the milliseconds the model write took, or ``None`` when nothing was
    sent. A write that fails is logged and the session keeps the model it has.
    With *raise_on_error*, the caller handles a write failure or runtime death.
    Value refusals reported by the handle still use `model_pin_refused`.
    """
    if not configured_model or configured_model == DEFAULT_MODEL:
        return None
    # Withhold a model this account cannot run rather than sending it.
    # session/new has already reported what is on offer. Sending the pin
    # anyway is what put a raw "-32603 ... model is not available" in the
    # transcript on every turn: kiro-cli ACCEPTS the id here (so the except
    # below never fires) and only the service rejects it, mid-prompt. Leaving
    # it unset keeps the session on the backend's own default, so the turn
    # succeeds.
    advertised = advertised_model_ids(handle.available_models)
    send_model = fold_on_session_list(configured_model, backend, advertised)
    namespace = model_registry_namespace(backend)
    foreign_scope = not model_scope.pin_applies(configured_model, namespace, advertised=advertised)
    if foreign_scope:
        send_model = ""
        logger.info(
            "Configured model %s belongs to another harness, not %s; "
            "leaving the session on the backend default",
            configured_model,
            namespace,
        )
    elif model_is_unusable(send_model, advertised):
        # A literal miss can be a stale `<namespace>::` qualifier on a model
        # the backend fully serves: resolve to the advertised spelling and send
        # THAT, the same fold the display verdict uses, so chip and wire agree.
        # It can also be a BARE pin on a harness that advertises only
        # ``<model>[<effort>]`` rows while its ``model`` option takes the bare
        # id, and the backend-aware resolver answers that with the model the
        # operator pinned, leaving the adapter to own the effort. The fold runs
        # FIRST, against the snapshot already held: a qualifier-only miss
        # resolves here with no wire traffic and must not pay a throwaway
        # session/new on every start.
        send_model = resolve_pin_spelling_on(configured_model, advertised, backend=backend)
        if not send_model:
            # The fold found nothing, so this looks like a genuine miss. But
            # the snapshot was captured seconds ago at session/new, inside the
            # startup window where an entitlement lookup racing a token refresh
            # answers the free-tier default. Withholding an entitled pin on that
            # unconfirmed answer drops the model for the whole session with no
            # retry, so revalidate ONCE against the live backend and re-run both
            # checks. A failed probe leaves ``advertised`` as it was (fail open:
            # no evidence never widens or narrows entitlement).
            try:
                # force=True: one probe per start, deciding whether to DROP a
                # configured pin, so it earns a fresh answer rather than a
                # recent no-evidence failure replay.
                advertised = (
                    advertised_model_ids(await handle.refresh_available_models(force=True))
                    or advertised
                )
            except Exception:
                pass
            send_model = fold_on_session_list(configured_model, backend, advertised)
            if model_is_unusable(send_model, advertised):
                send_model = resolve_pin_spelling_on(send_model, advertised, backend=backend)
    if not send_model:
        if not foreign_scope:
            logger.warning(
                "Configured model %s is not available to this account; "
                "leaving the session on the backend default (advertised: %s)",
                configured_model,
                ", ".join(advertised),
            )
            # The pin never runs: record it where a caller billing or labelling
            # the turn by the pin reads (model_pin_refused).
            handle.model_pin_refused = configured_model
        return None
    started = time.monotonic()
    try:
        await handle.set_model(send_model)
        if not handle.model_pin_refused:
            handle.picked_model = handle._model
        logger.info("Kiro runtime model set: %s", send_model)
    except AcpAnswerSuperseded as exc:
        logger.info("Kiro runtime model %s %s; the later write stands", send_model, exc)
    except Exception:
        if raise_on_error:
            raise
        logger.warning(
            "Failed to set model %s on kiro runtime session",
            send_model,
            exc_info=True,
        )
    return (time.monotonic() - started) * 1000.0


async def _push_model_config_option(self: AcpSessionHandle, model_id: str, *, strict: bool) -> str:
    """Push the model over ``session/set_config_option``, trying each spelling.

    Returns the spelling that was accepted, or ``""`` when none was and the
    session must stay on the backend default.

    Three answers are possible when a write fails, and conflating any two of
    them breaks a session:

    * ``unknown config option`` — this adapter build has no model option at
      all, so no spelling can help. Strict re-raises; otherwise the caller
      stays on the default.
    * ``config option model`` in the message — the adapter named the option
      while refusing the VALUE, so the next spelling is worth trying.
    * a bare ``-32602`` — the request shape here is fixed and the value is
      the only thing that varies, so the code IS the refusal. Read as a
      protocol failure instead, it re-raises, the session init fails, and a
      model pin carried over from another harness kills every session at
      startup.

    Anything else is a transport or protocol fault and must keep propagating:
    swallowing it would report a model switch that never reached the process.

    ``strict=True`` (an explicit user pick) raises
    :class:`~kiro_crew.acp.client.AcpModelUnavailable` on exhaustion, because
    reporting success while running something else is worse than failing.
    ``strict=False`` (a substitute or inherited value) returns ``""``.
    """
    # Each push describes only itself; the split below sets it again.
    self.model_pin_partial = ""
    last_exc: AcpError | None = None
    # ONE home for the spelling ladder, imported rather than copied: the
    # order is a fact about how a model id is spelled on the wire, not about
    # which driver is asking, and two copies of an ORDER drift silently --
    # both still return candidates and only a cold cache on one driver shows
    # which list ran.
    for cand in AcpClient._model_config_candidates(model_id):
        try:
            await self.set_config_option(MODEL_CONFIG_ID, cand)
        except AcpError as exc:
            lowered = str(exc).lower()
            if "unknown config option" in lowered:
                if strict:
                    raise
                logger.debug(
                    "adapter exposes no %r config option; skipping model push",
                    MODEL_CONFIG_ID,
                )
                return ""
            if not _is_config_value_rejection(exc, MODEL_CONFIG_ID, self._runtime.acp_backend):
                raise
            last_exc = exc
            continue
        if cand != model_id:
            logger.info(
                "ACP model %r rejected by the adapter; applied fallback spelling %r",
                model_id,
                cand,
            )
        return cand
    # Every spelling refused as one value. A ``<model>[<effort>]`` pair --
    # the shape codex-acp advertises but its ``model`` option does not take --
    # is applied as its two halves instead (shared seam with AcpClient).
    split_applied = await _push_model_via_effort_split(self, self._runtime.acp_backend, model_id)
    if split_applied:
        return split_applied
    # Redacted through the platform context before the id reaches a log or an
    # exception message: it is caller-supplied text on a path that ends up in
    # front of a user, and this process can compose a companion redactor -- so
    # the baseline two-pass call would scan it with the weaker pass. Same call
    # this file already makes for the unserved-default warning, which is the
    # same shape of value going to the same kind of place.
    _rejected_log = redact_log_via_context(str(model_id))
    advertised_ids = self._advertised_model_ids()
    if strict:
        raise AcpModelUnavailable(
            _rejected_log,
            advertised_ids,
            backend=self._runtime.acp_backend,
            # Only a pair-id harness earns the adapter-mismatch wording: on
            # those the advertised list IS the entitlement, so refusing
            # something on it is the adapter contradicting itself. Elsewhere an
            # advertised id may simply be out of the account's reach, and the
            # entitlement wording plus the `whoami` hint is the true answer.
            advertised_but_refused=(
                model_id in advertised_ids
                and self._runtime.acp_backend in ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS
            ),
        ) from last_exc
    logger.warning(
        "ACP model %s rejected by the adapter; staying on the backend default %s "
        "(advertised: %s)",
        _rejected_log,
        self._resolved_model_id or DEFAULT_MODEL,
        ", ".join(advertised_ids) or "none",
    )
    return ""


async def _config_option_answer(
    handle: AcpSessionHandle,
    answer: asyncio.Future[dict[str, Any]],
    drain_done: asyncio.Event | None,
    sent: WriteMark | None = None,
) -> dict[str, Any]:
    """The result of a ``session/set_config_option`` *answer*, or the error it means.

    Waits :data:`_CONFIG_OPTION_REPLY_TIMEOUT` from the send, then, while the
    start's MCP wait is still running (*drain_done* not set), until that wait
    ends: the deadline is the later of the two. A start's early pin write (*sent*
    marks it) then lets the start go on and keeps waiting
    (``kas_start_late_answer.wait_past_start``). No answer by then raises
    :class:`AcpTimeoutError`, as a reply read off the queue did, and the
    registration is dropped so a reply that never comes holds nothing.
    """
    try:
        done, _ = await asyncio.wait({answer}, timeout=_CONFIG_OPTION_REPLY_TIMEOUT)
        if not done and drain_done is not None and not drain_done.is_set():
            drain_end = asyncio.ensure_future(drain_done.wait())
            waiters: set[asyncio.Future[Any]] = {answer, drain_end}
            try:
                await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
            finally:
                drain_end.cancel()
        await wait_past_start(handle, answer, sent)
        if not answer.done():
            raise AcpTimeoutError(f"Timeout waiting for response to {METHOD_SET_CONFIG_OPTION}")
    finally:
        if not answer.done():
            handle._runtime.forget_request(answer)
    if answer.cancelled():
        raise handle._died("Runtime process died while waiting for response")
    error = answer.exception()
    if isinstance(error, AcpRuntimeDead):
        raise handle._died("Runtime process died while waiting for response") from error
    if error is not None:
        rpc_error = getattr(error, "rpc_error", None)
        raise_answer_error(handle, rpc_error if rpc_error is not None else {"message": str(error)})
        # An error answer the mapping did not raise for reads as an answer with
        # no result, as it did off the queue.
        return {}
    return answer.result()


def raise_answer_error(handle: AcpSessionHandle, error: object) -> None:
    """Raise what an error answer to one of this session's requests means.

    The ONE mapping every request that waits for its answer reads, whether the
    answer came through the session queue (``_wait_for_response``) or straight
    from the runtime (``set_config_option``): the shared raise helper gives the SAME treatment as
    AcpClient: actionable prose from _format_acp_error (model-unavailable /
    throttle / auth / 5xx), credential+URL redaction, the transient= verdict for
    the chat_runner / llm_helpers retry ladder, and the AcpPromptBusy subclass for
    a concurrent in-flight prompt. Raising a bare f"ACP error: {error}" put the
    raw JSON-RPC dict in front of the user. The advertised ids let the shared
    entitlement discriminator tell "your plan lacks this model" (terminal) from a
    capacity blip (retryable).

    The raw JSON-RPC code is re-attached on the way out: the shared helper decides
    everything from the frame's prose, and a bare ``-32602 Invalid params``
    carries no prose to decide from. A config-option write is the one request
    whose shape is fixed and whose value is the only variable, so for it that
    code IS a value refusal rather than a malformed request. Nothing else
    branches on ``code``, so setting it cannot change any other path's outcome.
    Under KAS machine mode a refused credential is the host token's.
    """
    from kiro_crew.agent_sdk.kas_machine import raise_turn_error

    try:
        raise_turn_error(
            handle._runtime,
            error,
            handle._advertised_model_ids(),
            backend=handle._runtime.acp_backend,
        )
    except AcpError as _exc:
        if getattr(_exc, "code", None) is None:
            _exc.code = _jsonrpc_error_code(error)
        raise


async def set_config_option(self: AcpSessionHandle, config_id: str, value: str) -> None:
    """Set a session config option (e.g. effort level).

    Sends session/set_config_option JSON-RPC request. When the response
    carries the session's full ``configOptions`` (the ACP response shape),
    they replace the cached ones: a write can change which options exist --
    KAS serves its ``effortLevel`` select only once a concrete model is set --
    and the matching ``config_option_update`` notification sits buffered on
    the queue until the next turn drains it, so a follow-up write gated on
    :meth:`supports_config_option` would otherwise read the stale list.

    The answer is read straight from the runtime (``send_request_for_answer``),
    never off the session queue: a start's MCP wait drains that queue and
    discards every response on it, and a write the start sends alongside that
    wait (``create_session``'s ``on_mode_set``) would lose its answer there.
    The wait lasts :data:`_CONFIG_OPTION_REPLY_TIMEOUT` from the send. For a write
    a task ``on_mode_set`` started sends, it lasts until the start's MCP wait ends
    (:data:`START_WAIT_END`) when that is later, since an answer that lands while
    the start is still waiting costs it nothing. The start's early pin task waits
    on past that, after the start goes on (``kas_start_late_answer``).
    """
    drain_done = START_WAIT_END.get()
    # Counted before the send, so an older answer read while this frame drains sees it.
    sent = note_config_write(self, config_id)
    answer = await self._runtime.send_request_for_answer(
        METHOD_SET_CONFIG_OPTION,
        {"sessionId": self._session_id, "configId": config_id, "value": value},
    )
    result = await _config_option_answer(self, answer, drain_done, sent)
    config_options = result.get("configOptions") if isinstance(result, dict) else None
    if isinstance(config_options, list):
        self._config_options = config_options
        self._sync_effort_levels()


def _advertised_model_ids(self: AcpSessionHandle) -> list[str]:
    """Advertised model ids, for the model-rejection error path.

    Parity with ``AcpClient._advertised_model_ids``. Empty when the backend
    advertised nothing (no session yet, or a backend that omits ``models``),
    which the error path reads as "entitlement unknown" and leaves the
    transient/capacity handling alone.

    This handle is the shared-runtime path every dashboard chat takes, so
    without it the entitlement discrimination in ``_model_is_unentitled``
    would only ever fire for direct-spawn ``AcpClient`` sessions.
    """
    ids = []
    for entry in self._available_models:
        model_id = entry.get("modelId") if isinstance(entry, dict) else None
        if isinstance(model_id, str) and model_id.strip():
            ids.append(model_id)
    return ids


def supports_config_option(self: AcpSessionHandle, config_id: str) -> bool:
    """Whether the session advertised a config option with this id.

    Returns True when no config options were reported yet (lazy backend).
    """
    if not self._config_options:
        return True
    return any(isinstance(opt, dict) and opt.get("id") == config_id for opt in self._config_options)


def get_valid_effort_levels(self: AcpSessionHandle) -> list[str]:
    """Return valid effort levels from config options, preserving order.

    The option id is resolved per backend (``effort`` for most,
    ``reasoning_effort`` for codex-acp): a hard-coded spelling returns an
    empty list on a backend that spells it differently, which every caller
    reads as "this model has no effort levels".
    """
    effort_option = effort_config_option_id(self._runtime.acp_backend)
    for opt in self._config_options:
        if not isinstance(opt, dict):
            continue
        if opt.get("id") == effort_option:
            options = opt.get("options", [])
            if isinstance(options, list):
                return effort_config_option_levels(
                    self._runtime.acp_backend,
                    [o.get("value", "") for o in options if isinstance(o, dict) and o.get("value")],
                )
    return []


def _crew_agent_name(self: AcpSessionHandle, name: str) -> str:
    """*name* as Crew records it: the runtime's launch copy reads as its own agent."""
    crew_name = getattr(self._runtime, "crew_agent_name", None)
    if not callable(crew_name):
        return name
    mapped = crew_name(name)
    return mapped if isinstance(mapped, str) else name


def store_session_config(self: AcpSessionHandle, resp: dict[str, Any]) -> None:
    """Extract configOptions and available models from session/new or session/load response.

    Called after create_session() or load() to populate state.
    """
    modes = resp.get("modes")
    current_agent = modes.get("currentModeId") if isinstance(modes, dict) else None
    # The mode names a mode-change notice reads (``acp.harness_notices``); a no-op
    # on a backend outside ``ACP_BACKENDS_HARNESS_NOTICES``.
    harness_notices.note_session_modes(cast(Any, self), resp)
    self.active_agent = (
        self._crew_agent_name(current_agent) if isinstance(current_agent, str) else ""
    )
    store_config_options(self, resp)


def store_config_options(self: AcpSessionHandle, resp: dict[str, Any]) -> None:
    """Absorb a ``configOptions`` list and the model list it or *resp* carries.

    The half of :func:`store_session_config` that does not read ``modes``, so a
    KAS ``config_option_update`` can run it too: from engine 0.66.117 the
    ``session/new`` answer carries no ``model`` select and the engine sends it
    in a ``config_option_update`` about 0.3 s later.
    """
    config_options = resp.get("configOptions")
    if isinstance(config_options, list):
        self._config_options = config_options
        self._sync_effort_levels()
        # Read the whole select once and keep only its answer, so a long list
        # is never truncated and never stored. Only the KAS arm of
        # ``ensure_served_default`` reads it.
        select = model_select_envelope(resp) or {}
        ids = [
            m["modelId"]
            for m in select.get("availableModels", [])
            if isinstance(m.get("modelId"), str)
        ]
        self._kas_auto_fallback = (
            pick_served_default("auto", ids) if select.get("currentModelId") == "auto" else ""
        )
        # A response without a select (some ``session/load`` answers), or with one
        # naming only the session's current model (a KAS ``session/load``), keeps
        # the list an earlier response gave.
        if (
            self._runtime.acp_backend == ACP_BACKEND_KAS
            and ids
            and not select_lists_only_its_current_model(select)
        ):
            self._kas_served_ids = ids
            self.kas_select_seen.set()
        # KAS sends no ``models`` object, so the select's ``currentValue`` is
        # the only place it says which model the session runs (``auto`` on a
        # new session). Without it ``served_model`` stays ``""`` and every turn
        # is recorded unattributed. A ``models`` block below still wins.
        select_current = select.get("currentModelId")
        if self._runtime.acp_backend == ACP_BACKEND_KAS and isinstance(select_current, str):
            self._resolved_model_id = select_current
    # The same select is the KAS engine's CATALOG (its served models with their
    # credit multipliers), kept for the bundle-route picker, which has no
    # ``--list-models`` to read. A catalog, not this session's advertised list:
    # ``_available_models`` below is untouched by it. Positive KAS gate inside;
    # stamped with the vault identity read when this session's request went out,
    # so a response is served only to the account it was asked for. Per request,
    # not per process: the engine fetches its credential per call
    # (``_kiro/auth/getAccessToken``), so a long-lived runtime answers for
    # whoever is in the vault NOW.
    record_catalog(
        resp,
        self._runtime.acp_backend,
        identity=self.request_vault_identity,
    )
    # Where this host's model list lives is asked in ONE place
    # (``session_models_envelope``): a host in
    # ``ACP_BACKENDS_ADVERTISED_MODEL_SELECTION`` advertises no ``models`` object
    # and puts the list in a ``configOptions`` ``model`` select, and a reader that
    # knows about one shape and not the other answers ``[]`` for such a host.
    # Absent stays absent, so the shape branches below are then untaken.
    models = session_models_envelope(resp, self._runtime.acp_backend)
    if isinstance(models, dict):
        # Record the resolved model id (kiro-cli's currentModelId) so
        # _backfill_context_window can look up the window on pct-only
        # metadata even when the user never explicitly switched models.
        current_model_id = models.get("currentModelId")
        if isinstance(current_model_id, str) and current_model_id:
            self._resolved_model_id = current_model_id
        avail = models.get("availableModels", [])
        if isinstance(avail, list):
            # The shape walk is delegated to the canonical parser so this
            # snapshot and a probe's answer stay directly comparable.
            # The envelope is the same checked-binding discipline
            # as the client's, though here the parser's dict-or-list
            # fallback is unreachable by construction (the inner dict
            # always has a key). The isinstance check above is the
            # assignment gate: a non-list ``availableModels`` must not
            # clobber an already-stored list. A well-formed EMPTY list
            # still overwrites — that asymmetry with
            # ``AcpClient._capture_available_models`` (non-empty guard) is
            # deliberate, not an oversight.
            self._available_models = parse_advertised_models({"models": {"availableModels": avail}})
            self._mark_available_models_captured()
        # A backend may advertise its model list without echoing
        # ``currentModelId`` (it is best-effort in the ACP shape). When it
        # names exactly one model that IS the served model unambiguously, so
        # adopt it as the resolved id — otherwise ``served_model`` reports
        # ``""`` for the whole session on an unpinned run (no ``set_model``,
        # no ``currentModelId``), which is why the panel's model chip stays
        # blank until completion fills it from a different source. With two
        # or more advertised and no ``currentModelId`` the served choice is
        # genuinely unknown, so leave it empty rather than guess.
        if not self._resolved_model_id and len(self._available_models) == 1:
            self._resolved_model_id = self._available_models[0]["modelId"]
    elif isinstance(models, list):
        self._available_models = parse_advertised_models({"availableModels": models})
        self._mark_available_models_captured()


#: How long a new KAS session waits for its ``model`` select after ``session/new``.
#: Measured about 0.3 s on engine 0.66.117 and 0.66.119.
#: shortcut: a fixed bound; raise it if a slow model service makes the select later.
_KAS_SELECT_WAIT_SECS = 2.0
#: Quiet window per drain round while waiting for that select.
_KAS_SELECT_POLL_SECS = 0.1


async def kas_switch_off_unserved_auto(handle: AcpSessionHandle) -> None:
    """The KAS arm of :func:`ensure_served_default`: leave an ``auto`` this account lacks.

    Called by ``ensure_served_default``, and directly by a start's early pin task
    (``kas_start_pin``), which makes the check the MCP wait left to it.
    """
    # ``_kas_auto_fallback`` was read off the select while the session sat on
    # ``auto``; a session a pin or an earlier switch has since moved is not.
    if handle.served_model not in ("", DEFAULT_MODEL):
        return
    fallback = handle._kas_auto_fallback
    if not fallback:
        return
    logger.warning(
        "KAS session %s defaults to auto, which its model select does not list; switching to %s",
        handle._session_id,
        fallback,
    )
    intent = handle._model
    try:
        await handle.set_model(fallback)
    except (AcpError, AcpRequestTimeout) as exc:
        # session/new already succeeded; a refused switch must not fail
        # the session start. Stay on the backend default, the substitute
        # path's own contract.
        logger.warning(
            "KAS session %s could not switch off auto: %s",
            handle._session_id,
            redact_log_via_context(str(exc)),
        )
    finally:
        handle._model = intent


async def settle_kas_model_select(
    self: AcpSessionHandle, *, wait_secs: float | None = None
) -> None:
    """Read a KAS select that came after the session answer, then judge the default.

    From engine 0.66.117 ``session/new`` answers without its ``model`` select
    and the engine sends it in a ``config_option_update`` about 0.3 s later.
    The KAS start path (``_wait_managed_mcp``) calls this after its notification
    drain. On an engine known to send the select late (the bundle route, whose
    version Crew pins) the start-path check found no select, so: while the select
    is still missing, the queue is drained (through ``drain_init``, so every
    frame gets the same handling) until it is in or the bound runs out, and the
    served-default check then runs on it, whether the drain or this wait read
    it. A no-op on other backends and on an engine that answers with the select.

    *wait_secs* replaces the start path's bound (``_KAS_SELECT_WAIT_SECS``) for a
    caller that can wait longer: the cold model probe, whose session exists only
    to read that select, waits as long as the engine's own model-list call may take.
    """
    if not self._runtime.acp_backend == ACP_BACKEND_KAS:
        return
    from kiro_crew.acp.kas_engine_features import engine_sends_model_select_late

    if not engine_sends_model_select_late(self.kas_bundle_engine_version):
        return
    # Counted in rounds rather than read off a clock, so the bound holds
    # whatever the drain's own timing does.
    bound = _KAS_SELECT_WAIT_SECS if wait_secs is None else wait_secs
    for _ in range(int(bound / _KAS_SELECT_POLL_SECS)):
        if self._kas_served_ids or not self._runtime.is_alive():
            break
        await self.drain_init(
            duration=_KAS_SELECT_POLL_SECS,
            idle_exit=_KAS_SELECT_POLL_SECS,
            no_report_ceiling=0.0,
        )
    if self._kas_served_ids:
        await self.ensure_served_default()


def absorb_config_options(self: AcpSessionHandle, config_options: list[Any]) -> None:
    """Take the ``configOptions`` a ``config_option_update`` pushed.

    One reader for the live update path and the start-up drain. On KAS it is
    :func:`store_config_options`, since from engine 0.66.117 the ``model``
    select arrives here rather than in ``session/new``; other backends only
    replace the options and resync effort.
    """
    if self._runtime.acp_backend == ACP_BACKEND_KAS:
        store_config_options(self, {"configOptions": config_options})
    else:
        self._config_options = config_options
        self._sync_effort_levels()


def _feed_advertised_model_cache(self: AcpSessionHandle) -> None:
    """Record this session's advertised ids in the cross-session model cache.

    The shared-runtime twin of ``AcpClient._capture_available_models``'s cache
    feed. ``store_session_config`` captures the backend's advertised list into
    ``self._available_models``, but without this the list lived ONLY on the live
    handle: the dashboard picker (``_advertised_cc_models``) reads a live session
    when one exists and otherwise falls back to
    ``model_registry.advertised_models(namespace)``, so a harness whose models
    are captured only here (codex, opencode, goose, pi, deepseek) lost its whole
    picker list the moment no session of it was live — a harness switch away and
    back, or a gateway restart — leaving only ``auto`` and the configured
    default. kiro does not hit this because its catalog is seeded from
    ``--list-models`` (``refresh_kiro_catalog``), which persists.

    Gated on the advertised-selection capability, not on a backend id
    (harness-parity H6): only a backend whose served list is the authority on
    what it accepts feeds this cache, keyed by its own registry namespace so one
    harness's ids never overwrite another's. In-memory and synchronous; the
    runtime's create and load call it right after ``store_session_config``,
    inside the same membership gate as
    :meth:`_persist_advertised_models_if_changed`, which offloads the disk write
    when this reports a change.
    """
    backend = self._runtime.acp_backend
    if backend not in ACP_BACKENDS_ADVERTISED_MODEL_SELECTION:
        return
    ids = advertised_model_ids(self._available_models)
    if not ids:
        return
    if model_registry.refresh_advertised_models(
        model_registry_namespace(backend),
        ids,
        rows=self._available_models,
        confirm_shrink=backend not in ACP_BACKENDS_ADVERTISED_SHRINK_AT_ONCE,
    ):
        self._advertised_models_changed = True


async def _persist_advertised_models_if_changed(self: AcpSessionHandle) -> None:
    """Offload a disk persist of the provider-model cache when it changed.

    The shared-runtime twin of ``AcpClient._persist_advertised_models_if_changed``.
    :meth:`_feed_advertised_model_cache` did the cheap in-memory update and set
    ``_advertised_models_changed``; this offloads only the blocking write so the
    init path never persists on the event loop, and never for an unchanged cache.
    Best-effort — a write failure is swallowed
    by ``persist_advertised_models`` itself.
    """
    if not self._advertised_models_changed:
        return
    self._advertised_models_changed = False
    await asyncio.to_thread(model_registry.persist_advertised_models)


async def ensure_served_default(self: AcpSessionHandle, *, activated_model: str = "") -> None:
    """Move an inheriting pooled session off a backend default it cannot run.

    The pooled twin of ``AcpClient._ensure_served_default``.
    ``store_session_config`` records ``session/new``'s ``currentModelId``
    as the session's resolved model without judging it against the list the
    same response advertised. A partition does not have to serve the model
    its backend defaults to — an account whose region omits ``"auto"`` can
    be handed ``"auto"`` at birth — and then every prompt on this session
    dies with "your account does not have access to model 'auto'".

    The kiro backend judges any current id: its advertised ids are exactly
    the ids ``session/set_model`` accepts, so "absent from the advertised
    list" genuinely means unusable there. KAS judges only an ``auto``
    default, against its ``model`` select (see the branch below).

    Routed through :meth:`set_model` rather than a second wire call, so the
    KAS-vs-``session/set_model`` verb choice and the window/meter rebase
    stay in one place. On kiro the id handed to it is an advertised one; on
    KAS it comes from the host's own select and passes because KAS
    advertises no list. Either way ``resolve_usable_model`` lets it through.

    ``_model`` is restored afterwards. That field is the session's INTENT
    (``""``/``"auto"`` mean "inherit"), and it is what the warm-pool
    re-apply and the slot backfill read: left as the fallback id, a fresh
    pooled session would be pinned to whichever model happened to be first
    on the list, and an unpinned slot would stop following the default.
    Only ``_resolved_model_id`` — what the session actually runs — changes.

    ``activated_model`` is the model a ``session/set_mode`` just applied.
    kiro-cli switches the session to the model the activated agent's spec
    pins, replacing whatever it ran before — including the served model an
    earlier call here moved it to. The id recorded from ``session/new`` is
    stale then, so the caller passes the model kiro-cli reported for the
    activation and it is judged instead.
    """
    if self._runtime.acp_backend == ACP_BACKEND_KIRO:
        if activated_model.strip():
            self._resolved_model_id = activated_model.strip()
        unserved = self._resolved_model_id or ""
        fallback = pick_served_default(unserved, self._advertised_model_ids())
        if not fallback:
            return
        _unserved_log = redact_log_via_context(str(unserved))
        logger.warning(
            "ACP backend default %s is not in this account's served list (advertised: %s); "
            "switching session %s to %s",
            _unserved_log,
            ", ".join(self._advertised_model_ids()),
            self._session_id,
            fallback,
        )
        intent = self._model
        try:
            await self.set_model(fallback)
        finally:
            self._model = intent
    elif self._runtime.acp_backend == ACP_BACKEND_KAS:
        # KAS defaults a new session to ``auto`` and lists its models only in
        # the ``model`` select. That list answers ONE question here: is the
        # ``auto`` this session sits on missing from it? A listed id is served,
        # so moving to one is safe even if the list is incomplete. A concrete
        # current model is never judged against it, since a partial list would
        # move a session off a model the account can run.
        #
        # While a start's early pin is out, its task makes this check itself once
        # the write ends (``kas_start_pin``), so the switch never lands on top of
        # the pin and is never sent twice. Waiting for that write here would
        # deadlock: this runs inside the MCP wait whose end the write's answer may
        # wait for.
        if self.served_default_after_pin:
            return
        await kas_switch_off_unserved_auto(self)
    elif getattr(getattr(self._runtime, "_harness", None), "reasserts_reported_model", False):
        # An inheriting session is sent the model its adapter reports, as the
        # per-chat claude client does (``_reassert_adapter_resolved_model``):
        # claude-agent-acp reports the settings model verbatim without passing it
        # on, so a resumed session can run Claude Code's built-in default instead.
        # Nothing is sent for a pinned session, for the head of the advertised list
        # (the adapter's ``default``), or for an id the list does not carry. The
        # write is inherited, not a pin: ``_model`` still reads "inherit". Best
        # effort: a refused write leaves the adapter's own model.
        advertised = self._advertised_model_ids()
        reported = self._resolved_model_id or ""
        if (
            self._model not in ("", DEFAULT_MODEL)
            or not advertised
            or reported not in advertised
            or reported == advertised[0]
        ):
            return
        _reported_log = redact_log_via_context(reported)
        try:
            sent = await self._push_model_config_option(reported, strict=False)
        except (AcpError, AcpRuntimeError) as exc:
            logger.warning(
                "ACP model %s reported by the backend could not be re-applied: %s",
                _reported_log,
                redact_log_via_context(str(exc)),
            )
            return
        if sent:
            self._resolved_model_id = sent
            self.inherited_model = sent
            logger.info(
                "ACP model: re-applied %s, resolved by the backend's settings", _reported_log
            )


def _normalize_models(advertised: list[Any]) -> list[dict[str, str]]:
    """Normalize advertised models to ``{modelId, name, description}`` with
    guaranteed keys — the canonical normalization. Every consumer
    (``parse_advertised_models``, and through it ``store_session_config``,
    ``AcpClient._capture_available_models``, and the pooled-runtime
    entitlement probe ``AcpRuntime.probe_advertised_models``) shares this
    shape, so probe answers and session-init snapshots are directly
    comparable and the dashboard model dropdown gets a stable shape
    regardless of backend."""
    captured: list[dict[str, str]] = []
    for m in advertised:
        if not isinstance(m, dict):
            continue
        model_id = m.get("modelId") or m.get("value") or ""
        if not model_id:
            continue
        captured.append(
            {
                "modelId": str(model_id),
                "name": str(m.get("name") or model_id),
                "description": str(m.get("description") or ""),
            }
        )
    return captured


async def refresh_available_models(
    self: AcpSessionHandle, *, force: bool = False
) -> list[dict[str, str]]:
    """Re-resolve the advertised-model snapshot against the live backend.

    ``_available_models`` is otherwise written once, from this session's own
    ``session/new`` — an answer the backend resolved from the account state
    it held at that instant. When that answer was degraded (a lookup racing
    a token refresh answers with the default tier), the session refuses
    models the account actually has, for its whole life. Every consumer of
    entitlement — the explicit-pick refusal, the prompt-time pin withhold,
    the dashboard picker filter — reads through this handle's snapshot, so
    one refresh heals them all.

    The snapshot is replaced only by a NON-EMPTY probe result: a failed or
    empty probe is not evidence about entitlement, so the prior snapshot is
    kept. Returns the probe result either way, so callers can distinguish
    "revalidated" from "could not revalidate".

    ``force`` is forwarded to the runtime probe: a user action (the
    explicit-pick refusal heal, the spawn-time pin withhold) passes
    ``force=True`` so it earns a fresh probe instead of being refused on a
    recent no-evidence failure replay. The read path leaves it False.
    """
    # The floor is this snapshot's capture time, so a non-empty return is
    # always at least as new as the snapshot it replaces: a broader answer
    # cached on the shared runtime before this session captured a narrower
    # one is never replayed over it. The stored snapshot is then dated by the
    # ANSWER's own clock (the runtime's result clock, which is the arrival
    # time of a fresh answer and the original arrival time of a replayed
    # one), never by this call's time: dating a replay by the call would
    # raise this handle's floor above the data it holds, so its next refresh
    # within the TTL would open a real session/new instead of replaying, and
    # a replay captured inside the spawn-race window would be re-dated past
    # it and marked confirmed, disabling the read-path heal for this handle.
    asked_at = time.monotonic()
    fresh = await self._runtime.probe_advertised_models(
        force=force, not_before=self._available_models_captured_at
    )
    if fresh:
        served_at = self._runtime.entitlement_probe_result_at
        self._available_models = list(fresh)
        # A runtime that answered without stamping its result clock (a probe
        # seam that bypasses the store) is dated by the call instead, which
        # is still never later than the answer.
        self._available_models_captured_at = served_at if served_at > 0.0 else asked_at
        self._available_models_probe_confirmed = True
    return fresh


def _mark_available_models_captured(self: AcpSessionHandle) -> None:
    """Stamp the session-init snapshot's capture time (an unconfirmed
    answer). A snapshot written from ``session/new`` is NOT probe-confirmed:
    only :meth:`refresh_available_models` sets that flag, because only a live
    re-probe proves the answer is not the startup-race default."""
    self._available_models_captured_at = time.monotonic()
    self._available_models_probe_confirmed = False


async def maybe_refresh_available_models(
    self: AcpSessionHandle, catalog_ids: list[str]
) -> list[dict[str, str]]:
    """Revalidate the snapshot on the READ path when it would narrow the catalog.

    The dashboard picker filter narrows the ``--list-models`` catalog through
    the newest live session's ``availableModels`` snapshot. When that snapshot
    is the startup-race default (an entitlement lookup racing a token refresh
    answered with the free tier), the picker hides models the account has and
    ``auto`` chats silently inherit the degraded default — and because no
    explicit pick is ever refused, the refresh-before-refuse path never fires.
    This is the read-path counterpart: revalidate the snapshot BEFORE the
    picker trusts it to hide anything.

    ``catalog_ids`` is the full ``--list-models`` catalog (the ids the picker
    would offer unfiltered). The verdict of what to keep/drop is NOT decided
    here — it is :func:`catalog_row_would_drop`, the same per-row verdict the
    picker endpoint applies, built on ``model_is_unusable`` (the single
    spelling of "what this account can run") and ``resolve_pin_spelling``.
    This method only decides WHETHER
    the snapshot is trustworthy enough to narrow with, and reuses the existing
    :meth:`refresh_available_models` heal path when it is not (no second
    probe, no second parser).

    Staleness heuristic (a scheduling decision, never an entitlement one):
    probe only when the snapshot would actually narrow the catalog (some row
    drops and the endpoint does not fail open to the full catalog) AND one of

    * it was never probe-confirmed, or
    * it was captured within ``_READ_PATH_SPAWN_RACE_SECS`` of runtime spawn
      (the exact window the degraded answer is resolved in), or
    * it advertises only ``auto`` against a richer catalog — the strongest
      staleness signal.

    Rate limit: a probe is skipped when this session probed on the read path
    within ``_READ_PATH_REPROBE_MIN_INTERVAL_SECS`` AND the snapshot is either
    probe-confirmed or not auto-only, so a hot poll does not re-probe on every
    runtime TTL expiry forever. An UNCONFIRMED auto-only snapshot is exempt
    from the interval — it always gets to probe — while a probe-CONFIRMED
    auto-only snapshot (a genuine free-tier account really is ``auto``-only)
    honours the interval like any other rather than re-probing forever. The
    runtime's own single-flight probe TTL bounds the cost of the exempt case.

    Fast path: the probe runs as a single in-flight task per handle, shielded
    under ``_READ_PATH_PROBE_DEADLINE_SECS``. On deadline expiry this RAISES
    :class:`EntitlementRevalidating` while the task KEEPS RUNNING to
    completion — so its throwaway probe session is cleaned up and a later
    read serves the corrected list, and the endpoint returns its degraded
    response (rather than serving the un-revalidated snapshot as a live 200
    the frontend caches). A subsequent read while the same task is still in
    flight awaits it too, so it never bypasses the raise. A probe FAILURE
    (as opposed to a timeout) NEVER makes the picker worse: the current
    snapshot is returned unchanged (fail open).
    """
    snapshot = list(self._available_models)
    advertised = advertised_model_ids(snapshot)
    if not advertised:
        # No live list to narrow with — nothing to revalidate, fail open.
        return snapshot
    # Count only rows the picker would actually hide AND a fresher snapshot
    # could restore, using the endpoint's own per-row verdict
    # (``catalog_row_would_drop``): ``auto`` is always kept, an advertised or
    # ``ns::``-foldable row is kept, and an empty id drops against every
    # snapshot, so none of those can justify a probe.
    dropped = [
        cid for cid in catalog_ids if cid.strip() and catalog_row_would_drop(cid, advertised)
    ]
    survivors = [
        cid
        for cid in catalog_ids
        if cid.strip()
        and cid.strip().lower() not in ("auto", "default")
        and not catalog_row_would_drop(cid, advertised)
    ]
    advertises_auto = any(a.strip().lower() in ("auto", "default") for a in advertised)
    # The endpoint FAILS OPEN — serves the whole catalog unfiltered — when the
    # snapshot does not advertise ``auto`` and no non-``auto`` row survives
    # (a namespace mismatch rather than an entitlement answer). A snapshot in
    # that state hides nothing, so it is not narrowing either.
    fails_open = not advertises_auto and not survivors
    would_narrow = bool(dropped) and not fails_open
    if not would_narrow:
        # The snapshot keeps the whole catalog, so a stale snapshot cannot
        # currently hide anything — do not spend a probe.
        return snapshot
    auto_only = len(advertised) == 1 and advertised[0].strip().lower() == "auto"
    now = time.monotonic()
    spawn_at = self._runtime.spawn_monotonic
    within_spawn_race = (
        spawn_at is not None
        and self._available_models_captured_at > 0.0
        and (self._available_models_captured_at - spawn_at) <= _READ_PATH_SPAWN_RACE_SECS
    )
    suspect = not self._available_models_probe_confirmed or within_spawn_race or auto_only
    if not suspect:
        return snapshot
    # An in-flight probe from an earlier read (its deadline expired but the
    # shielded task kept running) MUST be awaited, not bypassed: on the
    # frontend's degraded re-poll the interval gate below would otherwise
    # return the un-revalidated snapshot as a normal answer, the endpoint
    # would serve it as a live 200, and the corrected list this very probe is
    # fetching would never reach the picker. So when a task is still running,
    # skip the interval gate and fall through to await it — the poll gets the
    # landed result or raises EntitlementRevalidating again.
    task = self._read_refresh_task
    in_flight = task is not None and not task.done()
    if not in_flight:
        recently_probed = (
            self._available_models_read_probe_at > 0.0
            and (now - self._available_models_read_probe_at) < _READ_PATH_REPROBE_MIN_INTERVAL_SECS
        )
        # The interval applies to a probe-CONFIRMED snapshot and to every
        # non-auto-only snapshot: a genuine free-tier account is legitimately
        # auto-only, so once confirmed it must not re-probe on every poll. An
        # UNCONFIRMED auto-only snapshot is exempt from the interval — it
        # always gets to probe (its docstring promise), and the runtime's own
        # single-flight probe TTL still bounds the cost of a burst.
        if recently_probed and (self._available_models_probe_confirmed or not auto_only):
            return snapshot
        self._available_models_read_probe_at = now
        task = asyncio.ensure_future(self.refresh_available_models())
        self._read_refresh_task = task
    # Non-None in both branches: in-flight reused an existing task, else one
    # was just started above.
    assert task is not None
    try:
        # Shield so a timeout leaves the task RUNNING (it finishes the probe
        # and cleans up its throwaway session); we just stop waiting on it.
        await asyncio.wait_for(asyncio.shield(task), timeout=_READ_PATH_PROBE_DEADLINE_SECS)
    except (TimeoutError, asyncio.TimeoutError):
        # The probe did not land inside the deadline and is STILL RUNNING.
        # We must not return the un-revalidated snapshot as a normal answer:
        # the picker endpoint serves that as a live HTTP 200 that the
        # frontend caches with no refetch, so the corrected list this probe
        # is fetching would never be served. Signal "revalidation in flight"
        # so the endpoint returns its degraded response and the frontend
        # keeps its last-good list and polls again; the next read (once the
        # task has landed) serves the corrected list.
        raise EntitlementRevalidating from None
    except Exception:
        # Fail open exactly as today: no evidence never worsens the picker.
        logger.debug("read-path entitlement revalidation failed", exc_info=True)
        return list(self._available_models)
    # refresh_available_models already replaced the snapshot in place on a
    # non-empty probe and kept it on an empty one; either way the live
    # snapshot is the answer to narrow with.
    return list(self._available_models)


def _sync_effort_levels(self: AcpSessionHandle) -> None:
    """Push ACP-reported effort levels to the global validation set (parity
    with AcpClient._sync_effort_levels). Without this, the unified kiro path
    never refreshes the reasoning-effort allow-list. A backend in
    ``ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION`` advertises a per-session
    list: it joins the validation set but never replaces the global fallback
    order other slots are served. Function-level import avoids the
    chat_persistence -> dashboard -> session -> acp import cycle."""
    levels = self.get_valid_effort_levels()
    if not levels:
        return
    if self._runtime.acp_backend in ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION:
        # circular import: chat_persistence -> dashboard -> session -> acp
        from kiro_crew.dashboard.chat_persistence import register_reasoning_effort_values

        register_reasoning_effort_values(levels)
        return
    # circular import: chat_persistence -> dashboard -> session -> acp
    from kiro_crew.dashboard.chat_persistence import update_reasoning_effort_values

    update_reasoning_effort_values(levels)
