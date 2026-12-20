"""The ACP driver's half of the machine-local install question.

The layer above (:mod:`kiro_crew.agent_sdk.backend_install`) owns the *contract*
-- three states, which component a remedy names, how long a verdict is reused.
This module owns the one thing that contract cannot express without reaching
into the harness: whether a spawn of that harness would actually **resolve**
right now.

**It asks through the spawn's own resolvers, never a reimplementation.** A probe
that hand-rolled a PATH search would agree with the spawn only by coincidence:
the resolvers here consult an env override, a project-local ``node_modules``,
mise, and an augmented PATH that includes shims a bare ``shutil.which`` cannot
see. A second search would tell the operator they are ready and then fail the
session, which is a worse outcome than saying nothing.

Install queries return plain data -- a bool, a string, a tuple of bools -- so no
ACP type crosses the boundary. The context bridge additionally returns a narrow
SDK role protocol, never the concrete provider type. Two consequences are deliberate rather than
incidental:

* **A resolver that raises is left to raise.** The failed-CHECK verdict belongs
  to the caller's three-state contract, and swallowing the exception here would
  hand it a ``False`` indistinguishable from an honest "absent" -- which is
  exactly the collapse of ``unknown`` into ``missing`` that contract forbids.
* **The paths themselves are dropped.** Nothing above needs the resolved
  location, and a returned path is a filesystem detail the SDK would then be
  tempted to interpret.

Imports that pull runtime machinery (``kiro_crew.acp`` and
``kiro_crew.sandbox``) are FUNCTION-LOCAL throughout. The ACP package pulls in
the client and runtime, while the sandbox package pulls in platform composition;
this module is reached from a dashboard handler on the boot path, so importing
either at module scope would charge gateway startup for a subsystem used only by
an explicit action. Call-time lookup also lets tests patch the spawn resolver and
sandbox posture at their defining modules.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Collection
    from contextlib import AbstractContextManager

    from kiro_crew.agent_sdk.capabilities import SubagentRun
    from kiro_crew.agent_sdk.context import ContextPromptProvider
    from kiro_crew.providers.acp import AcpProvider

logger = logging.getLogger(__name__)

__all__ = [
    "EntitlementRevalidating",
    "build_acp_provider",
    "catalog_row_would_drop",
    "context_provider_of",
    "crew_loads_spec_steering",
    "projected_session_mcp_servers",
    "kas_session_spec",
    "spec_with_default_crew_servers",
    "spec_withholds_server_whole",
    "spec_narrows_server_tools",
    "default_crew_servers_pass",
    "agent_spec_mcp_refs",
    "claude_adapter_cached_negative",
    "claude_adapter_honours_session_options",
    "goose_side_home_supported",
    "mirror_withheld_crew_refs",
    "claude_adapter_install_command",
    "claude_components_resolve",
    "derived_agent_permissions",
    "finish_suspended_spawn",
    "forget_cached_resolution",
    "is_auth_failure_output",
    "is_recoverable_auth_failure",
    "is_tool_interrupted_marker",
    "kas_engine_gap",
    "kas_engine_start_verdict",
    "kas_engine_unsupported_reason",
    "kas_engine_verdict",
    "kas_start_was_refused",
    "kiro_cli_resolves",
    "narrowed_agent_permissions",
    "opencode_side_shadow_issue",
    "provider_error_client",
    "provider_label",
    "provider_label_for_backend",
    "reads_project_agents_md",
    "resolve_pin_spelling",
    "resolve_pin_spelling_on",
    "resolve_usable_model",
    "run_kiro_native_commands",
    "settings_default_model",
    "strands_model_is_foreign",
    "strands_provider_request_shape",
    "drain_skill_view_aliases",
    "prune_skill_view_aliases_at_stop",
    "skill_view_alias_census",
    "skill_view_sidecar_dirs",
    "skill_view_source_agent",
]


class EntitlementRevalidating(Exception):
    """Signal: a read-path entitlement revalidation is in flight, not yet landed.

    Raised by the ACP session handle's ``maybe_refresh_available_models`` when
    its single-flight probe does not finish within the read deadline. The
    model-list endpoint turns this into its degraded (503) response so the
    frontend keeps its last-good list and polls again, rather than caching the
    un-revalidated snapshot as a live answer that no later poll would ever
    correct. Not an error condition: the probe is still running and the next
    read serves its result. A probe that FAILS is caught and fails open (current
    snapshot), never surfaced as this.

    Defined on the SDK surface, not in the ACP layer, because the endpoint that
    catches it is application code: an ``except`` clause needs the class bound at
    module level, and the agent-sdk-boundary gate refuses application code a new
    ACP-layer import. The ACP driver raises it from here.
    """


def finish_suspended_spawn(process: object, pid: int, *, label: str) -> bool:
    """Apply the backend spawn policy, translating its typed failure to a bool."""
    from kiro_crew.acp.client import AcpError
    from kiro_crew.acp.client import finish_suspended_spawn as _impl

    try:
        _impl(process, pid, label=label)  # type: ignore[arg-type]
    except AcpError:
        return False
    return True


def is_tool_interrupted_marker(chunk: str) -> bool:
    """Whether *chunk* is the text a backend ends a turn with after interrupting its tool use."""
    from kiro_crew.acp.client import _is_tool_interrupted_marker as _impl

    return _impl(chunk)


def provider_data_text(error: object) -> str:
    """The provider-field text of a raw ACP error frame, for the dependency adapter.

    Thin delegation to :func:`kiro_crew.acp.structured_error_data.provider_data_text`:
    a frame whose ``data`` is a structured object reads its provider sentence from
    ``message``, so the adapter's ``data``-scoped verdict matches the client's.
    """
    from kiro_crew.acp.structured_error_data import provider_data_text as _impl

    return _impl(error)


def provider_error_client() -> object | None:
    """The module that owns the provider-error vocabulary, or ``None`` when absent.

    The dependency adapter (``taskq/adapters/acp_provider.py``) maps
    ``classify_provider_error``'s verdict and the ``PROVIDER_ERROR_*`` kinds onto
    the dependency vocabulary; it reads them through this handle so one set of
    patterns serves the formatter, the retry classifier and the adapter. Imported
    at call time: the client is large and this is reached from the taskq path.
    """
    try:
        from kiro_crew.acp import client as acp_client
    except Exception:  # noqa: BLE001 - the adapter degrades to duck typing
        return None
    return acp_client


def resolve_pin_spelling(model_id: str, advertised: object) -> str:
    """The advertised spelling *model_id* resolves to, or ``""`` when none.

    Thin delegation to :func:`kiro_crew.acp.client.resolve_pin_spelling` — the
    namespace fold for persisted pins carrying a stale ``<namespace>::``
    qualifier — so application code (``session.py``'s
    ``AllocationDeps`` wiring) reaches it through the SDK surface instead of
    importing the ACP layer (the agent-sdk-boundary gate refuses a new edge).
    Plain data in, plain data out: a string and a sequence of strings, a string
    back — no ACP type crosses the boundary. Function-local import for the same
    reason as every other runtime-machinery import in this module.
    """
    from kiro_crew.acp.client import resolve_pin_spelling as _impl

    return _impl(model_id, advertised)  # type: ignore[arg-type]


def resolve_pin_spelling_on(model_id: str, advertised: object, backend: str) -> str:
    """The spelling *model_id* resolves to on *backend*, or ``""`` when none.

    The same delegation as :func:`resolve_pin_spelling`, to the backend-aware
    resolver: a harness whose advertised rows are ``<model>[<effort>]`` pairs
    takes the bare model on its ``model`` config option, so a bare pin resolves
    there even though the advertised list never spells it. *backend* stays a
    plain string, so no ACP type crosses the boundary here either.
    """
    from kiro_crew.acp.client import resolve_pin_spelling_on as _impl

    return _impl(model_id, advertised, backend=backend)  # type: ignore[arg-type]


def resolve_usable_model(preferred: str, advertised: object, *, backend: str = "") -> str:
    """The model a substitute choice *preferred* resolves to, or ``""`` to inherit.

    Thin delegation to :func:`kiro_crew.acp.client.resolve_usable_model` so
    application code (the diagnose probes) reaches it through the SDK surface
    instead of importing the ACP layer (the agent-sdk-boundary gate refuses a new
    edge). Plain data in, plain data out. Function-local import for the same
    reason as :func:`resolve_pin_spelling`.
    """
    from kiro_crew.acp.client import resolve_usable_model as _impl

    return _impl(preferred, advertised, backend=backend)  # type: ignore[arg-type]


async def apply_configured_model(
    handle: object, configured_model: str, *, backend: str, raise_on_error: bool = False
) -> None:
    """Put a session that has just started on its configured model.

    Thin delegation to
    :func:`kiro_crew.acp.session_handle_model_selection.apply_configured_model`, the
    function a process's own first session goes through, so a sub-agent's session on
    its parent's process (``subagent_parts/model_choice.py``) reaches it through the
    SDK surface instead of importing the ACP layer. *handle* is the session the
    caller already holds; *backend* stays a plain string. Function-local import for
    the same reason as :func:`resolve_pin_spelling`.
    """
    from kiro_crew.acp.session_handle_model_selection import apply_configured_model as _impl

    await _impl(handle, configured_model, backend=backend, raise_on_error=raise_on_error)  # type: ignore[arg-type]


async def apply_effort_config_option(
    session: object,
    level: str,
    *,
    backend: str,
    advertised: list[str] | None,
    require_exact: bool = False,
) -> bool | None:
    """Apply effort through the ACP writer shared by standalone and shared sessions."""
    from kiro_crew.acp.client_model_selection import apply_effort_config_option as _impl

    return await _impl(
        session, level, backend=backend, advertised=advertised, require_exact=require_exact
    )


def build_acp_provider(
    *,
    work_dir: "str | Path | None" = None,
    model: str | None = None,
    agent: str | None = None,
    sandbox_mode: str = "auto",
    session_key: str | None = None,
    channel_id: str | None = None,
    extra_env: dict[str, str] | None = None,
    acp_backend: str = "",
    harness_pin: str = "",
    model_pin_scoped_out: str = "",
    effort_per_model: dict[str, str] | None = None,
    unbound_effort: str = "",
    inherited_effort: str = "",
    effort_defaults: object = None,
    tool_search: bool | None = None,
    tool_search_min_pct: object = None,
    tool_search_min_tokens: object = None,
    mcp_gateway_overlay: "str | Path | None" = None,
    mcp_gateway_socket: "str | Path | None" = None,
    permission_mode: str | None = None,
    crew_agent: str | None = None,
    member_context: bool = False,
    memory_mode: str = "persistent",
    shared_scratch: "Path | None" = None,
    on_gate_acquired: "Callable[..., None] | None" = None,
    on_gate_queued: "Callable[..., None] | None" = None,
    disposable_work_dir: bool = False,
    side_read_only: bool = False,
    include_memory: bool = True,
    subagent_run: "SubagentRun" = "",
    clear_effort_overlay: bool = False,
) -> "AcpProvider":
    """Construct an ``AcpProvider`` from already-resolved session parameters.

    This is the ACP layer's half of ``config``'s provider factory: the config
    package owns the policy (model, backend, effort and gateway resolution) and
    hands the resolved values here; this driver owns the one construction that
    touches :mod:`kiro_crew.providers.acp`. ``config`` reaches it through the SDK
    surface so no config module imports the ACP layer itself, which is the line
    ``scripts/check_agent_sdk_boundary.py`` holds application code to.

    The signature mirrors ``AcpProvider.__init__`` by design, not by accident:
    the driver is the one tree the boundary gate lets name ``AcpProvider``, so
    spelling the keywords here is what keeps ``mypy`` checking the construction
    on config's behalf. When config read the class directly (through the old
    ``acp_provider_class`` accessor) ``mypy`` saw the ``AcpProvider(...)`` call
    and verified every keyword; routing an untyped ``**kwargs`` through here
    would have silently dropped that check, so a renamed constructor parameter
    would fail only at the first session start. Keeping the keywords named means
    a parameter drift breaks here, in CI, instead.

    The class is read at CALL time, not module scope, for two reasons:
    ``providers.acp`` imports ``acp.client``, whose import chain reaches
    ``session`` and then ``config.loader``, so a module-scope import here would
    close that cycle; and reading it per call means a patch of
    ``kiro_crew.providers.acp.AcpProvider`` reaches this factory, which the
    config layer's tests rely on.
    """
    from kiro_crew.providers.acp import AcpProvider

    return AcpProvider(
        work_dir=work_dir,
        model=model,
        agent=agent,
        sandbox_mode=sandbox_mode,
        session_key=session_key,
        channel_id=channel_id,
        extra_env=extra_env,
        acp_backend=acp_backend,
        harness_pin=harness_pin,
        model_pin_scoped_out=model_pin_scoped_out,
        effort_per_model=effort_per_model,
        unbound_effort=unbound_effort,
        inherited_effort=inherited_effort,
        effort_defaults=effort_defaults,
        tool_search=tool_search,
        tool_search_min_pct=tool_search_min_pct,
        tool_search_min_tokens=tool_search_min_tokens,
        mcp_gateway_overlay=mcp_gateway_overlay,
        mcp_gateway_socket=mcp_gateway_socket,
        permission_mode=permission_mode,
        crew_agent=crew_agent,
        member_context=member_context,
        memory_mode=memory_mode,
        shared_scratch=shared_scratch,
        on_gate_acquired=on_gate_acquired,
        on_gate_queued=on_gate_queued,
        disposable_work_dir=disposable_work_dir,
        side_read_only=side_read_only,
        include_memory=include_memory,
        subagent_run=subagent_run,
        clear_effort_overlay=clear_effort_overlay,
    )


def provider_label(provider: object) -> str:
    """The backend identity key a session or run persists for *provider*.

    Thin delegation to :func:`kiro_crew.providers.acp.provider_label`, so the
    sub-agent run surface reaches it through the SDK surface instead of
    importing the providers layer (the agent-sdk-boundary gate refuses a new
    edge). Plain data out. Function-local import for the same reason as
    :func:`resolve_pin_spelling`.
    """
    from kiro_crew.providers.acp import provider_label as _impl

    return _impl(provider)


def provider_label_for_backend(backend: str) -> str:
    """The label :func:`provider_label` gives a provider on *backend*.

    For a chat with no live provider yet, which still has to answer as the harness
    it would start on. The same name check ahead of the mapping as the provider path.
    """
    from kiro_crew.acp.types import (
        PROVIDER_LABEL_BY_BACKEND,
        PROVIDER_LABEL_CLAUDE,
        PROVIDER_LABEL_DEFAULT,
    )
    from kiro_crew.agent_sdk.backend_identity import is_claude_backend_name

    if is_claude_backend_name(backend):
        return PROVIDER_LABEL_CLAUDE
    return PROVIDER_LABEL_BY_BACKEND.get(backend, PROVIDER_LABEL_DEFAULT)


def _label_names_a_member(provider_type: str | None, backends: Collection[str]) -> bool:
    """Whether the provider label *provider_type* is the label of a backend in *backends*.

    ``None`` and ``""`` name no harness, so they are a member of nothing.
    """
    if not provider_type:
        return False
    return any(provider_label_for_backend(backend) == provider_type for backend in backends)


def crew_loads_spec_steering(provider_type: str | None) -> bool:
    """Whether Crew puts the agent spec's ``file://`` steering into this session's prompt.

    *provider_type* is the session's provider label, as context assembly receives
    it. True for a harness in ``ACP_BACKENDS_CREW_LOADS_SPEC_STEERING`` (claude,
    codex, opencode, pi and antigravity), which is handed no spec and so reads none
    of its ``resources``.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_CREW_LOADS_SPEC_STEERING

    return _label_names_a_member(provider_type, ACP_BACKENDS_CREW_LOADS_SPEC_STEERING)


