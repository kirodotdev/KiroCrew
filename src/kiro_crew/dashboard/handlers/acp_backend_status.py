"""``/api/acp-backends`` -- per-backend selectability and machine readiness.

One row per backend id in ``acp_backends.ACP_BACKENDS_KNOWN``, sorted by
``policy_id``, including ids this build cannot serve: the dashboard's backend
switch lists all of them and must be able to say which is which, so an
unservable backend needs a row rather than silent absence.

Five facts per row, from five owners that must not be conflated:

* ``selectable`` -- build capability AND deployment policy, read from
  ``handlers.core._selectable_acp_backends()``. That helper is already the
  single derivation feeding the PATCH allowlist and ``/api/config/schema``, and
  it already applies the ``agent_backend`` governance scope. Re-deriving it here
  from ``acp_backends.selectable_backend_values()`` would restore exactly the
  drift that a literal list in three places once caused: the wire would accept
  a value this endpoint calls unselectable, or the reverse.
* ``installed`` -- whether the harness is on THIS machine, from
  :mod:`kiro_crew.agent_sdk`, which asks through the spawn's own resolvers.
  Reached through the SDK rather than the ACP layer directly: this handler is
  application code, and ``scripts/check_agent_sdk_boundary.py`` is what keeps
  that true.
* ``sandbox_refusal`` -- whether a session start would refuse the harness on THIS
  host, from the launch's own predicate (``agent_sdk.tool_gate``). A harness the
  build serves and policy permits can still be one this host cannot sandbox, and
  the panel must not offer a switch every session then refuses.
* ``auth`` -- how the harness signs in, projected from its one declaration in
  ``agent_sdk.host_auth``. Installed and signed-in are different questions with
  different remedies, and a panel that only had ``installed`` could show a green
  row for a harness whose every session dies at start on an authentication
  error. Nothing here READS a credential: the declaration is static data, so the
  row says which store holds the entitlement and what to run, and never that a
  particular harness is currently signed in.
* the CARD -- ``capabilities``, ``security_notes``, ``operator_notes``,
  ``tool_approval`` and ``offered_by_build``, projected from the harness's own
  capability memberships
  by :mod:`kiro_crew.agent_sdk.backend_cards`. This is the question the other
  three cannot answer: an operator is choosing between harnesses, and
  selectability plus install state say only whether a choice is available, never
  what it costs. The projection is spread into the row rather than nested under
  one key, because each of those four is a field the panel reads on its own.

  The classification -- which memberships are user-facing, which are operator
  notes, and which reach no card at all -- belongs to the projection and not to
  this handler or to the panel. A second place deciding it is a second place that
  can disagree about what a line means.

  A capability line carries THREE states, and this handler forwards all three
  untouched: ``available`` is a bool, and ``measured`` is false on the cells the
  projection declares nobody has driven yet. Nothing here collapses the pair,
  which is the one thing that would matter -- ``available`` is already false on an
  unmeasured line, so a reader of that field alone gets the fail-closed answer,
  and a handler that dropped ``measured`` would silently turn "no answer yet" into
  "this harness cannot".

Owner-only, and the snapshot is offloaded: the Claude probe shells out to mise
and walks the filesystem, and resolving the governance ceiling loads config, so
neither may run on the event loop.

## Why there are two verbs

The GET reports; it never mutates. That is why ``restart_required`` exists at
all: a harness installed AFTER this gateway cached its absence reads as
installed-but-unusable, and every ``*_cached_negative`` seam in
``agent_sdk.drivers.acp`` documents that it CONSULTS the spawn path's cache
rather than clearing it, because a replayable, unattributed read must not have a
side effect.

An operator who has just run the install command the panel printed is in exactly
that state, and telling them to restart the gateway is a real cost for a fact only
this process still believes. So the clear is offered as its OWN request:
``POST /api/acp-backends/recheck`` names one backend, drops what this process cached
about it, re-probes, and returns that one row.

The VERB is what makes the mutation legitimate. Every ``*_cached_negative`` seam
documents that it only ever consults the spawn path's cache, and the rule behind that
is about replayability: a GET is unattributed and may be retried by anything, so a
side effect inside one is a mutation nobody requested. A POST is the request that
did. It is owner-gated, validated, and audited, and the GET's contract is unchanged.

**The clear runs on the event loop; only the probe is offloaded.** That split is
load-bearing, not tidiness -- see :func:`api_acp_backend_recheck` and the driver
seam's own docstring. Doing it the other way round is a real defect: every reader on
the spawn path has no ``await`` between its check and its read, so a clear from a
worker thread can land inside that pair and either raise ``KeyError`` in a session
spawn or make an installed adapter report "not found".

``restart_required`` is not suppressed by the re-check, only unblocked. The re-probe
reads it from the spawn path again AFTER the clear, so a component this process
somehow still holds a negative for keeps saying so. There is no parameter here that
writes a verdict.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, List, Tuple

from aiohttp import web

from kiro_crew import env_windows_path
from kiro_crew.dashboard.handlers.kiro_prerequisite import _is_dashboard_owner
from kiro_crew.env import extend_process_path, rescan_node_all_bin_dirs
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: Machine-readable error code, per the dashboard error-code contract
#: (``test/test_error_code_contract.py``): the client branches on this, and the
#: English prose beside it is advisory. Spelled to match the other owner-gated
#: dashboard handlers rather than inventing a per-endpoint code.
_CODE_OWNER_REQUIRED = "dashboard_owner_required"
_OWNER_REQUIRED_MESSAGE = "dashboard owner required"

#: The re-check's own refusal, for a body that names no backend this build knows.
#: A distinct code because the remedy is distinct: the owner code means "sign in as
#: the owner", this one means "that is not a backend id".
_CODE_UNKNOWN_BACKEND = "unknown_agent_backend"
_UNKNOWN_BACKEND_MESSAGE = "unknown agent backend"

_AUDIT_OPERATION = "acp_backend_status_access"
#: Audited under its own operation name, and audited on the SUCCESS path too --
#: unlike the GET beside it, this request mutates spawn-path state, so the record
#: of who cleared what is the point rather than a denial log.
_AUDIT_RECHECK_OPERATION = "acp_backend_recheck"


async def _deny_non_owner(
    request: web.Request, *, operation: str = _AUDIT_OPERATION
) -> web.Response | None:
    """Refuse a non-owner, mirroring the prerequisite handlers' 403 shape.

    Which components are installed on the host is host-configuration state and
    belongs to the same audience as the first-run setup surface it complements,
    so it reuses that module's owner predicate rather than a second one.

    *operation* is what the denial is recorded AS. Defaulted to the read so the GET
    is unchanged, and passed explicitly by the re-check: an auditor asking who tried
    to re-probe a harness would otherwise find those attempts filed under the
    read's name, which is the one question the audit log exists to answer.
    """
    if _is_dashboard_owner(request):
        return None

    caller = str(request.get("user") or "")
    audit_caller = str(request.get("app") or caller or "unknown")

    def _audit() -> None:
        sel().log_api_access(
            caller=audit_caller,
            operation=operation,
            outcome="denied",
            source="dashboard",
            resources=request.path,
            error=_OWNER_REQUIRED_MESSAGE,
        )

    try:
        await asyncio.to_thread(_audit)
    except Exception:
        # An unwritable audit log must not convert a denial into a 500 -- the
        # refusal is the security-relevant half and still has to land.
        logger.debug("Could not audit denied ACP backend status access", exc_info=True)
    return web.json_response(
        {"error": _OWNER_REQUIRED_MESSAGE, "code": _CODE_OWNER_REQUIRED},
        status=403,
    )


def _row(state: Any, selectable: set) -> Dict[str, Any]:
    """One backend's wire row, from its install state and the selectable set.

    Shared by both verbs on purpose. The re-check returns the SAME shape the GET
    sends, so the panel splices its answer into the list it already has rather
    than holding a second, differently-shaped notion of a row -- and a field added
    to one verb cannot go missing from the other.
    """
    from kiro_crew.acp_backends import backend_to_stored
    from kiro_crew.agent_sdk import (
        INSTALLED,
        MISSING,
        card_payload,
        signs_in_separately,
    )
    from kiro_crew.agent_sdk.backends import (
        ACP_BACKENDS_INDEPENDENT_SETUP,
        FLOOR_DENIED_REFUSAL,
        policy_denied_placeholder,
    )
    from kiro_crew.agent_sdk.host_auth import declaration_for, sign_in_remedy

    policy_denied = policy_denied_placeholder(state.backend)
    return {
        # The config-file spelling, so a row id is exactly what the panel PATCHes
        # into ``agent.acp_backend`` (Kiro CLI is ``"kiro"``, never ``""``).
        "id": backend_to_stored(state.backend),
        "policy_id": state.policy_id,
        "selectable": state.backend in selectable,
        # Apart from ``selectable``: a policy that denies every harness keeps the
        # floor listed (so every reader gets an id) while its spawn refuses. Every
        # setup surface reads this to show the refusal, never success.
        # ``policy_refusal`` is the spawn's own sentence, rendered verbatim like
        # ``sign_in_remedy``.
        "policy_denied": policy_denied,
        "policy_refusal": FLOOR_DENIED_REFUSAL if policy_denied else "",
        "independent_setup": state.backend in ACP_BACKENDS_INDEPENDENT_SETUP,
        "installed": state.installed,
        # Enforced here, not just by the probes: the contract makes this
        # non-empty ONLY for a MISSING verdict, so an UNKNOWN row can
        # never name a component the check never confirmed was absent.
        "missing_components": (
            list(state.missing_components) if state.installed == MISSING else []
        ),
        "install_command": state.install_command,
        # A tool that command needs and this host lacks; MISSING-only.
        "install_tool_missing": state.install_tool_missing if state.installed == MISSING else "",
        # Text for an install no one command performs; MISSING-only, never copyable.
        "install_instructions": state.install_instructions if state.installed == MISSING else "",
        # The release a resolving binary runs when it is not the verified one
        # (``BackendInstallState.found_version``); MISSING-only, like the
        # components it explains, so the panel shows "Wrong version" for it.
        "found_version": state.found_version if state.installed == MISSING else "",
        # The release an installed binary must be when its own could not be read
        # (``BackendInstallState.required_version``); INSTALLED-only, so the panel
        # says that instead of "ready to use".
        "required_version": state.required_version if state.installed == INSTALLED else "",
        # The harness's own CLI, found while its ACP adapter is the missing component
        # (``BackendInstallState.present_components``); MISSING-only, like the
        # components it sits beside, so the panel asks for the adapter by name.
        "present_components": (
            list(state.present_components) if state.installed == MISSING else []
        ),
        # Clamped to a MISSING-free verdict for the same reason as
        # ``missing_components`` above: "installed but the running gateway
        # cannot use it yet" is only meaningful once the components are
        # actually there. A MISSING or UNKNOWN row carries False.
        "restart_required": (
            bool(state.restart_required) if state.installed == INSTALLED else False
        ),
        # Apart from ``selectable``, which HIDES a row: a refused harness is shown
        # with its reason and a dead Use button.
        "sandbox_refusal": _sandbox_refusal(state.backend),
        # ``sign_in_remedy`` is a finished English sentence. The panel renders
        # it as sent unless the catalog holds that exact English (its
        # ``serverCopy.ts``). A per-harness sign-in string in i18n is a
        # per-harness edit to thirteen locale files by construction, and a
        # harness nobody adds rows for must still show its remedy -- so an
        # untranslated remedy that is present beats a translated one that is missing.
        #
        # Only what is read: the panel renders the remedy and the steps, and
        # branches on ``signs_in_separately``; the entitlement source's
        # identifier has no frontend reader and is not sent -- a field can
        # return with its first consumer.
        "auth": {
            "sign_in_remedy": sign_in_remedy(state.backend),
            "signs_in_separately": signs_in_separately(state.backend),
            # What a person types to sign in: the command, then what to type inside
            # it. Commands, so there is nothing to translate; empty for none.
            "sign_in_steps": list(declaration_for(state.backend).sign_in_steps),
        },
        # The card. Every line is keyed by a machine id whose LABEL is the
        # panel's, phrased once per capability -- the opposite trade from
        # ``sign_in_remedy`` above, and the reason it is translated for every
        # harness: a capability label is reused by every harness, so a new
        # harness costs no locale edit while a new LINE costs thirteen.
        **card_payload(state.backend),
    }


def _sandbox_refusal(backend: str) -> str:
    """Whose fix it is that a session start refuses *backend* here, or ``""``.

    The launch's own predicate (``tool_gate.sandbox_floor_refusal``) at the tier a
    session of *backend* starts at (``agent.sandbox`` raised to its
    ``agent.harness_sandbox`` floor), so the row cannot disagree with a session start. ``"setting"``
    when the host has a sandbox backend that ``agent.sandbox`` leaves off, ``"host"``
    when it has none: the split first-run setup makes (``sandbox_facts`` in
    ``kiro_prerequisite_service``), because the remedies are opposite. ``"platform"``
    on native Windows for a harness the Windows harness mask does not run: no host
    or setting change there can start it.
    """
    from kiro_crew import platform_compat, sandbox
    from kiro_crew.agent_sdk.tool_gate import (
        WINDOWS_MASK_STATE_FOLDERS,
        configured_harness_sandbox_mode,
        sandbox_floor_refusal,
    )

    if not sandbox_floor_refusal(backend, configured_harness_sandbox_mode(backend)):
        return ""
    if sandbox.detect_backend() != "none":
        return "setting"
    if platform_compat.IS_WINDOWS and backend not in WINDOWS_MASK_STATE_FOLDERS:
        return "platform"
    return "host"


def _snapshot() -> List[Dict[str, Any]]:
    """Build the rows. BLOCKING -- run under ``asyncio.to_thread``.

    ``_selectable_acp_backends`` is imported here rather than at module scope:
    ``handlers.core`` is a large sibling in the same package, and a
    module-scope import from a module the package ``__init__`` also imports is
    how a cycle gets introduced later.
    """
    from kiro_crew.agent_sdk import probe_backends
    from kiro_crew.dashboard.handlers.core import _selectable_acp_backends

    selectable = set(_selectable_acp_backends())
    return [_row(state, selectable) for state in probe_backends()]


def _recheck(backend: str) -> Dict[str, Any]:
    """Probe one backend and build its row. BLOCKING -- run under ``to_thread``.

    Assumes the caches have ALREADY been dropped, on the event loop, by
    ``agent_sdk.forget_for_recheck``. The two halves are deliberately not bundled
    into one offloadable call: the clear is only thread-safe on the loop, so a
    function that did both would have to run somewhere that makes one of them
    wrong. :func:`api_acp_backend_recheck` is where the order is visible.
    """
    from kiro_crew.agent_sdk import probe_backend
    from kiro_crew.dashboard.handlers.core import _selectable_acp_backends

    selectable = set(_selectable_acp_backends())
    return _row(probe_backend(backend), selectable)


async def api_acp_backend_status(request: web.Request) -> web.Response:
    """GET /api/acp-backends -- selectability + install state for every backend."""
    denial = await _deny_non_owner(request)
    if denial is not None:
        return denial
    backends = await asyncio.to_thread(_snapshot)
    runs_on_kas, crewmates = await asyncio.to_thread(_sign_in_fields)
    # ``kiro_selection_runs_on_kas``: the stored pick is Kiro CLI and sessions run it
    # on KAS (``agent_sdk.backends.KIRO_SELECTION_BACKEND``). The panel explains it
    # and offers no save: the saved pick keeps the sandbox kiro-cli's sandbox gave it.
    # ``crewmate_harness``: what a Crew bot with no pin of its own runs on, and which
    # setting decided it (``crewmate_harness.inherited_harness_source``), plus the
    # Bots kept on KAS by their own settings and whether the Bots on KAS cannot
    # start for want of Kiro Crew's sign-in.
    body: Dict[str, Any] = {
        "backends": backends,
        "kiro_selection_runs_on_kas": runs_on_kas,
    }
    if crewmates is not None:
        body["crewmate_harness"] = crewmates
    return web.json_response(body)


def _sign_in_fields() -> Tuple[bool, Dict[str, Any] | None]:
    """BLOCKING: the reply's two fields that ask about the sign-in, from one read.

    Each of them can read kiro-cli's sign-in store, and each read writes a
    synchronous SEL audit row; the dashboard polls this reply, so they share one
    read (``lts_sign_in.one_kiro_cli_store_read``).
    """
    from kiro_crew.lts_sign_in import one_kiro_cli_store_read

    with one_kiro_cli_store_read():
        return _kiro_selection_runs_on_kas(), _crewmate_harness()


def _crewmate_harness() -> Dict[str, Any] | None:
    """BLOCKING. ``None`` on any failure: the readout is optional, the panel is not.

    Beside the harness and its source: the Bots with no pin that their own settings
    keep on KAS (``kept_on_kas``), which the line names; the same with the pinned Bots
    in (``inherits_kas``), which says what no pick would give each; each Bot's own pick
    (``pins``) and the harnesses a Bot may be pinned to (``harnesses``), which the
    panel's Bot list shows and offers; and whether a Bot on KAS
    cannot start for want of Kiro Crew's sign-in (``bots_need_sign_in``): the stored
    one lapsed (``kas_bundle.crew_sign_in_lapsed``), or its own route has none
    (``kas_bundle.bundle_route_lacks_sign_in``). False when unknown.
    """
    try:
        from kiro_crew.agent_sdk import kas_bundle
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.crewmate_harness import (
            bots_kept_on_kas,
            crewmate_harnesses,
            crewmate_pins,
            inherited_harness_source,
            kas_bot_route_pins,
            worker_spec_forces_kas,
        )

        config = KiroCrewConfig.load()
        readout: Dict[str, Any] = inherited_harness_source(config).as_dict()
        readout["kept_on_kas"] = bots_kept_on_kas(config)
        readout["inherits_kas"] = [
            str(crew)
            for crew in sorted(getattr(config, "agents", {}) or {})
            if worker_spec_forces_kas(config, str(crew))
        ]
        readout["pins"] = crewmate_pins(config)
        readout["harnesses"] = crewmate_harnesses(config)
        # Each Bot's start is routed by its own pin (``kas_route`` rule 2), so each
        # distinct pin of a Bot on KAS is asked once.
        pins = kas_bot_route_pins(config)
        readout["bots_need_sign_in"] = any(
            kas_bundle.crew_sign_in_lapsed(pin) or kas_bundle.bundle_route_lacks_sign_in(pin)
            for pin in sorted(pins)
        )
        return readout
    except Exception:
        logger.debug("could not read the Crew bot harness", exc_info=True)
        return None


def _kiro_selection_runs_on_kas() -> bool:
    """BLOCKING. ``False`` on any failure: the offer is optional, the panel is not."""
    try:
        from kiro_crew.kiro_on_kas_notice import kiro_selection_runs_on_kas

        return kiro_selection_runs_on_kas()
    except Exception:
        logger.debug("could not read whether Kiro CLI runs on KAS", exc_info=True)
        return False


async def api_acp_backend_recheck(request: web.Request) -> web.Response:
    """POST /api/acp-backends/recheck -- re-probe ONE backend, cache cleared first.

    The body names the backend: ``{"backend": "<id>"}``, in the row-id (config
    file) vocabulary, where Kiro CLI is ``"kiro"``. The runtime id ``""`` is also
    accepted for Kiro CLI, so an absent key and ``""`` cannot be told apart by
    truthiness -- the key's PRESENCE is what is checked.

    The id is validated against ``ACP_BACKENDS_KNOWN`` before anything is cleared or
    probed. Not defensive tidying: an unvalidated id would be a caller-chosen key
    written into this process's probe cache on every request, so the check is what
    bounds that dict to the ids the build knows.

    The clear happens HERE, inline on the event loop; the folder scan before it and
    the probe after it are offloaded.
    Reversing that is a defect rather than a preference: readers on the spawn path
    have no ``await`` between their check and their read, so they are atomic against
    other loop tasks and NOT against a worker thread. See
    ``drivers.acp.forget_cached_resolution``.
    """
    denial = await _deny_non_owner(request, operation=_AUDIT_RECHECK_OPERATION)
    if denial is not None:
        return denial

    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict) or "backend" not in body:
        return web.json_response(
            {"error": _UNKNOWN_BACKEND_MESSAGE, "code": _CODE_UNKNOWN_BACKEND},
            status=400,
        )
    backend = body.get("backend")

    # ``acp_backends`` is the application-facing spelling of the backend
    # vocabulary -- the same module ``handlers.core`` reads the selectable set
    # from -- so the id set and the allowlist the PATCH validates against come
    # from one place. The SDK is not asked for it because its only answer would
    # be ``probe_backends()``, which probes all eight to learn eight names.
    from kiro_crew.acp_backends import (
        ACP_BACKEND_KIRO,
        ACP_BACKENDS_KNOWN,
        STORED_BACKEND_KIRO,
    )
    from kiro_crew.agent_sdk import MISSING, forget_for_recheck

    if backend == STORED_BACKEND_KIRO:
        backend = ACP_BACKEND_KIRO
    if not isinstance(backend, str) or backend not in ACP_BACKENDS_KNOWN:
        return web.json_response(
            {"error": _UNKNOWN_BACKEND_MESSAGE, "code": _CODE_UNKNOWN_BACKEND},
            status=400,
        )

    # Before the clear, so a poll that lands after it reads the new list too.
    await asyncio.to_thread(rescan_node_all_bin_dirs)

    # Windows: a harness installed after this gateway started is on the PATH saved
    # in the registry, not on the one this process copied at start. Its new folders
    # are appended (``env_windows_path``) before the clear, so the re-probe and the
    # next spawn search them. The read is offloaded; the ``os.environ`` write is not.
    saved_path = await asyncio.to_thread(env_windows_path.persisted_path_additions)
    if saved_path:
        try:
            extend_process_path("", prepared=saved_path)
        except (OSError, ValueError):
            # Windows refuses a joined PATH over its length limit and keeps the old one.
            saved_path = None
    if saved_path is None:
        logger.warning(
            "Check again could not read the PATH Windows saved for this user; it searches "
            "the PATH the gateway started with. Quit the terminal or desktop app that started "
            "Kiro Crew, then start Kiro Crew again."
        )

    # On the loop, before the offload: the clear must not run in the worker thread.
    forget_for_recheck(backend)
    row = await asyncio.to_thread(_recheck, backend)

    # The configured harness may have been installed after the initial config
    # PATCH. This owner-requested POST is the first state-derived opportunity to
    # persist first-run completion once the fresh probe says it is usable. GET
    # remains read-only; a failed marker write is a retryable partial success.
    from kiro_crew.kiro_prerequisite import KiroPrerequisiteService

    prerequisite = request.app.get("kiro_prerequisite_service")
    marker_write_failed = False
    if (
        isinstance(prerequisite, KiroPrerequisiteService)
        and not prerequisite.initial_setup_complete
    ):
        from kiro_crew.config.loader import KiroCrewConfig

        configured = await asyncio.to_thread(KiroCrewConfig.load)
        if configured.agent.acp_backend == backend:
            try:
                await prerequisite.record_independent_backend_setup(backend)
            except Exception:
                logger.warning(
                    "Could not record independent backend setup on re-check", exc_info=True
                )
                marker_write_failed = True

    error_code = "setup_marker_write_failed" if marker_write_failed else ""
    if saved_path is None and row["installed"] == MISSING:
        # Not a verdict: the folder the install added may be the one not searched.
        error_code = "saved_path_read_failed"

    caller = str(request.get("user") or "")
    audit_caller = str(request.get("app") or caller or "unknown")

    def _audit() -> None:
        sel().log_api_access(
            caller=audit_caller,
            operation=_AUDIT_RECHECK_OPERATION,
            outcome="error" if error_code else "success",
            source="dashboard",
            resources=backend or "kiro",
            error=error_code,
        )

    # AFTER the work, not before it. Auditing first would record a success for a
    # re-probe that then raised, and the caller would have a 500 in hand while the
    # log said it worked -- the one direction an audit record must not be wrong in.
    # A raising probe needs no record of its own: it mutated nothing but a verdict
    # this module owns and rebuilds on the next read.
    try:
        await asyncio.to_thread(_audit)
    except Exception:
        # An unwritable audit log must not turn a completed re-probe into a 500.
        # The answer is already computed and is what the operator asked for.
        logger.debug("Could not audit ACP backend re-check", exc_info=True)

    if error_code == "saved_path_read_failed":
        return web.json_response(
            {
                "error": "Could not check for a new install. Quit the terminal or desktop app that started Kiro Crew, then start Kiro Crew again.",
                "code": "saved_path_read_failed",
            },
            status=503,
        )
    if marker_write_failed:
        # The fresh probe row rides along on the failure: the re-probe itself
        # succeeded and only the marker write did not, so a client that dropped
        # ``row`` here would re-paint the stale pre-install verdict under a
        # "could not check" line. The client applies it exactly as it does the
        # 200 body and still shows this marker-write message.
        return web.json_response(
            {
                "error": "Agent check completed, but setup completion could not be recorded. Press Check again.",
                "code": "setup_marker_write_failed",
                "backend": row,
            },
            status=503,
        )
    return web.json_response({"backend": row})
