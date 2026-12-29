"""Which declared env keys a shared backend never gets, and what follows from it.

The one rule the rewriter (which backend a new chat's stub asks for), gatewayd (what it
forwards) and a running stub (what it asks for when it registers again) decide by.

A leaf, because the stub reads it: one stub runs per chat per MCP server, so nothing
here may load the rewriter, the manager or the sandbox
(``test_mcp_gateway_stub_import_budget``). :mod:`~kiro_crew.mcp_gateway.manager` and
:mod:`~kiro_crew.mcp_gateway.rewriter_env` re-export these names.
"""

from __future__ import annotations

from typing import Any, Collection, Mapping

from kiro_crew.mcp_gateway.hashing import is_secret_env_key
from kiro_crew.sandbox_leaves import _SENSITIVE_ENV_PREFIXES as _SANDBOX_SENSITIVE_ENV_PREFIXES

# Env-var prefixes scrubbed before spawning the gateway daemon and every
# pooled MCP backend it spawns. Reuse sandbox's canonical all-modes list so
# the AWS/SSH/GPG/credential-helper prefixes stay in sync going forward
# (the previous hand-maintained tuple carried a stale
# "Mirrors sandbox" comment that could silently drift). ``AWS_ACCESS`` is kept
# on top because the daemon is more exposed than a credential_process-backed
# session. The scrub always runs; the one thing added back after it is the
# gateway's boot-time ``SSH_AUTH_SOCK``, for the backends an operator names
# (``agent_socket``), on its own channel and never through this list.
#
# We deliberately do NOT scrub ``sandbox._AGENT_DENIED_ENV_KEYS``
# (SLACK_BOT_TOKEN/APP/USER, KIROCREW_OWNER_ID). config/loader_config.py seeds those
# into os.environ specifically so TRUSTED children — the gateway, its pooled
# MCP backends, and cron — inherit them (a pooled slack-mcp needs its Slack
# token). The sandbox strips those keys from the LLM *agent* subprocess via
# wrap_argv(); MCP backends sit on the trusted side of that boundary in both
# per-session and pooled topologies, so scrubbing them here would break those
# servers without closing any privilege gap.
_SENSITIVE_ENV_PREFIXES: tuple[str, ...] = (
    "AWS_ACCESS",
    *_SANDBOX_SENSITIVE_ENV_PREFIXES,
)


def is_credential_env_key(key: str) -> bool:
    """Return ``True`` if ``key`` matches :data:`_SENSITIVE_ENV_PREFIXES`.

    The single matching rule behind :func:`_scrub_sensitive_env`, exposed so the
    declared-env forwarding path can refuse to re-introduce a credential key
    that the daemon scrub deliberately removed. Note this list is BROADER than
    ``hashing.ENV_SCRUB_PREFIXES`` (it also covers ``AWS_ACCESS``,
    ``SSH_AUTH_SOCK``, ``GNUPGHOME``, ``GIT_ASKPASS``), so forwarding must
    honour both.

    The match folds case: Windows env names are case-insensitive, so a child
    reads ``ssh_auth_sock`` as ``SSH_AUTH_SOCK``.
    """
    upper = key.upper()
    return any(upper.startswith(prefix) for prefix in _SENSITIVE_ENV_PREFIXES)


def _needs_private_backend(withheld: int, entry_env: Mapping[str, Any]) -> bool:
    """True when a routed server must get a connection-private backend to run at all.

    A server whose env would be partly withheld from a SHARED backend is normally
    left unwrapped, so the session launches it with its declared env. That cannot
    work when the env names a vault secret: the session cannot read the vault, so
    the server would start with the literal ``secret://`` text as its credential.
    A private backend receives the whole declared env
    (``daemon/launch._declared_env_for_private_backend``) and is spawned by the
    gateway, which is the one place the reference is resolved.
    """
    if not withheld:
        return False
    # Deferred: it brings in the vault module, which a stub needs only here.
    from kiro_crew.mcp_gateway.secret_uri import secret_reference_keys

    return bool(secret_reference_keys(entry_env))


def _withheld_env_count(
    entry_env: Mapping[str, Any],
    forward_env: bool,
    identity_keys: Collection[str] = (),
) -> int:
    """How many declared env keys a shared pooled backend would NOT receive.

    The pooling bargain is "the backend starts with your declared env"; any
    withheld key can be the one the server dies without, so a non-zero count
    disqualifies the entry from pooling. With forwarding
    off every key is withheld. With forwarding on, gatewayd's forwarder still
    drops rotating-secret keys (excluded from the PoolKey, so co-tenants can
    disagree on their values) and the daemon's own credential-scrub set —
    mirroring ``gatewayd._declared_non_secret_env`` exactly, so this
    classifier never promises an env the forwarder will refuse to apply.

    ``identity_keys`` is :func:`rewriter_env.pool_identity_env_keys`, and a named
    key stops being withheld here for the same reason the forwarder starts applying it: it
    is now inside ``effective_env_hash``. The two sides consult ONE resolved set
    so they cannot disagree, and because that helper already drops
    credential-scrub names, a name can never be un-withheld here while the
    forwarder still refuses it.

    That mirror is load-bearing BECAUSE of the default flip: with forwarding off
    this function short-circuits on ``len(entry_env)`` and the forwarder is never
    consulted, so the two could not disagree. With forwarding on they must agree
    key for key, which ``test_the_eligibility_count_matches_the_forwarder_key_for_key``
    pins by construction.
    """
    if not forward_env:
        return len(entry_env)
    identity = frozenset(identity_keys)
    return sum(
        1
        for k in entry_env
        if (is_secret_env_key(k) and k not in identity) or is_credential_env_key(k)
    )