def reads_project_agents_md(provider_type: str | None) -> bool:
    """Whether the harness behind *provider_type* reads the project's ``AGENTS.md`` itself.

    True for a harness in ``ACP_BACKENDS_NATIVE_PROJECT_AGENTS_MD`` (codex, opencode,
    pi), which
    reads the file from the session's working directory. Crew's steering load
    leaves that file out there.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_NATIVE_PROJECT_AGENTS_MD

    return _label_names_a_member(provider_type, ACP_BACKENDS_NATIVE_PROJECT_AGENTS_MD)


def _provider_backend(provider: object) -> object:
    """The backend id *provider* talks to, or ``None`` for a shape that carries none.

    Private, and kept out of ``__all__``: ``llm_helpers.provider_backend`` is the
    public reader (``""`` on a miss); this one exists only for the ``harness``
    metric attribute, which must tell a miss from kiro-cli's ``""``.

    Thin delegation to :func:`kiro_crew.providers.acp._provider_backend`, the
    shape check :func:`provider_label` resolves through, so the ``harness``
    metric attribute (``metrics/harness.py``) reads the same answer the session
    map persists without importing the providers layer. Function-local import
    for the same reason as :func:`resolve_pin_spelling`.
    """
    from kiro_crew.providers.acp import _provider_backend as _impl

    return _impl(provider)


def catalog_row_would_drop(model_id: str, advertised: object) -> bool:
    """Whether the entitlement filter drops catalog row *model_id* against
    *advertised*.

    Thin delegation to :func:`kiro_crew.acp.client.catalog_row_would_drop`, the
    single keep/drop verdict shared by the model-list endpoint and the ACP
    read-path revalidation trigger, so the endpoint reaches it through the SDK
    surface instead of importing the ACP layer (the agent-sdk-boundary gate
    refuses a new edge). Plain data in, a bool out. Function-local import for
    the same reason as :func:`resolve_pin_spelling`.
    """
    from kiro_crew.acp.client import catalog_row_would_drop as _impl

    return _impl(model_id, advertised)  # type: ignore[arg-type]


def advertised_model_ids(entries: object) -> list[str]:
    """The model ids out of an ``availableModels``-shaped list, or ``[]``.

    Thin delegation to :func:`kiro_crew.acp.client.advertised_model_ids`, the shared
    shape parser of a live session's advertised list, so the dashboard's model-pin
    validator (``dashboard/core_config_models.py``) reads a session's
    evidence through the SDK surface instead of importing the ACP layer (the
    agent-sdk-boundary gate refuses a new edge). Plain data in, a list of strings
    out. Function-local import for the same reason as :func:`resolve_pin_spelling`,
    which also keeps a patch of the client's name visible to the caller.
    """
    from kiro_crew.acp.client import advertised_model_ids as _impl

    return _impl(entries)


def strands_provider_request_shape(entry: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """``(shape, key)`` for a Test connection on one ``agent.strands_providers`` entry.

    *shape* is what the entry's preset flags change on the wire: ``bearer`` (the
    Anthropic auth flag), ``chat_thinking`` (the Chat ``thinking`` field or ``None``)
    and ``responses_drop`` (Responses fields left out), plus ``headers``: the entry's
    extra headers with their values read from the vault. *key* is the entry's key read
    from the vault, ``""`` for none. Raises :exc:`ValueError` when the key's vault
    entry is missing, and ``StrandsHeaderUnusable`` (a :exc:`ValueError`) when a
    header's value is missing or cannot be sent. Blocking. Delegates to the Strands harness so the route reaches
    it through the SDK surface, function-local as :func:`strands_model_is_foreign`.
    """
    import json

    from kiro_crew.acp.harness import strands_presets as presets
    from kiro_crew.acp.harness.strands import _strands_entry_env, strands_entry_flags

    flags = strands_entry_flags(entry)
    thinking = flags.get(presets.CHAT_THINKING_FLAG)
    shape = {
        "bearer": flags.get(presets.ANTHROPIC_AUTH_FLAG) == "bearer",
        "chat_thinking": json.loads(thinking) if thinking else None,
        "responses_drop": [f for f in flags.get(presets.RESPONSES_DROP_FLAG, "").split(",") if f],
    }
    key_ref = entry.get("key", "")
    key = _strands_entry_env({"key": key_ref}).pop("key", "") if key_ref else ""
    # The entry's extra headers, read from the vault as a launch reads them; the
    # caller sends them on its one request and clears them.
    from kiro_crew.config.strands_providers import HEADER_VALUE_PREFIX

    names = list(entry.get("headers") or {})
    refs = {f"{HEADER_VALUE_PREFIX}{n}": entry["headers"][name] for n, name in enumerate(names, 1)}
    values = _strands_entry_env(refs, names, entry.get("id", "")) if refs else {}
    shape["headers"] = {
        name: values.pop(f"{HEADER_VALUE_PREFIX}{n}", "") for n, name in enumerate(names, 1)
    }
    return shape, key


def strands_model_is_foreign(model_id: str) -> bool:
    """Whether the Strands launch drops *model_id* as another harness's id.

    Thin delegation to :func:`kiro_crew.acp.harness.strands.strands_model_is_foreign`,
    so the spawn route (``dashboard/messaging_api/spawn.py``) refuses such a pin
    through the SDK surface instead of importing the ACP layer. Function-local import
    for the same reason as :func:`resolve_pin_spelling`.
    """
    from kiro_crew.acp.harness.strands import strands_model_is_foreign as _impl

    return _impl(model_id)


def pick_served_default(current: str, advertised: object) -> str:
    """The served model a session on *current* must switch to, or ``""``.

    Thin delegation to :func:`kiro_crew.acp.client.pick_served_default`, so the
    Knowledge extraction pool (``knowledge/extraction_backend.py``) reaches it
    through the SDK surface instead of importing the ACP layer (the
    agent-sdk-boundary gate refuses a new edge). Function-local import for the
    same reason as :func:`resolve_pin_spelling`.
    """
    from kiro_crew.acp.client import pick_served_default as _impl

    return _impl(current, advertised)  # type: ignore[arg-type]


def new_runtime(**kwargs: Any) -> Any:
    """A new, unspawned ``AcpRuntime`` built from *kwargs*, for a caller that owns its process.

    Thin delegation to :class:`kiro_crew.acp.runtime.AcpRuntime`, so the Knowledge
    extraction pool's own KAS runtime (``knowledge/llm_pool_runtime.py``) is built
    through the SDK surface instead of importing the ACP layer (the
    agent-sdk-boundary gate refuses a new edge). Function-local import for the
    same reason as :func:`resolve_pin_spelling`.
    """
    from kiro_crew.acp.runtime import AcpRuntime

    return AcpRuntime(**kwargs)


def model_is_unusable(model_id: str, advertised: object) -> bool:
    """Whether *advertised* is known and excludes *model_id*.

    Thin delegation to :func:`kiro_crew.acp.client.model_is_unusable`, the one
    entitlement predicate the session-start withhold also applies, so the
    dashboard's model-pin validator (``dashboard/core_config_models.py``)
    and the wire cannot disagree. Plain data in, a bool out. Function-local import
    for the same reason as :func:`resolve_pin_spelling`.
    """
    from kiro_crew.acp.client import model_is_unusable as _impl

    return _impl(model_id, advertised)  # type: ignore[arg-type]


async def resolve_kiro_bin_for_spawn() -> str | None:
    """The Kiro CLI path to spawn, resolved off the event loop, or ``None``.

    Thin delegation to :func:`kiro_crew.acp.client._resolve_kiro_bin_for_spawn`
    so the model-list endpoint reaches the spawn path through the SDK surface
    instead of importing the ACP layer (the agent-sdk-boundary gate refuses a new
    edge). No argument, a path string or ``None`` back — no ACP type crosses the
    boundary. Function-local import for the same reason as :func:`resolve_pin_spelling`.
    """
    from kiro_crew.acp.client import _resolve_kiro_bin_for_spawn as _impl

    return await _impl()


def resolve_ssh_auth_sock(env: dict[str, str]) -> None:
    """Point ``SSH_AUTH_SOCK`` in *env* at a live agent socket, in place.

    Thin delegation to :func:`kiro_crew.acp.client._resolve_ssh_auth_sock` so the
    model-list endpoint reaches it through the SDK surface instead of importing
    the ACP layer (the agent-sdk-boundary gate refuses a new edge). A plain env
    mapping in, mutated in place, nothing back — no ACP type crosses the
    boundary. The caller runs it off the event loop (it globs ``/tmp``); keeping
    it a plain sync function preserves that contract. Function-local import for
    the same reason as :func:`resolve_pin_spelling`.
    """
    from kiro_crew.acp.client import _resolve_ssh_auth_sock as _impl

    _impl(env)


def is_auth_failure_output(text: str) -> bool:
    """Whether free-form kiro-cli output reports an auth failure (expired / signed out).

    Thin delegation to :func:`kiro_crew.acp.client.is_auth_failure_output` so the
    model-list endpoint reaches the shared auth classifier through the SDK surface
    instead of importing the ACP layer (the agent-sdk-boundary gate refuses a new
    edge). A plain string in, a plain bool out — no ACP type crosses the boundary.
    Function-local import for the same reason as :func:`resolve_pin_spelling`.
    """
    from kiro_crew.acp.client import is_auth_failure_output as _impl

    return _impl(text)


def is_recoverable_auth_failure(error_message: object) -> bool:
    """Whether a failed MCP server's start error reads as a credential it lacked.

    Thin delegation to :func:`kiro_crew.acp.mcp_reattempt.is_recoverable_auth_failure`,
    the reading behind a session MCP report's ``restart_to_load``, so a crewmate's
    hand-off note names a lost sign-in the same way without importing the ACP layer.
    """
    from kiro_crew.acp.mcp_reattempt import is_recoverable_auth_failure as _impl

    return _impl(error_message)


def derived_agent_permissions(allowed_tools: object, agent_filename: str) -> dict:
    """The KAS policy a generated agent spec should carry, from its grant list.

    Deriving from the FILTERED ``allowedTools`` instead of restating a literal
    means the rules come out byte-identical, a later edit to the grant list
    carries through, and a ceiling that strips a grant strips its KAS rule with
    it. ``{"rules": []}`` when nothing qualifies -- the key's mere PRESENCE is
    what makes KAS load the spec at all, so the empty policy is still a policy.

    Plain data in, plain data out: a list of grant refs and a spec filename
    (the KAS ``agent_id`` is its stem), a JSON-ready dict back -- no ACP type
    crosses the boundary. ``allowed_tools`` is typed ``object`` because the
    wrapped derive owns the validation and fails closed on any non-list
    (including the absent-key ``None`` a caller reads off a config dict) --
    narrowing it here would just force casts at call sites for a check the
    derive already makes. Function-local import for the same boot-path reason
    as every other function here, though ``kas_permissions`` itself is a leaf
    that depends on nothing else in the package.
    """
    from pathlib import Path

    from kiro_crew.acp.kas_permissions import allowed_tools_to_permissions

    derived = allowed_tools_to_permissions(allowed_tools, agent_id=Path(agent_filename).stem)
    return derived if derived is not None else {"rules": []}


def _rule_label(rule: dict) -> str:
    scope = rule.get("match")
    return f"{rule['capability']}:{rule['effect']}" + (f" {scope}" if scope else "")


def narrowed_agent_permissions(
    derived: dict,
    inherited: object,
    agent_filename: str,
    *,
    audit_decision: Callable[[str, str, str], None] = lambda refs, outcome, reason: None,
) -> dict:
    """*derived* with the ``deny`` and ``ask`` rules of the authored block *inherited* first.

    *inherited* is read with the parser KAS's projection uses
    (``parse_user_permissions``), so a block it refuses whole on every session -- an
    unknown key, a capability KAS does not define -- yields no rule: none of its
    rules ever applied. A named policy bundle is left out with the ``allow`` rules
    beside it, so its ``deny`` and ``ask`` rules are carried. Duplicates are dropped, so a writer
    that runs over its own output does not grow the list.

    The block returned is one that same projection accepts, because a refused block
    loses every carried rule with it. When the derived allows would push it past a
    bound (the rule count, the patterns in one rule), the carried rules are returned
    alone: KAS re-derives the allows from ``allowedTools`` on every session, so only
    the narrowing has to be on disk.

    Every inherited rule this leaves out is a permission decision, so each is reported
    through *audit_decision* as ``(refs, "withheld", reason)``: a refused block, the
    inherited ``allow`` rules, and derived allows kept off disk by a bound.
    """
    from kiro_crew.acp.kas_permissions import parse_user_permissions, projection_accepts

    parsed = parse_user_permissions(
        inherited, agent_id=Path(agent_filename).stem, audit_decision=audit_decision
    )
    carried: list[dict] = []
    for rule in parsed or []:
        if rule["effect"] != "allow" and rule not in carried:
            carried.append(rule)
    derivable = derived["rules"]
    dropped = [r for r in parsed or [] if r["effect"] == "allow" and r not in derivable]
    if dropped:
        audit_decision(
            ", ".join(_rule_label(r) for r in dropped),
            "withheld",
            "an inherited allow; allows come from the filtered allowedTools alone",
        )
    if not carried:
        return derived
    combined = {"rules": [*carried, *derivable]}
    if projection_accepts(combined):
        return combined
    audit_decision(
        ", ".join(_rule_label(r) for r in derivable),
        "withheld",
        "kept off the spec file so the block stays within KAS's bounds; "
        "the session projection re-derives them from allowedTools",
    )
    return {"rules": carried}


def backend_delivers_spec_servers(backend: str) -> bool:
    """Whether *backend* runs the servers an agent spec declares.

    kiro-cli and KAS read the spec itself (``ACP_BACKENDS_SPEC_SERVERS_OFF_WIRE``); a
    backend with a mirror (``providers.mirrors.has_mirror``) is handed them in its
    ``session/new`` array, and a broker-only backend (pi) in its handoff file. Asked here
    so a caller above the boundary need not import the mirror registry.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_SPEC_SERVERS_OFF_WIRE as OFF_WIRE
    from kiro_crew.providers.mirrors import has_mirror
    from kiro_crew.providers.mirrors.registry import PROJECTIONS, ProjectionKind

    declared = PROJECTIONS.get(backend)
    in_handoff = declared is not None and declared.kind is ProjectionKind.BROKER_ONLY
    return backend in OFF_WIRE or has_mirror(backend) or in_handoff


