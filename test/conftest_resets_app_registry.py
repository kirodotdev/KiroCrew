"""Per-test isolation for app registry state and git operations.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_registry_prewarm_window():
    """Start each registry at its first row with no background batch, even if a test
    first imports store_art."""
    _clear_prewarm_state()
    yield
    _clear_prewarm_state()


def _clear_prewarm_state() -> None:
    for leaf, name in (
        ("store_art", "_PREWARM_NEXT_ROW"),
        ("prewarm_batch", "_PREWARM_BACKGROUND"),
        ("prewarm_batch", "_PREWARM_OWNERS"),
        ("prewarm_batch", "_PREWARM_CLOSED"),
    ):
        module = sys.modules.get(f"kiro_crew.apps.registry_pipeline.{leaf}")
        held = getattr(module, name, None)
        if held is not None:
            held.clear()


@per_test_guard
def _no_host_ssh_agent_in_registry_git_env(_floor_monkeypatch):
    """Keep a developer's ssh-agent sockets out of every registry git environment.

    A registry git network step that keeps the ssh agent repairs a stale
    ``SSH_AUTH_SOCK`` from the agent sockets it finds on the host
    (``_git_network_step_env``), and stats a socket it finds before it uses it. On a
    developer host with a live agent the environment a test's fake spawn receives
    would then name that socket, and on CI it would not. So the scan finds nothing,
    and a socket a test's own scan names is accepted without a look at the host. A
    test of the repair sets ``resolve_ssh_auth_sock`` itself, and a test of the
    judging sets ``agent_socket_refusal``. A module without a name is left alone:
    ``prove.py`` reverts the production hunks, and this setup must not then error
    every test.

    The host git's own TLS backend is kept out too: on Windows an index-originated
    transfer asks for it with one more git spawn, which a test's fake spawn would
    record there and nowhere else. A test of that question sets ``_system_tls_backend``.
    """
    from kiro_crew.apps.registry_pipeline import subprocess_env

    async def no_tls_backend(git_bin: str) -> str:
        return ""

    pins = {
        "resolve_ssh_auth_sock": lambda env: None,
        "agent_socket_refusal": lambda path: None,
        "_system_tls_backend": no_tls_backend,
    }
    for name, pin in pins.items():
        if hasattr(subprocess_env, name):
            _floor_monkeypatch.setattr(subprocess_env, name, pin)
