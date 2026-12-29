"""How each agent backend signs in, declared once per harness.

Before this module every auth fact about a harness was an edit to a shared table
or an ``if`` chain in a host module: the credential floor spelled the token leaf,
the sandbox mask spelled the one leaf to leave readable, a membership set spelled
whether a host logout may retire a running child, and the panel spelled the
sign-in advice in thirteen locale files. Nothing in the tree was a per-harness
auth object, so a harness that brought its own sign-in was onboarded by touching
twenty-four files -- and the harness that shipped selectable first touched none
of them, which is how a live agent-readable OAuth token sat off the floor while
that harness was already selectable.

One declaration per harness, and the host layers PROJECT from it:

============================================  ================================
consumer                                      projection it reads
============================================  ================================
``security.paths`` credential floor           :func:`credential_leaves`,
                                              :func:`override_anchored_leaves`,
                                              :func:`home_override_env_vars`
``agent_sdk.tool_gate`` own-leaf exclusion    :data:`AGENT_AUTH_DECLARATIONS`
``agent_sdk.backends`` logout-recycle set     :func:`backends_retired_by_host_logout`
``acp`` auth-required message                 :func:`signed_out_message`
``doctor_checks.agents`` sign-in row          :func:`declaration_for`
``GET /api/acp-backends`` auth object         :func:`declaration_for`
============================================  ================================

The split is the security property, not a tidiness one. A driver declares WHAT IT
STORES; the host decides what is fenced. A driver that could edit the mask could
exclude its way out of it, so no field here names a path to leave open in general
-- ``adapter_own_leaves`` may only name a leaf this same declaration already put
ON the floor, and :meth:`AgentAuthDeclaration.__post_init__` refuses a
declaration that tries otherwise.

Why this module is stdlib-only
------------------------------
``security.paths`` reads this table while building the credential floor, and it
is imported very early -- which is precisely why it reads
:mod:`kiro_crew.identity_stores`, a stdlib-only leaf, rather than anything
heavier. This table has to sit on the same footing or the floor cannot read it
without closing an import cycle. So the only non-stdlib imports here are
:mod:`kiro_crew.agent_sdk.backends`, itself stdlib-only, for the backend ids, and
:mod:`kiro_crew.kiro_cli_bundle`, also stdlib-only, for the kiro-cli sign-in
command the remedy text names.
``test/test_agent_sdk_host_auth.py`` pins that: it walks this module's own
module-scope imports against an allowlist AND spawns a cold interpreter to
assert importing it pulls in no third-party module and none of
``kiro_crew.security``, ``kiro_crew.acp``, ``kiro_crew.config`` or
``kiro_crew.sandbox``.

Interactive login is the OPTIONAL half
--------------------------------------
A harness that brings its own sign-in -- Codex, Claude Code -- needs no in-product
login flow, and :class:`AgentInteractiveLogin` is how that absence stays visible.
It is a ``runtime_checkable`` protocol tested with ``isinstance``, never a
boolean field, so a driver that does not implement it is a shape the type system
can see rather than one that answers a flag and then no-ops.
"""

from __future__ import annotations

import os
import shlex
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Dict, FrozenSet, Mapping, Optional, Protocol, Tuple, runtime_checkable

from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_MISTRAL_VIBE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
    ACP_BACKEND_STRANDS,
    ACP_BACKENDS_KNOWN,
)
from kiro_crew.kiro_cli_bundle import (
    KIRO_CLI_LOGIN_COMMAND,
    powershell_single_quoted,
    spawn_login_command,
)

# ── Where a harness's entitlement comes from ──
# Named sources rather than a free string: the doctor row, the panel and the
# logout policy all branch on this, and a typo'd spelling would read as a
# harness nobody has an answer for instead of failing the parity test.

#: Signed in through the HOST's own identity store -- the one ``kiro-cli login``
#: writes. A logout there invalidates a running child, which is what makes
#: ``host_logout_retires_children`` true for these harnesses and only these.
ENTITLEMENT_HOST_IDENTITY_STORE = "host_identity_store"

#: Signed in through the harness's OWN credential file, which it writes and reads
#: itself. Kiro Crew never reads it and only ever checks that it exists.
ENTITLEMENT_OWN_CREDENTIAL_FILE = "own_credential_file"

#: Entitled by a key Kiro Crew holds in ITS OWN secret vault and hands to the
#: harness's process as an environment variable at spawn.
#:
#: The third source, and it is what lets a harness be enforced with NO carve-out in
#: :attr:`AgentAuthDeclaration.adapter_own_leaves`: the key never has to be readable
#: as a file inside the child's tree, so the credential leaves stay masked for the
#: whole process tree instead of being spared for it. Only usable by a harness that
#: (a) resolves a provider credential from its inherited environment and (b) keeps
#: that class of variable away from the shells it spawns itself -- both properties of
#: the harness, verified against it rather than assumed, which is why this is a
#: declared source and not a flag any driver may set.
ENTITLEMENT_HOST_VAULT = "host_vault"

# Three sources, because three are constructed. A harness whose entitlement arrives
# from the ambient cloud environment (an AWS profile, an instance role) rather than
# from a file it owns or from Crew's vault would add a fourth here, with its label,
# when it exists.

#: Entitlement source -> what to call it in front of an operator.
#:
#: The identifiers above are code, and doctor printed them raw: a triage row read
#: ``own_credential_file``, and the KAS token row went from "owned by kiro-cli" to
#: ``host_identity_store``. Snake_case internals in output a human is meant to read
#: is a regression whether or not the fact behind it is right, so the label lives
#: beside the identifier rather than being spelled at each print site.
ENTITLEMENT_LABELS: Dict[str, str] = {
    ENTITLEMENT_HOST_IDENTITY_STORE: "kiro-cli's own sign-in",
    ENTITLEMENT_OWN_CREDENTIAL_FILE: "the harness's own credential file",
    ENTITLEMENT_HOST_VAULT: "a key in Kiro Crew's secret vault",
}

ENTITLEMENT_SOURCES: FrozenSet[str] = frozenset(
    {
        ENTITLEMENT_HOST_IDENTITY_STORE,
        ENTITLEMENT_OWN_CREDENTIAL_FILE,
        ENTITLEMENT_HOST_VAULT,
    }
)