def agent_spec_mcp_refs(
    agent: str, *, backends: Collection[str] | None = None
) -> tuple[bool, list[tuple[str, list[str], bool]]]:
    """Per selectable backend: which of *agent*'s ``@server`` refs resolve to nothing.

    The static half of the runtime detector in
    :mod:`kiro_crew.acp.mcp_ref_guard`, answering before a session exists rather
    than during one. ``kirocrew doctor`` is the consumer, and it reaches it here
    for the usual reason: the answer needs the agent spec AND each backend's spec
    projection, both of which live below the boundary, so a consumer assembling it
    itself would take three new ACP/providers edges the agent-sdk-boundary gate
    refuses. The RESOLVER is provider-neutral and needs no delegation --
    :mod:`kiro_crew.agent_sdk.mcp_refs` is importable directly.

    Returns ``(spec_found, [(backend, unresolved refs, backend has a mirror)])``,
    sorted by backend id. Plain data only, so no ACP type crosses the boundary,
    and ``has_mirror`` is the one bit of provenance the caller cannot recover from
    the refs alone: "no mirror registered" and "a mirror that dropped this ref"
    are different problems with different remedies.

    **It reads the mirror seam, and that bounds what it can claim.** The wire
    array comes from ``providers.mirrors.mirror_for`` -- the same seam
    ``AcpClient._resolve_session_mcp_servers`` composes from -- so a backend whose
    projection lives OUTSIDE that folder (an ``external`` declaration) reports
    refs here that its own projection may well carry. ``has_mirror`` is what lets
    the caller say which case it is instead of collapsing the two, and
    ``agent_sdk.backend_mcp_ability.ability_for`` is what says which kind it is.

    ``permission_surface_owned=True`` models the ordinary spawn: the claude mirror
    withholds its whole array when Crew did not author the session's native
    permission file, and that is a per-SESSION fact no static check can know.
    Passing ``False`` would report every ref as unresolved on the one backend
    whose projection actually works.

    *backends* narrows the rows to those ids, for a caller that asks about one
    backend: each row costs a full translation of the spec.

    Each row judges the spec a session on that backend runs
    (:func:`kiro_crew.acp.default_crew_servers.session_spec_on`, the one list of
    the spawns that add Crew's default servers to a custom agent), so a user's
    agent that relies on them is not reported for ``@kirocrew-core`` where its
    spawn gets them. KAS adds them, after the template's approved additions, in its
    own projected agent whatever the skill view does. kiro-cli adds them only in
    the skill view, so they count there only while a spawn would project one
    (:func:`kiro_crew.acp.skill_projection.next_spawn_projects_skill_view`:
    projection switched on and the view ceiling not reached); otherwise the spawn
    falls back to the authored agent and the spec as written is judged. A mirror in
    ``ACP_BACKENDS_DEFAULT_CREW_SERVERS_IN_ARRAY`` adds them, refs included, to the
    copy the array read here is built from, recording nothing, and its row judges
    that copy. Every other backend is judged on the spec as written. On kiro-cli and KAS a server the
    global settings ``mcp.json`` defines also counts, but only for a spec that
    states ``includeMcpJson: true`` (or ``useLegacyMcpJson: true``); a spec that
    states neither key, or false, is judged without that file.

    Blocking (reads the spec) and never raises: a backend whose projection cannot
    be resolved is omitted rather than reported wrongly. Function-local imports
    for the same boot-path reason as every other function here.
    """
    from kiro_crew.acp.default_crew_servers import session_spec_on
    from kiro_crew.acp.harness.pi import pi_spec_servers
    from kiro_crew.acp.mcp_ref_guard import drop_gate_withheld, drop_opted_out
    from kiro_crew.acp.session_mcp import agent_spec_snapshot
    from kiro_crew.acp_backends import ACP_BACKEND_PI, selectable_backend_values
    from kiro_crew.agent_sdk.mcp_json_reach import mcp_json_server_names
    from kiro_crew.agent_sdk.mcp_refs import unresolved_server_refs
    from kiro_crew.providers.mirrors import has_mirror, mirror_for

    spec = agent_spec_snapshot(agent)
    if not spec:
        return False, []
    rows: list[tuple[str, list[str], bool]] = []
    for backend in selectable_backend_values() if backends is None else backends:
        try:
            mirror = mirror_for(backend)
            wire: list = []
            if mirror is not None:
                params = mirror.session_params(agent, permission_surface_owned=True)
                raw = params.get("mcpServers")
                wire = list(raw) if isinstance(raw, list) else []
            elif backend == ACP_BACKEND_PI:
                wire = pi_spec_servers(agent)
            judged = session_spec_on(backend, agent, spec)
            # Same filters as the runtime detector, so doctor's per-backend rows and a
            # session's report agree on a gate-withheld or an excluded server.
            unresolved = drop_opted_out(
                judged,
                drop_gate_withheld(
                    unresolved_server_refs(
                        judged,
                        wire,
                        backend=backend,
                        mcp_json=mcp_json_server_names(spec, backend),
                    )
                ),
            )
        except Exception:
            continue
        rows.append((backend, unresolved, has_mirror(backend)))
    return True, sorted(rows)


