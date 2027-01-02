"""Structural lock on ``ChatRuntimeKey``'s completeness.

The key decides WHICH process a chat session may join, so a process-level spawn
input missing from it widens the key silently: two sessions that differ on that
input land on one process and one of them runs under the other's value. The key's
own ``build`` is keyword-only and exhaustive so the mistake cannot be made by
accident at the call site -- but exhaustive is not self-enforcing, because nothing
stops a new input being added somewhere else and never reaching ``build`` at all.

So the shape is locked from outside, over TWO populations, because a process-level
input reaches ``kiro-cli`` through either of two channels:

* a constructor parameter of the runtime that owns the process, and
* a key written into the workspace ``cli.json`` the process reads at startup.

One population alone is not enough: the argv/parameter channel does not carry the
effort level or the Tool Search setting, which travel as files, and a file-only
scan does not carry the model or the sandbox tier. A name in either population
must be either KEYED or listed with the REASON it is not a compatibility
property. An unknown name in either direction fails, so the next person adding a
process-level input has to decide rather than remember.
"""

from __future__ import annotations

import ast
import inspect
import pathlib

from kiro_crew.acp.chat_runtime_sharing_fabric import ChatRuntimeKey
from kiro_crew.acp.runtime import AcpRuntime

#: Runtime constructor parameter -> the key field that carries it.
_SPAWN_INPUT_KEYED = {
    "work_dir": "work_dir",
    "agent": "agent",
    # The raw value the runtime spawns with and reports; ``sandbox_mode`` in the
    # key is the effective tier observed from it (_OBSERVED_KEYED).
    "sandbox_mode": "spawn_sandbox_mode",
    "extra_env": "extra_env",
    "mcp_gateway_overlay": "mcp_gateway_overlay",
    "mcp_gateway_socket": "mcp_gateway_socket",
    "model": "model",
    "acp_backend": "acp_backend",
    "memory_mode": "memory_mode",
    "tool_search": "tool_search",
    "forward_ssh_auth_sock": "forward_ssh_auth_sock",
    "launch_agent": "launch_agent",
    "harness_pin": "harness_pin",
    # The operator's agent.env, read once by the placement and handed to the
    # founding spawn, which otherwise reads it from config at launch.
    "agent_env": "agent_env",
    # The telemetry opt-out, judged once by the placement and sent in the founding
    # KAS initialize, which otherwise judges it at spawn.
    "kas_telemetry": "kas_telemetry",
    # Read once by the placement and used by the founding spawn, which otherwise reads
    # it from config at launch.
    "codex_external_sandbox": "codex_external_sandbox",
    # Whether the session is a Bot's: off KAS a Bot session carries its member id and
    # store in its trust scope, so a Bot and a plain chat never share and two Bots never
    # do. On KAS each session sends its own projection, so the scope leaves them empty.
    "member_context": "trust_scope",
}