@dataclass(frozen=True)
class AgentAuthDeclaration:
    """Everything one harness's sign-in commits the host to.

    Frozen, and every field is either data or a plain string, so a consumer can
    read it from inside the credential floor's own construction without reaching
    a resolver, the config, or the filesystem.

    ``credential_leaves`` and ``adapter_own_leaves`` are HOME-RELATIVE and
    authored with POSIX ``/`` separators on every host, matching the floor's own
    spelling -- ``security.paths`` splits them and re-joins with
    ``os.path.join`` so the same declaration names the same file under Windows
    separators.
    """

    #: The harness id, as ``acp_backend`` spells it. ``""`` is kiro-cli.
    backend: str

    #: Credential leaves this harness STORES, home-relative. Spliced onto the
    #: read-gate floor, so an agent's file tools can never read one.
    #:
    #: Empty for a harness whose entitlement is the host identity store: those
    #: locations are the HOST's, declared by :mod:`kiro_crew.identity_stores`
    #: and fenced from there. A harness re-declaring them would give a driver a
    #: say over the host's own store.
    credential_leaves: Tuple[str, ...]

    #: Environment variables that relocate this harness's credential HOME.
    #:
    #: An override moves the real file out from under the ``$HOME``-rooted
    #: anchor, so the floor re-anchors every declared leaf under each of these
    #: as well. Naming them here is what makes a relocated token still fenced.
    home_override_env_vars: Tuple[str, ...]

    #: The leaf this harness's OWN child must still be able to read.
    #:
    #: The sandbox mask hides the whole credential floor from an enforced
    #: harness's child; without this the adapter cannot authenticate. MUST be a
    #: subset of :attr:`credential_leaves`: excluding a leaf the declaration
    #: never put on the floor is either a no-op or an attempt to open something
    #: the host fenced for another reason.
    #:
    #: ACCEPTED RISK, stated so a reader meets it here rather than deducing it. The
    #: leaf named is the harness's OWN provider credential, and the model already
    #: holds its USE-power through the harness: every turn it takes is already spent
    #: against that credential. What the exclusion adds is the possibility of
    #: EXFILTRATION -- a shell the model spawns inside the harness can read the file
    #: and send the secret somewhere. That is a real residual risk and it is carried
    #: knowingly, because the alternative is a harness that cannot sign in at all.
    #: Six harnesses carry it today -- codex, OpenCode, pi, goose, Copilot and
    #: Antigravity. For codex, OpenCode, pi and goose the maintainer weighed and
    #: accepted this exact trade rather than it being an oversight. Antigravity
    #: declares the same exclusion for its own token files, and the maintainer
    #: accepted it in review when the harness was added. What bounds it is the
    #: subset rule above: the exclusion can only re-open a file this same
    #: declaration put on the floor, so no harness can reach another harness's
    #: credential or anything the floor fences for a different reason.
    #:
    #: It is NOT the only shape an enforced harness can take. A harness declaring
    #: :data:`ENTITLEMENT_HOST_VAULT` is fed its key as an environment variable at
    #: spawn and declares ``()`` here, so its credential leaves stay masked for the
    #: whole process tree and the exfiltration path above does not exist for it. The
    #: DeepSeek Harness is the first enforced harness of that shape: it resolves a
    #: provider key from its inherited environment, and it scrubs every variable
    #: whose NAME matches ``/KEY|PASSWORD|SECRET|TOKEN/i`` before spawning any child
    #: of its own, so the key is invisible to the shells it runs. A harness that can
    #: be entitled that way must be, rather than carrying a carve-out it does not
    #: need.
    adapter_own_leaves: Tuple[str, ...]

    #: What an operator DOES to sign this harness in. Rendered as sent, through
    #: :func:`sign_in_remedy`, which names the kiro-cli command runnable here.
    #:
    #: States the ACTION and never the STATE, because most of the places it
    #: appears have taken no measurement: the backend panel shows it as a standing
    #: caveat, and the doctor row prints it under an explicit "not checked here".
    #: A sentence asserting "is not signed in" in those places tells an operator
    #: who IS signed in something false, which is how a standing line trains its
    #: reader to skip it. Where the host does have evidence, it uses
    #: :attr:`signed_out_message` instead.
    #:
    #: PROSE, not terminal output. The dashboard renders this as plain text in a
    #: div, so it must read as a sentence there: an em dash rather than the ``--``
    #: this codebase writes in comments, and no markdown backticks, both of which
    #: reach the reader literally one line below sibling copy that uses a real em
    #: dash. :attr:`signed_out_message` is under no such rule -- it goes to a
    #: terminal row and to the chat error card, which render both.
    #:
    #: Server-owned and untranslated by default. A translated per-harness string
    #: is a per-harness edit to thirteen locale files by construction, and an
    #: untranslated remedy that is correct beats a translated one nobody adds.
    #: Carries no ``{{productName}}`` placeholder for the same reason: the string
    #: must survive being handed to a renderer that does no interpolation. The
    #: dashboard translates one only where its catalog holds that exact English
    #: (``website/src/components/agentHarness/serverCopy.ts``).
    sign_in_remedy: str

    #: The message for a harness the host has EVIDENCE is signed out. Read through
    #: :func:`signed_out_message`, for the same command rewrite.
    #:
    #: Used only on that evidence -- the auth-required raise sites, which reach it
    #: because the harness's own stderr said so, and the doctor row for the host
    #: identity store, which is the one store this core can read. It may therefore
    #: assert the state, which is exactly what :attr:`sign_in_remedy` may not.
    signed_out_message: str

    #: Whether a HOST logout may retire this harness's already-running children.
    #:
    #: True only for a harness that resolves its tokens from the host identity
    #: store: retiring a child over a store it never reads would end a live turn
    #: for no reason, and NOT retiring one that does read it would keep serving
    #: turns on the previous account's credentials.
    host_logout_retires_children: bool

    #: Which of :data:`ENTITLEMENT_SOURCES` this harness's entitlement comes from.
    entitlement_source: str

    #: For each credential leaf, the spelling it takes UNDER an override root.
    #:
    #: Empty means the root stands in for the leaf's PARENT, so the leaf keeps only
    #: its final segment there -- ``CODEX_HOME`` moves ``.codex/auth.json`` to
    #: ``$CODEX_HOME/auth.json``. That is not the only shape an override has:
    #: ``XDG_DATA_HOME`` replaces the ``.local/share`` PREFIX of
    #: ``.local/share/opencode/auth.json``, so the relocated file keeps two
    #: segments and a floor anchored on the final one alone fences a path the
    #: harness never writes -- leaving the real relocated token readable.
    #:
    #: Which prefix an override replaces is knowledge the HARNESS has and the floor
    #: cannot infer, so it is declared here beside the variable that does the
    #: relocating. Same length as :attr:`credential_leaves` when given, and each
    #: entry must be a trailing slice of its leaf's own segments: a declaration may
    #: re-spell where its file lands, never name a different file.
    override_relative_leaves: Tuple[str, ...] = ()

    #: What a person types to sign in: the command to run in a terminal, then what to
    #: type inside it (``("pi", "/login")``). The panel shows it beside the remedy, so
    #: it is a command and never prose. Empty when no one command signs it in.
    sign_in_steps: Tuple[str, ...] = ()

    #: The phrase in this harness's OWN error text that means it cannot reach a
    #: model until the operator signs it in or configures a provider.
    #:
    #: Matched case-insensitively as a substring of a JSON-RPC error's ``data`` and
    #: ``message``. A match is the evidence :attr:`signed_out_message` needs, so the
    #: client shows that message and does not retry: a respawn meets the same
    #: missing configuration. The phrase is copied from a live capture of the
    #: harness, never guessed, because a phrase that also appears in a transient
    #: failure would turn a retryable error into a terminal one. Empty means the
    #: harness's signed-out answers are already read by the shared auth vocabulary
    #: (or have not been captured yet).
    signed_out_signature: str = ""

    # There is deliberately NO field for re-exposing a file the mask hides.
    #
    # A re-exposure is an EDIT to the mask, and the rule this class exists to
    # enforce is that a driver declares what it stores while the host decides what
    # is fenced -- a driver that could edit the mask could unmask itself. No
    # structural check can recover that: the one legitimate re-exposure in the tree
    # (``.aws/config``, which a Bedrock-backed adapter reads to find its
    # ``credential_process``) and the worst illegitimate one (``.ssh/id_rsa``) are
    # both files under a directory the mask hides, so "must sit under something
    # masked" admits them equally. The host keeps that table in
    # :mod:`kiro_crew.agent_sdk.tool_gate`, where adding an entry is a change to a
    # security control and reads like one.

    def __post_init__(self) -> None:
        """Refuse a declaration the host cannot honour.

        Raising at import time is the point. Every consumer here is a security
        control reading this table during its own construction, so a malformed
        declaration must stop the process rather than reach a floor that quietly
        fences less than the author believed.
        """
        if self.entitlement_source not in ENTITLEMENT_SOURCES:
            raise ValueError(
                f"{self.backend!r} declares unknown entitlement source "
                f"{self.entitlement_source!r}; known: {sorted(ENTITLEMENT_SOURCES)}"
            )
        if not self.sign_in_remedy.strip():
            raise ValueError(f"{self.backend!r} declares no sign-in remedy")
        if not self.signed_out_message.strip():
            raise ValueError(f"{self.backend!r} declares no signed-out message")
        if self.signed_out_signature and not self.signed_out_signature.strip():
            # A blank phrase is a substring of every error, so it would make every
            # failure of this harness terminal and hide its real cause.
            raise ValueError(f"{self.backend!r} declares a blank signed-out signature")
        stray = tuple(
            leaf for leaf in self.adapter_own_leaves if leaf not in self.credential_leaves
        )
        if stray:
            raise ValueError(
                f"{self.backend!r} would exclude {stray!r} from the credential mask, but "
                "does not declare it as a credential leaf: a driver may only ask the mask "
                "to spare a leaf its own declaration put on the floor"
            )
        if self.override_relative_leaves:
            if len(self.override_relative_leaves) != len(self.credential_leaves):
                raise ValueError(
                    f"{self.backend!r} declares {len(self.override_relative_leaves)} "
                    f"override spelling(s) for {len(self.credential_leaves)} credential "
                    "leaf/leaves: the two are positional, so a partial list would "
                    "anchor the wrong file"
                )
            for leaf, relative in zip(self.credential_leaves, self.override_relative_leaves):
                # Parsed as POSIX rather than split on a literal separator: these
                # specs are authored with ``/`` on every host, and the floor's own
                # reader treats them the same way, so the comparison here has to be
                # the one that runs on Windows too.
                segments = PurePosixPath(relative).parts
                if not segments:
                    raise ValueError(
                        f"{self.backend!r} declares an empty override spelling for {leaf!r}"
                    )
                leaf_segments = PurePosixPath(leaf).parts
                if leaf_segments[-len(segments) :] != segments:
                    raise ValueError(
                        f"{self.backend!r} would anchor {leaf!r} as {relative!r} under its "
                        "override root, which is not a trailing slice of the leaf: a "
                        "declaration may re-spell where its own file lands, not name "
                        "another file"
                    )
        if self.host_logout_retires_children and (
            self.entitlement_source != ENTITLEMENT_HOST_IDENTITY_STORE
        ):
            raise ValueError(
                f"{self.backend!r} would be retired by a host logout while resolving its "
                f"entitlement from {self.entitlement_source!r}: a logout says nothing about "
                "a store the harness never reads"
            )
        if (
            self.entitlement_source == ENTITLEMENT_HOST_IDENTITY_STORE
            and not self.host_logout_retires_children
        ):
            # The reverse direction is refused too. A harness that resolves its
            # tokens from the host store but is NOT retired when that store changes
            # account keeps serving turns on the previous account's credentials,
            # which is the exact failure the recycle set exists to prevent.
            raise ValueError(
                f"{self.backend!r} resolves its entitlement from the host identity store "
                "but would survive a host logout: a child on that store must be retired "
                "when the store starts naming a different account"
            )


#: The fail-closed answer for a harness this build cannot name.
#:
#: Declares nothing, fences nothing, and is NOT retired by a host logout -- an
#: unknown harness must not have a live turn ended over a store there is no
#: evidence it reads. The remedy is generic because a specific one would be a
#: guess, and a wrong sign-in instruction costs an operator more than a vague one.
UNKNOWN_AGENT_AUTH = AgentAuthDeclaration(
    backend="",
    credential_leaves=(),
    home_override_env_vars=(),
    adapter_own_leaves=(),
    sign_in_remedy=(
        "No sign-in instruction is recorded for this agent backend. Complete the "
        "harness's own sign-in, then start a new chat."
    ),
    signed_out_message=(
        "This agent backend is not signed in, and Kiro Crew has no sign-in "
        "instruction recorded for it. Complete the harness's own sign-in, then "
        "start a new chat."
    ),
    host_logout_retires_children=False,
    entitlement_source=ENTITLEMENT_OWN_CREDENTIAL_FILE,
)


#: Where a dashboard user finds the terminal a harness's own sign-in runs in. It
#: follows the sentence naming "a terminal on the gateway host". Conditional on
#: purpose: the Terminal panel is owner-only, absent from first-run setup, and off
#: when a security policy (``boot.allow_terminal``) or ``dashboard.terminal.enabled``
#: turns it off.
HOST_TERMINAL_NOTE = (
    "After setup, the gateway owner can open such a terminal from the dashboard's "
    "Terminal panel, where that panel is on."
)


