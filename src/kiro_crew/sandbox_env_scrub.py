"""Name the environment keys a sandboxed or delegated spawn scrubs, as ``env -u`` flags.

The per-tier scrub set the Seatbelt wrap, the kiro-cli delegation and the first-party
no-backend carve-out all drop, read from the live environment. One of the owners
``kiro_crew.sandbox`` is carved into: every name here stays readable and patchable as
``kiro_crew.sandbox.<name>``.
"""

from __future__ import annotations

import os

from kiro_crew.sandbox_plan import scrub_prefixes as _agent_scrub_prefixes
from kiro_crew.sandbox_tiers import (
    _AGENT_DENIED_ENV_KEYS,
    _PYTHON_ENV_PREFIXES,
    _SENSITIVE_ENV_PREFIXES,
    scrub_prefixes_for,
)


def _sandbox_env_scrub_keys(
    sandbox_level: str, strip_python_env: bool, forward_ssh_auth_sock: bool = False
) -> list[str]:
    """Names of the live environment keys to scrub for a given sandbox level.

    The single source of the per-level scrub set, shared by
    :func:`_sandbox_env_unset_args` (which renders it as ``env -u`` flags) and
    the first-party no-backend carve-out in :func:`wrap_argv` (which hands the
    keys to :func:`_unset_env_argv` for a trusted-absolute-path ``env`` prefix),
    so the two paths can never scrub different sets.
    """
    prefixes = list(scrub_prefixes_for(_SENSITIVE_ENV_PREFIXES, os.environ))
    if sandbox_level in ("cc", "strict"):
        prefixes.extend(_AGENT_DENIED_ENV_KEYS)
    if strip_python_env:
        prefixes.extend(_PYTHON_ENV_PREFIXES)
    # Honour the SSH_AUTH_SOCK forward opt-in on the seatbelt
    # ``env -u`` path (macOS) exactly as on the Linux launcher. The decision is
    # passed in (resolved off-loop on the agent path) and defaults False, so a
    # generic caller keeps the socket in the unset flags.
    prefixes = _agent_scrub_prefixes(prefixes, forward_ssh_auth_sock)
    return [key for key in os.environ if any(key.startswith(p) for p in prefixes)]


def _sandbox_env_unset_args(
    sandbox_level: str, strip_python_env: bool, forward_ssh_auth_sock: bool = False
) -> list[str]:
    """``env -u`` flags scrubbing sensitive vars for a sandboxed/delegated spawn.

    Shared by ``sandbox_exec_argv`` (seatbelt wrap) and
    ``_delegate_to_kiro_internal_sandbox`` (macOS mutual-exclusion path) so the
    env-scrub guarantee is identical whether or not Kiro Crew's own seatbelt is
    the active isolation layer.
    """
    unset_args: list[str] = []
    for key in _sandbox_env_scrub_keys(sandbox_level, strip_python_env, forward_ssh_auth_sock):
        unset_args.extend(["-u", key])
    return unset_args
