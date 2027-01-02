"""Whether a harness runtime is fenced tighter than a gateway backend.

A backend gatewayd starts runs outside the runtime's own sandbox. A runtime
whose sandbox tier is stricter than ``standard``, or whose enforced harness
runs under Kiro Crew's credential mask, would reach a process fenced less than
itself through any backend the daemon serves it. The gateway says so in the
``claim`` it pushes for that runtime (``claim.build_claim_frame``), and gatewayd
then refuses every Register from under it (``daemon.identity._caller_confined``),
so each of its servers runs per chat inside the runtime's sandbox instead.

Read only off the gateway's own runtime objects, never off a frame: the agent
inside the runtime cannot choose the answer.
"""

from __future__ import annotations

from typing import Any


def _tier_rank(tier: str) -> int:
    """Strictness of an applied tier: ``""`` lowest, ``off`` below every sandbox tier."""
    from kiro_crew.sandbox_tiers import _TIER_ORDINALS, _mode_to_level

    if not tier:
        return -1
    return 0 if tier == "off" else _TIER_ORDINALS[_mode_to_level(tier)]


def stricter_tier(a: str, b: str) -> str:
    """The stricter of two applied sandbox tiers (``""`` loses to anything)."""
    return a if _tier_rank(a) >= _tier_rank(b) else b


def confinement_mode(runtime: Any) -> str:
    """The tier to judge *runtime*'s confinement on.

    The tier its current process was wrapped at (``_spawn_sandbox_tier``, recorded
    by the launch), so a governance floor lowered after the spawn cannot mark a
    process that still runs strict as unconfined. Falls back to the configured
    ``_sandbox_mode`` before the first spawn. A process that carries its app's home masks
    (``_spawn_app_masked``, ``acp.launch_app_masks``) is judged as ``strict``: a shared
    backend runs without those masks, so, as for any session confined beyond
    ``standard``, its servers run per chat inside its own sandbox, as the recorded
    decision that MCP server sharing has no launch approval keeps them.
    """
    tier = getattr(runtime, "_spawn_sandbox_tier", "") or getattr(runtime, "_sandbox_mode", "")
    if getattr(runtime, "_spawn_app_masked", False) is True:
        return stricter_tier(tier, "strict")
    return tier


def applied_sandbox_level(runtime: Any) -> str:
    """Report only the live launch's own record, never a requested or inferred tier."""
    process = getattr(runtime, "_process", None)
    if process is None or process.returncode is not None:
        return ""
    return str(getattr(runtime, "_applied_sandbox_tier", ""))


def runtime_confined(acp_backend: str, sandbox_mode: str) -> bool:
    """Whether a runtime of *acp_backend* spawned at *sandbox_mode* is confined.

    The rule the provider factory marks a session per chat by
    (``session_confinement.uses_shared_backends``), asked of the runtime's own
    tier. An empty *sandbox_mode* (a caller that names no runtime) is not
    confined. A tier that cannot be read answers True: the cost is a per-chat
    server, never a fence lost.
    """
    if not sandbox_mode:
        return False
    try:
        from kiro_crew.mcp_gateway.session_confinement import uses_shared_backends

        return not uses_shared_backends(acp_backend or "", sandbox_mode)
    except Exception:  # fail closed: an unreadable tier is treated as confined
        return True