#: kiro-cli's action, and its signed-out statement, kept separate for the reason on
#: the two fields. The statement is the string the auth-required path raises: that
#: path reaches it on the harness's own stderr evidence. Both end at sending again:
#: signing in again keeps the chat, so its next message succeeds.
#:
#: Each names :data:`KIRO_CLI_LOGIN_COMMAND`, the form that works for a kiro-cli
#: on the user's ``PATH``. :func:`sign_in_remedy` and :func:`signed_out_message`
#: swap it for the absolute-path form when the spawn runs a copy the user's shell
#: does not find, such as the desktop app's bundled one.
_KIRO_REMEDY = f"Run {KIRO_CLI_LOGIN_COMMAND} in your terminal, then send your message again."
_KIRO_SIGNED_OUT = (
    f"kiro-cli is not logged in. Run `{KIRO_CLI_LOGIN_COMMAND}` in your terminal, then "
    "send your message again."
)
# Choosing KAS means Kiro Crew's own engine and sign-in (``acp/kas_route.py``): the
# Kiro sign-in card is the remedy, never kiro-cli. :func:`sign_in_remedy` and
# :func:`signed_out_message` name the engine in front of it once a spawn has run.
# Plain prose (no backticks, no "--") in the remedy: the panel renders it as text.
# The path names the Kiro account tab, which holds the card on every harness.
_KAS_CARD = "Settings → Kiro account"
_KAS_REMEDY = f"Sign in from {_KAS_CARD}, then send your message again."
_KAS_SIGNED_OUT = f"Not signed in to Kiro. Sign in from {_KAS_CARD}, then send your message again."
#: A sign-in that could not be renewed now and was not refused: no sign-in needed.
KAS_SIGN_IN_NOT_RENEWED = (
    "Couldn't renew your Kiro sign-in. You don't need to sign in again. Try again in a "
    "minute. If it keeps happening, check your network."
)


def renewal_failure(organization_blocked: bool) -> tuple[str, str]:
    """The text and the error tag of a renewal that failed without a refusal.

    *organization_blocked* is that renewal's own answer, never an older one's: the rule
    wins over "try again in a minute", since waiting changes nothing.
    """
    from kiro_crew.auth.organization_block import ORGANIZATION_BLOCKED_TEXT

    if organization_blocked:
        return ORGANIZATION_BLOCKED_TEXT, "organization_blocked"
    return KAS_SIGN_IN_NOT_RENEWED, "sign_in_not_renewed"


#: The same sign-in as a terminal names it: the command first, because a host
#: reached by ssh may have no browser to open the dashboard in.
KAS_TERMINAL_SIGN_IN = f"Sign in with `kirocrew kas login` (or in the dashboard: {_KAS_CARD})"


