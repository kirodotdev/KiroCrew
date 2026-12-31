"""The KAS engine's model catalog, read off the ``model`` select it advertises.

Measured on the bundled engine (KAS 0.66.117, again on 0.66.157 and on 0.66.173, run from
Kiro Crew's own install with no kiro-cli on the host; the frame is
``test/fixtures/acp_frames/kas/bundle-session-live.jsonl``): neither the
``session/new`` response nor the ``config_option_update`` that follows it carries
a ``models`` object. On 0.66.117 and 0.66.127 the ``model`` select came only in
that update; 0.66.157 sent it in the response as well, and 0.66.173 sends it only
in the update again. The model list is the ``configOptions``
``model`` select alone, one option per served model --
``{value, name, description, _meta.kiro.{rateMultiplier, rateUnit, hasEffort,
...}}`` -- and no option carries a structured context-window field.

On kiro-cli's relay route the dashboard picker reads ``kiro-cli chat
--list-models`` (``dashboard/handlers/agents.py``), a catalog kiro-cli prints
from its account API. On the bundle route there is no kiro-cli to ask, so the
select IS the catalog, and so it is on a relay started on Crew's sign-in alone
once kiro-cli's gate refuses. This module turns the select into rows shaped like that
``--list-models`` catalog (``model_id`` / ``model_name`` / ``display_name`` /
``description`` / ``rate_multiplier``), so the readers that already consume
catalog rows -- ``model_registry.refresh_kiro_catalog`` for the ``acp``
vocabulary bucket and the credit multipliers, the picker for its rows --
consume ONE shape whichever route fed them. The select never becomes a
session's advertised (entitlement) list; see model-selection.md, "KAS sends no
``models`` object". It is a catalog, read the way the kiro-cli catalog is.

The last select a KAS session advertised is kept in memory, process-wide, for
``GET /api/models`` on those routes (``dashboard/handlers/models_kas_bundle.py``).
In memory only, like the catalog's prices: what the engine serves is a fact
about the account signed in NOW, so a cold process has no catalog until a
session advertises one. A select is what ONE account is served, so the
recording carries the vault identity fingerprint its request went out under
(:func:`vault_identity`, read by the KAS harness as the session payload is built),
and the reader serves it only while the vault still names that account
(:func:`recorded_catalog_snapshot`). The fingerprint is read from the vault
file itself, so the fence holds whichever process changed the account -- the
dashboard's sign-in card, or ``kirocrew kas login`` / ``kas logout`` in a shell
-- and needs no notice from the writer.
Recorded by the shared-runtime driver (``AcpSessionHandle.store_session_config``;
KAS runs on ``AcpRuntime`` only, ``ACP_BACKENDS_ACP_RUNTIME``) on a positive KAS
identity, so a KAS session on either route records; the picker READS it on the
bundle route, and on the relay only where that relay starts on Crew's sign-in
alone and kiro-cli's gate refuses.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from kiro_crew import model_registry
from kiro_crew.agent_sdk import engine_sign_in
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

logger = logging.getLogger(__name__)

#: Longest string kept on a catalog row besides its id -- the same bound the
#: advertised-id store applies, so a row cannot carry more than the id store would
#: admit for its name.
_ROW_TEXT_MAX_CHARS = model_registry.ADVERTISED_MODEL_ID_MAX_CHARS

#: The rows of the last non-empty select a KAS session advertised. Guarded by
#: ``_LOCK``: the recorders run on the event loop, the reader may run on a worker
#: thread, and a torn read would serve half a catalog.
_recorded: list[dict[str, Any]] | None = None
#: The vault identity fingerprint (``auth.bridge.vault_identity_fingerprint``)
#: read as the recording's request went out: WHICH account the rows are. Under
#: ``_LOCK`` with the rows, as one state.
_recorded_identity = ""
#: The account's hidden models as the engine's connection view last stated them
#: (``acp.kas_shared_model_picker``), with the vault identity they were read
#: under; ``None`` until an engine states the row. Under ``_LOCK`` like the rows:
#: the chat picker reads both together.
_recorded_hidden: list[str] | None = None
_recorded_hidden_identity = ""
#: Receive order of the view the recording came from (:func:`next_hidden_models_seq`),
#: so a view whose vault read finished late cannot overwrite a newer one.
_recorded_hidden_seq = 0
_hidden_models_seq = 0
_LOCK = threading.Lock()
#: Told, outside ``_LOCK``, each time the recorded hidden models change, so a
#: picker that already holds a list reads again (the dashboard registers its
#: ``models_changed`` broadcast). ``None`` until a consumer registers one.
_hidden_models_changed: Callable[[], None] | None = None


def _clamp(value: object) -> str:
    text = value if isinstance(value, str) else ""
    return text[:_ROW_TEXT_MAX_CHARS]


def _multiplier(option: dict[str, Any]) -> float | None:
    """``_meta.kiro.rateMultiplier`` as a number, or ``None`` when absent / not one.

    ``bool`` is refused (``True`` would read as a 1.0x price). The picker and
    ``model_registry._catalog_rates`` apply their own positive-finite test; this
    only decides whether the row carries the field at all.
    """
    meta = option.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    rate = kiro.get("rateMultiplier") if isinstance(kiro, dict) else None
    if isinstance(rate, bool) or not isinstance(rate, (int, float)):
        return None
    return float(rate)


def catalog_rows_from_session(resp: dict[str, Any]) -> list[dict[str, Any]]:
    """The ``model`` select of a session response as ``--list-models``-shaped rows.

    ``[]`` when the response advertises no such select or an empty one. Row order
    is the select's order (the engine lists its routing entry first). A row whose
    ``value`` is over the id bound is refused, never truncated, the same rule
    :func:`model_registry.admit_catalog_rows` applies, and the list is cut at
    ``ADVERTISED_MODELS_MAX_IDS`` rows so what is retained is never more than the
    id store will admit; both refusals are counted and logged once per call. ``rate_multiplier`` is
    present only on a row whose option carried a numeric ``rateMultiplier``; a
    reader that finds it absent knows the price, not just the number, is unknown.
    No ``context_window_tokens`` is ever synthesized: the select carries none.
    """
    # Lazy: acp.session_handle imports model_registry-adjacent modules at import
    # time, and this module is imported by the session drivers themselves.
    from kiro_crew.acp.session_handle_model_selection import _select_options

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    # Refused, and said so ONCE per call like ``model_registry._admit_ids``: an
    # option cut for the count or the id length would otherwise look exactly like
    # a model the engine never served, in the picker, the vocabulary and the
    # prices alike. A blank or non-string ``value`` and a duplicate are malformed
    # or redundant, not refused, and are skipped silently as there.
    refused = 0
    for opt in resp.get("configOptions") or []:
        if not isinstance(opt, dict) or opt.get("id") != "model" or opt.get("type") != "select":
            continue
        for option in _select_options(opt.get("options")):
            value = option.get("value")
            if not isinstance(value, str) or not value.strip() or value in seen:
                continue
            if (
                len(value) > model_registry.ADVERTISED_MODEL_ID_MAX_CHARS
                or len(rows) >= model_registry.ADVERTISED_MODELS_MAX_IDS
            ):
                refused += 1
                continue
            seen.add(value)
            row: dict[str, Any] = {
                "model_id": value,
                "model_name": value,
                "display_name": _clamp(option.get("name")) or value,
                "description": _clamp(option.get("description")),
            }
            rate = _multiplier(option)
            if rate is not None:
                row["rate_multiplier"] = rate
            rows.append(row)
        break
    if refused:
        logger.warning(
            "KAS model select refused %d option(s): over %d ids or over %d chars",
            refused,
            model_registry.ADVERTISED_MODELS_MAX_IDS,
            model_registry.ADVERTISED_MODEL_ID_MAX_CHARS,
        )
    return rows


def vault_identity(machine: object = engine_sign_in.CONFIGURED) -> str:
    """The account key of the engine's sign-in now; ``""`` when there is none or it cannot be read.

    Blocking (reads the vault); call off the loop. Never raises. The one read
    both the KAS harness's stamp (:func:`spawn_identity`) and the picker's match go
    through: :func:`engine_sign_in.engine_sign_in`'s ``identity``. A stored sign-in
    gives the vault identity fingerprint; on a workload-identity host it is the
    workload's own key, and the vault is not read. A pod with no sign-in of its own
    uses the host account its last lend named, ``""`` before one
    (``pod_host_sign_in.catalog_identity``).

    In KAS machine mode (``agent_sdk/kas_machine.py``) the rows are keyed by the token
    file, first, as the spawn gives machine mode precedence on any host. The
    harness's stamp passes *machine*, the settings its process was started with
    (``None`` for Crew's own sign-in), so a retained engine keeps recording under the
    file it still reads after the configuration changes; the picker leaves it out
    and matches the configured file, or the ``KIRO_API_KEY`` a new chat signs in with.
    """
    identity = engine_sign_in.engine_sign_in(machine, warn=False).identity
    if identity:
        return identity
    # Deferred: kiro_crew.auth pulls the ``cryptography`` wheel, which must not
    # load on the session drivers' import path (see kiro_crew.acp.kas_host_auth).
    from kiro_crew import pod_host_sign_in

    return pod_host_sign_in.catalog_identity()


def spawn_identity(harness: object) -> str:
    """The account key a request on *harness*'s process goes out under.

    The key the launch handed that process when it signs in with ``KIRO_API_KEY``
    (``KasHarness.spawn_api_key_identity``), else :func:`vault_identity` under the
    machine settings of the same launch. Blocking; never raises.
    """
    keyed = getattr(harness, "spawn_api_key_identity", "")
    if isinstance(keyed, str) and keyed:
        return keyed
    return vault_identity(getattr(harness, "spawn_machine_auth", None))


def record_catalog(resp: dict[str, Any], backend: str, *, identity: object) -> bool:
    """Remember the select a KAS session response advertised; ``True`` when recorded.

    Positive on KAS identity: the fact recorded here -- that the ``model`` select
    is the engine's catalog -- is a KAS wire fact, and no other harness's select
    is read as one. Another backend records nothing and nothing is cleared: a
    response that advertises no select (a ``session/load`` on some engines) must
    not wipe a catalog a ``session/new`` recorded a moment ago, and neither must
    one whose select names only the session's current model (a KAS
    ``session/load`` from kiro-cli 3.4; ``select_lists_only_its_current_model``).
    Nor does a select that names ``auto`` alone replace rows recorded for the
    same account that name a concrete model: an engine whose model list has not
    landed yet answers ``session/load`` with that one entry (measured on the
    bundled 0.66.117 behind a slow list call) and sends the full list only in a
    later ``config_option_update``. On a cold recording, or one for another
    account, it records as before.

    *identity* is the vault fingerprint read as the producing session's request
    went out (``AcpSessionHandle.request_vault_identity``), kept with the rows.
    Anything but a non-empty ``str`` -- an unstamped request, an empty vault --
    is refused, so an unknown origin can never pass as the signed-in account. A
    response that lands after an account switch is recorded under the account it
    was asked for, and the reader does not serve it to the next one.
    """
    global _recorded, _recorded_identity
    if backend == ACP_BACKEND_KAS:
        rows = catalog_rows_from_session(resp)
        if rows:
            # Lazy for the same import-order reason as ``catalog_rows_from_session``.
            from kiro_crew.acp.session_handle_model_selection import (
                model_select_envelope,
                select_lists_only_its_current_model,
            )

            if select_lists_only_its_current_model(model_select_envelope(resp) or {}):
                logger.debug(
                    "KAS model catalog not recorded: the select names only the session's model"
                )
                return False
            if not (isinstance(identity, str) and identity):
                logger.debug(
                    "KAS model catalog not recorded: the request carried no vault identity"
                )
                return False
            with _LOCK:
                kept = (
                    not rows_name_a_model(rows)
                    and _recorded is not None
                    and _recorded_identity == identity
                    and rows_name_a_model(_recorded)
                )
                changed = rows != _recorded or identity != _recorded_identity
                if not kept:
                    _recorded = rows
                    _recorded_identity = identity
            if kept:
                logger.debug(
                    "KAS model catalog not recorded: an auto-only select does not replace "
                    "the models recorded for this account"
                )
                return False
            # A KAS start records the same select more than once (after
            # ``session/new`` and again after ``set_mode``), so only a recording
            # that changes the rows or the account is logged.
            if changed:
                logger.debug(
                    "KAS model catalog recorded from the session's model select (%d rows)",
                    len(rows),
                )
            return True
    return False


def rows_name_a_model(rows: list[dict[str, Any]]) -> bool:
    """Whether catalog *rows* name a model besides ``auto`` (see :func:`record_catalog`)."""
    return any(row.get("model_name") != "auto" for row in rows)


def config_options_refuse_auto(config_options: Any) -> bool:
    """Whether a KAS session's stored ``configOptions`` select leaves ``auto`` out.

    :func:`kiro_crew.acp.session_handle_model_selection.kas_select_refuses_auto` over
    the select's ids, for the dashboard's live Auto pick, which holds the stored
    options rather than the handle. A reopened chat's one-entry select is not the
    account's list, so it refuses nothing (``select_lists_only_its_current_model``).
    """
    # Lazy for the same import-order reason as ``catalog_rows_from_session``.
    from kiro_crew.acp.session_handle_model_selection import (
        kas_select_refuses_auto,
        model_select_envelope,
        select_lists_only_its_current_model,
    )

    if not isinstance(config_options, list):
        return False
    select = model_select_envelope({"configOptions": config_options})
    if select is None or select_lists_only_its_current_model(select):
        return False
    return kas_select_refuses_auto([m["modelId"] for m in select["availableModels"]])


def session_lists_auto(session: object) -> bool:
    """Whether the ids a KAS ``set_model("auto")`` on *session* is judged by list ``auto``.

    *session* is the dashboard provider's session client: on KAS the
    ``AcpSessionProvider`` around the session handle, whose ``kas_auto_judged_ids``
    reads the handle's
    :func:`kiro_crew.acp.session_handle_model_selection.kas_auto_judged_ids` (the
    session's full select, else the catalog recorded for its account). Known
    means they name a concrete model too, the rule that judges the pick; False
    when they are not known, or when *session* carries no such ids (the
    placeholder client before the session starts). For the turn's settle step,
    which moves a session onto an Auto set before it last ran only on this ground.
    """
    ids = getattr(session, "kas_auto_judged_ids", None)
    if not isinstance(ids, list):
        return False
    return "auto" in ids and any(m != "auto" for m in ids)


def recorded_catalog_snapshot(identity: str) -> list[dict[str, Any]] | None:
    """A copy of the last recorded select's rows, if they belong to *identity*.

    *identity* is the vault fingerprint the caller just read. The rows are
    ``None`` unless they were recorded for exactly that account: when the vault
    names another one, the recording is the previous account's and cold is the
    honest answer. ``""`` (an empty or unreadable vault) never matches. Nothing
    is forgotten on a mismatch: if the vault comes back to that account, its rows
    serve again. A reader that awaits between taking this copy and serving it
    reads the vault again afterwards and discards the copy if the account moved.
    """
    with _LOCK:
        if _recorded is None or not identity or identity != _recorded_identity:
            return None
        return [dict(row) for row in _recorded]


def next_hidden_models_seq() -> int:
    """The receive-order stamp for a view about to be recorded.

    Taken on the loop when the view arrives, before the vault read that precedes
    :func:`record_hidden_models`; a recording stamped lower than the one held is
    refused, so two views whose reads finish out of order land in receive order.
    """
    global _hidden_models_seq
    with _LOCK:
        _hidden_models_seq += 1
        return _hidden_models_seq


def record_hidden_models(hidden: list[str] | None, *, identity: object, seq: int = 0) -> bool:
    """Remember the account's hidden models the engine stated; ``True`` when recorded.

    *hidden* is the ``modelPickerHidden`` row's ids, ``[]`` for an account that hid
    nothing, or ``None`` for a view that states no row, which records nothing: the
    chat picker then keeps whatever an earlier view stated. *identity* is the vault
    fingerprint the engine's request went out under, refused when empty for the same
    reason :func:`record_catalog` refuses one. *seq* is the view's
    :func:`next_hidden_models_seq` stamp; a view older than the recorded one is
    refused, and ``0`` (no stamp) always records.
    """
    global _recorded_hidden, _recorded_hidden_identity, _recorded_hidden_seq
    if hidden is None or not (isinstance(identity, str) and identity):
        return False
    with _LOCK:
        if seq and seq < _recorded_hidden_seq:
            logger.debug(
                "KAS account hidden models: view %d is older than recorded %d",
                seq,
                _recorded_hidden_seq,
            )
            return False
        changed = _recorded_hidden != list(hidden) or _recorded_hidden_identity != identity
        _recorded_hidden = list(hidden)
        _recorded_hidden_identity = identity
        _recorded_hidden_seq = max(_recorded_hidden_seq, seq)
    logger.debug("KAS account hidden models recorded (%d ids)", len(hidden))
    listener = _hidden_models_changed
    if changed and listener is not None:
        try:
            listener()
        except Exception:  # noqa: BLE001 - a consumer's failure does not unrecord the row
            logger.debug("hidden-models listener failed", exc_info=True)
    return True


def on_hidden_models_changed(listener: Callable[[], None] | None) -> None:
    """Register the one consumer told when the recorded hidden models change.

    The dashboard registers its ``models_changed`` broadcast at install, so an
    open picker reads again when the account hides or shows a model on another
    client, or when the first read lands after the picker's own. ``None``
    unregisters.
    """
    global _hidden_models_changed
    _hidden_models_changed = listener


def recorded_hidden_models_snapshot(identity: str) -> list[str] | None:
    """A copy of the account's hidden models, if they were stated for *identity*.

    ``None`` when no engine stated the row for that account (nothing to hide from
    the account), as :func:`recorded_catalog_snapshot` answers for the rows.
    """
    with _LOCK:
        if _recorded_hidden is None or not identity or identity != _recorded_hidden_identity:
            return None
        return list(_recorded_hidden)