#: Runtime constructor parameter -> why it is NOT a compatibility property.
#: A reason, never a boolean: the next reader needs to know why without
#: re-deriving it, and a boolean invites flipping.
_SPAWN_INPUT_NOT_KEYED = {
    "shared_scratch": (
        "The scratch tree a resumed chat was recorded in. Sessions of one scope share "
        "by trust_scope, which IS keyed; a joiner runs in the directory the process it "
        "joins mounts and records that one, so keying the directory only split one "
        "scope into one process per directory it had ever recorded."
    ),
    "max_age_secs": (
        "A recycle threshold, not an input the child behaves differently under. "
        "A hard module default with no config path, so every chat slot passes the "
        "same value; and the harness narrows it AFTER a key would be built, so a "
        "keyed copy would name a threshold the process is not governed by. The "
        "harness is selected by acp_backend, which IS keyed."
    ),
    "max_rss_mb": (
        "Same as max_age_secs: a hard module default, no config path, and narrowed "
        "per harness after the key is built."
    ),
    "expect_mcp_reports": (
        "Whether sessions wait for the MCP readiness ceiling. A hard default with "
        "no config path; the one caller that passes a different value is the "
        "background session path, which does not share a chat runtime."
    ),
    "background_qos": (
        "The Windows background-work mark. Only the sub-agent companion runtime "
        "and a task run's own runtime pass it; a chat runtime, shared placements "
        "included, never does, so every chat slot passes the same False and it "
        "selects no shared process."
    ),
    "crew_agent": (
        "The canonical crew identity for telemetry context and watchdog settings. "
        "Per session, not per process, and it selects no spawn behaviour."
    ),
    "founder_hosts_other_sessions": (
        "Whether the provider starts a process other sessions run on (a task run's), "
        "read only by the KAS handshake's deferral gate (``kas_engine_loader``), which "
        "then pins. A task run's process is never a chat slot, so it selects no shared "
        "process."
    ),
    "founder_session_key": (
        "The chat the process is started for, read only by the KAS handshake's deferral "
        "gate (``kas_engine_loader``). A process that defers through it is published "
        "closed to joins (``chat_joinable``), so no joiner runs under the founder's "
        "``neverDefer``; one that pins sends what it sends without the key."
    ),
    "governance_scope": (
        "The (session key, app) pair whose governance app the KAS projection sends. "
        "Per session, not per process: only the session whose key matches gets the "
        "app, and every other session on the process (a joiner, a subagent) gets "
        "none, for which every app-bound profile counts. So it selects nothing a "
        "joiner inherits."
    ),
    "native_skill_projection": (
        "Whether the runtime may build a native skill projection. A hard default "
        "the chat start path never passes, so every chat runtime carries the same "
        "value; only test and probe callers turn it off."
    ),
}

#: Key field -> the workspace ``cli.json`` writer that produces it, for the
#: fields that reach the process as a FILE rather than as a parameter.
_SETTINGS_KEYED = {
    "reasoning_effort": "_write_cli_overlay",
}

#: Key field -> why it is OBSERVED rather than passed or written: a third channel,
#: for state the process acquires at spawn from somewhere the caller does not hand
#: it. Neither population above can carry these, and a field with no producer at
#: all is dead weight in a compatibility key -- so each names its source here.
_OBSERVED_KEYED = {
    "mask_tree": (
        "The session tree of a session the edition hides or seals directories for "
        "(SandboxPolicy.session_masks), which the launch resolves once for the "
        "session a process is started for. Empty where the edition asks for nothing."
    ),
    "sealed_paths": (
        "What the spawn's sandbox covers only because it exists then: on Linux the home "
        "credential folders and files its tier hides, and, in place of work_dir where the "
        "folder is per session, the project MCP files it seals read-only "
        "(project_mcp_targets via the project_folder wrap option). A session never runs "
        "on a process that left one of these open."
    ),
    "sandbox_mode": (
        "The effective tier: the raw sandbox_mode parameter clamped by the governed "
        "sandbox.min_level floor, which wrap_argv reads at spawn rather than taking "
        "from the caller; a floor raised after a spawn makes two keys of one raw value."
    ),
    "spawn_identity": (
        "The account era the allocator read immediately before start(). The process "
        "authenticates once, at spawn, and every parameter a session passes is "
        "identical before and after a login to another account -- so the era cannot "
        "come from the parameter channel and cannot be left out."
    ),
    "spec_generation": (
        "The stat identity of the --agent spec files the spawn resolves, in the work "
        "directory scope then the user scope. kiro-cli reads that file itself, at "
        "startup, so it is neither a parameter this layer passes nor a file this "
        "layer writes; a grant revoked in it cannot be undone inside a running "
        "process, so two generations must be two keys."
    ),
    "trust_scope": (
        "The person the session's work runs for (admission's binding, else the slot's "
        "creator), then, off KAS, its Bot and memory store from its execution record. "
        "It is no spawn input: co-tenants of one process can read each other's tokens, "
        "so two people must never share one."
    ),
    "tool_surface_pinned": (
        "Whether the session's own spec grants no tool_search loader while Tool Search "
        "is on, read from its projected spec at the start. The handshake decides the "
        "deferral once per process from the founder's spec, so such a session keys its "
        "agent and spec and never shares with another spec's process."
    ),
}