#: Every harness this build knows, and how it signs in. Table order is projection
#: order, so the floor, the mask and the panel all read the harnesses in one order.
#:
#: ``test/test_agent_sdk_host_auth.py`` fails when a member of
#: ``ACP_BACKENDS_KNOWN`` is missing here. That is the parity gate: a harness
#: becomes selectable by joining that set, and joining it without an auth answer
#: is exactly how a live OAuth token stayed off the credential floor once already.
AGENT_AUTH_DECLARATIONS: Tuple[AgentAuthDeclaration, ...] = (
    AgentAuthDeclaration(
        backend=ACP_BACKEND_KIRO,
        # None of its own. kiro-cli signs in to the HOST identity store, whose
        # locations ``identity_stores.IDENTITY_STORE_ROOTS`` declares and splices
        # onto the floor itself -- eight directories across three platforms, plus
        # their WAL/SHM/journal sidecars. Re-declaring them here would hand a
        # driver a say over the host's own store.
        credential_leaves=(),
        home_override_env_vars=(),
        adapter_own_leaves=(),
        sign_in_remedy=_KIRO_REMEDY,
        signed_out_message=_KIRO_SIGNED_OUT,
        host_logout_retires_children=True,
        entitlement_source=ENTITLEMENT_HOST_IDENTITY_STORE,
    ),
    AgentAuthDeclaration(
        backend=ACP_BACKEND_KAS,
        # Crew's own engine (``acp/kas_route.py``) draws its access token from
        # Crew (``ACP_BACKENDS_HOST_AUTH_CALLBACK``). It stores nothing of its own
        # and IS retired by a host logout: a recycle is harmless, since the
        # replacement re-reads the vault, so the answer stays conservative. Its
        # messages name the Kiro sign-in alone.
        credential_leaves=(),
        home_override_env_vars=(),
        adapter_own_leaves=(),
        sign_in_remedy=_KAS_REMEDY,
        signed_out_message=_KAS_SIGNED_OUT,
        host_logout_retires_children=True,
        entitlement_source=ENTITLEMENT_HOST_IDENTITY_STORE,
    ),
    AgentAuthDeclaration(
        backend=ACP_BACKEND_STRANDS,
        # The Strands CLI stores no credential of its own: its config keeps provider
        # settings and strips every key name (``normalizeStoredProviderEnvironment``
        # deletes the ``PROVIDER_CREDENTIAL_KEYS``). A key reaches it from the process
        # environment, which Crew fills from its own vault (``agent.strands_env``). The
        # sandbox masks ``~/.aws``, so Bedrock needs a mapped Bedrock API key too.
        credential_leaves=(),
        home_override_env_vars=(),
        # Nothing spared: the routing is ``VERIFIED_GATE_EXTENSION`` (enforced), so the
        # mask denies the child the whole floor. The vault keys never enter a launch
        # environment: they reach the gate module through a one-time owner-only file
        # (``acp/harness/strands_keys.py``), which it loads into its own runtime
        # environment, removes, and withholds from every shell and code child the
        # agent runs; the worker then goes non-dumpable -- proved per spawn by its
        # load marker (agent-host-contract.md, "No provider key is in any launch
        # environment").
        adapter_own_leaves=(),
        sign_in_remedy=(
            "The Strands harness reaches its model with the provider settings Kiro Crew "
            "holds for it. Pick a provider and save what it needs under Settings → "
            "Agent Harness → Strands → Model provider, which keeps each key in "
            "Settings → Secrets. For Bedrock, that is AWS_BEARER_TOKEN_BEDROCK and "
            "AWS_REGION: the harness runs sandboxed without ~/.aws or the host's AWS "
            "environment."
        ),
        signed_out_message=(
            "The Strands harness has no model credential. Pick a provider and save its "
            "key under Settings > Agent Harness > Strands > Model provider, which keeps "
            "it in Settings > Secrets (for Bedrock, `AWS_BEARER_TOKEN_BEDROCK` and "
            "`AWS_REGION`), then start a new chat."
        ),
        # Its credential is not the host's: a kiro-cli logout cannot bear on it.
        host_logout_retires_children=False,
        entitlement_source=ENTITLEMENT_HOST_VAULT,
    ),
    AgentAuthDeclaration(
        backend=ACP_BACKEND_CODEX,
        credential_leaves=(".codex/auth.json",),
        home_override_env_vars=("CODEX_HOME",),
        # The one leaf the mask must spare: the adapter authenticates ITSELF, so a
        # mask that took its own token away would fail every session at start with
        # an opaque authentication error. The asymmetry is safe -- the read gate
        # still refuses that leaf to the AGENT's file tools, so the two controls
        # cover different readers rather than cancelling each other.
        adapter_own_leaves=(".codex/auth.json",),
        sign_in_steps=("codex login",),
        sign_in_remedy=(
            "Codex is a separate tool that signs in on its own — complete its "
            "sign-in, or name a model provider in ~/.codex/config.toml "
            "(CODEX_HOME moves that folder), in a terminal on the gateway host. "
            f"{HOST_TERMINAL_NOTE} Neither is checked here: the adapter reads them."
        ),
        signed_out_message=(
            "Codex is not signed in. In a terminal on the gateway host, complete "
            "Codex's own sign-in, or name a model provider in ~/.codex/config.toml "
            "(CODEX_HOME moves that folder), then resume this chat. If that file "
            "already names Amazon Bedrock, check its AWS credentials instead. "
            f"{HOST_TERMINAL_NOTE}"
        ),
        # Excluded deliberately: it signs in through its own credentials file, so
        # a ``kiro-cli logout`` says nothing about whether a running codex session
        # is still authenticated.
        host_logout_retires_children=False,
        entitlement_source=ENTITLEMENT_OWN_CREDENTIAL_FILE,
        # codex-acp with no sign-in and no model provider answers ``session/new``
        # with -32000 ``Authentication required``, and gives the same answer when
        # its AWS credentials do not load, so the message above names both.
        signed_out_signature="Authentication required",
    ),
    AgentAuthDeclaration(
        backend=ACP_BACKEND_CLAUDE,
        credential_leaves=(".claude/.credentials.json",),
        home_override_env_vars=("CLAUDE_CONFIG_DIR", "CLAUDE_HOME"),
        # Nothing excluded from the mask, because no mask is applied: this harness
        # is outside ``tool_gate.ENFORCED_ROUTINGS``, so
        # ``adapter_hidden_credential_dirs`` returns empty for it and there is
        # nothing to carve an exception out of. Declaring an exclusion anyway would
        # be an assertion about a control that never runs.
        adapter_own_leaves=(),
        sign_in_steps=("claude",),
        sign_in_remedy=(
            "Claude Code is a separate app you sign into yourself — run claude in "
            "a terminal on the gateway host and complete its sign-in. "
            f"{HOST_TERMINAL_NOTE} It is not checked here."
        ),
        signed_out_message=(
            "Claude Code is not signed in. Run `claude` in a terminal on the gateway "
            f"host and complete its sign-in, then start a new chat. {HOST_TERMINAL_NOTE}"
        ),
        host_logout_retires_children=False,
        entitlement_source=ENTITLEMENT_OWN_CREDENTIAL_FILE,
    ),
    AgentAuthDeclaration(
        backend=ACP_BACKEND_OPENCODE,
        # Verified on disk rather than read off documentation: run with
        # ``XDG_DATA_HOME`` pointed at a scratch tree, the harness prints its own
        # credential path and creates the tree there.
        credential_leaves=(".local/share/opencode/auth.json",),
        # Only the DATA home. The harness also honours ``XDG_CONFIG_HOME``, and that
        # one is deliberately absent: config is not the credential store, and
        # anchoring a token on it would fence a file that holds no token while
        # leaving the real one behind.
        home_override_env_vars=("XDG_DATA_HOME",),
        # ``XDG_DATA_HOME`` replaces ``.local/share``, not the token's parent, so the
        # relocated file keeps both remaining segments.
        override_relative_leaves=("opencode/auth.json",),
        # The one leaf the mask must spare: this harness is enforced, so the mask
        # denies it the whole credential floor, and its adapter authenticates ITSELF
        # from this file. The read gate still refuses the same leaf to the AGENT's
        # file tools, so the two controls cover different readers.
        adapter_own_leaves=(".local/share/opencode/auth.json",),
        # States the ACTION only, and asserts no state, because for this harness
        # there may be no state to assert: a model served locally on the operator's
        # own machine needs no sign-in at all.
        sign_in_steps=("opencode auth login",),
        sign_in_remedy=(
            "OpenCode signs in on its own — run opencode auth login in a terminal "
            f"on the gateway host to reach a hosted model. {HOST_TERMINAL_NOTE} "
            "A model served locally on this machine needs "
            "no sign-in: name it in the project's opencode.json instead. Neither is "
            "checked here: the harness reads them."
        ),
        signed_out_message=(
            "OpenCode has no model provider it can use: none is signed in, or its "
            "key was refused. Run `opencode auth login` in a terminal on "
            "the gateway host and complete its sign-in, or name a locally served "
            "model in the project's opencode.json, then start a new chat. "
            f"{HOST_TERMINAL_NOTE}"
        ),
        # Excluded deliberately: it signs in through its own credential file, so a
        # ``kiro-cli logout`` says nothing about whether a running opencode session
        # is still authenticated.
        host_logout_retires_children=False,
        entitlement_source=ENTITLEMENT_OWN_CREDENTIAL_FILE,
        # opencode 1.19.1, driven live against a provider that answers 401, drops
        # the status and answers ``session/prompt`` with -32603 ``Internal error:
        # Incorrect API key provided.`` (data ``errorName: "APIError"``, which it
        # also uses for other provider faults). The phrase is the OpenAI-style
        # provider's own, relayed verbatim; a provider worded otherwise keeps the
        # raw text. A signed-out host gives no error at all: opencode starts on its
        # own hosted model instead, which the start-time model check refuses
        # (``acp/no_model_provider.py``).
        signed_out_signature="Incorrect API key provided",
    ),
    AgentAuthDeclaration(
        backend=ACP_BACKEND_GOOSE,
        # Verified on disk rather than read off documentation: the harness's own
        # ``goose info`` reports its config directory, and pointed at a scratch
        # ``XDG_CONFIG_HOME`` it reports and populates the tree there. This leaf is
        # the FILE-BASED half of a two-store design: the harness keeps provider
        # secrets in the OS keyring by default and writes this file instead when
        # ``GOOSE_DISABLE_KEYRING`` selects file storage, which the harness itself
        # describes as plain text. The keyring half is fenced by the OS rather than
        # by a path, so a floor can only name this one -- which is the half an
        # agent's file tools could otherwise read. On Windows goose keeps the same
        # file in ``%APPDATA%\Block\goose\config`` instead (its ``etcetera`` app
        # strategy, which reads no XDG variable there; read from goose's source,
        # not measured on a Windows host), so that folder's default under the home
        # is the second leaf.
        credential_leaves=(
            ".config/goose/secrets.yaml",
            "AppData/Roaming/Block/goose/config/secrets.yaml",
        ),
        # Only the CONFIG home, because on this harness that IS where the secret
        # store lives -- the inverse of the opencode declaration above, whose token
        # sits under the data home and whose config home is therefore deliberately
        # absent. The data and state homes are excluded here for that same reason:
        # they hold this harness's session database and logs, and anchoring a
        # credential on them would fence files that carry no secret. ``APPDATA`` is
        # the Windows config home. Each leaf is anchored under both variables, so
        # each also gains one target under the other platform's root that goose
        # never writes; a fence on an empty path refuses nothing anyone reads.
        home_override_env_vars=("XDG_CONFIG_HOME", "APPDATA"),
        # ``XDG_CONFIG_HOME`` replaces ``.config`` and ``APPDATA`` replaces
        # ``AppData/Roaming``, not the leaf's parent, so each relocated file keeps
        # the segments after its root.
        override_relative_leaves=("goose/secrets.yaml", "Block/goose/config/secrets.yaml"),
        # The one leaf the mask must spare: this harness is enforced, so the mask
        # denies it the whole credential floor, and it resolves its own provider
        # secret from this file. The read gate still refuses the same leaf to the
        # AGENT's file tools, so the two controls cover different readers. The
        # Windows leaf is not spared: a goose session is refused on native Windows,
        # where no OS sandbox applies the mask (``agent_sdk.tool_gate``).
        adapter_own_leaves=(".config/goose/secrets.yaml",),
        # Action only, and no state, because for this harness there may be no state
        # to assert: a model served locally on the operator's own machine needs no
        # provider secret at all.
        sign_in_steps=("goose configure",),
        sign_in_remedy=(
            "goose signs in on its own — run goose configure in a terminal on the "
            "gateway host to name a provider and store its key. "
            f"{HOST_TERMINAL_NOTE} A model served locally on this machine "
            "needs no key: name it as the provider instead. Neither is checked here: "
            "the harness reads them."
        ),
        # Names the keyring case because it is the one ``goose configure`` alone
        # cannot fix. goose keeps keys in the OS keyring by default, and the
        # sandboxed child cannot reach the session bus it lives behind (measured:
        # ``busctl --user`` inside Crew's sandbox answers "Permission denied"). goose
        # 1.52.0, driven live with no reachable bus, logs "Keyring unavailable. Using file
        # storage for secrets.", reads only ``secrets.yaml``, and answers
        # ``session/prompt`` with -32000 ``Authentication required``. With the key
        # in ``secrets.yaml`` instead, the same run reaches its provider.
        signed_out_message=(
            "goose has no provider it can use here: none is configured, or its key "
            "is in the system keyring, which Kiro Crew's sandbox cannot open. Run "
            "`GOOSE_DISABLE_KEYRING=true goose configure` in a terminal on the gateway "
            "host so the key is saved to goose's secrets.yaml, or configure a locally "
            f"served model, then start a new chat. {HOST_TERMINAL_NOTE}"
        ),
        # Excluded deliberately: it resolves its own provider secret, so a
        # ``kiro-cli logout`` says nothing about whether a running goose session can
        # still reach its model.
        host_logout_retires_children=False,
        entitlement_source=ENTITLEMENT_OWN_CREDENTIAL_FILE,
        # goose 1.64.0, driven live with no provider configured, answers
        # ``session/new`` with -32603 and ``Failed to resolve provider and model:
        # Configuration value not found: GOOSE_PROVIDER`` (1.50.1 and 1.52.0 say
        # ``Failed to resolve provider:``). No session opens, so no retry can help
        # until ``goose configure`` has run.
        signed_out_signature="Failed to resolve provider",
    ),
    AgentAuthDeclaration(
        backend=ACP_BACKEND_PI,
        # Verified on disk rather than read off documentation: a key written into
        # ``auth.json`` under a scratch ``PI_CODING_AGENT_DIR`` is what
        # ``pi auth check --credentials`` reports back, and the same probe against
        # the default directory reports the provider absent. API keys and OAuth
        # tokens for every provider share this one file.
        credential_leaves=(".pi/agent/auth.json",),
        # The variable relocates pi's WHOLE agent directory -- settings, models,
        # sessions and this file together -- so it stands in for the leaf's parent
        # and the default override spelling (final segment) is the right one.
        home_override_env_vars=("PI_CODING_AGENT_DIR",),
        # The one leaf the mask must spare: this harness is enforced, so the mask
        # denies its child the whole credential floor, and pi authenticates ITSELF
        # from this file. The read gate still refuses the same leaf to the agent's
        # file tools.
        adapter_own_leaves=(".pi/agent/auth.json",),
        # Action only, no state: a model served locally on the operator's own
        # machine needs no sign-in, only a provider entry.
        sign_in_steps=("pi", "/login"),
        sign_in_remedy=(
            "Pi signs in on its own — run pi in a terminal on the gateway host and use "
            f"its /login command to reach a hosted model. {HOST_TERMINAL_NOTE} "
            "A model served locally on this machine needs no "
            "sign-in: name it in pi's models.json instead. Neither is checked here: "
            "the harness reads them."
        ),
        signed_out_message=(
            "Pi is not signed in. Run `pi` in a terminal on the gateway host and "
            "complete `/login`, or name a locally served model in "
            f"`~/.pi/agent/models.json`, then start a new chat. {HOST_TERMINAL_NOTE}"
        ),
        # Excluded deliberately: it signs in through its own credential file, so a
        # ``kiro-cli logout`` says nothing about whether a running pi session is
        # still authenticated.
        host_logout_retires_children=False,
        entitlement_source=ENTITLEMENT_OWN_CREDENTIAL_FILE,
        # pi-acp 0.0.34, driven live with an empty pi home, answers ``session/new``
        # with -32000 ``Authentication required: Configure an API key or log in
        # with an OAuth provider.`` It raises that same text when pi lists no
        # model or reports a 401/403, so no respawn helps until the operator signs
        # in. The phrase is pi-acp's own, not the SDK's generic prefix, so no other
        # harness's auth answer matches it.
        signed_out_signature="Configure an API key or log in with an OAuth provider",
    ),
    AgentAuthDeclaration(
        backend=ACP_BACKEND_DEEPSEEK,
        # The harness's ACP layer authenticates NOTHING: its ``initialize`` result
        # advertises no auth methods and its ``authenticate`` returns immediate
        # success. The secret it needs is a PROVIDER key, resolved inside the harness
        # from its own store, so these are the leaves that store is made of.
        #
        # Verified on disk rather than read off documentation: run with ``DSH_HOME``
        # pointed at a scratch tree, the harness creates its home there and its own
        # credential provider names ``<home>/.credentials.yaml`` as the file it
        # writes and ``<home>/.env`` as the read-only fallback it also resolves keys
        # from. The fallback is on the floor beside the writable file because a key
        # is a key wherever the harness reads it: fencing only the file it writes
        # would leave the same secret readable one path over.
        credential_leaves=(".dsh/.credentials.yaml", ".dsh/.env"),
        # One variable relocates the whole home, which is what makes it the override
        # that matters here.
        home_override_env_vars=("DSH_HOME",),
        # Stated rather than left empty. ``DSH_HOME`` stands in for the leaves' own
        # parent, so each keeps only its final segment there, and that happens to be
        # what an empty tuple would have anchored. Spelling it out is the point: the
        # floor re-anchors by the spelling declared here, and a reader checking
        # whether the right file is fenced under an override should not have to
        # re-derive which prefix this variable replaces.
        override_relative_leaves=(".credentials.yaml", ".env"),
        # NOTHING excluded, and for this harness that is a positive choice rather than
        # the absence of one. Its routing is ``VERIFIED_GATE_EXTENSION``, inside
        # ``tool_gate.ENFORCED_ROUTINGS``, so ``adapter_hidden_credential_dirs``
        # denies its child the whole read-gate floor -- both leaves above included --
        # and an enforced harness that needs a FILE to authenticate has to carve one
        # back out. This one does not need a file: its own credential layering resolves
        # a provider key from the INHERITED PROCESS ENVIRONMENT first, above both files
        # (verified against the installed harness: ``dsh-credentials-local`` documents
        # inherited environment > ``$DSH_HOME/.credentials.yaml`` > ``<cwd>/.env`` >
        # ``$DSH_HOME/.env``, and a credential reference IS an environment-variable
        # name). So Crew hands it the key from its own vault instead
        # (``agent.deepseek_env`` -> ``acp/client.py``) and both leaves stay masked for
        # the WHOLE process tree.
        #
        # That is what closes the residual every other enforced harness carries. A
        # carve-out removes the leaf for the whole sandboxed tree, and this harness
        # ships a ``bash`` tool, so a command it runs could read its own provider key
        # out of the spared file; the gate sees that command, but the read itself is
        # one ``open()`` and the sensitive-path matcher is not the enforcement point.
        # Feeding the key through the environment removes the file from the equation:
        # the harness scrubs every inherited variable whose name matches
        # ``/KEY|PASSWORD|SECRET|TOKEN/i`` before spawning ANY child of its own
        # (``dsh-subprocess``'s ``scrubbedParentEnv``, used by both its bash and its
        # terminal tools), and Crew REFUSES to inject a name outside that class for
        # exactly that reason.
        #
        # One residual remains, named rather than closed, and MEASURED rather than
        # argued. In the confined mode Crew pins, the harness runs each tool command
        # inside its own per-call Landlock domain (``landlock-run``), and Landlock
        # scopes ptrace-class access to a process's own domain or its children -- so
        # ``cat /proc/<harness pid>/environ`` from the model's shell answers
        # ``Permission denied`` (observed live, same uid, under Crew's sandbox wrap:
        # every ancestor from the harness process up to the gateway refused, the
        # gateway's own environ never carried the key, and ``env`` in the shell counted
        # zero copies). What stands between the shell and the harness's environ is
        # that per-call sandbox, and the harness's ``danger-full-access`` mode drops
        # it -- so that mode is where the residual lives (not driven here: the
        # harness refuses to compose that mode with this profile's defaults, so its
        # read was not observed either way). Escalating to that mode is itself a
        # ``session/request_permission`` this routing's gate sees, so the exposure is
        # two gated steps rather than one ungated read.
        adapter_own_leaves=(),
        # States the ACTION only, and asserts no state, because for this harness
        # there may be no state to assert: a provider route pointed at a model served
        # on the operator's own machine needs no key at all.
        sign_in_remedy=(
            "DeepSeek Harness reaches a hosted model with a provider key Kiro Crew "
            "holds for it. Save the key under Settings → Agent Harness → DeepSeek "
            "Harness → Provider key, which keeps it in Settings → Secrets. A model "
            "served locally on this machine needs no key: point a provider route at "
            "it instead. Another provider route's key is mapped in agent.deepseek_env "
            "under the name that route reads."
        ),
        signed_out_message=(
            "DeepSeek Harness has no provider key. Save one under Settings > Agent "
            "Harness > DeepSeek Harness > Provider key, which keeps it in Settings > "
            "Secrets, or point a provider route at a model served locally on this "
            "machine, then start a new chat."
        ),
        # Excluded deliberately, and for this harness the reason is stronger than a
        # separate store: there is no host credential on the wire at all, so a
        # ``kiro-cli logout`` cannot bear on whether a running session still works.
        # The vault this harness draws on is Crew's SECRET vault, which a kiro-cli
        # logout does not touch either.
        host_logout_retires_children=False,
        entitlement_source=ENTITLEMENT_HOST_VAULT,
        # dsh 0.1.5-rc.3, driven live with no key in its environment and an empty
        # ``DSH_HOME``, opens the session and then answers the first
        # ``session/prompt`` with -32603 ``... no API key for provider route
        # "deepseek-official"; store DEEPSEEK_API_KEY ...``.
        signed_out_signature="no API key for provider route",
    ),
    AgentAuthDeclaration(
        backend=ACP_BACKEND_COPILOT,
        # Copilot CLI resolves its GitHub credential in this order (its own
        # authentication reference): ``COPILOT_GITHUB_TOKEN``, ``GH_TOKEN``,
        # ``GITHUB_TOKEN``, the OS keychain under the service ``copilot-cli``, a
        # PLAINTEXT ``config.json`` in its home when no keychain is reachable (which
        # is the case inside Crew's sandbox, with no session bus), and last the
        # GitHub CLI's own token. The plaintext file is the one leaf this harness
        # itself STORES that a path can name, so it is the one on the floor; the
        # keychain is fenced by the OS, and the GitHub CLI's store is that tool's.
        credential_leaves=(".copilot/config.json",),
        # ``COPILOT_HOME`` relocates the whole home (``copilot help environment``:
        # "defaults to $HOME/.copilot"), so it stands in for the leaf's parent and
        # the relocated file keeps only its final segment.
        home_override_env_vars=("COPILOT_HOME",),
        override_relative_leaves=("config.json",),
        # The one leaf the mask must spare: this harness is enforced
        # (``Routing.SESSION_CONFIG``), so the mask denies its child the whole
        # credential floor, and the same file carries its settings and, without a
        # keychain, its own token. The read gate still refuses the leaf to the
        # AGENT's file tools, so the two controls cover different readers.
        adapter_own_leaves=(".copilot/config.json",),
        # Action only, and no state: a provider of the operator's own
        # (``COPILOT_PROVIDER_BASE_URL``) needs no GitHub sign-in at all.
        sign_in_steps=("copilot login",),
        sign_in_remedy=(
            "GitHub Copilot CLI signs in on its own — run copilot login in a "
            "terminal on the gateway host, or sign the GitHub CLI in there with gh "
            f"auth login, which Copilot CLI falls back to. {HOST_TERMINAL_NOTE} "
            "A model provider of your own "
            "(COPILOT_PROVIDER_BASE_URL) needs no GitHub sign-in."
        ),
        signed_out_message=(
            "GitHub Copilot CLI is not signed in. Run `copilot login` in a terminal "
            "on the gateway host (or `gh auth login`, which Copilot CLI falls back "
            f"to), then start a new chat. {HOST_TERMINAL_NOTE}"
        ),
        # Excluded deliberately: it signs in with a GitHub credential of its own, so a
        # ``kiro-cli logout`` says nothing about whether a running session can still
        # reach its model.
        host_logout_retires_children=False,
        entitlement_source=ENTITLEMENT_OWN_CREDENTIAL_FILE,
        # Copilot CLI 1.0.100, driven live with an empty home (no stored token and no
        # GitHub CLI to fall back to), answers ``session/new`` with -32000
        # ``Authentication required`` and creates no session.
        signed_out_signature="Authentication required",
    ),
    AgentAuthDeclaration(
        backend=ACP_BACKEND_MIMOCODE,
        # Verified on disk rather than read off documentation: a
        # ``mimo providers login --provider xiaomi`` run against a scratch home wrote
        # this file (mode 600) holding a platform API key, and nothing under
        # ``.config``, ``.cache`` or ``.local/state``.
        credential_leaves=(".local/share/mimocode/auth.json",),
        # ``XDG_DATA_HOME`` is the one override declared. The harness's other
        # relocation, ``MIMOCODE_HOME``, moves the file to
        # ``$MIMOCODE_HOME/data/auth.json`` -- a spelling no single override suffix
        # can share with this one -- so the launch refuses a session whose
        # environment sets it (``acp.harness.mimocode``) instead of leaving the relocated
        # token outside the floor.
        home_override_env_vars=("XDG_DATA_HOME",),
        # ``XDG_DATA_HOME`` replaces ``.local/share``, so the file keeps two segments.
        override_relative_leaves=("mimocode/auth.json",),
        # The harness authenticates ITSELF from this file, so the mask spares it to
        # its own child, as for opencode. A vault-fed key (the DeepSeek shape) is
        # reachable through ``MIMOCODE_AUTH_CONTENT``, which the harness withholds
        # from the children it spawns; until that is wired, the carve-out stands.
        adapter_own_leaves=(".local/share/mimocode/auth.json",),
        # Action only, no state: a provider configured in the project's
        # mimocode.json may need no sign-in at all.
        sign_in_steps=("mimo providers login",),
        sign_in_remedy=(
            "MiMo Code signs in on its own — run mimo providers login in a terminal "
            "on the gateway host to reach a hosted model, or name a provider in the "
            f"project's mimocode.json. {HOST_TERMINAL_NOTE} Neither is checked here: "
            "the harness reads them."
        ),
        signed_out_message=(
            "MiMo Code is not signed in. Run `mimo providers login` in a terminal on "
            "the gateway host and complete its sign-in, or name a provider in the "
            f"project's mimocode.json, then start a new chat. {HOST_TERMINAL_NOTE}"
        ),
        # Excluded deliberately: it signs in through its own credential file, so a
        # ``kiro-cli logout`` says nothing about whether a running mimocode session is
        # still authenticated.
        host_logout_retires_children=False,
        entitlement_source=ENTITLEMENT_OWN_CREDENTIAL_FILE,
    ),
    AgentAuthDeclaration(
        backend=ACP_BACKEND_ANTIGRAVITY,
        # The standalone ACP runtime owns authentication and keeps both consumer
        # and Gemini Enterprise tokens under its private profile. On macOS it also
        # mirrors them into the login keychain under the ``antigravity-acp`` and
        # ``antigravity-acp-business`` accounts; the file forms are the readable
        # leaves that belong on Crew's credential floor. Its 1.4.4 settings loader
        # states that ``settings.json`` holds only ``auth.type`` and
        # ``gcp.project``/``gcp.location``; credentials are never written there.
        # API-key auth reads ``GEMINI_API_KEY`` from the launch environment.
        credential_leaves=(
            ".gemini/antigravity-acp/acp_token.json",
            ".gemini/antigravity-acp/acp_business_token.json",
        ),
        home_override_env_vars=("GEMINI_HOME",),
        override_relative_leaves=(
            "antigravity-acp/acp_token.json",
            "antigravity-acp/acp_business_token.json",
        ),
        # This runtime authenticates itself from those files, so its child is the
        # same trust carve-out as the other enforced FILE-authenticated harnesses.
        adapter_own_leaves=(
            ".gemini/antigravity-acp/acp_token.json",
            ".gemini/antigravity-acp/acp_business_token.json",
        ),
        sign_in_remedy=(
            "Google Antigravity ACP signs in on its own. In a terminal on the gateway "
            "host, set auth.type to oauth-personal in "
            "$GEMINI_HOME/antigravity-acp/settings.json and start a new chat; the "
            f"runtime opens Google sign-in in the browser. {HOST_TERMINAL_NOTE} Kiro "
            "Crew verifies Google Antigravity ACP 1.4.4 and 1.5.2 only and refuses other "
            "versions."
        ),
        signed_out_message=(
            "Google Antigravity ACP is not signed in. In a terminal on the gateway host, "
            "set auth.type to `oauth-personal` in "
            "`~/.gemini/antigravity-acp/settings.json`, then start a new chat to open "
            f"Google sign-in. {HOST_TERMINAL_NOTE}"
        ),
        signed_out_signature="No authentication method selected",
        host_logout_retires_children=False,
        entitlement_source=ENTITLEMENT_OWN_CREDENTIAL_FILE,
    ),
    AgentAuthDeclaration(
        backend=ACP_BACKEND_MISTRAL_VIBE,
        # Two credential stores, one per auth mechanism. API-key mode (vibe
        # <= 3.0.x default, ``vibe setup`` with a key): the key persists in
        # ``~/.vibe/.env`` and env vars take precedence. OIDC mode (mistral-vibe
        # >= 3.1 deprecates the old vibe tokens; ``auth_mechanism.json`` says
        # ``oidc``): the token bundle lives in the OS keyring
        # (``ai.mistral.vibe.oidc`` / ``cli-oidc:v1:tokens``) or, when no keyring
        # backend exists, in the file store ``~/.vibe/oidc_tokens.json`` -- the
        # same file the harness seeds from the keyring before a sandboxed spawn
        # (``acp/harness/_vibe_oidc_handoff.py``), because Crew's sandbox masks
        # the session D-Bus and a child cannot reach Secret Service.
        credential_leaves=(".vibe/.env", ".vibe/oidc_tokens.json"),
        # ``VIBE_HOME`` relocates the whole vibe home, credentials included.
        home_override_env_vars=("VIBE_HOME",),
        # The leaves the mask must spare. The routing is now
        # ``VERIFIED_SEEDED_SETTINGS`` (inside ``tool_gate.ENFORCED_ROUTINGS``), so
        # ``adapter_hidden_credential_dirs`` hides the whole floor from the child
        # unless this names the leaf the harness authenticates with. Vibe CAN also
        # resolve ``MISTRAL_API_KEY`` from the inherited process environment above
        # this file (verified against the installed mistral-vibe 3.0.3:
        # ``load_dotenv_values`` never overrides an existing variable), but an
        # operator who signed in with ``vibe setup`` has the key ONLY in this file,
        # and under OIDC ``auth_mechanism.json`` may set ``ignore_shell_api_key``,
        # so the child needs the files readable. The vault route is NOT available:
        # Vibe does not scrub key-named variables from the children its own ``bash``
        # tool spawns (checked in the installed 3.0.3 -- no env scrub exists), so
        # feeding the key from Crew's vault as an environment variable would put it
        # in every shell the model runs, in every sandbox mode. The carve-out below
        # carries the documented accepted risk instead: the model already holds the
        # key's USE-power through the harness, and the exposure it adds is
        # exfiltration via a shell reading the spared file -- the same trade the
        # other four enforced harnesses (codex, opencode, pi, goose) carry.
        adapter_own_leaves=(".vibe/.env", ".vibe/oidc_tokens.json"),
        sign_in_remedy=(
            "Mistral Vibe needs credentials — in a terminal on the gateway host, "
            "run vibe to sign in through your browser, or run vibe setup and enter "
            "a Mistral API key, or set MISTRAL_API_KEY in your environment "
            "(API-key mode only; an OIDC sign-in with ignore_shell_api_key ignores "
            f"it). Get a key at https://console.mistral.ai. {HOST_TERMINAL_NOTE}"
        ),
        signed_out_message=(
            "Mistral Vibe is not signed in. In a terminal on the gateway host, run "
            "vibe to sign in through your browser, or run vibe setup and enter a "
            f"Mistral API key, then start a new chat. {HOST_TERMINAL_NOTE}"
        ),
        # Captured live on mistral-vibe 3.2.3 with the session bus masked (the
        # sandbox state): session/new answers -32000 "Sign in to Mistral to
        # continue." when no credential store the child can reach holds a token.
        signed_out_signature="Sign in to Mistral to continue",
        # Excluded deliberately: it signs in through its own credential file, so a
        # ``kiro-cli logout`` says nothing about whether a running vibe session is
        # still authenticated.
        host_logout_retires_children=False,
        entitlement_source=ENTITLEMENT_OWN_CREDENTIAL_FILE,
    ),
)


