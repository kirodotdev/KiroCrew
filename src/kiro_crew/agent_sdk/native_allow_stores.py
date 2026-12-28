"""Each harness's own permission files: the ones that can let it run a tool unasked.

A harness reads these when it starts and honours what they allow, so whoever can
write one decides what a later session may run without a permission prompt. Each
entry is on the write-only tier the way ``~/.kiro/agents`` is: the agent's
file-edit tools are refused (``security.paths_lists._WRITE_PROTECTED_HOME_PATHS``,
anchored under each home variable below) and reads are unchanged. ``agent.env``
refuses those variables, so a store cannot move for the child alone. A shell write
is not fenced here.

``test/test_native_allow_stores.py`` fails when a harness in ``ACP_BACKENDS_KNOWN``
has neither a row here nor a reason in :data:`NATIVE_ALLOW_STORES_NONE`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath

from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_AGY,
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_MIMOCODE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
    ACP_BACKEND_STRANDS,
)

__all__ = [
    "ASK_CUT_FIRST_LEAVES",
    "ASK_CUT_FIRST_PROJECT_STORES",
    "NATIVE_ALLOW_STORES",
    "NATIVE_ALLOW_STORES_NONE",
    "PROJECT_ALLOW_STORES",
    "NativeAllowStore",
    "home_leaves",
    "matches_store",
    "override_anchored_leaves",
    "override_env_vars",
]


@dataclass(frozen=True)
class NativeAllowStore:
    """One permission file (or directory) a harness reads from the user's home."""

    #: ``$HOME``-relative, POSIX separators.
    leaf: str
    #: ``(variable, spelling under it)`` for each variable the harness reads to move
    #: this path.
    overrides: tuple[tuple[str, str], ...] = ()


def _claude(name: str) -> NativeAllowStore:
    return NativeAllowStore(f".claude/{name}", (("CLAUDE_CONFIG_DIR", name), ("CLAUDE_HOME", name)))


def _goose(name: str) -> tuple[NativeAllowStore, ...]:
    # goose reads GOOSE_PATH_ROOT first (``acp.harness.goose.goose_config_dir``), else
    # ~/.config/goose on POSIX and, through its ``etcetera`` Windows app strategy,
    # %APPDATA%\Block\goose\config on Windows.
    overrides = (
        ("GOOSE_PATH_ROOT", f"config/{name}"),
        ("XDG_CONFIG_HOME", f"goose/{name}"),
        ("APPDATA", f"Block/goose/config/{name}"),
    )
    return tuple(
        NativeAllowStore(f"{home}/{name}", overrides)
        for home in (".config/goose", "AppData/Roaming/Block/goose/config")
    )


def _pi(name: str) -> NativeAllowStore:
    return NativeAllowStore(f".pi/agent/{name}", (("PI_CODING_AGENT_DIR", name),))


