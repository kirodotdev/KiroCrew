"""How Kiro Crew reaches KAS: kiro-cli's own ACP relay, not a private spawn.

kiro-cli exposes the KAS (Kiro Agent Server) engine through its ``acp``
subcommand -- ``--agent-engine v3`` selects it. The relay forwards ACP frames to
KAS in both directions, so Kiro Crew speaks ordinary ACP to a kiro-cli process
and never touches KAS's bundle or its Node runtime.

Who answers the engine's credential callback is a per-spawn choice:

- ``--auth-method cli`` makes kiro-cli resolve access tokens from its own
  credential store and consume the engine's ``_kiro/auth/getAccessToken``
  request itself. This is the default here, and the whole story for an operator
  who signs in with ``kiro-cli login``.
- ``--auth-method client`` makes kiro-cli leave the wire untouched: the same
  request travels upstream to the ACP client, i.e. to Crew. Crew takes this
  shape when its own vault (:mod:`kiro_crew.auth`, the sign-in that lives in the
  dashboard) holds an identity, and answers from
  :meth:`kiro_crew.auth.provider.KasAuthProvider.get_access_token_callback`. The
  refresh token never leaves Crew; the engine sees an access token and its
  expiry. The flag is passed unless the installed kiro-cli is known to be below
  :data:`kiro_crew.kiro_cli.KAS_AUTH_CLIENT_MIN_KIRO_CLI`; from that floor an
  omitted flag means ``cli``. Below the floor the Crew-owned spawn omits the
  flag, which those releases read as client-owned. An unknown version gets the
  flag, so a release that lacks the value stops at argument parse.

Crew does NOT locate kiro-cli's *extracted* KAS bundle and run it: that would
make Crew depend on kiro-cli's internal on-disk layout (a
``{data_dir}/kas/{version}-{hash}/node_modules/@kiro/agent/...`` path that
kiro-cli is free to change). The relay owns that layout.

The second route is Crew's OWN bundle (``agent.kas_bundle = true``,
:mod:`kiro_crew.acp.kas_bundle`): a pinned ``@kiro/agent`` build plus a Node
runtime that ``kirocrew kas install`` fetched from a sha256-pinned manifest and
laid down under Crew's data home, where Crew controls the layout. The harness
then spawns ``node --experimental-wasm-modules <acp-server.js> --transport=stdio
--auth=acp-callback --cloud-config-endpoint=<bff>`` itself. Crew supplies the
validated BFF endpoint for the sign-in stage. There is no ``--auth-method`` on this route:
the engine's ``_kiro/auth/getAccessToken`` reaches Crew, and Crew's vault is
the only credential (:func:`build_kas_bundle_argv`) unless the operator's
``agent.kas_api_key_sign_in`` has the engine sign in with ``KIRO_API_KEY``.

Frame parity between the two routes is measured, not assumed:
all forward methods Crew sends (``initialize``, ``session/new`` carrying
``_meta.kiro.customAgents``, ``session/set_mode``, ``session/prompt``,
``session/cancel``, ``session/load``, ``_kiro/session/delete``) behave
identically, and every reverse frame Crew consumes arrives unchanged --
``session/update`` (including the ``_meta.kiro`` display kinds
:mod:`kiro_crew.acp.kas_wire` matches on), ``session/request_permission``
round-trips, and the connection-level notifications. The relay additionally
advertises two extension methods the direct route does not, so its surface is a
superset. ``_kiro/auth/getAccessToken`` is the one frame whose presence depends
on the auth owner chosen above.

The two routes differ in who sandboxes the process, and Crew follows that per
spawn. KAS implements its own OS sandbox -- seatbelt on macOS, bubblewrap on
Linux -- selected by an ``--sandbox`` argument on its ACP server, and it wraps
each bash command rather than the agent process. Neither route passes that
argument (kiro-cli's ``spawn_kas_process`` builds exactly ``node
--experimental-wasm-modules <acp-server.js> --transport=stdio
--auth=acp-callback``), and KAS's sandbox factory returns its no-op backend for
an absent config, so the KAS server never sandboxes itself.

The relay process is kiro-cli, though, and kiro-cli starts its OWN internal
sandbox when its settings switch is on, before it spawns the KAS server as its
child -- the same layer the v2 engine runs under, and one that cannot nest
inside Crew's seatbelt on macOS (a relay spawned inside Crew's seatbelt exits
before ``initialize`` with ``sandbox initialization failed: Operation not
permitted``). So the relay route takes kiro-cli's delegation, and the bundle
route, with no kiro-cli in the chain, keeps Crew's seatbelt: the harness says
which route a spawn is (``SpawnPlan.kiro_cli_internal_sandbox``, set on macOS
while that sandbox is on) and ``ACP_BACKENDS_RELAY_INTERNAL_SANDBOX`` in
:mod:`kiro_crew.agent_sdk.backends` is what lets that statement move the
sandbox. On Windows the relay's KAS child was measured unconfined whatever the
switch says, so there the relay keeps the no-backend path.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.acp.kas_endpoints import resolve_cloud_config_endpoint

#: kiro-cli subcommand that speaks ACP on stdio.
KAS_RELAY_SUBCMD = "acp"

#: Engine selector. kiro-cli's ``acp`` defaults to ``v2`` (its own agent loop);
#: ``v3`` is the KAS engine. Stated explicitly rather than relying on a default,
#: because the default is kiro-cli's to change and a silent fall back to v2 would
#: look like KAS working while serving a different agent entirely.
KAS_RELAY_ENGINE_FLAG = "--agent-engine"
KAS_RELAY_ENGINE = "v3"

#: Auth owner flag. ``cli`` keeps token resolution inside the kiro-cli process,
#: which already holds that store's OIDC refresh token. ``client`` sends the
#: engine's ``_kiro/auth/getAccessToken`` request to the ACP client, and Crew
#: answers it from its own vault. An omitted flag is ``cli`` from
#: :data:`kiro_crew.kiro_cli.KAS_AUTH_CLIENT_MIN_KIRO_CLI` and ``client`` below
#: it, so a Crew-owned spawn names ``client`` unless the installed release is
#: known to be below that floor.
KAS_RELAY_AUTH_FLAG = "--auth-method"
KAS_RELAY_AUTH_OWNER = "cli"
KAS_RELAY_AUTH_CLIENT = "client"

#: The connection-level request the engine raises for a credential when Crew is
#: the auth owner. Covenant method name only; the response shape Crew returns is
#: :meth:`kiro_crew.auth.provider.KasAuthProvider.get_access_token_callback`.
METHOD_KAS_AUTH_GET_ACCESS_TOKEN = "_kiro/auth/getAccessToken"

#: JSON-RPC error code Crew answers the callback with when it holds no usable
#: credential or cannot refresh one. Measured against kiro-cli 2.21.0's relay
#: (isolated HOME, host answering every callback with this code): the engine
#: does not wedge -- ``initialize`` and ``session/new`` still complete, it
#: re-asks on each attempt, and ``session/prompt`` fails with its own
#: ``-32000`` "not signed in ... Please sign in and retry"
#: (``ModelRegistryUnauthenticatedError`` / ``TokenExpiredError``), which is
#: the auth-failure vocabulary the runtime already maps to a sign-in prompt.
KAS_AUTH_CALLBACK_ERROR_CODE = -32000


def build_kas_argv(
    kiro_bin: str, *, host_auth: bool = False, client_flag: bool = False
) -> list[str]:
    """argv for a KAS stdio session served by kiro-cli's ACP relay.

    ``host_auth=False`` (default) pins ``--auth-method cli``: kiro-cli owns the
    credential and Crew never sees the engine's token callback. *client_flag*
    has no effect on this branch.

    ``host_auth=True`` hands the engine's ``_kiro/auth/getAccessToken`` request
    to Crew, which answers from :mod:`kiro_crew.auth`. With *client_flag* set it
    renders ``--auth-method client``; without it the flag is omitted, which is
    client-owned only on releases below
    :data:`kiro_crew.kiro_cli.KAS_AUTH_CLIENT_MIN_KIRO_CLI`, so the caller
    clears it only for a release known to be below that floor. The caller decides
    both from the vault and the installed release (see
    ``AcpRuntime._resolve_spawn_plan``); this function only renders the choice.

    No ``--agent``: Crew binds its agent by sending ``_meta.kiro.customAgents``
    on ``session/new`` and then activating it with ``session/set_mode`` (see
    :mod:`kiro_crew.acp.kas_agents`), which the relay forwards. Passing an
    ``--agent`` here would name a kiro-cli mode instead, and the wire-injected
    agent is the one Crew's governance ceiling has actually filtered.

    No ``--model`` either: the model is chosen per session over the wire, so
    pinning one at process start would apply it to every session on this
    process.
    """
    if not kiro_bin:
        raise ValueError("kiro_bin must be a non-empty path to kiro-cli")
    argv = [
        kiro_bin,
        KAS_RELAY_SUBCMD,
        KAS_RELAY_ENGINE_FLAG,
        KAS_RELAY_ENGINE,
    ]
    if not host_auth:
        argv += [KAS_RELAY_AUTH_FLAG, KAS_RELAY_AUTH_OWNER]
    elif client_flag:
        argv += [KAS_RELAY_AUTH_FLAG, KAS_RELAY_AUTH_CLIENT]
    return argv


#: Node flag the engine needs: its tree-sitter and z3 dependencies ship as wasm
#: modules imported with ESM syntax, which Node still gates behind this flag.
KAS_BUNDLE_NODE_FLAG = "--experimental-wasm-modules"
#: The engine's own CLI: stdio transport, and the token asked of the ACP client.
KAS_BUNDLE_TRANSPORT_ARG = "--transport=stdio"
KAS_BUNDLE_AUTH_ARG = "--auth=acp-callback"
KAS_BUNDLE_CLOUD_CONFIG_FLAG = "--cloud-config-endpoint"


#: Preload that makes the engine's PowerShell write UTF-8 (#61190).
KAS_UTF8_SHELL_PRELOAD = Path(__file__).with_name("kas_utf8_shell.cjs")


def _utf8_shell_preload_args(*, windows: bool | None = None) -> list[str]:
    """``--require <preload>`` on Windows, where PowerShell 5.1 answers in the console page."""
    if not (platform_compat.IS_WINDOWS if windows is None else windows):
        return []
    return ["--require", str(KAS_UTF8_SHELL_PRELOAD)]


def build_kas_bundle_argv(
    node_bin: str, acp_server: str, *, environ: Mapping[str, str] | None = None
) -> list[str]:
    """argv for a KAS stdio session served by Crew's own installed bundle.

    Crew is the auth owner on this route -- there is no kiro-cli to hand the
    credential to; only ``agent.kas_api_key_sign_in`` (on by default) has the engine
    sign in with its own key (:mod:`kiro_crew.acp.kas_host_auth`). Without it the
    plan built from this argv carries
    ``host_auth=True`` unconditionally, and a vault with no identity surfaces as
    the engine's own "not signed in" prompt failure (the same vocabulary the
    runtime already maps to a sign-in prompt), never as a silent fallback to a
    credential store Crew does not own.

    No ``--agent`` and no ``--model``, for the reasons :func:`build_kas_argv`
    gives: both travel over the wire per session.
    """
    if not node_bin:
        raise ValueError("node_bin must be a non-empty path to a Node runtime")
    if not acp_server:
        raise ValueError("acp_server must be a non-empty path to the engine's acp-server.js")
    endpoint = resolve_cloud_config_endpoint(os.environ if environ is None else environ)
    return [
        node_bin,
        *_utf8_shell_preload_args(),
        KAS_BUNDLE_NODE_FLAG,
        acp_server,
        KAS_BUNDLE_TRANSPORT_ARG,
        KAS_BUNDLE_AUTH_ARG,
        f"{KAS_BUNDLE_CLOUD_CONFIG_FLAG}={endpoint}",
    ]