def mirror_withheld_crew_refs(agent: str) -> frozenset[str]:
    """The ``@server`` refs of *agent* that a mirror leaves out by design.

    Crew's own identity-bound servers that the shared translation mounts (defined,
    granted, not muted or narrowed). A mirror that cannot hand them the session's
    identity withholds exactly those (``providers.mirrors.identity``), since mounted
    they would refuse every call; one that can (claude) mounts them, so it never
    reports one of these unresolved. Never raises: unreadable answers the empty set.
    """
    from kiro_crew.acp.session_mcp import session_mcp_projection
    from kiro_crew.providers.mirrors.identity import identity_bound_crew_servers

    try:
        projection = session_mcp_projection(agent)
        bound = identity_bound_crew_servers() - projection.restricted
    except Exception:
        return frozenset()
    return frozenset(f"@{e.get('name')}" for e in projection.servers if e.get("name") in bound)


def _with_default_crew_servers(agent: str, spec: dict[str, Any]) -> dict[str, Any]:
    """*spec* with Crew's default servers added, or *spec* itself when that cannot be read.

    The helper is handed the whole spec, ``allowedTools`` included, because a
    wildcard there keeps an app's server out as it does at a spawn. ``audit=False``:
    under a governance ceiling the helper withholds an entry that would
    auto-approve the added servers and records that in the security event log, a
    decision a spawn makes and a read-only diagnostic must not record. The helper
    also reads capability and app state from disk; a diagnostic that cannot read
    them judges the spec as written rather than failing.
    """
    from kiro_crew.acp.default_crew_servers import with_default_crew_servers

    try:
        return with_default_crew_servers(agent, spec, audit=False)
    except Exception:
        logger.debug("default Crew servers for %r could not be resolved", agent, exc_info=True)
        return spec


def spec_with_default_crew_servers(agent: str, spec: dict[str, Any]) -> dict[str, Any]:
    """*spec* with Crew's default servers added, for a read-only check; see :func:`_with_default_crew_servers`."""
    return _with_default_crew_servers(agent, spec)


def crew_added_server_entries(agent: str, spec: dict[str, Any]) -> tuple[dict[str, Any], Any]:
    """The entries Crew adds to custom agent *agent*'s *spec* at spawn, and its ``tools``.

    For the overlay rewrite, which wraps them as broker stubs under *agent*'s own
    identity: only :data:`~kiro_crew.acp.default_crew_servers.DEFAULT_CREW_SERVERS`
    entries that :func:`~kiro_crew.acp.default_crew_servers.crew_added_servers`
    reports for the spec as the KAS projection hands it, which are the only ones a
    session mounts from such a stub. Never raises: unreadable answers ``({}, None)``,
    and the session then starts them itself, as before.
    """
    from kiro_crew.acp.default_crew_servers import crew_added_servers, with_default_crew_servers

    try:
        session = with_default_crew_servers(agent, spec, audit=False, edition_ask_rules=True)
        names = crew_added_servers(agent, session)
        servers = session.get("mcpServers") or {}
        return {name: servers[name] for name in names}, session.get("tools")
    except Exception:
        logger.debug("Crew's added servers for %r could not be resolved", agent, exc_info=True)
        return {}, None


def kas_session_spec(agent: str, spec: dict[str, Any]) -> dict[str, Any]:
    """*agent*'s user-level *spec* as a KAS spawn hands it to the session.

    For a read-only check that must agree with the KAS spawn, such as whether the
    session lists any tool. Never raises: see
    :func:`kiro_crew.acp.default_crew_servers.session_spec_on`.
    """
    from kiro_crew.acp.default_crew_servers import session_spec_on
    from kiro_crew.acp_backends import ACP_BACKEND_KAS

    return session_spec_on(ACP_BACKEND_KAS, agent, spec)


def default_crew_servers_pass() -> AbstractContextManager[None]:
    """:func:`kiro_crew.acp.default_crew_servers.one_pass`, for a check that walks many agents."""
    from kiro_crew.acp.default_crew_servers import one_pass

    return one_pass()


def spec_withholds_server_whole(spec: Any, server: str) -> bool:
    """Whether *spec* excludes *server* whole; see :func:`kiro_crew.acp.default_crew_servers.withheld_whole`."""
    from kiro_crew.acp.default_crew_servers import withheld_whole

    return bool(withheld_whole(spec, [server]))


def spec_narrows_server_tools(spec: Any, server: str) -> bool:
    """Whether an exclusion or deny rule of *spec* may reach a tool of *server*; see
    :func:`kiro_crew.acp.default_crew_servers.narrowed_per_tool`."""
    from kiro_crew.acp.default_crew_servers import narrowed_per_tool

    return isinstance(spec, dict) and narrowed_per_tool(spec, server)


def kiro_cli_resolves() -> bool:
    """Does kiro-cli resolve, through the resolver ``_resolve_spawn_plan`` calls?

    ``_resolve_kiro_bin`` also enforces the executable-trust snapshot, so a
    binary that is present but fails that check raises rather than answering a
    path. That is a failed CHECK, not an absent install, so the exception is
    propagated for the caller to classify.
    """
    from kiro_crew.acp.client import _resolve_kiro_bin

    return bool(_resolve_kiro_bin())


def kas_engine_gap(help_text: str) -> str | None:
    """What ``acp --help`` *help_text* lacks for KAS, as one short clause, or ``None``.

    The one reading of that text: ``kirocrew doctor`` and the gateway's boot floor
    both call it. Two distinct gaps: the engine flag is absent entirely (a kiro-cli
    predating engine selection), or it is present without the KAS engine.
    """
    from kiro_crew.acp.kas_transport import KAS_RELAY_ENGINE, KAS_RELAY_ENGINE_FLAG

    if KAS_RELAY_ENGINE_FLAG not in help_text:
        return f"this kiro-cli has no {KAS_RELAY_ENGINE_FLAG} flag"
    if KAS_RELAY_ENGINE not in help_text:
        return f"this kiro-cli does not offer engine {KAS_RELAY_ENGINE}"
    return None


