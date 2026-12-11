"""The ``openCommand`` spawn adds no bus-locator shim, and its docs match the code.

The route wraps with ``wrap_argv_async`` + ``cgroup_scope_argv`` and spawns with an
explicit ``env=``. It never calls ``sandbox.sandboxed_spawn_argv``, so no ``env -u``
shim sits inside the cgroup scope: ``systemd-run`` keeps ``XDG_RUNTIME_DIR`` from the
``minimal_env`` allowlist, which it needs to reach the user manager. The child does
not: the namespace launcher drops every bus and runtime-dir locator and covers the
runtime directory before the manifest's command execs. That half is pinned in
``test_sandbox_user_runtime_dir_hidden.py``; the spawn env carrying no bus address is
pinned in ``test_s29_spawn_env_regression.py``.

This file pins the argv chain: nothing between the manifest's shell command and the
spawn primitive prepends a shim, and the sandbox's bus-locator helper is never
consulted. The remaining tests tie the two name lists the app-kit manifest reference
spells out -- what ``scrub_env`` removes, and the desktop hints -- to the production
code on bytes.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from test_s29_spawn_env_regression import BUS_LOCATOR_KEYS, open_app_spawn

from kiro_crew import sandbox
from kiro_crew.apps import routes
from kiro_crew.apps.registry_pipeline import subprocess_env


@pytest.mark.asyncio
async def test_open_command_spawn_adds_no_locator_dropping_shim(tmp_path, monkeypatch) -> None:
    """No ``env -u`` shim and no bus-locator helper anywhere on this spawn path.

    Unlike ``sandboxed_spawn_argv``, which drops the locators inside the scope, this
    route spawns exactly ``cgroup_scope_argv(wrap_argv(command))`` and never calls
    ``cgroup_scope_bus_env``.
    """
    spawn = await open_app_spawn(tmp_path, monkeypatch)
    argv = spawn.argv
    wrap_calls = spawn.wrap_calls
    scope_calls = spawn.scope_calls

    assert spawn.bus_env_calls == [], (
        "cgroup_scope_bus_env ran during an openCommand launch: this path has moved "
        "onto the sandboxed_spawn_argv restore-then-drop chokepoint, which the "
        "rationale comment says it does not use"
    )
    assert len(wrap_calls) == 1 and len(scope_calls) == 1, (
        f"expected one wrap and one scope on the route's own path, saw "
        f"{len(wrap_calls)} wrap / {len(scope_calls)} scope"
    )
    wrap_received, wrap_returned = wrap_calls[0]
    scope_received, scope_returned = scope_calls[0]
    assert wrap_received == ["/bin/sh", "-c", "true"], wrap_received
    assert (
        scope_received == wrap_returned
    ), "something was inserted between the sandbox wrapper and the cgroup scope"
    assert (
        argv == scope_returned
    ), "something was inserted between the cgroup scope and the spawn primitive"
    for index, token in enumerate(argv):
        if token == "-u" and index + 1 < len(argv):
            assert argv[index + 1] not in BUS_LOCATOR_KEYS, (
                f"an `env -u {argv[index + 1]}` shim is on the openCommand argv; the "
                f"rationale comment says this path never drops the locators"
            )


@pytest.mark.parametrize("sandbox_level", ["none", "unconfined", "standard", "cc", "strict"])
@pytest.mark.parametrize("strip_python_env", [False, True])
@pytest.mark.parametrize("forward_ssh_auth_sock", [False, True])
def test_real_wrapper_scrub_never_names_a_bus_locator(
    monkeypatch, sandbox_level: str, strip_python_env: bool, forward_ssh_auth_sock: bool
) -> None:
    """The real ``wrap_argv`` launchers cannot drop a locator either.

    The test above stubs ``wrap_argv``. Every real launcher (Linux ``ENV_PREFIXES``,
    macOS seatbelt, no-backend carve-out) takes its scrub set from
    :func:`sandbox._sandbox_env_scrub_keys`, pinned here over every level and flag.
    """
    for key in BUS_LOCATOR_KEYS:
        monkeypatch.setenv(key, f"{key.lower()}-planted")

    scrubbed = set(
        sandbox._sandbox_env_scrub_keys(sandbox_level, strip_python_env, forward_ssh_auth_sock)
    )

    assert not (scrubbed & set(BUS_LOCATOR_KEYS)), (
        f"sandbox level {sandbox_level!r} (strip_python_env={strip_python_env}, "
        f"forward_ssh_auth_sock={forward_ssh_auth_sock}) would `env -u` "
        f"{sorted(scrubbed & set(BUS_LOCATOR_KEYS))}: the real wrapper drops a bus "
        f"locator; the launcher, not this env -u set, is what drops them for the child"
    )


# docs/app-kit/manifest-reference.md -- the openCommand environment subsection

_MANIFEST_REFERENCE = (
    Path(__file__).resolve().parents[1] / "docs" / "app-kit" / "manifest-reference.md"
)
_SECTION_START = "#### `openCommand` — Environment"
_SECTION_END = "## Validation Rules"
_BACKTICKED_ENV_NAME = re.compile(r"`([A-Z][A-Z0-9_]+)\*?`")


def _environment_section() -> str:
    text = _MANIFEST_REFERENCE.read_text(encoding="utf-8")
    start = text.index(_SECTION_START)
    return text[start : text.index(_SECTION_END, start)]


def _bullet(section: str, heading: str, next_heading: str) -> str:
    start = section.index(heading)
    return section[start : section.index(next_heading, start)]


def test_manifest_reference_scrub_names_match_scrub_env() -> None:
    """The doc names exactly the allowlisted keys ``scrub_env`` removes."""
    section = _environment_section()
    scrub_bullet = _bullet(section, "**Removed again", "**Desktop hints")
    documented = set(_BACKTICKED_ENV_NAME.findall(scrub_bullet)) & set(
        subprocess_env._SAFE_ENV_KEYS
    )
    planted = {key: "v" for key in subprocess_env._SAFE_ENV_KEYS}
    removed = set(planted) - set(sandbox.scrub_env(planted))

    assert documented == removed, (
        f"docs say scrub_env removes {sorted(documented)} from the allowlist; "
        f"it removes {sorted(removed)}"
    )


def test_manifest_reference_desktop_hints_match_the_route() -> None:
    """The doc's desktop-hint list is ``_OPEN_COMMAND_DESKTOP_ENV_KEYS``, on bytes."""
    section = _environment_section()
    hint_bullet = _bullet(section, "**Desktop hints", "The two user-bus locators")
    documented = set(_BACKTICKED_ENV_NAME.findall(hint_bullet))

    assert documented == set(routes._OPEN_COMMAND_DESKTOP_ENV_KEYS), (
        f"docs desktop hints {sorted(documented)} != "
        f"routes._OPEN_COMMAND_DESKTOP_ENV_KEYS {sorted(routes._OPEN_COMMAND_DESKTOP_ENV_KEYS)}"
    )
