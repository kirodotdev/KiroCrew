"""The knowledge pool's refusals: the errors that stop a whole ingest, and what they say.

Each error here means no prompt can run, so the batch stops and nothing is stored
without its extraction. ``_kiro_cli_signed_out`` tells a signed-out Kiro CLI from any
other worker failure, and ``_unconfirmed_spec_detail`` names the file a refused worker
loaded and the keys it sets.

``kiro_crew.knowledge.llm_pool`` raises these and re-exports every name callers use; it
stays their import path. The pool's ``AGENT_NAME`` is read from it at call time, so this
module never imports it while loading.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("kiro_crew.knowledge.llm_pool")


class KnowledgeHarnessUnavailable(RuntimeError):
    """The knowledge pool has no harness it can run here.

    The pool runs on a harness that honours its zero-tool spec and that it can
    reach: a client it spawns itself, the gateway's background runtime
    (:class:`SessionWorker`), or, in the gateway, a KAS process of its own. There is
    no Kiro CLI harness to fall back to any more, in any build. Otherwise (a backend
    no path can run, or KAS with no session manager to reach it through) it refuses
    before any process.
    """

    code = "knowledge_harness_unavailable"

    def __init__(self, reason: str) -> None:
        super().__init__(
            f"{self.code}: knowledge extraction cannot run here ({reason}). Run it "
            "from the gateway, or pick a harness for it (knowledge.extraction_backend) "
            "that can run here. Nothing runs on another harness in its place."
        )


class KnowledgeKiroCliSignedOut(KnowledgeHarnessUnavailable):
    """The pool's Kiro CLI worker cannot start or answer because Kiro CLI is signed out.

    The pool runs on Kiro CLI when it is picked, and in an ``oss`` build whenever
    no other path can run the chosen agent, so a gateway signed in only to KAS
    can still reach a signed-out Kiro CLI here.
    Every chunk then failed on its own, each one spawning Kiro CLI twice, so a
    long document outlived its caller's timeout and a short one was stored with
    no extraction. A subclass of the harness refusal so it takes the same path:
    the batch stops, the ingest job ends ``failed`` with this text and nothing is
    stored. An agent document is ingested in full when it is added again after
    sign-in; a watched-folder file reads ``failed`` with this text until a sweep reads it again.
    """

    code = "knowledge_kiro_cli_signed_out"

    def __init__(self) -> None:
        from kiro_crew.agent_sdk.host_auth import HOST_TERMINAL_NOTE
        from kiro_crew.kiro_cli_bundle import spawn_login_command

        # Skip the parent's LTS text: this is not a build refusal.
        RuntimeError.__init__(
            self,
            "Knowledge Library extraction needs Kiro CLI signed in when it runs on "
            "Kiro CLI. Kiro CLI is not signed in here, so nothing "
            f"was added. Run `{spawn_login_command()}` in a terminal on the gateway "
            "host, then add the document again (a watched-folder file is read again "
            "on its own). Documents already in the library stay "
            # Last, so a store that keeps 500 characters (a folder row's error)
            # loses only this hint, never the command.
            f"searchable. {HOST_TERMINAL_NOTE}",
        )


async def _kiro_cli_signed_out(exc: BaseException) -> bool:
    """Whether a Kiro CLI worker failed because Kiro CLI is signed out.

    kiro-cli's own words in the error are enough: the ACP layer's auth-failure
    check, which also knows an expired or invalid token. Otherwise ask the gateway's
    ``whoami`` check, which answers True only on an explicit "not logged in"
    and False outside the gateway, so an unrelated failure keeps its old path.
    """
    # The SDK's delegation, not kiro_crew.acp: the agent-sdk-boundary gate
    # refuses a new ACP import edge here.
    from kiro_crew.agent_sdk.drivers.acp import is_auth_failure_output
    from kiro_crew.kiro_prerequisite import kiro_signed_out_confirmed

    if any(cls.__name__ == "AcpAuthRequired" for cls in type(exc).__mro__):
        return True
    # A KAS model-gateway error keeps KAS's words (``acp/kas_gateway_errors.py``): an
    # ``HTTP 401`` the gateway answered is not a Kiro sign-in.
    error_type = getattr(exc, "kas_gateway_error", "")
    if isinstance(error_type, str) and error_type:
        return False
    if is_auth_failure_output(str(exc)):
        return True

    return await kiro_signed_out_confirmed()


class LLMPoolClosed(RuntimeError):
    """A send on a shut-down pool, or one its shutdown cut short.

    Not a failed item: the reply never comes, so an ingest must fail rather
    than store the chunk with no extraction.
    """

    def __init__(self) -> None:
        super().__init__("the LLM pool is shut down")


class KnowledgeSpecUnconfirmed(RuntimeError):
    """The worker's spec could not be confirmed to mount nothing, even after its repair.

    Not a failed item: every chunk would spawn a worker, repair the spec and be
    refused again, so the ingest fails with this message instead, and the pool
    refuses further starts for :data:`SPEC_REFUSAL_COOLDOWN_SECS`.
    """

    code = "knowledge_spec_unconfirmed"


#: How long a pool refuses to start a worker after :class:`KnowledgeSpecUnconfirmed`.
#: A spec that is still wrong after the repair is being rewritten by something
#: else, so retrying sooner only spawns a process to be refused again.
SPEC_REFUSAL_COOLDOWN_SECS = 600.0

#: The top-level keys the zero-tool guard (``acp.client_mcp_array.spec_is_toolless``)
#: judges, in the order a refusal names them.
_ZERO_TOOL_KEYS = (
    "tools",
    "allowedTools",
    "mcpServers",
    "hooks",
    "permissions",
    "toolsSettings",
    "includePowers",
)


def _mounting_keys(spec: object) -> list[str]:
    """The top-level keys that make *spec* mount something; names only, never values.

    For the refusal message only: the guard already refused the spec, and this
    names what it saw. A key counts when it is set to anything but an empty list
    or object (``False`` for ``includePowers``); ``tools`` and ``includeMcpJson``
    also count when they are not the exact values a zero-tool spec carries.
    """
    if not isinstance(spec, dict):
        return ["(not a JSON object)"]
    found = []
    for key in _ZERO_TOOL_KEYS:
        if key not in spec:
            if key == "tools":
                found.append("tools (missing)")
            continue
        value = spec[key]
        if key == "includePowers":
            if value is not False:
                found.append(key)
        elif not (isinstance(value, (list, dict)) and not value):
            found.append(key)
    if spec.get("includeMcpJson") is not False:
        found.append("includeMcpJson")
    return found


def _unconfirmed_spec_detail(client: Any) -> str:
    """Which file kiro-cli loaded for the worker, and what it mounts; names and keys only.

    Read after the refusal, for the message only, from the branch the confirmation
    took. With a prepared projection kiro-cli loaded the published skill-view alias,
    so the view and that alias file are named and the authored spec is not: it was
    not loaded, and rewriting it cannot change the answer. Without one kiro-cli
    loaded the spec the declared-name resolver returns (``session_agent_spec_path``,
    pins applied), which is named, or its ambiguity or pin error; a project spec of
    the same name is refused before the spawn (``acp.managed_agent_shadow``).
    Never raises.
    """
    from kiro_crew import agent as agent_mod
    from kiro_crew.agent_discovery import _read_agent_spec
    from kiro_crew.agent_files import KNOWLEDGE_AGENT_FILENAME
    from kiro_crew.knowledge.llm_pool import AGENT_NAME

    parts: list[str] = []

    def judge(spec: object, label: str) -> bool:
        if spec is None:
            parts.append(f"{label} is missing or unreadable")
            return False
        keys = _mounting_keys(spec)
        if keys:
            parts.append(f"{label} sets {', '.join(keys)}")
            return False
        return True

    def read(path: Any) -> object:
        return _read_agent_spec(path, operation="knowledge_spec_refusal", source="unknown")

    try:
        agents_dir = agent_mod.kiro_agents_dir_path()
        installed = agents_dir / KNOWLEDGE_AGENT_FILENAME
        projection = getattr(client, "_native_skill_projection", None)
        if projection is not None:
            view_ok = judge(
                projection.specs.get(AGENT_NAME),
                f"the skill view Kiro Crew prepared from {installed}",
            )
            alias = projection.aliases.get(AGENT_NAME)
            if not alias:
                parts.append("the projection published no skill-view alias for it")
            else:
                path = agents_dir / f"{alias}.json"
                if not judge(read(path), f"the published skill-view alias {path}") and view_ok:
                    parts.append(
                        "the view Kiro Crew prepared mounts nothing, so that file was "
                        "rewritten after Kiro Crew published it, most likely by a tool that "
                        "rewrites the spec files in that directory when kiro-cli starts"
                    )
        else:
            # The file the confirmation judged: the declared-name resolver, with
            # ``agent.spec_pins`` applied, which may not be the installed file.
            try:
                resolved = agent_mod.session_agent_spec_path(AGENT_NAME)
            except ValueError as exc:
                parts.append(str(exc))
            else:
                if resolved is None:
                    parts.append(f"no readable spec resolves to {AGENT_NAME!r}")
                else:
                    label = "the installed spec" if resolved == installed else "the spec"
                    judge(read(resolved), f"{label} {resolved}")
    except Exception:
        logger.debug("AcpWorker: could not describe the unconfirmed spec", exc_info=True)
    if not parts:
        return (
            "no file mounts anything when read again, so another tool rewrote it while "
            "kiro-cli started"
        )
    return "; ".join(parts)