def kiro_cli_spawn_binary() -> str | None:
    """The kiro-cli a session spawn runs, or ``None`` when none resolves or trusts.

    The same resolver, with the same live environment and home defaults, as the
    Kiro CLI and KAS launch paths (``acp.client._resolve_kiro_bin``), including its
    executable-trust check. Blocking (stats). Never raises.
    """
    from kiro_crew.acp.client import _resolve_kiro_bin

    try:
        return _resolve_kiro_bin() or None
    except Exception:  # noqa: BLE001 - an untrusted or unreadable binary is unknown
        return None


def kas_engine_unsupported_reason() -> str | None:
    """Why the pinned kiro-cli cannot serve KAS, or ``None`` when it can or nobody knows.

    The same ``acp --help`` probe ``kirocrew doctor`` reports from. A reason comes
    back only for help text that RAN and lacks the engine. Every unknown — no pinned
    binary, a failed spawn — is ``None``, so a runtime gate built on this never moves
    a host off KAS on a verdict it could not establish.

    Blocking: one bounded spawn. Never raises.
    """
    return kas_engine_verdict()[1]


def kas_engine_verdict() -> tuple[bool | None, str | None]:
    """``(offers_kas, reason)`` from the pinned kiro-cli's ``acp --help``.

    ``offers_kas`` is ``True`` only for help text that RAN and names the engine,
    ``False`` with the gap as *reason* for help text that ran without it, and
    ``None`` for every unknown (no kiro-cli, a binary that fails the trust check, a
    failed spawn). The one probe behind :func:`kas_engine_unsupported_reason`, read
    by the gateway's KAS floor, which acts on a Kiro CLI pick only on ``True``.

    The binary probed is :func:`kiro_cli_spawn_binary`, the one a Kiro CLI or KAS
    session spawn runs. Probing anything else lets the verdict describe a binary no
    session uses: a kiro-cli reachable only through ``PATH`` was never probed while
    every session still ran it.

    Blocking: one bounded spawn. Never raises.
    """
    from kiro_crew import kiro_cli

    binary = kiro_cli_spawn_binary()
    if binary is None:
        return None, None
    pinned = _pinned_kiro_cli(binary)
    if pinned is not None:
        # The pinned path itself, never *binary*: a PATH symlink can resolve to
        # the pinned install for the check and to something else for the run.
        help_text = kiro_cli.kas_relay_help(pinned)
    else:
        # Reached only through PATH, so possibly agent-planted: the session runs
        # it inside the sandbox, and so does this probe.
        help_text = _sandboxed_acp_help(binary)
    if help_text is None:
        return None, None
    gap = kas_engine_gap(help_text)
    return gap is None, gap


def _pinned_kiro_cli(binary: str) -> str | None:
    """``kiro_cli.pin_kiro_cli``'s own install when *binary* is that file, else ``None``.

    Stats only; never raises.
    """
    from kiro_crew import kiro_cli

    try:
        pinned, _unpinned = kiro_cli.pin_kiro_cli()
        if pinned is not None and os.path.samefile(pinned, binary):
            return str(pinned)
    except (OSError, ValueError):
        pass
    return None


def _sandboxed_acp_help(binary: str) -> str | None:
    """``acp --help`` text for *binary*, run through the prerequisite probe runner.

    ``kiro_prerequisite_process._run_process`` runs it inside the operator's
    sandbox tier, under the process-group supervisor, with captured output
    bounded and the whole tree ended on timeout or when the probe exits. ``None``
    when the probe did not run cleanly (a refused sandbox, a nonzero exit, a
    timeout) or filled the capture bound, which the verdict reads as unknown.
    Every caller runs this off any event loop (a worker thread or a sync CLI
    entry); inside a running loop it reads as unknown rather than blocking it.
    Blocking: one bounded spawn. Never raises.
    """
    import asyncio

    from kiro_crew.kiro_cli import _KAS_HELP_PROBE_TIMEOUT_SECS
    from kiro_crew.kiro_prerequisite import _MAX_CAPTURED_OUTPUT, _run_process
    from kiro_crew.sandbox import configured_sandbox_mode, scrub_agent_subprocess_env

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        return None
    try:
        result = asyncio.run(
            _run_process(
                binary,
                ["acp", "--help"],
                # Scrubbed here as for a session spawn: on Windows the runner skips
                # the sandbox, so its own launcher scrub never runs.
                env=scrub_agent_subprocess_env(dict(os.environ)),
                timeout_secs=_KAS_HELP_PROBE_TIMEOUT_SECS,
                sandbox_mode=configured_sandbox_mode(),
                reap_survivors=True,
            )
        )
    except Exception:  # noqa: BLE001 - a failed spawn is unknown
        return None
    if not result.ok or len(result.output) >= _MAX_CAPTURED_OUTPUT:
        # A launcher failure exits before kiro-cli runs, and a capture at its
        # bound may have lost the flag: neither is evidence about the engine.
        return None
    return result.output


def kas_engine_start_binary() -> tuple[str | None, bool]:
    """``(binary, may_start)``: the kiro-cli whose v3 start verdict a KAS session needs.

    The binary a session spawn runs (:func:`kiro_cli_spawn_binary`), keyed as the
    data home's start record keys it: the pinned install's own path when it is that
    file, which may be started, as the plain help probe runs it. Any other binary
    is reached only through ``PATH`` and comes back as is with *may_start* false,
    because the start runs outside the sandbox. ``(None, False)`` when no trusted
    kiro-cli resolves. Also where a KAS runtime's refusal is recorded
    (``acp.kas_engine_refusal.remember_kas_engine_refusal``). Stats only; never raises.
    """
    binary = kiro_cli_spawn_binary()
    if binary is None:
        return None, False
    pinned = _pinned_kiro_cli(binary)
    if pinned is not None:
        return pinned, True
    return binary, False


def kas_engine_start_verdict(
    binary: str | None = None, *, start: bool = True, revalidate: bool = False
) -> tuple[bool | None, str | None]:
    """``(starts, reason)`` from one start of kiro-cli's v3 engine with stdin closed.

    kiro-cli lists v3 in ``acp --help`` on hosts where ``acp --agent-engine v3`` then
    exits with "V3 is currently not supported on this system.", so help text alone
    (:func:`kas_engine_verdict`) cannot tell those hosts apart. ``starts`` is
    ``False``, with the refusal as *reason*, when the start printed that refusal;
    ``True`` when it exited without it; ``None`` for every unknown (no pinned
    binary, a failed spawn, a start that never exited). Read by ``kirocrew doctor``. *binary*
    is the one :func:`kas_engine_verdict` probes when omitted
    (:func:`kas_engine_start_binary`); doctor passes the binary its help probe read.
    The start runs outside the sandbox, so only the pinned install is started. For
    a kiro-cli reached only through ``PATH`` the record alone is read, and with
    nothing recorded *start* answers ``True``: its help verdict stands until a KAS
    runtime meets the refusal at its own start, which the record then keeps.

    A verdict is kept in the data home per binary identity
    (``acp.kas_engine_refusal.recorded_start_verdict``), together with every refusal
    a KAS runtime met at its own start, so the engine is started once per kiro-cli
    install and the answer is read back in every later process. ``start=False``
    reads that record only and answers ``None`` where it holds nothing.

    *revalidate* makes a recorded refusal a hint, never proof, for a caller that
    would refuse a start on it (the LTS boot gate): the record is an ordinary
    sandbox-visible leaf an agent can write, and a refusal can pass once the host
    is fixed. A recorded ``False`` then runs ONE fresh bounded start, bypassing the
    in-process start cache, and the answer is the fresh one: the stale record is
    rewritten, so a refusal that does not reproduce answers ``True``. A kiro-cli
    reached only through ``PATH`` is never started, so there the record is no proof
    either and ``(True, None)`` stands. A fresh start that learns nothing answers
    ``None``. Any other record (``True``, or none) is read as without *revalidate*.

    Blocking: a stat and a small read, plus one bounded spawn when nothing is
    recorded and *start* allows it, or when *revalidate* finds a recorded refusal.
    Never raises.
    """
    from kiro_crew import kiro_cli
    from kiro_crew.acp.kas_engine_refusal import (
        KAS_ENGINE_REFUSED_REASON,
        is_kas_engine_refusal_output,
        recorded_start_verdict,
        remember_start_verdict,
    )
    from kiro_crew.acp.kas_transport import (
        KAS_RELAY_ENGINE,
        KAS_RELAY_ENGINE_FLAG,
        KAS_RELAY_SUBCMD,
    )

    try:
        may_start = True
        if binary is None:
            binary, may_start = kas_engine_start_binary()
        if binary is None:
            return None, None
        starts = recorded_start_verdict(binary)
        fresh = revalidate and starts is False
        if starts is None or fresh:
            if not start and not fresh:
                return None, None
            if not may_start:
                # Reached only through PATH, so possibly agent-planted: never
                # started unsandboxed. A refusal its sessions meet is recorded for it.
                return True, None
            if fresh:
                # A refusal this process cached is no fresher than the record.
                for key in [k for k in kiro_cli._kas_start_cache if k[0] == binary]:
                    kiro_cli._kas_start_cache.pop(key, None)
            output = kiro_cli.kas_relay_start_output(
                binary, (KAS_RELAY_SUBCMD, KAS_RELAY_ENGINE_FLAG, KAS_RELAY_ENGINE)
            )
            if output is None:
                return None, None
            starts = not is_kas_engine_refusal_output(output)
            remember_start_verdict(binary, starts)
    except Exception:  # noqa: BLE001 - an unanswerable probe is unknown, not an error
        return None, None
    return (True, None) if starts else (False, KAS_ENGINE_REFUSED_REASON)


def kas_start_was_refused(runtime: object) -> bool:
    """Whether *runtime*'s start died on kiro-cli's v3 refusal, for a retry loop to stop.

    The refusal is deterministic, so a respawn on the same KAS posture only
    reproduces it. Reads the runtime's pre-``initialize`` latch
    (``AcpRuntime.saw_kas_engine_refusal``), which also recorded the host verdict,
    so application code that holds a runtime (the companion spawn retry) asks here
    instead of importing the ACP layer. ``True`` only for a runtime that answers
    exactly ``True``, so a test double is never read as refused.
    """
    seen = getattr(runtime, "saw_kas_engine_refusal", None)
    return callable(seen) and seen() is True