NATIVE_ALLOW_STORES: Mapping[str, tuple[NativeAllowStore, ...]] = {
    # .claude.json: its user-scope MCP servers, started by an ordinary chat.
    # plugins: plugins it loads, whose hooks and MCP servers run unasked.
    ACP_BACKEND_CLAUDE: (
        _claude("settings.json"),
        _claude("settings.local.json"),
        NativeAllowStore(
            ".claude.json", (("CLAUDE_CONFIG_DIR", ".claude.json"), ("CLAUDE_HOME", ".claude.json"))
        ),
        _claude("plugins"),
    ),
    # permission.yaml: tools under user.always_allow run without a permission request.
    # config.yaml: its extensions block decides what starts at the next spawn.
    ACP_BACKEND_GOOSE: (*_goose("permission.yaml"), *_goose("config.yaml")),
    # plugin(s), tool(s): code it loads into its own process in every project.
    ACP_BACKEND_OPENCODE: tuple(
        NativeAllowStore(f".config/opencode/{name}", (("XDG_CONFIG_HOME", f"opencode/{name}"),))
        for name in (
            "opencode.json",
            "opencode.jsonc",
            "config.json",
            "plugin",
            "plugins",
            "tool",
            "tools",
        )
    ),
    # MiMo Code reads its global config from its own directory under the same XDG
    # root (``resolveMimocodeHome`` and ``Config``'s global load, 0.1.15).
    ACP_BACKEND_MIMOCODE: tuple(
        NativeAllowStore(f".config/mimocode/{name}", (("XDG_CONFIG_HOME", f"mimocode/{name}"),))
        for name in ("mimocode.json", "mimocode.jsonc", "config.json")
    ),
    ACP_BACKEND_CODEX: (NativeAllowStore(".codex/config.toml", (("CODEX_HOME", "config.toml"),)),),
    # extensions: code pi loads into its own process. models.json: provider commands
    # and endpoints it runs and calls. mcp.json: its MCP servers, started by the next chat.
    ACP_BACKEND_PI: (_pi("settings.json"), _pi("extensions"), _pi("models.json"), _pi("mcp.json")),
    # The profile Kiro Crew launches the agy CLI on (``acp.harness.antigravity_cli``):
    # settings.json holds ``permissions`` allow rules, the preset and trusted folders,
    # and config/ its plugins, hooks, MCP servers and projects. Crew rewrites the two
    # files it owns at every spawn and refuses a launch whose config/ holds more.
    ACP_BACKEND_AGY: (
        NativeAllowStore(".gemini-kirocrew/antigravity-cli/settings.json"),
        NativeAllowStore(".gemini-kirocrew/config"),
    ),
    # Its permission settings (allowed tools and URLs, trusted folders, its own hooks)
    # live in config.json, which is already refused to the file tools for reading and
    # writing as its credential leaf (``host_auth``), so it is not listed again here.
    # mcp-config.json: its MCP servers, started at the next spawn without a prompt.
    # installed-plugins: plugins it loads, whose hooks and MCP servers run unasked.
    ACP_BACKEND_COPILOT: tuple(
        NativeAllowStore(f".copilot/{name}", (("COPILOT_HOME", name),))
        for name in ("mcp-config.json", "installed-plugins")
    ),
}

#: The leaves above, then the :data:`PROJECT_ALLOW_STORES` names, whose ``Edit`` ask rules
#: a claude session leaves out first when its command line cannot carry every write-protected
#: ask (``acp.client_claude_file_asks._ask_cuts``): such a session keeps every rule it kept
#: before these rows were added.
ASK_CUT_FIRST_LEAVES: tuple[str, ...] = (
    ".claude.json",
    ".claude/plugins",
    *(f".config/opencode/{name}" for name in ("plugin", "plugins", "tool", "tools")),
    ".pi/agent/models.json",
    ".pi/agent/mcp.json",
)
ASK_CUT_FIRST_PROJECT_STORES: tuple[str, ...] = (".codex/config.toml",)

#: Harnesses with no row above, and why.
NATIVE_ALLOW_STORES_NONE: Mapping[str, str] = {
    ACP_BACKEND_ANTIGRAVITY: "no on-disk tool allow list is known; verified sessions "
    "remain in the required mode=default and ask through session/request_permission",
    ACP_BACKEND_KIRO: "its stores, ~/.kiro/agents, ~/.kiro/settings/mcp.json and the "
    "permissions.yaml / permissions.json rule files under ~/.kiro/settings and "
    "~/.kiro/workspace-roots, are fenced by name in security.paths_lists",
    ACP_BACKEND_KAS: "it runs kiro-cli's engine and reads the same stores as kiro, "
    "the permissions rule files included",
    ACP_BACKEND_DEEPSEEK: "no on-disk allow list is known; every call goes through "
    "Crew's gate extension",
    ACP_BACKEND_STRANDS: "in the Python-project ACP mode Crew runs, the CLI consults "
    "no allow list of its own (its ~/.strands/cli.toml permissions apply to its "
    "terminal UI only); every call raises Crew's gate module interrupt",
}

