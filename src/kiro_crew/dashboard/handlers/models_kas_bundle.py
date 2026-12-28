"""``GET /api/models`` on the KAS bundle route: the picker with no kiro-cli.

``agents.api_models`` serves the kiro family from ``kiro-cli chat --list-models``
and gates that spawn on kiro-cli readiness. With ``agent.acp_backend == "kas"``
and ``agent.kas_bundle`` on, KAS runs Crew's own installed engine and the host
may have no kiro-cli at all, so that path answered a permanent degraded 503 and
the picker stayed on ``auto`` with no context windows and no credit multipliers.
This module is the bundle route's answer, dispatched BEFORE the kiro-cli path on
``agent_sdk.kas_bundle.kas_bundle_route`` so that path is not changed and never
spawns here. It also answers KAS's relay when that spawn starts on Crew's sign-in
alone and kiro-cli's gate refuses (:func:`api_models_kas_crew_relay`): the same
recording, with no cold probe, so nothing is spawned there either. A cold read
there is marked ``"cold": true``, and keeps the gate's 503 when its kiro-cli
check only timed out.

* **Readiness is the bundle's**: the installed engine
  (``kas_bundle.installed_bundle``) and whatever signs it in
  (``agent_sdk.engine_sign_in``: machine mode, a stored Kiro Crew sign-in, or
  ``KIRO_API_KEY`` under ``agent.kas_api_key_sign_in``; in a pod, an active pod
  host-sign-in source), never kiro-cli's latch.
  An engine not installed yet passes when this host can install it (the first
  spawn does); a host that cannot, or one with no sign-in for the engine, is a
  coded 503 and nothing is spawned.
* **The list is the engine's ``model`` select**, recorded by the runtime
  driver into :mod:`kiro_crew.agent_sdk.kas_model_catalog` when a KAS session
  starts -- measured, that select is the only place the bundled engine
  advertises its models (``test/fixtures/acp_frames/kas/bundle-session-live.jsonl``).
  Each row carries the select's ``rateMultiplier`` as ``rate_multiplier``; a
  ``context_window`` is attached only where :func:`model_registry.model_window`
  knows the id (operator declaration, an earlier kiro-cli catalog, the static
  registry), and is OMITTED otherwise, because the select carries none and an
  invented number would scale the context meter on a guess.
* **A cold process serves ``auto`` alone with 200**, not a degraded 503: nothing
  has failed, no session has advertised yet. The dashboard refetches the list
  when a session spawns (``useWebSocket``'s ``spawned`` invalidation), so the
  first chat fills the picker, and a route that starts no probe marks its cold
  row, which the page reads again every 8 s. Cold again whenever the vault
  names a different account than the one the rows were recorded for: every
  request reads the vault's identity fingerprint and
  ``recorded_catalog_snapshot`` yields the rows only to that account, so a
  sign-in or sign-out from the dashboard or from ``kirocrew kas login`` /
  ``kas logout`` in a shell turns the picker cold until that account's first
  session. The fingerprint is read again after the handler's one await (the
  advertised-store persist), so a switch landing in that await is never served
  the snapshot taken before it. A ``KIRO_API_KEY`` sign-in is one more account:
  its rows are kept under the key's own account key, so a changed key, a
  sign-in added beside it and the setting turned off each turn the picker cold.
* **The ``acp`` vocabulary bucket and the credit multipliers are fed from these
  rows** through the one admission the kiro-cli catalog uses
  (``model_registry.refresh_kiro_catalog``), so a stored pin's native/foreign
  verdict and the cost badge work on this route as they do on the relay. No
  window is fed: the rows carry none.
* **The account's hidden models ride as a row flag.** Crew declares the
  ``sharedModelPicker`` client capability, so the engine lists every served model
  and states the ones the account hid from its Kiro model picker as a row of its
  connection view (``acp/kas_shared_model_picker.py``, recorded beside the
  catalog). Each such model's row carries ``hidden_by_account: true``; the chat
  picker leaves it out, the Bot and role pickers keep it.
* **No entitlement narrowing.** The kiro-cli path narrows its catalog to what a
  live session advertises because ``--list-models`` prints the same rows for
  every tier. The select is not that: the engine lists what the signed-in
  account is served, so the recording IS the entitled list. The kiro path's
  ``_entitled_kiro_models`` is deliberately not run here -- it reads the newest
  live provider in the shared ``acp`` namespace, which after a hot switch of
  ``agent.acp_backend`` can be a retained kiro-cli session whose own (possibly
  ``auto``-only) list has nothing to say about the bundle account.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew import model_registry
from kiro_crew.agent_sdk import engine_sign_in, host_auth, kas_model_catalog
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, model_registry_namespace
from kiro_crew.dashboard.kiro_readiness import is_probe_timeout_refusal
from kiro_crew.executors import maintenance_executor

logger = logging.getLogger(__name__)

#: ``code`` on the 503 when ``agent.kas_bundle`` is on but no engine is installed.
KAS_BUNDLE_NOT_INSTALLED_CODE = "kas_bundle_not_installed"
#: ``code`` on the 503 when the engine is installed but nothing signs it in:
#: the engine would refuse every session, so the list is unknown.
KAS_BUNDLE_SIGN_IN_REQUIRED_CODE = "kas_bundle_sign_in_required"


def _bundle_installed() -> bool:
    """Blocking (reads the engines directory); call off the loop."""
    from kiro_crew.agent_sdk import kas_bundle

    return kas_bundle.installed_bundle() is not None


def _engine_installable_here() -> bool:
    """Blocking (reads the host's platform and glibc); call off the loop."""
    from kiro_crew.agent_sdk.backend_install import _engine_installable_here as installable

    return installable()


def _engine_signed_in() -> bool:
    """Whether anything signs a new chat's engine in. Blocking; call off the loop. Never raises."""
    # DEBUG diagnostics: this runs on a poll, where the spawn-time WARNING would
    # repeat on every tick.
    if engine_sign_in.engine_sign_in(warn=False).kind != engine_sign_in.NONE:
        return True
    # A pod given its host's socket borrows the host's sign-in on this bundle
    # route; the token request reports a host refusal.
    from kiro_crew import pod_host_sign_in

    return pod_host_sign_in.active()


def _picker_row(
    row: dict[str, Any], hidden_by_account: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """One catalog row as the picker wire row, with only the fields a source backs.

    ``hidden_by_account: true`` marks a model the account hid from its Kiro model
    picker (``acp.kas_shared_model_picker``). The row stays in the list: the chat
    picker leaves such a model out, the Bot and role pickers keep it, and a slot
    already on it keeps naming it. ``judge_pinnable: false`` marks an id the wake
    judge's pin refuses (``config_editable_rules.judge_pin_takes``), as every model list
    does.
    """
    # circular import: handlers.agents loads this module (see agents._model_pin_rejected).
    from kiro_crew.dashboard.handlers.core import judge_pin_takes

    model_id = row["model_name"]
    out: dict[str, Any] = {
        "model_name": model_id,
        "display_name": row.get("display_name") or model_id,
        "description": row.get("description", ""),
    }
    if "rate_multiplier" in row:
        out["rate_multiplier"] = row["rate_multiplier"]
    window = model_registry.model_window(model_id)
    if window:
        out["context_window"] = window
    if model_id in hidden_by_account:
        out["hidden_by_account"] = True
    if not judge_pin_takes(model_id):
        out["judge_pinnable"] = False
    return out


async def api_models_kas_bundle(request: web.Request) -> web.Response:
    """The bundle route's ``GET /api/models``. See the module docstring."""
    # An engine that is not there yet is not an error: the first spawn installs
    # the pinned engine (``acp/kas_engine_install.py``), and the harness panel
    # reads that host as installed too (``backend_install._probe_kas``). Only a
    # host that cannot run the engine at all gets the coded 503.
    if not await asyncio.to_thread(_bundle_installed) and not await asyncio.to_thread(
        _engine_installable_here
    ):
        return web.json_response(
            {
                "error": "KAS engine bundle is not installed; run `kirocrew kas install`.",
                "code": KAS_BUNDLE_NOT_INSTALLED_CODE,
            },
            status=503,
        )
    # Whatever signs the engine in passes: KAS machine mode's token file, a stored
    # Kiro Crew sign-in, or ``KIRO_API_KEY`` under ``agent.kas_api_key_sign_in``.
    if not await asyncio.to_thread(_engine_signed_in):
        return web.json_response(
            {
                "error": host_auth.signed_out_message(ACP_BACKEND_KAS),
                "code": KAS_BUNDLE_SIGN_IN_REQUIRED_CODE,
            },
            status=503,
        )
    return await _serve_recording(request, start_probe=True)


async def api_models_kas_workload(request: web.Request) -> web.Response:
    """A workload-identity host's ``GET /api/models`` off the bundle: the recording.

    kiro-cli is never signed in there, so its ``--list-models`` cannot answer.
    The engine signs in with the Crew's JWT-SVID and records its own list, served
    as :func:`api_models_kas_crew_relay` serves it: nothing is spawned, and a cold
    read answers ``auto`` marked ``"cold": true``.
    """
    return await _serve_recording(request, start_probe=False)


def _crew_sign_in_starts_spawn() -> bool:
    """Blocking (vault, config and kiro-cli reads); call off the loop. Never raises.

    Its sign-in questions share one read of kiro-cli's sign-in store
    (``lts_sign_in.one_kiro_cli_store_read``), each read of which writes an SEL row.
    """
    from kiro_crew.agent_sdk import kas_bundle
    from kiro_crew.lts_sign_in import one_kiro_cli_store_read

    with one_kiro_cli_store_read():
        return kas_bundle.crew_sign_in_starts_spawn()


async def api_models_kas_crew_relay(
    request: web.Request, backend: str, refusal: web.Response
) -> web.Response | None:
    """The answer for KAS's relay started on Crew's sign-in alone, else ``None``.

    ``agents.api_models`` asks this only once kiro-cli's gate has refused, and
    hands over that *refusal*. That relay enters through ``kiro-cli-chat`` and
    draws its credential from Crew's vault, so kiro-cli's refusal does not decide
    its list: this serves the recording instead. Nothing is spawned: a cold read
    answers ``auto`` marked ``"cold": true``, since no probe runs here to send
    ``models_changed``. One cold read keeps the gate's 503: the one whose kiro-cli
    check only timed out, a failed read the page reports, not a cold list; it
    passes on a later read. The launcher relay and every other harness keep the
    gate's refusal (``None``).
    """
    if backend == ACP_BACKEND_KAS and await asyncio.to_thread(_crew_sign_in_starts_spawn):
        cold = refusal if is_probe_timeout_refusal(refusal) else None
        return await _serve_recording(request, start_probe=False, cold=cold)
    return None


async def _serve_recording(
    request: web.Request, *, start_probe: bool, cold: web.Response | None = None
) -> web.Response:
    """The recorded select for the account the vault names, or ``auto`` while cold.

    *start_probe* starts a background session to record a cold account's list;
    without one, nothing sends ``models_changed``, so the cold ``auto`` is marked
    ``"cold": true``. *cold* is the answer a cold read gives in place of it.
    """
    # Which account the vault names NOW, whichever process wrote it last: the
    # recording is served only to the account it was recorded for.
    identity = await asyncio.to_thread(kas_model_catalog.vault_identity)
    rows = kas_model_catalog.recorded_catalog_snapshot(identity)
    # Rows naming ``auto`` alone may be a reopened chat's answer from before the
    # engine's model list landed, so they are read again like a cold list; the
    # probe's cooldown bounds that for an account served ``auto`` alone.
    if start_probe and (rows is None or not kas_model_catalog.rows_name_a_model(rows)):
        # Answer now, and let a background session record this account's list.
        from kiro_crew.dashboard.handlers.models_cold_probe import start_cold_model_probe

        start_cold_model_probe(request.app.get("state"), ACP_BACKEND_KAS)
    if rows is None:
        return cold if cold is not None else _cold_response(marked=not start_probe)
    # The same admission the kiro-cli catalog goes through, into the same ``acp``
    # bucket (kiro and KAS share it): ids for the pin verdicts, prices for the
    # badge. ``windows_changed`` is dropped on purpose -- the rows carry no
    # ``context_window_tokens``, so the window cache cannot move here.
    _windows_changed, advertised_changed = model_registry.refresh_kiro_catalog(
        rows, model_registry_namespace(ACP_BACKEND_KAS)
    )
    if advertised_changed:
        await asyncio.get_running_loop().run_in_executor(
            maintenance_executor(), model_registry.persist_advertised_models
        )
        # The snapshot above was taken before an await. A sign-out or sign-in
        # that landed during it -- from any process -- made the rows the
        # previous account's, and the dashboard drops its own caches on its own
        # sign-in and sign-out; serving them now would hand it that list to
        # cache again. Cold is the answer the recording gives.
        if await asyncio.to_thread(kas_model_catalog.vault_identity) != identity:
            return cold if cold is not None else _cold_response(marked=not start_probe)
    hidden = frozenset(kas_model_catalog.recorded_hidden_models_snapshot(identity) or ())
    return web.json_response([_picker_row(row, hidden) for row in rows])


def _cold_response(*, marked: bool) -> web.Response:
    """``auto`` alone with 200: no KAS session has advertised its select for the
    signed-in account yet. ``auto`` is the one id every partition's engine
    resolves, so it is the one safe offering. *marked* adds ``"cold": true``,
    for a route that never starts a probe."""
    row: dict[str, Any] = {
        "model_name": "auto",
        "display_name": "Auto",
        "description": "Backend default",
        "context_window": model_registry.model_window("auto")
        or model_registry.REFERENCE_WINDOW_TOKENS,
    }
    if marked:
        row["cold"] = True
    return web.json_response([row])
