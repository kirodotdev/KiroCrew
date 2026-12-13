"""Opt-in, out-of-tree Kiro CLI ACP executable replacement.

The official KiroHarness launches ``kiro-cli acp --agent NAME`` and does NOT
project that saved agent over ACP session/new. Never reinterpret a missing
projection as an unrestricted BYO session: resolve and freeze an explicit
agent spec before accepting any ACP frames, or fail closed.

This adapter does not register a new Crew backend, impersonate Crew approval,
install Python into Crew, or rewrite host source. It is an experimental path
until the host's Windows executable trust and end-to-end policy gates pass.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from .. import __version__
from ..host.agent_projection import AgentProjection, from_session_params
from ..paths import default_native_cli_sidecar_home, legacy_native_cli_sidecar_paths
from ..platform import current_platform

_AGENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_MAX_SPEC_BYTES = 1024 * 1024
# These are the only Kiro CLI readiness probes delegated to the REAL installed
# CLI. We cannot claim that a BYO provider key is a Kiro login. A probe that
# fails must continue to fail; no synthetic successful identity is produced.
_NATIVE_CLI_ENV = "KIRO_BYO_REAL_KIRO_CLI"
_READ_ONLY_NATIVE_PROBES = frozenset({("whoami",)})
_AGENT_METADATA_FIELDS = frozenset({
    "name", "description", "prompt", "tools", "excludedTools", "allowedTools",
    "mcpServers", "hooks", "resources", "permissions", "includeMcpJson", "model",
})


def native_cli_sidecar_path() -> Path:
    """App-owned pointer that survives Crew's sanitized prerequisite environment.

    RC1 probe children retain LOCALAPPDATA (Windows) / HOME, but strip BYO
    environment variables. This sidecar contains a PATH ONLY, never secrets,
    authorization, approval grants or a replacement for real ``whoami``.

    On macOS this lives under the same application-support base as
    :func:`kiro_byo.paths.app_home`, so app state and the pointer no longer
    split between ``~/Library`` and ``~/.config``. Windows and Linux keep their
    existing locations.
    """
    return default_native_cli_sidecar_home() / "native-cli.json"


def _pointer_present(path: Path) -> bool:
    """True when a sidecar exists, including a broken symbolic link.

    A broken link must not silently fall through to a legacy location: the
    strict reader below reports it as redirected input instead.
    """
    return path.exists() or path.is_symlink()


def _read_native_cli_pointer(sidecar: Path) -> str:
    """Read and validate one pointer file without following unsafe links."""
    if sidecar.is_symlink():
        raise LaunchRefused("native CLI sidecar may not be a symbolic link")
    try:
        if sidecar.stat().st_size > 4096:
            raise LaunchRefused("native CLI sidecar exceeds 4 KiB")
        payload = json.loads(sidecar.read_text(encoding="utf-8-sig"))
    except LaunchRefused:
        raise
    except (OSError, UnicodeError, ValueError) as exc:
        raise LaunchRefused(
            f"{_NATIVE_CLI_ENV} is unset and BYO-owned native CLI pointer "
            f"is unavailable: {type(exc).__name__}"
        ) from exc
    if not isinstance(payload, dict) or set(payload) != {"native_cli"} or not isinstance(payload["native_cli"], str):
        raise LaunchRefused("native CLI sidecar is not a valid explicit CLI pointer")
    return payload["native_cli"].strip()


def _native_cli_path(*, launcher: Path | None = None) -> Path:
    raw = os.environ.get(_NATIVE_CLI_ENV, "").strip()
    if not raw:
        primary = native_cli_sidecar_path()
        legacy = legacy_native_cli_sidecar_paths()
        # Read the legacy macOS location only when the unified path is absent.
        # An existing-but-invalid primary must fail closed rather than be
        # masked by a stale legacy pointer.
        candidates = (primary,) if (_pointer_present(primary) or not legacy) else (primary, *legacy)
        raw = ""
        for sidecar in candidates:
            if not _pointer_present(sidecar):
                continue
            raw = _read_native_cli_pointer(sidecar)
            break
        if not raw:
            # Neither location exists: report the standard unavailable error
            # from the canonical path.
            raw = _read_native_cli_pointer(primary)
    candidate = Path(raw)
    if not raw or not candidate.is_absolute() or not candidate.is_file():
        raise LaunchRefused(
            f"{_NATIVE_CLI_ENV} or the explicit BYO native-cli.json must name "
            "the real installed Kiro CLI executable; no sign-in is simulated"
        )
    if candidate.is_symlink():
        raise LaunchRefused("native CLI path may not be a symbolic link")
    if launcher is not None and current_platform().paths_equal(candidate, launcher):
        raise LaunchRefused("native CLI resolves to the BYO launcher (recursive proxy)")
    return candidate


def delegate_read_only_native_probe(argv: list[str]) -> int:
    """Run exactly the official CLI's read-only readiness checks, unchanged.

    No shell, no generated identity, no fake agent-validation output. In
    particular, no `login`, `update` or arbitrary commands may reach this path.
    """
    permitted = tuple(argv) in _READ_ONLY_NATIVE_PROBES or (
        len(argv) == 4 and argv[:3] == ["agent", "validate", "--path"]
        and Path(argv[3]).is_absolute()
    )
    if not permitted:
        print("kiro-byo-acp: native CLI command not delegated", file=sys.stderr)
        return 2
    try:
        real = _native_cli_path(launcher=Path(sys.argv[0]) if sys.argv[0] else None)
        result = subprocess.run([str(real), *argv], check=False, timeout=45)
        return int(result.returncode)
    except (LaunchRefused, OSError, subprocess.TimeoutExpired) as exc:
        print(f"kiro-byo-acp: native CLI readiness failed: {exc}", file=sys.stderr)
        return 2


class LaunchRefused(ValueError):
    """The selected CLI agent cannot be proved safe to activate."""


def agent_spec_path(name: str, *, agents_root: Path | None = None) -> Path:
    """Only user-global authored agents; no ambient cwd/shadow search."""
    if not _AGENT_NAME.fullmatch(name) or name in {".", ".."}:
        raise LaunchRefused("unsafe --agent name (must be a plain identifier)")
    root = agents_root or Path.home() / ".kiro" / "agents"
    path = root / f"{name}.json"
    # Avoid traversal/absolute paths and source replacement by symlink to a
    # surprising location. Global policies belong to the host, not BYO.
    if path.is_symlink():
        raise LaunchRefused("symbolic-link saved Agent specs are not supported")
    return path


def _read_launch_manifest(name: str, *, agents_root: Path | None = None) -> dict[str, Any]:
    path = agent_spec_path(name, agents_root=agents_root)
    try:
        if path.stat().st_size > _MAX_SPEC_BYTES:
            raise LaunchRefused("saved Agent spec exceeds 1 MiB")
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise LaunchRefused(f"cannot load saved Agent {name!r}: {type(exc).__name__}") from exc
    if not isinstance(obj, dict):
        raise LaunchRefused("saved Agent spec must be a JSON object")
    return obj


def load_launch_agent(name: str, *, agents_root: Path | None = None,
                      manifest: dict[str, Any] | None = None) -> AgentProjection:
    """Resolve a deliberately strict subset of the Kiro saved-agent contract.

    Unrecognized policy features and missing tool visibility refuse launch.
    ``allowedTools`` is never trusted to authorize no-prompt grants: only the
    real ACP client may approve actions. A file can RESTRICT tools, not override
    the host's permission prompts or deny rules.
    """
    obj = manifest if manifest is not None else _read_launch_manifest(name, agents_root=agents_root)
    if obj.get("name") not in (None, name):
        raise LaunchRefused("saved Agent name differs from --agent")
    unknown = sorted(set(obj) - _AGENT_METADATA_FIELDS)
    if unknown:
        raise LaunchRefused(f"saved Agent declares unimplemented fields: {', '.join(unknown[:5])}")
    # An agent without an explicit tool list cannot be assumed equivalent to
    # the host's native Kiro CLI default. The compatibility layer only handles
    # the subset it can prove, not unknown implicit privileges.
    if not isinstance(obj.get("tools"), list):
        raise LaunchRefused("saved Agent must explicitly declare tools")
    if not isinstance(obj.get("prompt"), str):
        raise LaunchRefused("saved Agent must declare an inline prompt string")
    # Prompt file resolution (and permissions.rules) belongs to kiro-cli and is
    # not safe to approximate without auditing its real resolver and grants.
    if obj.get("includeMcpJson") not in (None, False):
        raise LaunchRefused("includeMcpJson=true requires native CLI global MCP discovery")
    if obj.get("model") not in (None, "", "auto"):
        raise LaunchRefused("pinned saved Agent model requires explicit BYO provider mapping")
    if obj.get("permissions"):
        raise LaunchRefused("saved Agent permissions rules need native CLI; adapter refuses")
    if obj.get("hooks"):
        raise LaunchRefused("saved Agent hooks are not implemented by the adapter")
    servers = obj.get("mcpServers")
    if servers is not None and (not isinstance(servers, dict)
                                or any(not isinstance(key, str) or not key.strip()
                                       or not isinstance(value, dict) for key, value in servers.items())):
        raise LaunchRefused("saved Agent mcpServers must be a named object map")
    # Real cli reads its own saved MCP declarations. We only translate the
    # narrow concrete transport subset and retain Crew's approval for calls.
    # Registry pointers, disabled-tools or nonstandard policies are refused.
    _saved_mcp_entries(obj)
    if obj.get("resources"):
        raise LaunchRefused("saved Agent resources require native CLI loading; adapter refuses")
    # Preserve all visibility restrictions; intentionally drop auto-approval.
    projected = {
        "id": name,
        "prompt": obj["prompt"],
        "tools": obj["tools"],
        "excludedTools": obj.get("excludedTools", []),
        "allowedTools": [],
    }
    try:
        agent = from_session_params({"_meta": {"kiro": {
            "modeId": name, "customAgents": [projected],
        }}})
    except ValueError as exc:
        raise LaunchRefused(f"invalid saved Agent tool restriction: {exc}") from exc
    if not agent.active or agent.agent_id != name or agent.allowed_tools:
        raise LaunchRefused("saved Agent projection failed closed")
    return agent


def _saved_mcp_entries(manifest: dict[str, Any]) -> tuple[dict[str, Any], ...]:
    """Translate concrete CLI saved-Agent servers to ACP session entries.

    Only a Kiro-created/author-maintained saved spec is the source. The host
    session overlay wins when it names the same server, just as KiroHarness's
    documented session MCP override does. No saved autoApprove is forwarded.
    Registry references and unsupported restriction fields refuse activation.
    """
    servers = manifest.get("mcpServers") or {}
    entries: list[dict[str, Any]] = []
    for name, item in servers.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(item, dict):
            raise LaunchRefused("malformed saved MCP server declaration")
        if "disabled" in item and not isinstance(item["disabled"], bool):
            raise LaunchRefused(f"MCP server {name!r} declares malformed disabled flag")
        if item.get("disabled") is True:
            # A disabled server cannot be re-enabled by an implicit fallback.
            continue
        unsupported = set(item) - {
            "command", "args", "env", "url", "headers", "type",
            "disabled", "autoApprove", "timeout",
        }
        if unsupported:
            raise LaunchRefused(f"MCP server {name!r} has unsupported restrictions: "
                                + ", ".join(sorted(unsupported)[:4]))
        if item.get("type") == "registry":
            raise LaunchRefused(f"MCP server {name!r} requires official registry governance resolution")
        if item.get("type") not in (None, "", "stdio", "http"):
            raise LaunchRefused(f"MCP server {name!r} declares unsupported transport")
        if "autoApprove" in item and not isinstance(item["autoApprove"], (list, bool)):
            raise LaunchRefused(f"MCP server {name!r} has malformed autoApprove")
        if "timeout" in item and (not isinstance(item["timeout"], (int, float))
                                       or isinstance(item["timeout"], bool)
                                       or not (0 < item["timeout"] <= 300)):
            raise LaunchRefused(f"MCP server {name!r} has malformed timeout")
        cmd = item.get("command")
        url = item.get("url")
        if isinstance(cmd, str) and cmd.strip() and not url:
            if item.get("type") not in (None, "", "stdio"):
                raise LaunchRefused(f"MCP server {name!r} transport disagrees with command")
            args = item.get("args", [])
            env = item.get("env", {})
            if (not isinstance(args, list) or any(not isinstance(a, str) for a in args)
                    or not isinstance(env, dict)
                    or any(not isinstance(k, str) or not isinstance(v, str) for k, v in env.items())):
                raise LaunchRefused(f"MCP server {name!r} has malformed stdio args/env")
            if any("${" in value for value in [cmd, *args, *env.values()]):
                raise LaunchRefused(f"MCP server {name!r} requires native CLI variable interpolation")
            entries.append({"type": "stdio", "name": name, "command": cmd,
                            "args": list(args),
                            "env": [{"name": k, "value": v} for k, v in env.items()]})
        elif isinstance(url, str) and url.startswith(("https://", "http://")) and not cmd:
            if item.get("type") not in (None, "", "http"):
                raise LaunchRefused(f"MCP server {name!r} transport disagrees with URL")
            headers = item.get("headers", {})
            if (not isinstance(headers, dict) or
                    any(not isinstance(k, str) or not isinstance(v, str) for k, v in headers.items())):
                raise LaunchRefused(f"MCP server {name!r} has malformed HTTP headers")
            if "${" in url or any("${" in value for value in headers.values()):
                raise LaunchRefused(f"MCP server {name!r} requires native CLI variable interpolation")
            entries.append({"type": "http", "name": name, "url": url,
                            "headers": [{"name": k, "value": v} for k, v in headers.items()]})
        else:
            raise LaunchRefused(f"MCP server {name!r} lacks a supported concrete transport")
    return tuple(entries)


def _merge_mcp_projection(params: dict[str, Any], saved_entries: tuple[dict[str, Any], ...]) -> dict[str, Any]:
    projected = params.get("mcpServers") or []
    if not isinstance(projected, list):
        raise ValueError("host MCP projection must be a list")
    if any(not isinstance(entry, dict) or not isinstance(entry.get("name"), str)
           or not entry["name"].strip() for entry in projected):
        raise ValueError("host projected malformed MCP server declarations")
    names = [item["name"] for item in projected]
    if len(names) != len(set(names)):
        raise ValueError("host projected duplicate MCP names")
    # A session-scoped host override beats its saved-Agent counterpart.
    # No unapproved entry is invented: saved entries are exactly what the
    # original kiro-cli would discover from its authored --agent path.
    return {**params, "mcpServers": [*projected, *[entry for entry in saved_entries
        if entry["name"] not in names]]}


def inspect_environment(*, agent: str = "", model: str = "") -> dict[str, Any]:
    """Read-only doctor. No imports of host, registry edits, or credential reads."""
    from ..config import config_path

    checks: list[dict[str, Any]] = []
    def add(key: str, status: str, detail: str) -> None:
        checks.append({"check": key, "status": status, "detail": detail})

    cfg = config_path()
    if not cfg.is_file():
        add("catalog", "fail", f"providers.json is missing: {cfg}")
    else:
        try:
            raw = json.loads(cfg.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("expected JSON object")
            add("catalog", "pass", f"readable JSON: {cfg} (model/provider validity not proved)")
        except (OSError, UnicodeError, ValueError) as exc:
            add("catalog", "fail", f"unreadable providers.json: {type(exc).__name__}")
    # JSON syntax alone is not a functioning provider/model pool. Check the
    # actual BYO runtime configuration and resolved user credential provider.
    try:
        from ..config import load_config
        config = load_config()
        provider_count = len(config.providers)
        model_count = len(config.models)
        if provider_count == 0 or model_count == 0:
            add("provider_models", "fail",
                f"No usable BYO provider/model entries ({provider_count} providers, {model_count} models)")
        else:
            add("provider_models", "pass",
                f"BYO runtime resolved {provider_count} providers and {model_count} models (network connectivity not tested)")
    except Exception as exc:
        add("provider_models", "fail", f"BYO runtime provider load failed: {type(exc).__name__}: {exc}")
    if agent:
        try:
            result = load_launch_agent(agent)
            add("agent", "pass", f"{result.agent_id}: restrictive projection; auto-approval disabled")
        except LaunchRefused as exc:
            add("agent", "fail", str(exc))
    else:
        add("agent", "warn", "No --agent selected; Crew launch cannot be validated")
    if model:
        try:
            from ..config import load_catalog_config
            conf = load_catalog_config()
            add("model", "pass" if conf.resolve_model(model) else "fail",
                "model exists in BYO catalogue" if conf.resolve_model(model) else "model is absent from BYO catalogue")
        except Exception as exc:
            add("model", "fail", f"model validation failed: {type(exc).__name__}")
    value = os.environ.get("KIROCREW_KIRO_BIN", "").strip()
    if not value:
        add("host_override", "fail", "KIROCREW_KIRO_BIN is unset in THIS process")
    else:
        path = Path(value)
        valid = path.is_absolute() and current_platform().is_executable(path)
        add("host_override", "pass" if valid else "fail",
            f"{path} (host executable trust check not run)" if valid else "must be an existing absolute executable")
    try:
        native = _native_cli_path()
        add("native_cli_identity", "pass", f"native CLI path configured for real whoami/agent validate: {native}")
    except LaunchRefused as exc:
        add("native_cli_identity", "fail", str(exc))
    add("saved_mcp_projection", "warn", "Saved-Agent concrete MCP transports are merged with host overrides; governance-only MCP specs refuse launch")
    add("windows_trust", "warn", "Actual RC1 snapshot_trusted_acp_executable + GUI session not verified")
    add("host_governance", "warn", "ACP host permission and Bot inheritance must be tested on the target PC")
    return {"ok": not any(c["status"] == "fail" for c in checks),
            "ready_for_unattended_use": False,
            "source_compat": "KiroCrew 0.13.0-rc.1/0740c4ddf3331db6157bf214144d8dfc47c13701",
            "checks": checks}


def _validate_host_mcp_projection(params: dict[str, Any], required: frozenset[str]) -> None:
    if not required:
        return
    entries = params.get("mcpServers")
    if not isinstance(entries, list):
        raise ValueError("host did not project the required saved-Agent MCP servers")
    if any(not isinstance(entry, dict) or not isinstance(entry.get("name"), str)
           or not entry["name"].strip() for entry in entries):
        raise ValueError("host projected malformed MCP server declarations")
    names = [entry["name"] for entry in entries]
    if len(names) != len(set(names)):
        raise ValueError("host projected duplicate MCP names")
    missing = sorted(required.difference(names))
    if missing:
        raise ValueError("host did not authorize/project saved-Agent MCP server(s): "
                         + ", ".join(missing[:8]))


class KiroCliReplacementServer:  # facade composition is local, never a monkey patch
    """Factory to isolate dedicated launch behaviour from normal BYO ACP."""

    @staticmethod
    def build(*, agent: AgentProjection, model: str = "",
              saved_mcp: tuple[dict[str, Any], ...] = (),
              required_host_mcp: frozenset[str] = frozenset()):
        from .acp_server import AcpServer
        from ..host.agent_projection import from_session_params

        policy_fields = {"prompt": agent.prompt, "tools": list(agent.tools),
                         "tools_declared": agent.tools_declared,
                         "excludedTools": list(agent.excluded_tools)}

        def matches_pinned_policy(saved: Any) -> bool:
            return isinstance(saved, dict) and saved.get("id") == agent.agent_id \
                and ("native_tools_disabled" not in saved or saved["native_tools_disabled"] is False) \
                and saved.get("byoDeniedMcpTools", []) == [list(pair) for pair in agent.denied_mcp_tools] \
                and all(saved.get(key) == value for key, value in policy_fields.items())

        class _Server(AcpServer):
            @classmethod
            def _persisted_session_records(cls) -> list[dict[str, Any]]:
                # ACP session/list in the ordinary BYO server enumerates a
                # shared persistent store. The zero-patch replacement is a
                # pinned --agent process: exposing other Agents' session IDs,
                # workspaces and timestamps through list is an identity leak,
                # even when session/load correctly refuses to restore them.
                # Filtering is read-only; no prior history is deleted.
                return [record for record in super()._persisted_session_records()
                        if matches_pinned_policy(record.get("agent"))]

            def _load_persisted_record(self, session_id: str) -> dict[str, Any] | None:
                # The ordinary BYO store is shared across sessions and Agent
                # identities. A replaced kiro-cli process is locked to its
                # --agent; never load another Agent's conversation and then
                # silently rebind the old transcript to this new identity.
                record = super()._load_persisted_record(session_id)
                if record is None:
                    return None
                saved = record.get("agent")
                saved_id = saved.get("id") if isinstance(saved, dict) else None
                if not isinstance(saved_id, str) or saved_id != agent.agent_id:
                    raise ValueError("persisted session Agent does not match pinned --agent")
                # A same-name Agent can be edited after a conversation is
                # recorded. Replaying its old transcript under a newly widened
                # or narrowed policy would blur identity and privilege scope.
                # Require the exact *visibility* policy and prompt that were
                # persisted; never take historic allowedTools as approval.
                if not matches_pinned_policy(saved):
                    raise ValueError("persisted session Agent policy changed; explicit migration required")
                return record

            def _custom_agent_from_params(self, params: dict[str, Any]) -> AgentProjection:
                # Crew can send a modeId without the corresponding customAgents
                # definition. from_session_params() deliberately returns an
                # inactive projection in that situation; NEVER treat an explicit
                # different Agent as permission to silently run the pinned one.
                meta = params.get("_meta")
                if isinstance(meta, dict) and "kiro-byo/no-native-tools" in meta:
                    raise ValueError("pinned --agent does not accept a separate native-tool restriction")
                kiro = meta.get("kiro") if isinstance(meta, dict) else None
                if isinstance(kiro, dict):
                    selected = kiro.get("modeId")
                    if selected is not None and not isinstance(selected, str):
                        raise ValueError("Crew modeId must be a string")
                    if isinstance(selected, str) and selected.strip() not in ("", "default", agent.agent_id):
                        raise ValueError("Crew session Agent disagrees with pinned --agent (different modeId); refusing")
                incoming = from_session_params(params)
                if incoming.active and (
                    incoming.agent_id != agent.agent_id
                    or incoming.prompt != agent.prompt
                    or incoming.tools != agent.tools
                    or incoming.excluded_tools != agent.excluded_tools
                    or incoming.denied_mcp_tools != agent.denied_mcp_tools
                ):
                    raise ValueError("Crew session Agent disagrees with pinned --agent; refusing")
                if isinstance(kiro, dict) and isinstance(kiro.get("customAgents"), list):
                    # Even when modeId='default' caused the generic ACP parser
                    # to produce no active projection, the host must not smuggle
                    # an unselected catalogue past our fixed launch boundary.
                    if kiro["customAgents"] and not incoming.active:
                        raise ValueError("Crew projected Agent definitions without selecting the pinned --agent")
                # File-based saved agents can only restrict visibility. The
                # adapter never accepts out-of-band auto-approval from either
                # JSON or wire-projected customAgents.
                return agent

            def _mcp_from_params(self, params: dict[str, Any]):
                # This check remains for callers requiring host-only governance.
                _validate_host_mcp_projection(params, required_host_mcp)
                return super()._mcp_from_params(_merge_mcp_projection(params, saved_mcp))

            def _handle_session_new_request(self, req_id: Any, params: dict[str, Any]) -> None:
                if model:
                    meta = params.get("_meta")
                    kiro = meta.get("kiro") if isinstance(meta, dict) else None
                    supplied = str(kiro.get("modelId") or "") if isinstance(kiro, dict) else ""
                    if supplied and supplied != model:
                        self.error(req_id, -32602, "host modelId disagrees with pinned --model")
                        return
                    # Treat the process launch flag like the host's explicit
                    # selection; no fabricated Agent or tool permissions.
                    params = {**params, "_meta": {**(meta if isinstance(meta, dict) else {}),
                        "kiro": {**(kiro if isinstance(kiro, dict) else {}), "modelId": model}}}
                return super()._handle_session_new_request(req_id, params)
        return _Server()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kiro-byo-acp", description="Opt-in Kiro CLI ACP replacement; restrictive Agent projection")
    parser.add_argument("--version", action="version", version=f"kiro-byo-acp {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    acp = sub.add_parser("acp", help="ACP stdio child (used by KiroCrew KiroHarness)")
    acp.add_argument("--agent", required=True)
    acp.add_argument("--model", default="")
    acp.add_argument("--agent-engine", choices=("v2",), default="v2")
    doctor = sub.add_parser("doctor", help="read-only host/agent compatibility report")
    doctor.add_argument("--agent", default="kirocrew")
    doctor.add_argument("--model", default="")
    doctor.add_argument("--json", action="store_true", dest="as_json")
    return parser


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if tuple(raw_args) in _READ_ONLY_NATIVE_PROBES or raw_args[:3] == ["agent", "validate", "--path"]:
        return delegate_read_only_native_probe(raw_args)
    args = build_parser().parse_args(raw_args)
    if args.command == "doctor":
        report = inspect_environment(agent=args.agent, model=args.model)
        if args.as_json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            for item in report["checks"]:
                print(f"{item['status'].upper():4} {item['check']}: {item['detail']}")
            print("Windows GUI E2E: NOT VERIFIED (no host mutation performed)")
        return 0 if report["ok"] else 2
    try:
        spec = _read_launch_manifest(args.agent)
        agent = load_launch_agent(args.agent, manifest=spec)
        saved_mcp = _saved_mcp_entries(spec)
        if args.model:
            from ..config import load_config
            if load_config().resolve_model(args.model) is None:
                raise LaunchRefused("--model not found in BYO provider catalogue")
    except (LaunchRefused, ValueError, OSError) as exc:
        print(f"kiro-byo-acp: launch refused: {exc}", file=sys.stderr)
        return 2
    from .acp_server import _force_utf8_std_streams
    _force_utf8_std_streams()
    return KiroCliReplacementServer.build(
        agent=agent, model=args.model, saved_mcp=saved_mcp,
    ).run()


if __name__ == "__main__":
    raise SystemExit(main())