_BY_BACKEND: Dict[str, AgentAuthDeclaration] = {
    declaration.backend: declaration for declaration in AGENT_AUTH_DECLARATIONS
}


# ── Projections ──
# Every one is pure, total and free of I/O. That is what lets the credential floor
# call them at module scope, where reaching a resolver would re-enter the very
# import that called it.


def declaration_for(backend: str) -> AgentAuthDeclaration:
    """How *backend* signs in, fail-closed for an id this build cannot name.

    Total: never raises, so a control asking about an unrecognised harness gets
    :data:`UNKNOWN_AGENT_AUTH` -- which fences nothing extra and retires nothing
    -- instead of an exception on a security path.
    """
    return _BY_BACKEND.get(backend, UNKNOWN_AGENT_AUTH)


def credential_leaves() -> Tuple[str, ...]:
    """Every declared credential leaf, home-relative, in table order.

    Spliced into ``security.paths._SENSITIVE_HOME_DIRS`` so an agent's file tools
    can read none of them. Sibling config files -- codex's ``config.toml``,
    claude's ``settings*.json`` -- are deliberately absent and stay readable:
    routing diagnosis needs them and they carry no credential.
    """
    return tuple(
        leaf for declaration in AGENT_AUTH_DECLARATIONS for leaf in declaration.credential_leaves
    )