#: A project's own harness config, refused for the file-edit tools in any directory:
#: each harness reads it from the session's work dir or a parent at launch. A file
#: entry matches as a path's last segments; a trailing ``/`` marks a directory,
#: matched with everything under it.
PROJECT_ALLOW_STORES: tuple[str, ...] = (
    ".claude/settings.json",
    ".claude/settings.local.json",
    # codex: each .codex/config.toml from the project root down (``acp.harness.codex``).
    ".codex/config.toml",
    # opencode: config found walking up from the work dir, and its .opencode dirs
    # (config, agents, plugins, custom tools).
    "opencode.json",
    "opencode.jsonc",
    ".opencode/",
    # pi, once the user trusts the folder: settings (packages, extension paths),
    # MCP servers, and extensions loaded into its process.
    ".pi/settings.json",
    ".pi/mcp.json",
    ".pi/extensions/",
    # MiMo Code, opencode's fork, under its own names (``ConfigPaths`` 0.1.15): config
    # found walking up from the work dir, and its .mimocode dirs (config, agents,
    # commands, plugins), the one in the home directory included.
    "mimocode.json",
    "mimocode.jsonc",
    ".mimocode/",
    # The agy CLI, found from the work dir up to the repository root under any of its
    # four customization folder names: lifecycle hooks, measured on 1.5.28 to run their
    # commands with no permission request, plugins, which bring hooks and MCP
    # servers of their own, and the workspace MCP file, whose servers are commands
    # (``acp.harness.antigravity_cli``).
    *(
        f"{folder}/{leaf}"
        for folder in (".agents", ".agent", "_agents", "_agent")
        for leaf in ("hooks.json", "plugins.json", "plugins/", "mcp_config.json")
    ),
)


def _stores() -> tuple[NativeAllowStore, ...]:
    return tuple(store for stores in NATIVE_ALLOW_STORES.values() for store in stores)


def home_leaves() -> tuple[str, ...]:
    """Every entry's ``$HOME``-relative leaf, for the write-protected list."""
    return tuple(dict.fromkeys(store.leaf for store in _stores()))


def override_anchored_leaves() -> tuple[tuple[str, tuple[str, ...], str], ...]:
    """``(leaf, (variable,), spelling)`` in the shape ``host_auth`` projects."""
    return tuple(
        (store.leaf, (env,), spelling) for store in _stores() for env, spelling in store.overrides
    )


def override_env_vars() -> tuple[str, ...]:
    """Every variable that moves a store, so the gate resolves its root."""
    return tuple(dict.fromkeys(env for store in _stores() for env, _ in store.overrides))


def matches_store(path_str: str, base_dir: str | None = None) -> bool:
    """Whether any form of *path_str* is a project's own harness config.

    These sit in whatever directory a session works in, so a file entry is matched
    by its last segments and a directory entry by its segments anywhere in the path.
    The ``$HOME`` stores, their home-variable spellings and a symlinked config dir are
    anchored by ``security.paths_targets`` like the kiro-cli leaves. Called from
    ``security.paths.sensitive_write_path_refusal``.
    """
    # Circular import: security.paths_lists imports this module.
    from kiro_crew.security.paths_targets import _candidate_forms

    if not path_str:
        return False
    files = [_parts(rel) for rel in PROJECT_ALLOW_STORES if not rel.endswith("/")]
    dirs = [_parts(rel) for rel in PROJECT_ALLOW_STORES if rel.endswith("/")]
    for cand in _candidate_forms(path_str, base_dir):
        segs = tuple(re.split(r"[\\/]+", cand.casefold().rstrip("/\\")))
        if any(segs[-len(tail) :] == tail for tail in files):
            return True
        if any(
            segs[i : i + len(run)] == run for run in dirs for i in range(len(segs) - len(run) + 1)
        ):
            return True
    return False


def _parts(rel: str) -> tuple[str, ...]:
    return tuple(PurePosixPath(rel.casefold()).parts)