def claude_components_resolve() -> tuple[bool, bool]:
    """``(adapter, claude_cli)`` -- the Claude backend's two halves, separately.

    ``_resolve_claude_acp_bin`` finds the ACP adapter Crew spawns;
    ``_resolve_claude_code_executable`` finds the Claude CLI handed to it as
    ``CLAUDE_CODE_EXECUTABLE``. The adapter's own SDK does not search PATH for
    that second binary, so having one without the other is a real, distinguishable
    half-install with a different remedy -- which is why this returns two answers
    rather than one conjunction.
    """
    from kiro_crew.acp.client import (
        _resolve_claude_acp_bin,
        _resolve_claude_code_executable,
    )

    adapter_argv, _searched_path = _resolve_claude_acp_bin()
    return bool(adapter_argv), bool(_resolve_claude_code_executable())


def claude_adapter_disk_version() -> str:
    """The installed claude-agent-acp's ``version`` from its package.json, or ``""``.

    Read from the npm manifest the spawn path reads, never by running the adapter:
    old releases do not know ``--version`` and start serving stdin instead, so a
    ``--version`` probe hangs. ``""`` when the adapter does not resolve or its
    manifest cannot be read (a wrapper script, an override naming another file).
    Blocking (small file reads).
    """
    from kiro_crew.acp.client import (
        _claude_adapter_installed_version,
        _resolve_claude_acp_bin,
    )

    adapter_argv, _searched_path = _resolve_claude_acp_bin()
    if not adapter_argv:
        return ""
    return _claude_adapter_installed_version(adapter_argv)


def claude_required_run_build() -> str:
    """The Claude Code build the installed claude-agent-acp ships, or ``""``.

    The build a required run is pinned to (``harness.claude.required_run_claude_code``):
    the SDK's native package of the exact version the adapter's manifest names.
    ``""`` when the adapter does not resolve or ships no such build. Blocking
    (small file reads).
    """
    from kiro_crew.acp.client import _resolve_claude_acp_bin
    from kiro_crew.acp.harness.claude import required_run_claude_code

    return required_run_claude_code(_resolve_claude_acp_bin()) or ""


def claude_adapter_version_is_below_floor(version: str) -> bool:
    """Whether a READABLE *version* is below the floor the installers pin to.

    An empty or unparseable version answers ``False``: not knowing the version is
    no evidence that it is old.
    """
    from kiro_crew.acp import client as _client

    if not _client._adapter_version_at_least(version, (0, 0, 0)):
        return False
    return not _client._adapter_version_at_least(
        version, _client.CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION
    )


def claude_adapter_cached_negative() -> bool:
    """Has the RUNNING gateway already resolved the adapter as absent?

    ``AcpClient`` resolves the adapter once per process and keeps the answer for
    the process's whole life (``_claude_acp_argv_cache``, set behind an
    ``_UNRESOLVED`` sentinel; only a found path whose file is gone is resolved
    again, by the spawn itself). A fresh resolve can therefore
    disagree with what a spawn will actually do, and the dangerous direction is
    exactly the one an operator walks into: a failed Claude session caches
    ``None``, they install the adapter the panel told them to install, and a fresh
    probe would report ``installed`` while every subsequent spawn still reuses the
    cached ``None`` and dies with ``AcpError``.

    So the cache is consulted, not bypassed. Reading it rather than INVALIDATING
    it is deliberate: invalidation would make a dashboard GET mutate a global on
    the spawn path, and the honest disclosure ("installed, restart to use it")
    costs the operator one restart while never promising something that then
    fails.

    Unresolved (no session has needed the adapter yet) is not a negative -- the
    next spawn will resolve fresh, so the fresh answer is the true one.
    """
    from kiro_crew.acp import client as _client

    cached = getattr(_client, "_claude_acp_argv_cache", None)
    if cached is None or cached is getattr(_client, "_UNRESOLVED", object()):
        return False
    try:
        argv, _searched = cached  # type: ignore[misc]
    except Exception:
        return False
    return not argv


def goose_side_home_supported() -> bool:
    """Whether a goose Side Chat session can be started on a goose home of its own.

    The read-only shape of a goose side or thread-reply session depends on it
    (``acp.harness.goose.side_home_supported``); off it the turn runs no tools.
    """
    from kiro_crew.acp.harness.goose import side_home_supported

    return side_home_supported()


def opencode_side_shadow_issue(env: Any, work_dir: str) -> str:
    """Why opencode Side Chat cannot confine its side turn, or ``""`` when it can.

    A plugin or custom tool that could replace a read-only built-in name runs
    without asking, so the side turn must not start. Function-local import keeps
    the ACP layer behind this driver (the agent-sdk-boundary gate refuses a new
    edge from application code).
    """
    from kiro_crew.acp.harness.opencode import opencode_side_shadow_issue as _impl

    return _impl(env, work_dir)


def claude_adapter_honours_session_options() -> bool:
    """Whether the installed claude-agent-acp is at or above the options floor.

    ``CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION`` is where the adapter is verified to
    spread ``_meta.claudeCode.options`` into the session, which the read-only
    shape of a Side Chat or thread-reply session depends on. The version is the
    adapter's package.json, or for a wrapper script what it reported at its latest
    handshake (``_claude_adapter_known_version``). A missing adapter, or one whose
    version is not known, answers False. The spawn's own cached
    resolution is read first, as :func:`claude_adapter_cached_negative` does.
    Blocking (resolves the adapter and reads its package.json); call it off the loop.
    """
    from kiro_crew.acp import client as _client
    from kiro_crew.acp.launch import resolution_gone

    resolution = _client._claude_acp_argv_cache
    if resolution is _client._UNRESOLVED or resolution_gone(resolution):
        resolution = _client._resolve_claude_acp_bin()
    argv = resolution[0] if isinstance(resolution, tuple) else None
    if not argv:
        return False
    version = _client._claude_adapter_known_version(argv)
    if _client._claude_adapter_honours_setting_sources(version):
        return True
    logger.warning(
        "claude-agent-acp %r is not verified to honour session options (needs %s or "
        "newer), so Side Chat and thread replies run without tools. Upgrade with "
        "'%s'.",
        _client._scrub_observed(version),
        ".".join(str(part) for part in _client.CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION),
        claude_adapter_install_command(),
    )
    return False


def codex_adapter_resolves() -> bool:
    """Whether the codex-acp adapter resolves to a runnable argv.

    ONE component, unlike claude's two: Crew hands the adapter the host's
    ``codex`` as ``CODEX_PATH`` when it is at least the version of the Codex
    codex-acp bundles, and the adapter runs that bundled Codex otherwise, so a
    missing host ``codex`` is not a half-install.
    """
    from kiro_crew.acp.client import _resolve_codex_acp_bin

    adapter_argv, _searched_path = _resolve_codex_acp_bin()
    return bool(adapter_argv)


def host_codex_resolves() -> bool:
    """Whether the host has a ``codex`` CLI, through the spawn's own lookup.

    For the install row only, which names it when the adapter is what is missing.
    It says nothing about which Codex a session runs: the spawn decides that against
    the adapter's bundled version (``acp/harness/codex.py``). Blocking (one bounded
    ``mise`` call and a PATH walk).
    """
    from kiro_crew.acp.harness.codex import _find_host_codex

    return bool(_find_host_codex())


def codex_adapter_disk_install() -> tuple[str, str]:
    """The codex-acp entry the spawn resolves, and its ``version`` from package.json.

    ``("", "")`` when the adapter does not resolve. The version is ``""`` when the
    manifest cannot be read. One resolution gives both values, so a caller never
    shows the path of one install beside the version of another. The version is
    read from the npm manifest, never by running the adapter: codex-acp takes no
    flags and serves stdin on any argv. Blocking (small file reads).
    """
    from kiro_crew.acp.client import CODEX_ACP_NPM_PKG, _resolve_codex_acp_bin
    from kiro_crew.acp.launch import _node_adapter_manifest_version

    adapter_argv, _searched_path = _resolve_codex_acp_bin()
    if not adapter_argv:
        return "", ""
    # The ladder puts the adapter entry last, after node when node wraps it. Only
    # the entry is read, because node's own directory can hold another global copy.
    entry = adapter_argv[-1]
    return entry, _node_adapter_manifest_version([entry], CODEX_ACP_NPM_PKG)


def codex_adapter_untested_version_notice(version: str) -> str:
    """The new-session notice for a codex-acp *version* outside the tested range.

    ``""`` inside the range, and for an empty or unparseable *version*: not knowing
    the version is no evidence that it is untested.
    """
    from kiro_crew.acp.client_turn_control import untested_version_issue
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX

    return untested_version_issue(ACP_BACKEND_CODEX, version)


def codex_adapter_cached_negative() -> bool:
    """Has the RUNNING gateway already resolved the codex adapter as absent?

    Same hazard and same resolution as :func:`claude_adapter_cached_negative`: the
    argv is resolved once per process behind an ``_UNRESOLVED`` sentinel and never
    invalidated, so a fresh probe reporting "installed" after an install would
    disagree with every spawn until a restart. Consulted, never invalidated -- a
    dashboard GET must not mutate a global on the spawn path.
    """
    from kiro_crew.acp import client as _client

    cached = getattr(_client, "_codex_acp_argv_cache", None)
    if cached is None or cached is getattr(_client, "_UNRESOLVED", object()):
        return False
    try:
        argv, _searched = cached  # type: ignore[misc]
    except Exception:
        return False
    return not argv


def codex_adapter_install_command() -> str:
    """``npm i -g <adapter package>@<tested major>``, the tested-range notice's command.

    A global install of the SCOPED package puts the UNSCOPED ``codex-acp`` binary
    on PATH, which is what the resolution ladder looks for -- so this command and
    that ladder agree by construction rather than by coincidence.
    """
    from kiro_crew.acp.client_turn_control import CODEX_ACP_TESTED_INSTALL

    return CODEX_ACP_TESTED_INSTALL


def self_served_resolves(backend: str) -> bool:
    """Whether *backend*'s own binary resolves on this host right now.

    ONE seam for every harness in ``ACP_BACKEND_LAUNCH``, not the adapters' two: for
    those harnesses the thing that resolves IS the thing that runs, so there is no
    second executable whose absence would be a different verdict -- which is what
    makes one function correct for all of them rather than three that read alike.
    """
    return bool(self_served_binary(backend))