def home_override_env_vars() -> Tuple[str, ...]:
    """Every declared ``$HOME``-override variable, in table order, deduplicated.

    The floor resolves each of these as an anchor root, so a token an operator
    relocated is still fenced. Deduplicated because two harnesses may legitimately
    honour the same variable, and resolving it twice would cost a second
    filesystem read per gate call for one answer.
    """
    seen: Dict[str, None] = {}
    for declaration in AGENT_AUTH_DECLARATIONS:
        for env_var in declaration.home_override_env_vars:
            seen.setdefault(env_var, None)
    return tuple(seen)


def override_anchored_leaves() -> Tuple[Tuple[str, Tuple[str, ...], str], ...]:
    """Each declared leaf, the variables that relocate it, and its spelling there.

    The leaf's own ``$HOME``-rooted form is anchored by the ordinary path in the
    floor's builder; this pairing covers only the overrides. A harness with no
    override variable is absent rather than present with an empty tuple, so a
    caller iterating this does no work for one.

    The third element is what the floor joins onto the override root. It is the
    leaf's final segment unless the harness declared
    :attr:`AgentAuthDeclaration.override_relative_leaves`, because an override that
    replaces a multi-segment prefix leaves a multi-segment path behind it.
    """
    return tuple(
        (
            leaf,
            declaration.home_override_env_vars,
            (
                declaration.override_relative_leaves[index]
                if declaration.override_relative_leaves
                else PurePosixPath(leaf).name
            ),
        )
        for declaration in AGENT_AUTH_DECLARATIONS
        if declaration.home_override_env_vars
        for index, leaf in enumerate(declaration.credential_leaves)
    )


