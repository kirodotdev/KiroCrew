"""The gateway settings a spawned app backend's SDK controls read from the environment.

A spawned backend starts with ``minimal_env()``, which keeps only location hints, so a
setting one of the backend SDK's controls reads from the environment would otherwise
be the child's default rather than the gateway's, and the control would answer more
loosely there than here. Two such sets exist, named here in one place:

* the executable check's (``vetted_executable``): the operator's strict
  provider-binary mode, told as ``"1"`` or ``"0"`` so the child can tell "relaxed"
  from "not told", and the project checkout and workspace root whose trees it refuses
  (``provider_check_settings.provider_check_env``). The checkout is also how a backend finds the
  gateway's source checkout (to discover its worktrees, say), and the workspace root is
  sent as the gateway resolved it even when no variable names it;
* the sensitive-path list's (every SDK path check and read): the home overrides it
  anchors on, ``KIRO_HOME`` and ``KIROCREW_OS_HOME``, and each harness's own
  credential home (``CLAUDE_CONFIG_DIR``, ``CODEX_HOME`` and the rest), so a relocated
  credential home is refused in the backend as it is in the gateway.

Each value is a flag or a path, never a secret. Every path is resolved here, once, and
sent fully qualified (``provider_check_settings.qualify_path``), because the backend starts in
another working directory and maybe on another drive: a value it read again against its
own would name another place. The backend SDK's executable check treats a path it was
sent that is not fully qualified as unknown, and checks strictly.
"""

from __future__ import annotations

import os

from kiro_crew import provider_check_settings


def backend_settings_env() -> dict[str, str]:
    """The variables to add to a spawned backend's ``minimal_env()``, by name.

    A root ``minimal_env()`` already passes (``XDG_CONFIG_HOME``, ``APPDATA``) is sent
    again, qualified, so it too reaches the backend as this process reads it. A Windows
    profile folder (``paths_targets._PROFILE_FOLDER_ENVS``) is sent as the root the gateway's
    floor holds (``paths_resolver._qualified_env_root``), no ``~`` expanded; where expanding one
    moves it, the ``~``-expanded root its adapter rows anchor on goes along too
    (``paths_targets._ADAPTER_SPELLING_ENVS``).
    """
    from kiro_crew.security import paths_resolver, paths_targets

    env = provider_check_settings.provider_check_env()
    for name in _sensitive_root_env_names():
        value = os.environ.get(name)
        if name in paths_targets._PROFILE_FOLDER_ENVS:
            value = paths_resolver._qualified_env_root(name)
        elif value:
            value = provider_check_settings.qualify_path(os.path.expanduser(value))
        if value:
            env[name] = value
    for name, spelt in paths_targets._ADAPTER_SPELLING_ENVS.items():
        raw = os.environ.get(name)
        adapter = provider_check_settings.qualify_path(os.path.expanduser(raw)) if raw else None
        if adapter and os.path.normpath(adapter) != env.get(name):
            env[spelt] = adapter  # the adapter rows' own root, as main sent it
    return env


def _sensitive_root_env_names() -> tuple[str, ...]:
    """The environment overrides the sensitive-path list anchors on, ``KIROCREW_HOME`` aside.

    ``KIROCREW_HOME`` is not forwarded from here: the spawn passes the gateway's resolved
    data home under that name itself.
    """
    from kiro_crew.security import paths_targets

    names = [env for _field, env in paths_targets._OVERRIDE_ROOT_ENVS if env != "KIROCREW_HOME"]
    names += paths_targets._ADAPTER_ROOT_ENVS
    return tuple(dict.fromkeys(names))