#: Every ``kas_cli_settings`` call the KAS ``initialize`` handshake makes -> what
#: accounts for it. A fourth channel: a user ``cli.json`` setting the handshake
#: READS (no Crew writer takes the lock for it) and sends once per process, so a
#: joiner cannot shed the founder's value. The key field it produces, or why none.
_HANDSHAKE_READS = {
    "kiro_cli_telemetry_enabled": "kas_telemetry",
    "kiro_cli_code_intelligence_enabled": "kas_chat_flags",
    "kiro_cli_knowledge_enabled": "kas_chat_flags",
}
_HANDSHAKE_NOT_KEYED = {
    "with_telemetry_opt_out": (
        "A pure transform of the capabilities dict by the boolean the read above "
        "produced; it reads nothing of its own, so it adds no input."
    ),
}
_HANDSHAKE_MODULE = "src/kiro_crew/acp/runtime_spawn_launch.py"
_HANDSHAKE_FUNCTION = "_handshake_client_capabilities"


def _handshake_settings_calls() -> set[str]:
    """Names of the ``kas_cli_settings.<name>`` the handshake references."""
    source = (_repo_root() / _HANDSHAKE_MODULE).read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == _HANDSHAKE_FUNCTION:
            return {
                sub.attr
                for sub in ast.walk(node)
                if isinstance(sub, ast.Attribute)
                and getattr(sub.value, "id", None) == "kas_cli_settings"
            }
    raise AssertionError(f"{_HANDSHAKE_FUNCTION} not found; this scan proves nothing")


#: Every function that takes the workspace ``cli.json`` lock -> what accounts for
#: it. Either the key field it produces, or the reason it needs none.
_CLI_JSON_WRITERS = {
    "_write_cli_overlay": (
        "Writes chat.modelDefaults.<model>.<family key>.effort. Keyed twice: "
        "reasoning_effort for the level, and model because the row is named by it."
    ),
    "_write_tool_search_overlay": ("Writes the flat toolSearch keys. Keyed as tool_search."),
    "_clear_cli_overlay_effort": (
        "Removes an effort entry rather than contributing a spawn input, so it "
        "adds no compatibility property of its own."
    ),
    "prepare_native_skill_projection": (
        "Writes the skill-discovery inheritance keys and rewrites the projected "
        "agent alias. Its inputs are the work directory and a host environment "
        "switch, and the alias follows the agent -- work_dir and agent are both "
        "keyed, so two sessions with one key project identically; a later start "
        "on the same process leases every agent the replaced projection served."
    ),
}

#: Modules scanned for workspace ``cli.json`` writers: the ones the chat spawn
#: path itself goes through.
_SCANNED_MODULES = (
    "src/kiro_crew/providers/acp_cli_overlay.py",
    "src/kiro_crew/acp/skill_projection_parts/preparation.py",
)

_LOCK_CALL = "workspace_cli_settings_lock"

#: The module holding the one ``ChatRuntimeKey.build`` call site in the tree.
_BUILD_CALL_SITE = "src/kiro_crew/providers/chat_share_fabric.py"


def _repo_root() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parents[1]


def _functions_taking_the_settings_lock(rel_path: str) -> set[str]:
    """Names of functions whose body calls the workspace settings lock."""
    source = (_repo_root() / rel_path).read_text(encoding="utf-8")
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Call):
                continue
            func = sub.func
            called = getattr(func, "id", None) or getattr(func, "attr", None)
            if called == _LOCK_CALL:
                names.add(node.name)
                break
    return names


def _runtime_spawn_inputs() -> set[str]:
    params = inspect.signature(AcpRuntime.__init__).parameters
    return {name for name in params if name != "self"}


def _key_fields() -> set[str]:
    return set(ChatRuntimeKey.__dataclass_fields__)