def backends_retired_by_host_logout() -> FrozenSet[str]:
    """Harness ids a host logout may retire the running children of.

    Positive membership derived from a declared fact, not "not claude": a harness
    authenticated some other way must never be recycled on a store it never reads.

    A function, and deliberately not a module-level ``ACP_BACKENDS_*`` set. That
    naming is harness VOCABULARY, and vocabulary belongs in
    :mod:`kiro_crew.agent_sdk.backends` so provider construction rejects a typo'd id
    -- which ``scripts/check_harness_parity.py`` enforces. It cannot be defined there
    either: that module supplies the four ids this table is keyed by, so it would have
    to import the module that imports it. Neither home is right because the premise is
    wrong. This is not vocabulary anyone spells; it is derived from each harness's own
    declaration, and the ids it returns were already checked against
    ``ACP_BACKENDS_KNOWN`` by the parity test. So it stays what it is.
    """
    return frozenset(
        declaration.backend
        for declaration in AGENT_AUTH_DECLARATIONS
        if declaration.host_logout_retires_children
    )


def _with_spawn_login_command(
    declaration: AgentAuthDeclaration,
    text: str,
    environ: Optional[Mapping[str, str]],
    platform_name: Optional[str],
) -> str:
    """*text* with the kiro-cli sign-in command this host's spawn actually needs.

    Only a harness on the host identity store signs in through kiro-cli, so only
    its text names :data:`KIRO_CLI_LOGIN_COMMAND`. When the spawn runs the desktop
    app's bundled copy, which the user's shell would not find as ``kiro-cli``,
    the bare command fails with command-not-found, so the absolute-path form the
    setup gate serves replaces it. An operator's ``KIROCREW_KIRO_BIN`` keeps the
    bare command (:func:`spawn_login_command` says why). Reads the environment
    only, never the filesystem, so a message raised on the event loop stays cheap.
    """
    if declaration.entitlement_source != ENTITLEMENT_HOST_IDENTITY_STORE:
        return text
    command = spawn_login_command(environ, platform_name)
    if command == KIRO_CLI_LOGIN_COMMAND:
        return text
    return text.replace(KIRO_CLI_LOGIN_COMMAND, command)


#: ``route`` left unset: the caller holds no runtime, so the process-wide last
#: spawn is the best evidence of the engine.
_LAST_SPAWN: Any = object()


def _with_kas_route(backend: str, text: str, *, quoted: bool, route: Any = _LAST_SPAWN) -> str:
    """*text*, led by the route the running KAS engine took, for a KAS message.

    *route* is the failing runtime's own (``AcpRuntime.kas_spawn_route``) when the
    caller holds one, so a second chat spawning on another route between this
    runtime's spawn and its error cannot change what the message says. Unset, it
    is the one the last KAS spawn in this process recorded
    (``acp.kas_route.last_spawn_route``). ``None`` names no route, as before any
    spawn chose one. A plain read of a module slot: no file or network IO, so a
    message raised on the event loop stays cheap.
    """
    if backend == ACP_BACKEND_KAS:
        if route is _LAST_SPAWN:
            # Read from ``sys.modules``, never imported here: importing it would
            # load the whole ACP package into callers that only want a string, and
            # a process that never loaded it has spawned no KAS engine to name.
            import sys

            kas_route = sys.modules.get("kiro_crew.acp.kas_route")
            route = kas_route.last_spawn_route() if kas_route is not None else None
    else:
        # Only a KAS message names a KAS route.
        route = None
    if route is None:
        return text
    if getattr(route, "key_waits", False):
        note = kas_key_waits_note(quoted=quoted)
    elif getattr(route, "config_unread", False):
        note = kas_config_unread_note(quoted=quoted)
    else:
        note = ""
    # After the sentence, so the sentence still reads back as its route
    # (:func:`kas_sentence_route`).
    return f"{route.describe()}. {text} {note}" if note else f"{route.describe()}. {text}"


def kas_key_waits_note(*, quoted: bool, environ: Optional[Mapping[str, str]] = None) -> str:
    """What to do when a stored Kiro Crew sign-in keeps ``KIRO_API_KEY`` from signing in.

    For a caller that knows it does (``KasRoute.key_waits``,
    ``auth.bridge.api_key_waits_on_sign_out``): the stored sign-in wins over the
    key, expired or not, so signing in again is one way out and removing the
    sign-in is the other. *quoted* wraps the commands in backticks, the message
    form; the panel renders a remedy as plain text. ``""`` inside a pod, whose
    own data home and restart the bare commands would miss: they would sign out
    and restart the host's Kiro Crew. Reads the environment only.
    """
    if (os.environ if environ is None else environ).get("KIROCREW_POD") == "1":
        return ""
    logout, restart = "kirocrew kas logout", "kirocrew restart"
    if quoted:
        logout, restart = f"`{logout}`", f"`{restart}`"
    return (
        "KIRO_API_KEY is set and agent.kas_api_key_sign_in is on, but the sign-in stored "
        "in Kiro Crew is used first, even an expired one. To sign in with the key instead, "
        f"run {logout}, then {restart}."
    )


def kas_config_unread_note(*, quoted: bool) -> str:
    """Why ``KIRO_API_KEY`` does not sign in while the settings cannot be read.

    For a caller that knows it (``KasRoute.config_unread``,
    ``auth.bridge.api_key_off_for_unread_config``). *quoted* wraps the command in
    backticks, as in :func:`kas_key_waits_note`.
    """
    doctor = "`kirocrew doctor`" if quoted else "kirocrew doctor"
    return (
        "KIRO_API_KEY is set, but Kiro Crew does not use it while it cannot read its "
        "settings (config.json or config.local.json), which may say to keep the key off. "
        "Fix the damaged file, or review a held change in Settings > Security; "
        f"{doctor} says what is wrong."
    )


def sign_in_remedy(
    backend: str,
    environ: Optional[Mapping[str, str]] = None,
    platform_name: Optional[str] = None,
) -> str:
    """What an operator does to sign *backend* in, for the binary this host runs.

    :attr:`AgentAuthDeclaration.sign_in_remedy` with the kiro-cli command made
    runnable here (:func:`_with_spawn_login_command`). *environ* and
    *platform_name* default to this process's own.
    """
    declaration = declaration_for(backend)
    return _with_spawn_login_command(
        declaration,
        _with_kas_route(backend, declaration.sign_in_remedy, quoted=False),
        environ,
        platform_name,
    )


def bedrock_auth_remedy(backend: str) -> str:
    """The Bedrock auth-failure text for a harness whose remedy is not the host's AWS
    sign-in, or ``""`` for the shared one.

    Strands runs under the enforced sandbox, whose mask hides ``~/.aws``, so the
    host's AWS profiles never reach it: the remedy is the Strands Model provider card,
    which keeps the Bedrock key in the vault.

    OpenCode's own mask plan exposes nothing under ``~/.aws`` but leaves its ``auth.json``
    readable, so its remedy is a Bedrock API key saved there. The text does not promise
    that ``~/.aws`` is unreadable: on Windows a live Codex session's plan keeps
    ``~/.aws/config`` readable to every masked session.

    kiro-cli and KAS sign in with Kiro's own login, never the host's AWS profile,
    so no AWS step can fix their refusal. The frame does not say whether the
    account lacks the chosen model or the Kiro sign-in expired (an expired login
    is also ``AccessDeniedException: "Invalid token"``), so both remedies are named.
    """
    if backend in (ACP_BACKEND_KIRO, ACP_BACKEND_KAS):
        return (
            "Kiro refused access to the model. Either the selected model is not "
            "available to this account, or the Kiro sign-in has expired. Pick a "
            "different model in the model picker. If every model is refused, sign in "
            f"to Kiro again. {sign_in_remedy(backend)}"
        )
    if backend == ACP_BACKEND_STRANDS:
        return (
            "Bedrock authentication failed. Strands runs sandboxed and cannot read ~/.aws "
            "profiles: pick Bedrock under Settings > Agent Harness > Strands > Model "
            "provider and save its AWS_BEARER_TOKEN_BEDROCK (a Bedrock API key) and "
            "AWS_REGION there, then start a new chat. A Bedrock Mantle model also needs "
            "the key's IAM identity to allow bedrock-mantle:CallWithBearerToken."
        )
    if backend == ACP_BACKEND_OPENCODE:
        return (
            "Bedrock authentication failed. OpenCode's own credential mask plan exposes no files "
            "under ~/.aws, on purpose, so do not rely on an AWS profile kept there (static "
            "keys, SSO or credential_process). Use a Bedrock API key instead: run `opencode "
            "auth login` in a terminal on the gateway host, choose Amazon Bedrock and save "
            f"the key, then start a new chat. {HOST_TERMINAL_NOTE} The key's IAM identity "
            "must allow bedrock:CallWithBearerToken and the model, and a short-term key "
            "lasts at most 12 hours."
        )
    return ""


#: The AWS SDK's words when its whole default credential chain found nothing, as
#: OpenCode 1.19.6 relays them for its ``amazon-bedrock`` provider.
_AWS_CHAIN_EMPTY = "could not load credentials from any providers"