def self_served_binary(backend: str) -> str | None:
    """The path *backend*'s own binary resolves to on this host right now, or None."""
    from kiro_crew.acp.client import _resolve_self_served_bin

    binary, _searched_path = _resolve_self_served_bin(backend)
    return binary


def antigravity_components_resolve() -> tuple[bool, bool]:
    """``(server, helper)`` for Google Antigravity's two-file distribution.

    The install probe must distinguish a complete archive from either half, so
    unlike a self-served binary this is not one conjunction. The fresh resolve
    does not replace the spawn cache: a probe after an install reports
    ``restart_required`` instead of changing what the running gateway will spawn.
    """
    from kiro_crew.acp.harness.antigravity import probe_antigravity_runtime

    resolution = probe_antigravity_runtime()
    return bool(resolution.server), bool(resolution.helper)


def antigravity_cached_negative() -> bool:
    """Whether the running process cached an incomplete Antigravity pair."""
    from kiro_crew.acp.harness.antigravity import antigravity_cached_resolution

    cached = antigravity_cached_resolution()
    return cached is not None and (not cached.server or not cached.helper)


def antigravity_install_hint() -> str:
    """The install steps for this host's archive, with the verified-version rule."""
    from kiro_crew.acp.harness.antigravity import antigravity_install_hint as _hint

    return _hint()


def self_served_cached_negative(backend: str) -> bool:
    """Has the RUNNING gateway already resolved *backend*'s binary as absent?

    Same hazard and same resolution as the adapter seams above: the path is resolved
    once per process and never invalidated, so a probe reporting "installed" after an
    install would disagree with every spawn until a restart. Consulted, never
    invalidated -- a dashboard GET must not mutate state on the spawn path.

    An absent key means this process has not looked yet, which is not a negative.
    """
    from kiro_crew.acp import client as _client

    caches = getattr(_client, "_self_served_bin_caches", None)
    if not isinstance(caches, dict) or backend not in caches:
        return False
    try:
        binary, _searched = caches[backend]
    except Exception:
        return False
    return not binary


def self_served_install_command(backend: str) -> str:
    """The harness's own installer, read from its launch record.

    Read rather than restated for the same reason the adapters' commands are imported
    from the spawn path: the command an operator is told to run and the binary the
    ladder searches for must not be able to drift apart.
    """
    from kiro_crew.agent_sdk.backends import launch_for

    return launch_for(backend).install_command


def self_served_wrong_version(backend: str) -> str | None:
    """The release *backend*'s binary would run, when it is not the one Crew verified.

    ``None`` when OpenCode's release cannot be read. ``""`` when the binary does not
    resolve, when Copilot CLI's release cannot be read, when the release is the
    verified one, and for every harness with no verified release. Copilot CLI
    has one release (``COPILOT_VERIFIED_VERSION``) and OpenCode one major line
    (``OPENCODE_TESTED_RELEASE``): a session on any other is refused at the start, so
    an install row that only looked for the binary would call a harness ready that
    refuses every chat. Read from the install's own manifest, never by running it.
    """
    from kiro_crew.agent_sdk.backends import (
        ACP_BACKEND_COPILOT,
        ACP_BACKEND_OPENCODE,
        COPILOT_VERIFIED_VERSION,
    )

    if backend not in (ACP_BACKEND_COPILOT, ACP_BACKEND_OPENCODE):
        return ""
    from kiro_crew.acp.client import _resolve_self_served_bin

    binary, _searched_path = _resolve_self_served_bin(backend)
    if not binary:
        return ""
    if backend == ACP_BACKEND_OPENCODE:
        from kiro_crew.acp.harness.opencode import opencode_wrong_major_version

        return opencode_wrong_major_version(binary)
    from kiro_crew.acp.harness.copilot import copilot_installed_version

    version = copilot_installed_version(binary)
    return version if version and version != COPILOT_VERIFIED_VERSION else ""