class TestEveryProcessLevelInputIsKeyedOrExplained:
    def test_no_spawn_input_is_unaccounted_for(self) -> None:
        """A new runtime parameter must be keyed or given a reason."""
        accounted = set(_SPAWN_INPUT_KEYED) | set(_SPAWN_INPUT_NOT_KEYED)
        unknown = _runtime_spawn_inputs() - accounted
        assert not unknown, (
            "process-level spawn input(s) neither keyed nor explained: "
            f"{sorted(unknown)}. Add each to _SPAWN_INPUT_KEYED with the "
            "ChatRuntimeKey field that carries it, or to _SPAWN_INPUT_NOT_KEYED "
            "with the reason it is per-session or host-level. Leaving it out lets "
            "two sessions that differ on it share one process."
        )

    def test_no_mapping_entry_is_stale(self) -> None:
        """A parameter that goes away must not leave its mapping row behind."""
        accounted = set(_SPAWN_INPUT_KEYED) | set(_SPAWN_INPUT_NOT_KEYED)
        stale = accounted - _runtime_spawn_inputs()
        assert not stale, f"mapping names parameters that do not exist: {sorted(stale)}"

    def test_a_parameter_is_not_claimed_both_ways(self) -> None:
        both = set(_SPAWN_INPUT_KEYED) & set(_SPAWN_INPUT_NOT_KEYED)
        assert not both, f"claimed as keyed AND not keyed: {sorted(both)}"

    def test_every_keyed_parameter_names_a_real_field(self) -> None:
        fields = _key_fields()
        wrong = {p: f for p, f in _SPAWN_INPUT_KEYED.items() if f not in fields}
        assert not wrong, f"mapped to key fields that do not exist: {wrong}"

    def test_every_reason_is_a_real_reason(self) -> None:
        """A reason has to explain; a placeholder does not lock anything."""
        thin = {
            name: reason
            for name, reason in _SPAWN_INPUT_NOT_KEYED.items()
            if len(reason.split()) < 8
        }
        assert not thin, f"reasons too thin to be reasons: {sorted(thin)}"


class TestEveryKeyFieldHasAProducer:
    def test_no_key_field_is_orphaned(self) -> None:
        """A field nothing produces cannot discriminate, so it must be justified.

        This is the other direction of the same lock: a key field with no spawn
        input and no settings writer behind it is dead weight, and dead weight in
        a compatibility key reads as protection that is not there.
        """
        produced = (
            set(_SPAWN_INPUT_KEYED.values())
            | set(_SETTINGS_KEYED)
            | set(_OBSERVED_KEYED)
            | set(_HANDSHAKE_READS.values())
        )
        orphaned = _key_fields() - produced
        assert not orphaned, (
            f"key field(s) no spawn input, settings writer or observation produces: "
            f"{sorted(orphaned)}. Either pass the value at the build call site or "
            "drop the field."
        )

    def test_every_observed_field_is_a_real_field_with_a_real_reason(self) -> None:
        """The third channel is prose, so it is held to the same bar as the others."""
        fields = _key_fields()
        unknown = set(_OBSERVED_KEYED) - fields
        assert not unknown, f"observed mapping names fields that do not exist: {unknown}"
        thin = {n: r for n, r in _OBSERVED_KEYED.items() if len(r.split()) < 8}
        assert not thin, f"reasons too thin to be reasons: {sorted(thin)}"

    def test_settings_channel_fields_name_a_real_writer(self) -> None:
        wrong = {f: w for f, w in _SETTINGS_KEYED.items() if w not in _CLI_JSON_WRITERS}
        assert not wrong, f"named writers that are not in the writer mapping: {wrong}"