def reports_hidden_aws_profile(backend: str, text: str) -> bool:
    """Whether *text* is OpenCode failing to find an AWS credential under the mask.

    OpenCode never runs without the credential mask (``tool_gate`` refuses the start),
    so an empty chain there means ``~/.aws`` was hidden or held nothing: either way
    :func:`bedrock_auth_remedy` is the way out.
    """
    return backend == ACP_BACKEND_OPENCODE and _AWS_CHAIN_EMPTY in text.casefold()


def signed_out_message(
    backend: str,
    environ: Optional[Mapping[str, str]] = None,
    platform_name: Optional[str] = None,
    *,
    route: Any = _LAST_SPAWN,
) -> str:
    """The message for *backend* when the host has evidence it is signed out.

    Only for a caller holding that evidence -- the harness's own stderr, or the
    host identity store this core can read. Everywhere else,
    :func:`sign_in_remedy` is the honest string. The kiro-cli command it names is
    the one runnable here, as in :func:`sign_in_remedy`. A caller holding the
    failing runtime passes its ``kas_spawn_route`` as *route*, so the KAS message
    names that runtime's engine (:func:`_with_kas_route`).
    """
    declaration = declaration_for(backend)
    return _with_spawn_login_command(
        declaration,
        _with_kas_route(backend, declaration.signed_out_message, quoted=True, route=route),
        environ,
        platform_name,
    )


def for_terminal(text: str) -> str:
    """*text* as a terminal prints it: a KAS sign-in names ``kirocrew kas login`` first.

    The messages above name the dashboard's sign-in card, and the panel matches
    that exact sentence to translate it, so the sentence stays as it is and a
    terminal surface swaps in :data:`KAS_TERMINAL_SIGN_IN`. Any other text is
    returned unchanged.

    Inside a pod the bare command would sign in the host's data home, not the
    pod's, so the command carries the pod's ``KIROCREW_HOME``
    (:func:`_kas_terminal_sign_in`).
    """
    text = text.replace(f"Sign in from {_KAS_CARD}", KAS_TERMINAL_SIGN_IN)
    return text.replace(KAS_TERMINAL_SIGN_IN, _kas_terminal_sign_in(os.environ))


def _kas_terminal_sign_in(environ: Mapping[str, str]) -> str:
    """:data:`KAS_TERMINAL_SIGN_IN`, or its pod form when *environ* is a pod's.

    A pod process carries ``KIROCREW_POD=1`` and its own ``KIROCREW_HOME``
    (``pod.runtime.build_pod_env``). Its Crew sign-in lives in that home, so a
    reader in a host shell must run the command with it set. The dashboard named
    is the pod's own, whose Kiro account card signs the pod in.
    """
    command = pod_kas_login_command(environ)
    if not command:
        return KAS_TERMINAL_SIGN_IN
    return f"This is a pod: sign it in with `{command}` (or in this pod's dashboard: {_KAS_CARD})"


def pod_kas_login_command(environ: Mapping[str, str]) -> str:
    """The ``kas login`` command that signs in the pod *environ* belongs to, or ``""``.

    A wrapping printer keeps it on one line (``doctor_checks.render``): split, the
    home assignment and the login run apart and the login signs in the host.
    """
    home = (environ.get("KIROCREW_HOME") or "").strip()
    if environ.get("KIROCREW_POD") != "1" or not home:
        return ""
    if os.name == "nt":
        # PowerShell needs an environment assignment, with every single-quote
        # character doubled: the ASCII apostrophe and U+2018 to U+201B, any of which
        # ends a single-quoted string. Restore the prior home even if login fails, so
        # later commands target the host.
        quoted = powershell_single_quoted(home)
        return (
            f"$prev=$env:KIROCREW_HOME; $env:KIROCREW_HOME={quoted}; "
            "try { kirocrew kas login } finally { $env:KIROCREW_HOME=$prev }"
        )
    return f"KIROCREW_HOME={shlex.quote(home)} kirocrew kas login"


def _leads_with(text: str, sentence: str) -> bool:
    """Whether *text* is *sentence*, alone or followed by more text after a space."""
    return text == sentence or text.startswith(f"{sentence} ")


#: :func:`kas_sentence_route` for text that is no KAS signed-out sentence.
NOT_A_KAS_SENTENCE: Any = object()


def kas_sentence_route(text: str) -> Any:
    """The route a KAS signed-out sentence was written for, read from the sentence.

    The ``KasRoute`` whose :func:`signed_out_message` leads *text*, ``None`` for the
    bare sentence (written with no route), and :data:`NOT_A_KAS_SENTENCE` for any
    other text. Read from the sentence, never from the process-wide last spawn:
    the sentence names the route of the runtime that failed, and a second chat
    spawning on another route before the row is drawn would otherwise make the
    row disagree with its own text.

    The sentence may be followed by more text after a space: the ACP error
    formatter appends its model-switch note and a request id.
    """
    if _leads_with(text, _KAS_SIGNED_OUT):
        return None
    import sys

    # A route-led sentence was written by a process that loaded this module to
    # spawn the engine it names; one that never loaded it wrote the bare sentence.
    kas_route = sys.modules.get("kiro_crew.acp.kas_route")
    if kas_route is None:
        return NOT_A_KAS_SENTENCE
    # The one route a spawn records (``KasHarness.resolve_spawn``). Any other
    # lead reads as no KAS sentence, which keeps the English.
    route = kas_route.OWN_ENGINE
    if _leads_with(text, signed_out_message(ACP_BACKEND_KAS, route=route)):
        return route
    return NOT_A_KAS_SENTENCE


def kas_signed_out_route(text: str) -> Optional[str]:
    """The route a KAS signed-out sentence names, for a translated copy of it.

    ``""`` for the bare sentence (no spawn had chosen a route), the route's name
    (``"relay"`` or ``"bundle"``) for the sentence led by a route, and ``None`` for
    anything else. ``None`` keeps the English, so a translation never says something the
    sentence did not. The route is the sentence's own (:func:`kas_sentence_route`).
    The translated copy drops any tail after the sentence; the row's own text
    keeps it.
    """
    route = kas_sentence_route(text)
    if route is None:
        return ""
    if route is NOT_A_KAS_SENTENCE:
        return None
    return route.name


def reports_signed_out(backend: str, text: str) -> bool:
    """Whether *text* is *backend*'s own answer for "not signed in / not configured".

    Reads only the phrase *backend* declares in
    :attr:`AgentAuthDeclaration.signed_out_signature`, so one harness's wording
    can never classify another harness's error. A True answer is the evidence
    :func:`signed_out_message` asks for.
    """
    signature = declaration_for(backend).signed_out_signature
    return bool(signature) and signature.casefold() in text.casefold()


def entitlement_label(backend: str) -> str:
    """What to call *backend*'s entitlement source in front of an operator.

    Falls back to the raw identifier only for a source this table does not name,
    which :meth:`AgentAuthDeclaration.__post_init__` already refuses -- so the
    fallback is unreachable through a declaration and exists so a direct caller
    passing an unknown string gets something rather than a KeyError.
    """
    source = declaration_for(backend).entitlement_source
    return ENTITLEMENT_LABELS.get(source, source)


def signs_in_separately(backend: str) -> bool:
    """Whether *backend* signs in somewhere other than the host identity store.

    What the panel needs in order to decide whether a standing sign-in caveat is
    worth showing at all: for a harness on the host store the sign-in is the one
    the operator already did, and repeating it there would be noise.
    """
    return declaration_for(backend).entitlement_source != ENTITLEMENT_HOST_IDENTITY_STORE


def missing_declarations() -> Tuple[str, ...]:
    """Known harness ids with no declaration here, sorted.

    Exists so the parity test names the gap rather than asserting a length.
    """
    return tuple(sorted(b for b in ACP_BACKENDS_KNOWN if b not in _BY_BACKEND))


@runtime_checkable
class AgentInteractiveLogin(Protocol):
    """An in-product sign-in flow, for a harness that has one.

    OPTIONAL, and the absence is the point. A harness that brings its own sign-in
    -- Codex, Claude Code -- simply does not implement this, and a consumer finds
    that out with ``isinstance`` rather than by reading a boolean and then calling
    a method that no-ops. A flag says "no flow" and still leaves a method there to
    call; a missing implementation cannot be called by accident.

    Declared here rather than in ``kiro_crew.auth`` so a dashboard handler can
    name the capability without taking an edge on that package -- and so a driver
    satisfies it structurally, with no base class to inherit and no registration
    step to forget.
    """

    def login_flows(self) -> Tuple[str, ...]:
        """The flow ids this harness offers, most preferred first."""
        ...

    async def begin_login(self, flow: str) -> Dict[str, object]:
        """Start *flow* and return what the operator must do next."""
        ...

    async def poll_login(self, flow: str) -> Dict[str, object]:
        """Report whether a started *flow* has completed."""
        ...

    async def logout(self) -> bool:
        """Discard this harness's credential. True when one was discarded."""
        ...


__all__ = [
    "AGENT_AUTH_DECLARATIONS",
    "AgentAuthDeclaration",
    "AgentInteractiveLogin",
    "ENTITLEMENT_HOST_IDENTITY_STORE",
    "ENTITLEMENT_HOST_VAULT",
    "ENTITLEMENT_LABELS",
    "ENTITLEMENT_OWN_CREDENTIAL_FILE",
    "ENTITLEMENT_SOURCES",
    "UNKNOWN_AGENT_AUTH",
    "backends_retired_by_host_logout",
    "credential_leaves",
    "declaration_for",
    "entitlement_label",
    "home_override_env_vars",
    "missing_declarations",
    "override_anchored_leaves",
    "reports_signed_out",
    "sign_in_remedy",
    "signed_out_message",
    "signs_in_separately",
]