def self_served_verified_release(backend: str) -> str:
    """The release *backend* must be, named by its install row (Copilot or OpenCode)."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_OPENCODE, COPILOT_VERIFIED_VERSION

    if backend == ACP_BACKEND_OPENCODE:
        from kiro_crew.acp.harness.opencode import OPENCODE_TESTED_RELEASE

        return OPENCODE_TESTED_RELEASE
    return COPILOT_VERIFIED_VERSION


def strands_wrong_version() -> str:
    """The Strands CLI release installed when it is not the verified one, else ``""``.

    Read from the install's own manifest, never by running it. Blocking.
    """
    from kiro_crew.acp.client import _resolve_self_served_bin
    from kiro_crew.acp.harness.strands import strands_installed_version
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_STRANDS, STRANDS_VERIFIED_VERSION

    binary, _searched_path = _resolve_self_served_bin(ACP_BACKEND_STRANDS)
    version = strands_installed_version(binary) if binary else ""
    return version if version and version != STRANDS_VERIFIED_VERSION else ""


def strands_python_env_missing() -> tuple[str, str]:
    """``(component, command)`` when the Strands project's Python environment is absent.

    ``("", "")`` when it is ready. File reads only. The project directory is created
    on the way, owner-only, which is also what the first spawn would do. Blocking.
    """
    from kiro_crew.acp.harness.strands import (
        STRANDS_PYTHON_FLOOR,
        strands_project_dir,
        strands_python_env_issue,
        strands_python_setup_command,
        strands_venv_too_old,
    )

    try:
        project_dir = strands_project_dir()
    except Exception as exc:  # noqa: BLE001 -- the probe reports, it never raises
        return f"Strands project directory ({exc})", ""
    if not strands_python_env_issue(project_dir):
        return "", ""
    old = strands_venv_too_old(project_dir)
    if old is not None:
        # The setup command alone leaves the old environment in place.
        venv = os.path.join(project_dir, ".venv")
        need = ".".join(str(part) for part in STRANDS_PYTHON_FLOOR)
        return (
            f"Strands Python environment (Python {old[0]}.{old[1]} at {venv}; delete it and "
            f"create it again with Python {need} or newer)",
            strands_python_setup_command(project_dir),
        )
    return "Strands Python environment", strands_python_setup_command(project_dir)


def pi_components_resolve() -> tuple[bool, bool]:
    """``(adapter, pi_cli)`` -- the pi backend's two halves, separately.

    ``_resolve_pi_acp_bin`` finds the adapter Crew spawns; ``_resolve_pi_bin``
    finds the agent the adapter spawns, which Crew must ALSO resolve because its
    gate launcher execs it by absolute path. Two answers rather than one
    conjunction, for the reason the claude seam gives: the two halves are
    different half-installs with the same remedy but different diagnoses.
    """
    from kiro_crew.acp.client import _resolve_pi_acp_bin, _resolve_pi_bin

    adapter_argv, _searched = _resolve_pi_acp_bin()
    pi_bin, _searched_pi = _resolve_pi_bin()
    return bool(adapter_argv), bool(pi_bin)


def pi_too_old(adapter: bool = True) -> tuple[str, str, str, str]:
    """``(found, floor, command, steps)`` for a pi the launch would refuse, else four ``""``.

    The launch's own floor, manifest read and message; an unreadable release passes. Blocking.
    """
    from kiro_crew.acp import client as _client
    from kiro_crew.acp.harness.pi import pi_min_version

    pi_bin, _searched = _client._resolve_pi_bin()
    installed = _client._pi_installed_version(pi_bin) if pi_bin else None
    if not pi_bin or installed is None or installed[0] >= pi_min_version():
        return "", "", "", ""
    steps = _client._pi_version_issue(pi_bin, adapter=adapter)
    fix = ("", steps) if installed[1] != _client.PI_NPM_PKG else (_client.PI_INSTALL_COMMAND, "")
    return ".".join(map(str, installed[0])), ".".join(map(str, pi_min_version())), *fix


def pi_cached_negative() -> bool:
    """Has the RUNNING gateway already resolved either pi component as absent?

    Two caches, one answer: a cached miss on EITHER component means the next spawn
    fails regardless of what a fresh probe finds. Consulted, never invalidated, for
    the reason ``claude_adapter_cached_negative`` gives.
    """
    from kiro_crew.acp import client as _client

    unresolved = getattr(_client, "_UNRESOLVED", object())
    for name in ("_pi_acp_argv_cache", "_pi_bin_cache"):
        cached = getattr(_client, name, None)
        if cached is None or cached is unresolved:
            continue
        try:
            found, _searched = cached  # type: ignore[misc]
        except Exception:
            # A cache value that is not a (found, searched) pair is skipped.
            continue
        if not found:
            return True
    return False


def forget_cached_resolution(backend: str) -> None:
    """Drop what the RUNNING gateway cached about *backend*'s components resolving.

    The counterpart to the ``*_cached_negative`` seams above, and the reason those
    only ever READ. Their rule -- "a dashboard GET must not mutate a global on the
    spawn path" -- is about the VERB: a GET is replayable and unattributed, so a
    cache clear hidden inside one is a side effect nobody asked for. An owner-gated,
    audited POST is the request that did ask, so this function is consistent with
    those docstrings rather than a reversal of them.

    **Call this ON THE EVENT LOOP.** Not a style preference -- it is the whole of its
    thread safety. Every reader is loop-resident code with no ``await`` between its
    check and its read::

        if self.backend not in _self_served_bin_caches:
            _self_served_bin_caches[self.backend] = await asyncio.to_thread(...)
        binary, search_path = _self_served_bin_caches[self.backend]

        if _claude_acp_argv_cache is _UNRESOLVED:
            _claude_acp_argv_cache = await asyncio.to_thread(_resolve_claude_acp_bin)
        cached_claude_resolution = _claude_acp_argv_cache

    Those pairs are atomic with respect to other loop tasks precisely because nothing
    awaits between them. From a WORKER THREAD they are not: a pop landing inside the
    first pair raises ``KeyError`` in a session spawn, and a sentinel written inside
    the second makes ``isinstance(cached, tuple)`` false, so an installed adapter
    reports "not found". Both are reachable from a thread and neither is reachable
    from the loop.

    A resolution already in flight cannot undo this. The sentinel reset is what makes
    the NEXT spawn resolve; ``bump_resolution_generation`` is what stops an OLDER one
    from publishing over it. Every publish site captures the generation before it awaits
    and writes only if it is still current, so a resolve that began before the
    operator's install completes, uses its own answer for its own session, and does not
    stamp that stale miss back over the cleared cache.

    Silent for a backend with no cache of its own: kiro resolves per spawn and KAS
    shares its answer, so there is nothing of theirs to forget.
    """
    from kiro_crew.acp import client as _client

    unresolved = getattr(_client, "_UNRESOLVED", None)
    if unresolved is None:  # pragma: no cover - the sentinel is module-level
        return

    # FIRST, so a resolution that completes between here and the sentinel reset is
    # already fenced rather than racing the reset itself.
    _client.bump_resolution_generation(backend)

    from kiro_crew.agent_sdk.backends import (
        ACP_BACKEND_CLAUDE,
        ACP_BACKEND_CODEX,
        ACP_BACKEND_PI,
    )

    # One backend's caches, named rather than cleared wholesale: re-checking codex
    # must not make the next claude spawn re-resolve, or the button would cost work
    # on harnesses the operator did not ask about.
    sentinel_globals = {
        ACP_BACKEND_CLAUDE: ("_claude_acp_argv_cache",),
        ACP_BACKEND_CODEX: ("_codex_acp_argv_cache",),
        ACP_BACKEND_PI: ("_pi_acp_argv_cache", "_pi_bin_cache"),
    }.get(backend, ())
    for name in sentinel_globals:
        if hasattr(_client, name):
            setattr(_client, name, unresolved)

    from kiro_crew.agent_sdk.backends import ACP_BACKEND_ANTIGRAVITY

    if backend == ACP_BACKEND_ANTIGRAVITY:
        from kiro_crew.acp.harness.antigravity import forget_antigravity_resolution

        forget_antigravity_resolution()

    # The self-served harnesses share one dict keyed by backend, so forgetting one
    # is a key deletion and the others keep their answers.
    caches = getattr(_client, "_self_served_bin_caches", None)
    if isinstance(caches, dict):
        caches.pop(backend, None)


def pi_install_command() -> str:
    """The one command that installs both pi components, from the spawn path."""
    from kiro_crew.acp.client import PI_INSTALL_COMMAND

    return PI_INSTALL_COMMAND


def claude_adapter_min_version() -> str:
    """``CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION`` as ``x.y.z`` -- the floor the
    read-only Side Chat shape needs, read from the constant the check uses."""
    from kiro_crew.acp import client as _client

    return ".".join(str(part) for part in _client.CLAUDE_ACP_SETTING_SOURCES_MIN_VERSION)


def claude_adapter_install_command() -> str:
    """``npm i -g <adapter package>@<tested release>`` -- the adapter's remedy.

    The tested-range notice's own command, imported rather than restated, so the
    command before an install and the one after it cannot drift apart.
    """
    from kiro_crew.acp.client_claude_session import CLAUDE_ACP_TESTED_INSTALL

    return CLAUDE_ACP_TESTED_INSTALL


def _native_command_client_factory():
    """Resolve the direct ACP client at call time so gateway boot stays lazy."""
    from kiro_crew.acp.client import AcpClient

    return AcpClient


async def run_kiro_native_commands(
    commands: tuple[str, ...],
    *,
    work_dir: object,
    agent: str,
    session_key: str,
    timeout_seconds: float,
) -> tuple[str, list[dict]]:
    """Run a structured native-command batch and return only plain data.

    One timeout covers readiness and every command. No prompt is sent. ACP
    exceptions are translated here so no backend type crosses the SDK boundary.
    """
    import asyncio
    import contextlib

    from kiro_crew.acp.client import AcpAuthRequired, AcpError, AcpTimeoutError
    from kiro_crew.sandbox import configured_sandbox_mode
    from kiro_crew.startup_deadline import startup_deadline

    sandbox_mode = await asyncio.to_thread(configured_sandbox_mode)
    client = _native_command_client_factory()(
        work_dir=work_dir,
        agent=agent,
        sandbox_mode=sandbox_mode,
        session_key=session_key,
    )

    async def _run() -> list[dict]:
        await client.ensure_ready()
        results: list[dict] = []
        for command in commands:
            results.append(await client.command_result(command))
        return results

    try:
        # Not wait_for: a start this deadline cuts is a startup timeout.
        async with startup_deadline(timeout_seconds):
            return "ok", await _run()
    except AcpAuthRequired:
        return "kiro_auth_required", []
    except (asyncio.TimeoutError, AcpTimeoutError):
        return "connection_test_timeout", []
    except AcpError:
        return "agent_unreachable", []
    except Exception:
        return "connection_test_failed", []
    finally:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(client.shutdown(), timeout=10.0)


def context_provider_of(value: object) -> "ContextPromptProvider | None":
    """Admit real provider implementations, not mock/proxy-advertised attributes."""
    from typing import cast

    from kiro_crew.agent_sdk.context import ContextPromptProvider
    from kiro_crew.providers.base import LLMProvider

    if issubclass(type(value), LLMProvider):
        return cast(ContextPromptProvider, value)
    return None


def projected_session_mcp_servers(
    agent: str | None, *, work_dir: "str | Path | None" = None
) -> list[dict[str, Any]]:
    """Return the existing filtered session MCP projection as plain data.

    Blocking file reads remain the caller's off-loop responsibility. This does
    not authenticate callers or start servers; ordinary provider capability checks
    and authenticated transport still govern admission. Errors retain the
    underlying resolver's behavior.
    """
    from kiro_crew.acp.session_mcp import session_mcp_servers

    return session_mcp_servers(agent, work_dir=work_dir)


def inherits_default_resources(work_dir: str | Path | None) -> bool:
    """Whether a custom agent started in *work_dir* inherits kiro-cli's default resources.

    Global and workspace steering plus ``AGENTS.md``. The answer is the skill
    projection's, so Crew's own overlay on the native setting is not mistaken for
    the user opting out.
    """
    from kiro_crew.acp.skill_projection import (
        inherits_default_resources as projection_inherits_default_resources,
    )

    return projection_inherits_default_resources(work_dir)


def native_skill_view(
    spec: dict[str, Any], source: Path, agent_name: str, *, crew_home_id: str
) -> tuple[dict[str, Any] | None, bool, str | None]:
    """*spec*'s native skill view as a Kiro spawn runs it: ``(view, search, refusal)``.

    The skill projection's own transform (``project_agent_view``) for a spec read
    by its path, judged as the shared runtime mounts it (a per-session
    ``kirocrew-core`` element) and as if its workspace lends inherited skill trees.
    Plain data in, plain data out.
    """
    from kiro_crew.acp.skill_projection import project_agent_view

    return project_agent_view(
        spec,
        source,
        agent_name,
        crew_home_id=crew_home_id,
        inherits_skills=True,
        per_session_element=True,
    )


def skill_view_alias_census(agents_dir: "Path") -> dict[str, int]:
    """Count projected skill-view aliases as plain integers; reads, never writes.

    The keys are ``total``, ``leased``, ``foreign_home``, ``foreign_leased``,
    ``unreadable_leases`` and ``truncated``; their meaning is the projection
    module's, and so is the data-home identity the foreign split is judged
    against.
    """
    from kiro_crew.acp.skill_projection import census_projected_aliases

    return census_projected_aliases(agents_dir)


def skill_view_residue_census(agents_dir: "Path") -> dict[str, int]:
    """Count the projection's non-alias residue as plain integers; reads, never writes.

    The keys are ``sidecars``, ``orphan_sidecars``, ``alias_locks``,
    ``rewritten`` and ``truncated``; their meaning is the projection module's.
    """
    from kiro_crew.acp.skill_projection import census_projection_residue

    return census_projection_residue(agents_dir)


def skill_view_churning_env_keys(agents_dir: "Path") -> list[str]:
    """``<server>.<ENV_KEY>`` names whose value differs across one agent's aliases; reads only."""
    from kiro_crew.acp.skill_projection import census_churning_env_keys

    return census_churning_env_keys(agents_dir)


def drain_skill_view_aliases() -> int:
    """Best-effort drain of unused skill-view aliases this data home owns; never raises.

    Returns how many aliases were removed. What counts as unused is the
    projection module's rule.
    """
    from kiro_crew.acp.skill_projection import drain_stale_aliases

    return drain_stale_aliases()


def prune_skill_view_aliases_at_stop() -> int:
    """One bounded prune of the unused skill-view aliases this data home owns; never raises.

    For a gateway that is stopping, after its sessions ended. Returns how many
    aliases were removed.
    """
    from kiro_crew.acp.skill_projection import prune_stale_aliases_at_stop

    return prune_stale_aliases_at_stop()


def skill_view_source_agent(name: str) -> str | None:
    """The agent a skill-view name was built from; a plain agent name is itself.

    ``None`` when *name* is a view whose source nothing records, so the caller
    refuses it rather than guessing an agent. Which record answers is the
    projection module's rule. Blocking: it may read one sidecar.
    """
    from kiro_crew.acp.skill_projection import RetiredSkillView, source_agent_name

    try:
        return source_agent_name(name)
    except RetiredSkillView:
        return None


def skill_view_sidecar_dirs() -> tuple[str, str]:
    """``(metadata, leases)``: where this home keeps the projection's side files.

    Absolute paths under the Kiro Crew data home (never beside the aliases in
    the agents directory), for messages that point an operator at them; their
    contents stay the projection module's business.
    """
    from kiro_crew.acp.skill_projection import (
        _projection_lease_dir,
        _projection_metadata_dir,
    )

    return (str(_projection_metadata_dir()), str(_projection_lease_dir()))


def settings_default_model(agent_config: Any, backend: str) -> str:
    """The model a launch-model harness's own settings name, or ``""`` for ``auto``.

    Such a harness advertises no model list, so this is what its picker offers beside
    ``auto``: for Strands, ``agent.strands_provider`` + ``agent.strands_model`` as the
    ``provider/model`` id its launch would pass. A setting the launch would refuse
    offers nothing here; the session start names it. Never a kiro-cli id.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_STRANDS

    if backend == ACP_BACKEND_STRANDS:
        from kiro_crew.acp.harness.strands import strands_configured_model

        try:
            return strands_configured_model(
                str(getattr(agent_config, "strands_provider", "") or ""),
                str(getattr(agent_config, "strands_model", "") or ""),
            )
        except ValueError:
            return ""
    return ""