class TestEverySettingsWriterIsAccountedFor:
    def test_no_cli_json_writer_is_unaccounted_for(self) -> None:
        """A new workspace cli.json writer must say what it contributes.

        The lock is the choke point: every in-product writer of that file takes
        it, so scanning for the lock finds the whole population without a list of
        key names to keep in sync.
        """
        discovered: set[str] = set()
        for rel in _SCANNED_MODULES:
            discovered |= _functions_taking_the_settings_lock(rel)
        unknown = discovered - set(_CLI_JSON_WRITERS)
        assert not unknown, (
            f"function(s) writing the workspace cli.json with nothing said about "
            f"them: {sorted(unknown)}. kiro-cli reads that file once at startup, so "
            "a setting written there is process-level: add the key field it needs, "
            "or record why it needs none."
        )

    def test_the_scan_finds_the_writers_it_is_supposed_to_find(self) -> None:
        """Guard the scan itself: an empty scan would pass the test above."""
        discovered: set[str] = set()
        for rel in _SCANNED_MODULES:
            discovered |= _functions_taking_the_settings_lock(rel)
        assert "_write_cli_overlay" in discovered
        assert "prepare_native_skill_projection" in discovered

    def test_no_writer_mapping_entry_is_stale(self) -> None:
        discovered: set[str] = set()
        for rel in _SCANNED_MODULES:
            discovered |= _functions_taking_the_settings_lock(rel)
        stale = set(_CLI_JSON_WRITERS) - discovered
        assert not stale, f"writer mapping names functions the scan does not see: {sorted(stale)}"


class TestEveryHandshakeReadIsAccountedFor:
    def test_no_handshake_settings_read_is_unaccounted_for(self) -> None:
        """A new ``cli.json`` setting the KAS handshake sends must be keyed or explained."""
        calls = _handshake_settings_calls()
        assert "kiro_cli_telemetry_enabled" in calls, "the scan found nothing it should"
        unknown = calls - set(_HANDSHAKE_READS) - set(_HANDSHAKE_NOT_KEYED)
        assert not unknown, (
            f"kas_cli_settings call(s) in the KAS handshake with nothing said about "
            f"them: {sorted(unknown)}. KAS takes them once per process: key them, or "
            "record why they need no key."
        )
        stale = (set(_HANDSHAKE_READS) | set(_HANDSHAKE_NOT_KEYED)) - calls
        assert not stale, f"handshake mapping names calls that are gone: {sorted(stale)}"

    def test_every_handshake_field_is_a_real_field(self) -> None:
        wrong = {c: f for c, f in _HANDSHAKE_READS.items() if f not in _key_fields()}
        assert not wrong, f"mapped to key fields that do not exist: {wrong}"


def _build_call_keywords() -> list[set[str]]:
    """The keywords each ``ChatRuntimeKey.build`` call site passes, one set per call."""
    source = (_repo_root() / _BUILD_CALL_SITE).read_text(encoding="utf-8")
    per_call: list[set[str]] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if getattr(func, "attr", None) != "build":
            continue
        owner = getattr(func, "value", None)
        if getattr(owner, "id", None) != "ChatRuntimeKey":
            continue
        per_call.append({kw.arg for kw in node.keywords if kw.arg})
    assert per_call, "no ChatRuntimeKey.build call site found; this scan proves nothing"
    return per_call


class TestEveryBuildCallSitePassesEveryField:
    """The field existing is not the same as a call site filling it.

    ``build`` gives every optional field a default, so a field a call site never
    passes is silently constant for the keys that site produces -- the key looks
    like it protects that property while it cannot tell any two sessions apart on
    it.

    Checked PER call site rather than over their union. There are two: the cold
    start, and the rebuild after the runtime died during resume, which has to
    re-key because it joins the dead process's scratch tree. A union would let one
    site cover for the other's omission, which is exactly the shape of the bug --
    the recovery path is the rarer one and so the likelier to be left behind.
    """

    def test_every_key_field_is_passed_by_every_call_site(self) -> None:
        fields = _key_fields()
        gaps = {i: sorted(fields - passed) for i, passed in enumerate(_build_call_keywords())}
        gaps = {i: missing for i, missing in gaps.items() if missing}
        assert not gaps, (
            f"build call site(s) not passing every field: {gaps}. Each missing "
            "field is at its default for the keys that site produces and cannot "
            "discriminate. Pass the value the spawn will really use, read through "
            "the same call the writer of that value uses."
        )

    def test_no_call_site_passes_anything_the_key_does_not_hold(self) -> None:
        fields = _key_fields()
        extra = {i: sorted(p - fields) for i, p in enumerate(_build_call_keywords())}
        extra = {i: names for i, names in extra.items() if names}
        assert not extra, f"call site(s) pass keywords the key has no field for: {extra}"
