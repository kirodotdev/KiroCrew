"""Kiro BYO native host-tool runtime.

The runtime is provider-neutral: tool metadata and execution live here, while a
provider adapter only translates schemas into its wire format.  Native tools use
Kiro CLI's canonical public names (read/write/glob/grep/shell) so prompts and
skills can move between the Kiro CLI and Kiro BYO backends without translation.

Filesystem access is governed by an app-owned execution policy (workspace +
allowed roots, read-only flag and sensitive-path denies). Crew alone owns approval
and authorization decisions for calls that survive these hard execution checks;
Kiro BYO does not maintain a second per-tool approval policy.
"""

from __future__ import annotations

import fnmatch
import hashlib
import base64
import io
import stat
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from ..config import home_dir
from ..sandbox import SandboxError, WorkspaceSandboxBackend, create_sandbox
from ..web_tools import SafeWebClient, WebToolError
from ..process_manager import ByteRingBuffer, ProcessError, ProcessManager
from ..process_isolation import child_environment, launch_owned_process
from ..code_intelligence import CodeIntelligenceEngine, CodeIntelligenceError
from ..state_io import _file_transaction_lock
from .text_encoding import TEXT_ENCODINGS, WRITE_ENCODINGS, decode_text, encode_text
from .terminal_encoding import decode_terminal_output


def _document_suffix(suffix: str) -> bool:
    from ..cardinal_modules.catalog import installed
    if installed("format_module"):
        from ..cardinal_modules.format_module.coverage import CREW_PREVIEW
        return suffix in CREW_PREVIEW
    return suffix in {".pdf", ".docx", ".pptx", ".xlsx"}


class NativeToolError(RuntimeError):
    pass


class ToolValidationError(NativeToolError):
    pass


class _DiscoveryInterrupted(Exception):
    pass


class PermissionDecision(str, Enum):
    DENY = "deny"
    HOST_GATE = "host_gate"
    ALLOW = "allow"


from ..native_specs import (
    NATIVE_TOOL_SPECS,
    TOOL_ALIASES,
    NativeRuntimePolicy,
    NativeToolSpec,
    advertised_native_tool_names, available_native_tool_specs,
    native_policy_path,
    _load_native_policy,
)

@dataclass(frozen=True)
class NativeInvocation:
    spec: NativeToolSpec
    arguments: dict[str, Any]
    provider_search_binding: Any = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class _PreparedEdit:
    raw_path: str
    path: Path
    original: bytes
    rendered: bytes
    mode: int


@dataclass(frozen=True)
class NativeToolResult:
    text: str
    touched_paths: tuple[str, ...] = ()
    exit_code: int = 0
    # Provider/session control is intentionally kept out of individual tool
    # schemas.  The runtime only reports that the *current invocation* yielded
    # to the ACP control plane.  TurnRunner decides whether that means ending
    # the turn (cancelled) or injecting a new user steer and replanning.
    interruption: str = ""
    # Transient media is never serialized to tool logs or persisted history.
    inline_images: tuple[tuple[str, str], ...] = ()


class NativePermissionEngine:
    """Harness-local policy seam before Crew's permission/hook gate.

    Read-only is a hard app execution boundary, not an approval policy. Every
    non-denied invocation returns through Crew's host gate so Side Chat, Crewmate
    Permission, hooks and Crew trust rules remain authoritative.
    """

    def __init__(self, policy: NativeRuntimePolicy) -> None:
        self.policy = policy

    def evaluate(self, invocation: NativeInvocation) -> PermissionDecision:
        if self.policy.read_only and (invocation.spec.capability not in {"fs_read", "web_fetch", "web_search", "plan"}
                or (invocation.spec.name == "web_search" and invocation.arguments.get("strategy") == "provider_native")):
            return PermissionDecision.DENY
        # Approval is deliberately not configurable here. Side Chat and each
        # Crewmate's permission policy live at Crew's host boundary.
        return PermissionDecision.HOST_GATE


class AuditLogger:
    def __init__(self) -> None:
        self._lock = threading.Lock()

    @staticmethod
    def _path() -> Path:
        return home_dir() / "data" / "audit" / "native_tools.jsonl"

    def record(
        self,
        *,
        session_id: str,
        call_id: str,
        tool: str,
        capability: str,
        permission: str,
        outcome: str,
        exit_code: int | None,
        touched_paths: tuple[str, ...] = (),
        detail: str = "",
    ) -> None:
        payload = {
            "ts": time.time(),
            "session_id": session_id,
            "call_id": call_id,
            "tool": tool,
            "capability": capability,
            "permission": permission,
            "outcome": outcome,
            "exit_code": exit_code,
            "touched_paths": list(touched_paths[:200]),
            "touched_path_count": len(touched_paths),
            "touched_paths_truncated": len(touched_paths) > 200,
        }
        if detail:
            payload["detail"] = detail[:1000]
        try:
            path = self._path()
            path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
            with self._lock, _file_transaction_lock(path):
                with path.open("a", encoding="utf-8", newline="\n") as fh:
                    fh.write(line)
        except OSError:
            # Audit is best-effort. A hardened deployment can choose to make
            # audit persistence fail closed independently of tool execution.
            return


class GitIgnoreMatcher:
    """Small no-dependency .gitignore subset for discovery tools.

    It intentionally handles the common path/glob/negation cases but is not sold
    as a byte-for-byte gitignore implementation.  The sandbox boundary remains
    authoritative even when ignore matching is imperfect.
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self.rules: list[tuple[bool, str, bool]] = []
        path = root / ".gitignore"
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
                return
            with path.open("rb") as fh:
                lines = fh.read(1024 * 1024 + 1).decode("utf-8-sig", errors="replace").splitlines()
        except OSError:
            return
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            negated = line.startswith("!")
            if negated:
                line = line[1:]
            if not line:
                continue
            directory_only = line.endswith("/")
            line = line.rstrip("/").replace("\\", "/")
            self.rules.append((negated, line, directory_only))

    @staticmethod
    def _matches(rel: str, pattern: str) -> bool:
        rel = rel.replace("\\", "/")
        if rel.startswith("./"):
            rel = rel[2:]
        pattern = pattern[2:] if pattern.startswith("./") else pattern
        anchored = pattern.startswith("/")
        pattern = pattern.lstrip("/")
        candidates = [rel]
        if "/" not in pattern and not anchored:
            candidates.extend(part for part in rel.split("/") if part)
        for candidate in candidates:
            if fnmatch.fnmatchcase(candidate, pattern):
                return True
            if pattern.startswith("**/") and fnmatch.fnmatchcase(candidate, pattern[3:]):
                return True
            if not any(ch in pattern for ch in "*?[") and (
                candidate == pattern or candidate.startswith(pattern + "/")
            ):
                return True
        return False

    def ignored(self, path: Path, *, is_dir: bool = False) -> bool:
        try:
            rel = path.relative_to(self.root).as_posix()
        except ValueError:
            return True
        if rel == ".git" or rel.startswith(".git/"):
            return True
        ignored = False
        for negated, pattern, directory_only in self.rules:
            if directory_only and not is_dir and "/" not in rel:
                continue
            if self._matches(rel, pattern):
                ignored = not negated
        return ignored


class NativeToolRuntime:
    MAX_TEXT_BYTES = 4 * 1024 * 1024
    MAX_LINE_CHARS = 4000

    def __init__(
        self,
        workspace_root: str | os.PathLike[str],
        *,
        additional_roots: tuple[str, ...] = (),
    ) -> None:
        self.policy = _load_native_policy()
        # ACP session roots are client-owned inputs and are merged with the
        # installation's hard policy roots. They do not bypass sensitive-path
        # guards and are re-supplied on every load/resume.
        effective_roots = tuple(self.policy.allowed_roots) + tuple(additional_roots)
        self.sandbox: WorkspaceSandboxBackend = create_sandbox(
            workspace_root,
            allowed_roots=effective_roots,
            read_only=self.policy.read_only,
            policy_path=native_policy_path(),
        )
        self.permission_engine = NativePermissionEngine(self.policy)
        self.audit = AuditLogger()
        self._plan_lock = threading.RLock()
        self._plan_steps: tuple[dict[str, str], ...] = ()
        self._plan_revision = 0
        self._code = CodeIntelligenceEngine(self.sandbox)
        self.refresh_catalogue()
        self._ignore = GitIgnoreMatcher(self.sandbox.root)
        self._web = SafeWebClient(
            timeout_seconds=self.policy.web_timeout_seconds,
            max_bytes=self.policy.web_max_output_bytes,
        )
        self._processes = ProcessManager(
            max_processes=self.policy.process_max_concurrent,
            max_history=self.policy.process_max_history,
            buffer_bytes=self.policy.process_buffer_bytes,
        )

    def refresh_catalogue(self, config: Any = None) -> None:
        """Refresh configured specialist availability at a serialized turn boundary."""
        active_specs = available_native_tool_specs(
            self.policy, tree_sitter_ok=self._code.tree_sitter_available, config=config,
        )
        from ..models.provider_native_search import configured_model
        self._native_search_model = "" if self.policy.read_only else configured_model()
        if self._native_search_model:
            # Advertise the optional strategy only when explicitly enabled by the installation owner.
            updated = []
            for spec in active_specs:
                if spec.name == "web_search":
                    schema = dict(spec.input_schema)
                    props = dict(schema["properties"])
                    props["strategy"] = {**props["strategy"], "enum": ["balanced", "multi_source", "provider_native"],
                        "description": props["strategy"]["description"] + " Provider_native: OPTIONAL separate paid official provider search (OpenAI or Anthropic); prefer the independent balanced or multi_source path unless specifically needed. One attempt per turn, Crew permission required."}
                    schema["properties"] = props
                    spec = replace(spec, input_schema=schema)
                updated.append(spec)
            active_specs = tuple(updated)
        self._active_specs = active_specs
        self._specs = {spec.name: spec for spec in active_specs}

    @property
    def workspace_root(self) -> Path:
        return self.sandbox.root

    def specs(self) -> tuple[NativeToolSpec, ...]:
        return self._active_specs

    def policy_summary(self) -> dict[str, Any]:
        return {
            "read_only": self.policy.read_only,
            "allowed_roots": [str(root) for root in self.sandbox.allowed_roots],
            "policy_path": str(native_policy_path()),
            "web_enabled": self.policy.web_enabled,
            "process_max_concurrent": self.policy.process_max_concurrent,
            "process_max_history": self.policy.process_max_history,
            "process_buffer_bytes": self.policy.process_buffer_bytes,
            "code_intelligence": self._code.status(),
        }

    def tool_specs(
        self, names: set[str] | None = None, *, ui_language: str = "auto",
        allow_provider_search: bool = True,
    ) -> list[dict[str, Any]]:
        selected = None if names is None else {self.canonical_name(name) for name in names}
        tools = [
            spec.to_tool_spec()
            for spec in self.specs()
            if selected is None or spec.name in selected
        ]
        if not allow_provider_search:
            from ..native_specs import WEB_SEARCH_SPEC
            for tool in tools:
                if tool["function"]["name"] == "web_search":
                    props = tool["function"]["parameters"]["properties"]
                    props["strategy"] = dict(WEB_SEARCH_SPEC.input_schema["properties"]["strategy"])
                    props["strategy"]["enum"] = list(props["strategy"]["enum"])
        # Tool schemas may vary by the session's UI language, without changing
        # tool identity or the runtime's canonical schema/validation rules.
        from ..runtime.tool_display import display_locale
        from ..i18n import locale_messages
        try:
            hint = locale_messages(display_locale(ui_language)).get("tool.description.hint", "")
        except (OSError, ValueError):
            hint = ""
        if hint:
            for tool in tools:
                props = tool["function"]["parameters"].get("properties", {})
                if "description" in props:
                    props["description"] = {**props["description"], "description": hint}
        return tools

    @staticmethod
    def canonical_name(name: str) -> str:
        return TOOL_ALIASES.get(name, name)

    def has_tool(self, name: str) -> bool:
        return self.canonical_name(name) in self._specs

    def kind_for(self, name: str) -> str:
        spec = self._specs.get(self.canonical_name(name))
        return spec.acp_kind if spec is not None else "other"

    def capability_for(self, name: str) -> str:
        spec = self._specs.get(self.canonical_name(name))
        return spec.capability if spec is not None else "unknown"

    @staticmethod
    def _require_tool_module(name: str) -> None:
        from ..cardinal.specialist_receipt_contracts import SPECIALIST_TOOLS
        from ..cardinal_modules.catalog import installed
        if name in SPECIALIST_TOOLS and not installed("tool_layer"):
            raise ToolValidationError("Cardinal Tool Module is not installed")

    def validate(self, name: str, arguments: dict[str, Any]) -> NativeInvocation:
        canonical = self.canonical_name(name)
        self._require_tool_module(canonical)
        spec = self._specs.get(canonical)
        if spec is None:
            if self.policy.read_only and canonical in {"write", "edit", "delete_file", "shell", "execute_shell_process", "control_shell_process"}:
                raise ToolValidationError(
                    f"native policy is read-only; {canonical} is disabled by {native_policy_path()}"
                )
            raise ToolValidationError(f"unknown native tool: {name}")
        if not isinstance(arguments, dict):
            raise ToolValidationError("tool arguments must be an object")
        allowed = set(spec.input_schema.get("properties", {}))
        extra = sorted(set(arguments) - allowed)
        if extra:
            raise ToolValidationError(f"unexpected argument(s): {', '.join(extra)}")

        normalized = dict(arguments)
        provider_search_binding = None
        if "description" in normalized:
            desc = normalized["description"]
            if not isinstance(desc, str) or len(desc) > 160:
                raise ToolValidationError("description must be text with at most 160 characters")
        if canonical in {"read", "read_files", "list_directory", "glob", "grep"}:
            normalized["max_chars"] = self._bounded_int(
                normalized.get("max_chars", 48000 if canonical == "read_files" else 24000),
                "max_chars", 1000, 64000,
            )
            normalized["offset"] = self._bounded_int(normalized.get("offset", 1), "offset", 1, 2_000_000_000)
        if canonical == "read":
            normalized["include_sha256"] = self._bool(normalized.get("include_sha256", False), "include_sha256")
            mode = normalized.get("mode", "snapshot")
            encoding = normalized.get("encoding", "auto")
            if mode in {"document", "format", "media", "package"}:
                from ..cardinal_modules.catalog import installed
                if not installed("format_module"):
                    raise ToolValidationError("invalid read mode: Cardinal Format Module is not installed")
            if mode not in spec.input_schema["properties"]["mode"]["enum"] or encoding not in TEXT_ENCODINGS:
                raise ToolValidationError("invalid read mode or encoding")
            if (mode != "snapshot" and normalized["include_sha256"]) or (mode in {"document", "format", "media"} and encoding != "auto"):
                raise ToolValidationError("explicit encoding is for text only and fingerprints are snapshot-only")
            self._require_nonempty_string(normalized, "path")
            if "member" in normalized:
                if mode != "package" or not isinstance(normalized["member"], str) or not 0 < len(normalized["member"]) <= 1024:
                    raise ToolValidationError("member requires package mode and a nonempty name of at most 1024 characters")
            elif mode == "package" and encoding != "auto":
                raise ToolValidationError("package inventory does not accept explicit encoding")
            normalized["offset"] = self._bounded_int(normalized.get("offset", 1), "offset", 1, 2_000_000_000)
            normalized["limit"] = self._bounded_int(normalized.get("limit", 400), "limit", 1, 2000)
        elif canonical == "read_files":
            if normalized.get("mode", "snapshot") not in ("snapshot", "auto"):
                raise ToolValidationError("invalid read_files mode")
            if normalized.get("encoding", "auto") not in TEXT_ENCODINGS:
                raise ToolValidationError("invalid read_files encoding")
            paths = normalized.get("paths")
            if not isinstance(paths, list) or not paths or len(paths) > 20:
                raise ToolValidationError("paths must be an array containing 1 to 20 file paths")
            cleaned: list[str] = []
            for value in paths:
                if not isinstance(value, str) or not value.strip():
                    raise ToolValidationError("each paths item must be a non-empty string")
                cleaned.append(value)
            normalized["paths"] = cleaned
            normalized["offset"] = self._bounded_int(normalized.get("offset", 1), "offset", 1, 2_000_000_000)
            normalized["limit"] = self._bounded_int(normalized.get("limit", 200), "limit", 1, 1000)
        elif canonical == "list_directory":
            normalized["path"] = self._optional_string(normalized.get("path", "."), "path", ".")
            normalized["limit"] = self._bounded_int(normalized.get("limit", 400), "limit", 1, 2000)
        elif canonical == "write":
            self._require_nonempty_string(normalized, "path")
            if not isinstance(normalized.get("content"), str):
                raise ToolValidationError("content must be a string")
            if normalized.get("encoding", "utf-8") not in WRITE_ENCODINGS:
                raise ToolValidationError("invalid write encoding")
            normalized["create_parent"] = self._bool(normalized.get("create_parent", True), "create_parent")
            normalized["create_only"] = self._bool(normalized.get("create_only", False), "create_only")
            self._validate_sha256(normalized)
            if normalized["create_only"] and "expected_sha256" in normalized:
                raise ToolValidationError("create_only and expected_sha256 cannot be combined")
        elif canonical == "edit":
            if "edits" in normalized:
                if set(normalized) - {"edits", "description"}:
                    raise ToolValidationError("edits cannot be combined with single-file arguments")
                edits = normalized["edits"]
                if not isinstance(edits, list) or not 2 <= len(edits) <= 12:
                    raise ToolValidationError("edits must contain 2 to 12 distinct files")
                normalized["edits"] = [self._validate_edit_fields(item) for item in edits]
                if sum(len(text) for item in normalized["edits"] for text in item.values()) > 2 * self.MAX_TEXT_BYTES:
                    raise ToolValidationError("edit batch is too large")
            else:
                self._validate_edit_fields({k: v for k, v in normalized.items() if k != "description"})
        elif canonical == "delete_file":
            self._require_nonempty_string(normalized, "path")
            self._validate_sha256(normalized)
        elif canonical == "glob":
            self._require_nonempty_string(normalized, "pattern")
            normalized["path"] = self._optional_string(normalized.get("path", "."), "path", ".")
            normalized["limit"] = self._bounded_int(normalized.get("limit", 200), "limit", 1, 1000)
            self._validate_relative_pattern(normalized["pattern"])
        elif canonical == "grep":
            self._require_nonempty_string(normalized, "pattern")
            normalized["path"] = self._optional_string(normalized.get("path", "."), "path", ".")
            normalized["glob"] = self._optional_string(normalized.get("glob", "**/*"), "glob", "**/*")
            normalized["case_sensitive"] = self._bool(normalized.get("case_sensitive", True), "case_sensitive")
            normalized["max_results"] = self._bounded_int(normalized.get("max_results", 200), "max_results", 1, 1000)
            self._validate_relative_pattern(normalized["glob"])
            normalized["literal"] = self._bool(normalized.get("literal", False), "literal")
            normalized["context_lines"] = self._bounded_int(normalized.get("context_lines", 0), "context_lines", 0, 5)
            try:
                if not normalized["literal"]:
                    re.compile(normalized["pattern"])
            except re.error as exc:
                raise ToolValidationError(f"invalid regex: {exc}") from exc
        elif canonical == "shell":
            self._require_nonempty_string(normalized, "command")
            normalized["cwd"] = self._optional_string(normalized.get("cwd", "."), "cwd", ".")
            normalized["timeout_seconds"] = self._bounded_number(
                normalized.get("timeout_seconds", self.policy.shell_timeout_seconds),
                "timeout_seconds",
                1.0,
                1800.0,
            )
        elif canonical == "execute_shell_process":
            self._require_nonempty_string(normalized, "command")
            normalized["cwd"] = self._optional_string(normalized.get("cwd", "."), "cwd", ".")
            normalized["initial_wait_ms"] = self._bounded_int(
                normalized.get("initial_wait_ms", 120), "initial_wait_ms", 0, 2000
            )
        elif canonical == "control_shell_process":
            self._require_nonempty_string(normalized, "process_id")
            action = normalized.get("action")
            if action not in {"status", "read", "stdin", "terminate", "kill"}:
                raise ToolValidationError("action must be one of status/read/stdin/terminate/kill")
            normalized["input"] = self._optional_string(normalized.get("input", ""), "input", "")
            normalized["append_newline"] = self._bool(normalized.get("append_newline", False), "append_newline")
            normalized["max_chars"] = self._bounded_int(normalized.get("max_chars", 12000), "max_chars", 256, 50000)
            normalized["grace_seconds"] = self._bounded_number(
                normalized.get("grace_seconds", 2.0), "grace_seconds", 0.05, 10.0
            )
        elif canonical in {"code_symbols", "code_query"}:
            self._require_nonempty_string(normalized, "path")
            normalized["max_results"] = self._bounded_int(normalized.get("max_results", 200), "max_results", 1, 1000)
            normalized["offset"] = self._bounded_int(normalized.get("offset", 1), "offset", 1, 1000000)
            normalized["max_chars"] = self._bounded_int(normalized.get("max_chars", 16000), "max_chars", 2000, 50000)
            if canonical == "code_symbols":
                normalized["name"] = self._optional_string(normalized.get("name", ""), "name", "")
            else:
                self._require_nonempty_string(normalized, "query")
                if len(normalized["query"]) > 8192:
                    raise ToolValidationError("query exceeds 8192 characters")
                normalized["start_line"] = self._bounded_int(normalized.get("start_line", 1), "start_line", 1, 2097153)
                if "end_line" in normalized:
                    normalized["end_line"] = self._bounded_int(normalized["end_line"], "end_line", normalized["start_line"], 2097153)
        elif canonical == "update_plan":
            operation = normalized.get("operation")
            if operation not in {"replace", "get"}:
                raise ToolValidationError("operation must be replace or get")
            if "expected_revision" in normalized:
                if operation != "replace":
                    raise ToolValidationError("expected_revision requires replace")
                normalized["expected_revision"] = self._bounded_int(normalized["expected_revision"], "expected_revision", 0, 2147483647)
            steps = normalized.get("steps", [])
            if not isinstance(steps, list):
                raise ToolValidationError("steps must be an array")
            if operation == "get" and ("steps" in normalized):
                raise ToolValidationError("get cannot include steps")
            if len(steps) > 20:
                raise ToolValidationError("plan exceeds 20 steps")
            cleaned = []
            seen: set[str] = set()
            for step in steps:
                if not isinstance(step, dict) or set(step) != {"id", "title", "status"}:
                    raise ToolValidationError("each step requires only id, title, status")
                sid, title, status = step["id"], step["title"], step["status"]
                if not isinstance(sid, str) or not (1 <= len(sid) <= 48) or not re.fullmatch(r"[A-Za-z0-9_-]+", sid):
                    raise ToolValidationError("invalid plan step id")
                if sid in seen:
                    raise ToolValidationError("duplicate plan step id")
                if not isinstance(title, str) or not (1 <= len(title.strip()) <= 240):
                    raise ToolValidationError("invalid plan step title")
                if not isinstance(status, str) or status not in {"pending", "in_progress", "completed"}:
                    raise ToolValidationError("invalid plan step status")
                seen.add(sid)
                cleaned.append({"id": sid, "title": title.strip(), "status": status})
            if operation == "replace" and sum(x["status"] == "in_progress" for x in cleaned) > 1:
                raise ToolValidationError("only one step may be in_progress")
            normalized["steps"] = cleaned
        elif canonical == "web_fetch":
            self._require_nonempty_string(normalized, "url")
            normalized["max_chars"] = self._bounded_int(normalized.get("max_chars", 30000), "max_chars", 1000, 100000)
            view = normalized.get("view", "auto")
            if not isinstance(view, str) or view not in {"auto", "full"}:
                raise ToolValidationError("invalid web fetch view")
            normalized["view"] = view
            normalized["offset"] = self._bounded_int(normalized.get("offset", 0), "offset", 0, 100000000)
            fingerprint = normalized.get("expected_sha256", "")
            if not isinstance(fingerprint, str) or (fingerprint and not re.fullmatch(r"[a-fA-F0-9]{64}", fingerprint)):
                raise ToolValidationError("invalid expected_sha256")
            normalized["expected_sha256"] = fingerprint
            if "find" in normalized and (not isinstance(normalized["find"], str) or not normalized["find"].strip() or len(normalized["find"]) > 256):
                raise ToolValidationError("find must be 1-256 nonblank characters")
        elif canonical == "web_search":
            self._require_nonempty_string(normalized, "query")
            if len(normalized["query"]) > 500:
                raise ToolValidationError("web query exceeds 500 characters")
            alternatives = normalized.get("additional_queries", [])
            if not isinstance(alternatives, list) or len(alternatives) > 2 or any(
                not isinstance(q, str) or not q.strip() or len(q) > 500 for q in alternatives
            ):
                raise ToolValidationError("additional_queries must contain at most two nonempty queries of at most 500 characters")
            queries = [normalized["query"], *alternatives]
            if len({q.strip() for q in queries}) != len(queries):
                raise ToolValidationError("duplicate web search queries")
            normalized["max_results"] = self._bounded_int(normalized.get("max_results", 8), "max_results", 1, 12)
            language = normalized.get("language", "auto")
            if not isinstance(language, str) or not (language == "auto" or re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8}){0,3}", language)):
                raise ToolValidationError("invalid web search language hint")
            freshness = normalized.get("freshness", "any")
            if not isinstance(freshness, str) or freshness not in {"any", "day", "week", "month", "year"}:
                raise ToolValidationError("invalid web search freshness")
            normalized.update(language=language, freshness=freshness)
            if "strategy" in normalized and normalized["strategy"] not in ("balanced", "multi_source", "provider_native"):
                raise ToolValidationError("invalid web search strategy")
            if "domains" in normalized:
                from ..web_tools import normalize_domains
                try:
                    normalized["domains"] = normalize_domains(normalized["domains"])
                except WebToolError as exc:
                    raise ToolValidationError(str(exc)) from exc
            if normalized.get("strategy") == "provider_native":
                if not self._native_search_model:
                    raise ToolValidationError("provider_native search is not enabled by the installation owner")
                from ..models.provider_native_search import resolve_binding
                try:
                    provider_search_binding = resolve_binding(self._native_search_model)
                except WebToolError as exc:
                    raise ToolValidationError(str(exc)) from exc
                # Actual target appears in host approval, not supplied by the model.
                normalized["provider_model"] = provider_search_binding.key
        elif canonical == "semantic_search":
            self._require_nonempty_string(normalized, "query")
            if len(normalized["query"]) > 1000:
                raise ToolValidationError("semantic query exceeds 1000 characters")
            docs = normalized.get("documents")
            if not isinstance(docs, list) or not 1 <= len(docs) <= 20 or any(
                not isinstance(item, str) or not item.strip() or len(item) > 4000 for item in docs
            ):
                raise ToolValidationError("documents must be 1-20 nonempty text snippets of at most 4000 characters")
            normalized["mode"] = self._optional_string(normalized.get("mode", "auto"), "mode", "auto")
            if normalized["mode"] not in spec.input_schema["properties"]["mode"]["enum"]:
                raise ToolValidationError("semantic search mode is not currently configured")
            normalized["top_n"] = min(len(docs), self._bounded_int(normalized.get("top_n", 5), "top_n", 1, 10))
            for key in ("embedding_model", "rerank_model"):
                normalized[key] = self._optional_string(normalized.get(key, ""), key, "")
                if len(normalized[key]) > 200:
                    raise ToolValidationError(f"{key} is too long")
        elif canonical == "transcribe_audio":
            self._require_nonempty_string(normalized, "file_path")
            normalized["model"] = self._optional_string(normalized.get("model", ""), "model", "")
            normalized["language"] = self._optional_string(normalized.get("language", ""), "language", "")
            normalized["expected_sha256"] = self._optional_string(normalized.get("expected_sha256", ""), "expected_sha256", "")
            if normalized["expected_sha256"] and not re.fullmatch(r"[0-9a-f]{64}", normalized["expected_sha256"]):
                raise ToolValidationError("invalid expected audio SHA-256")
            if len(normalized["model"]) > 200 or len(normalized["file_path"]) > 1024:
                raise ToolValidationError("audio path or model ID is too long")
            if normalized["language"] and not re.fullmatch(r"[a-zA-Z]{2,3}", normalized["language"]):
                raise ToolValidationError("invalid transcription language")
        elif canonical == "synthesize_speech":
            self._require_nonempty_string(normalized, "text")
            if len(normalized["text"]) > 2000:
                raise ToolValidationError("speech text exceeds 2000 characters")
            normalized["model"] = self._optional_string(normalized.get("model", ""), "model", "")
            normalized["voice"] = self._optional_string(normalized.get("voice", ""), "voice", "")
            normalized["format"] = self._optional_string(normalized.get("format", "mp3"), "format", "mp3")
            if len(normalized["model"]) > 200 or (normalized["voice"] and not re.fullmatch(r"[\w-]{1,64}", normalized["voice"])):
                raise ToolValidationError("invalid speech model or voice")
            if normalized["format"] not in {"mp3", "wav"}:
                raise ToolValidationError("unsupported speech format")
        elif canonical == "analyze_image":
            self._require_nonempty_string(normalized, "file_path")
            self._require_nonempty_string(normalized, "prompt")
            if len(normalized["file_path"]) > 2048 or len(normalized["prompt"]) > 4000:
                raise ToolValidationError("image path or prompt is too long")
            normalized["model"] = self._optional_string(normalized.get("model", ""), "model", "")
            normalized["mode"] = self._optional_string(normalized.get("mode", "describe"), "mode", "describe")
            if len(normalized["model"]) > 200 or normalized["mode"] not in {"describe", "ocr"}:
                raise ToolValidationError("invalid vision model or mode")
            if "expected_sha256" in normalized:
                digest = normalized["expected_sha256"]
                if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                    raise ToolValidationError("invalid expected image SHA-256")
        elif canonical == "consult_text":
            from ..cardinal.cardinal_capability import TEXT_CONSULT_TASKS
            self._require_nonempty_string(normalized, "prompt")
            normalized["task"] = self._optional_string(normalized.get("task", "text_generation"), "task", "text_generation")
            normalized["model"] = self._optional_string(normalized.get("model", ""), "model", "")
            if (len(normalized["prompt"]) > 12000 or len(normalized["model"]) > 200
                    or normalized["task"] not in TEXT_CONSULT_TASKS):
                raise ToolValidationError("invalid text consultation parameters")
        elif canonical == "extract_structured":
            self._require_nonempty_string(normalized, "text")
            if len(normalized["text"]) > 12000:
                raise ToolValidationError("structured input exceeds 12000 characters")
            normalized["model"] = self._optional_string(normalized.get("model", ""), "model", "")
            normalized["name"] = self._optional_string(normalized.get("name", "result"), "name", "result")
            if len(normalized["model"]) > 200 or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", normalized["name"]):
                raise ToolValidationError("invalid structured model or name")
            from ..providers.structured_output import StructuredOutputError, validate_schema
            try:
                validate_schema(normalized.get("schema"))
            except StructuredOutputError as exc:
                raise ToolValidationError(str(exc)) from exc
        elif canonical == "video_task":
            self._validate_video_task_arguments(normalized)
        elif canonical == "media_specialist":
            from ..specialized_media import validate_media_arguments, MediaSpecialistError
            try:
                description = normalized.get("description")
                normalized = validate_media_arguments(**{k: v for k, v in normalized.items() if k != "description"})
                if description is not None:
                    normalized["description"] = description
                if normalized["task"] not in spec.input_schema["properties"]["task"]["enum"]:
                    raise MediaSpecialistError("media task is not currently configured")
            except (TypeError, MediaSpecialistError) as exc:
                raise ToolValidationError(str(exc)) from exc
        elif canonical == "generate_image":
            self._require_nonempty_string(normalized, "prompt")
            if len(normalized["prompt"]) > 4000:
                raise ToolValidationError("image prompt exceeds 4000 characters")
            normalized["model"] = self._optional_string(normalized.get("model", ""), "model", "")
            if len(normalized["model"]) > 200:
                raise ToolValidationError("model ID is too long")
            normalized["size"] = self._optional_string(normalized.get("size", "1024x1024"), "size", "1024x1024")
            if normalized["size"] not in {"auto", "512x512", "1024x1024", "1024x1536", "1536x1024"}:
                raise ToolValidationError("unsupported image size")
        return NativeInvocation(spec=spec, arguments=normalized, provider_search_binding=provider_search_binding)

    def _validate_video_task_arguments(self, normalized: dict[str, Any]) -> None:
        """Action-specific video inputs, before asking Crew for approval."""
        self._require_nonempty_string(normalized, "action")
        if normalized["action"] not in {"submit", "status", "download", "reconcile", "cancel"}:
            raise ToolValidationError("unsupported video action")
        if normalized["action"] == "submit":
            self._require_nonempty_string(normalized, "prompt")
            if len(normalized["prompt"]) > 4000:
                raise ToolValidationError("video prompt exceeds 4000 characters")
            normalized["model"] = self._optional_string(normalized.get("model", ""), "model", "")
            normalized["request_key"] = self._optional_string(normalized.get("request_key", ""), "request_key", "")
            normalized["reference_image_path"] = self._optional_string(
                normalized.get("reference_image_path", ""), "reference_image_path", "")
            if "expected_sha256" in normalized:
                digest = normalized["expected_sha256"]
                if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                        or not normalized["reference_image_path"]):
                    raise ToolValidationError("expected_sha256 requires a reference image and a lowercase SHA-256")
            normalized["size"] = self._optional_string(normalized.get("size", "1280x720"), "size", "1280x720")
            normalized["seconds"] = self._bounded_int(normalized.get("seconds", 4), "seconds", 4, 12)
            if (normalized["size"] not in {"1280x720", "720x1280"}
                    or normalized["seconds"] not in {4, 8, 12}
                    or len(normalized["model"]) > 200 or len(normalized["request_key"]) > 120
                    or len(normalized["reference_image_path"]) > 2048):
                raise ToolValidationError("invalid video model, size, duration or request key")
            if "job_id" in normalized or "remote_id" in normalized:
                raise ToolValidationError("submit must not include job identifiers")
        else:
            self._require_nonempty_string(normalized, "job_id")
            if not re.fullmatch(r"[0-9a-f]{64}", normalized["job_id"]):
                raise ToolValidationError("invalid video job ID")
            if normalized["action"] == "reconcile":
                self._require_nonempty_string(normalized, "remote_id")
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", normalized["remote_id"]):
                    raise ToolValidationError("invalid remote video ID")
            elif "remote_id" in normalized:
                raise ToolValidationError("remote_id is only for reconciliation")
            if set(normalized) - ({"action", "job_id", "remote_id", "description"} if normalized["action"] == "reconcile"
                                  else {"action", "job_id", "description"}):
                raise ToolValidationError("extra arguments for video job action")

    def preflight(self, invocation: NativeInvocation) -> tuple[str, ...]:
        """Validate sandbox reachability before asking the host for consent.

        This performs no write, edit, or process launch.  It exists so an
        out-of-root or sensitive-path request fails *before* Crew asks the user
        to approve an operation that Kiro BYO can never execute.
        """
        name = invocation.spec.name
        self._require_tool_module(name)
        args = invocation.arguments
        if name in {"read", "list_directory", "glob", "grep", "code_symbols", "code_query"}:
            path = self.sandbox.resolve_read_path(args.get("path", "."))
            if name == "read":
                self._require_format_for_read(path, args.get("mode", "snapshot"))
            return (self.sandbox.relative_display(path),)
        if name == "read_files":
            paths = tuple(self.sandbox.resolve_read_path(raw) for raw in args["paths"])
            for path in paths:
                self._require_format_for_read(path, args.get("mode", "snapshot"))
                if not path.is_file():
                    raise NativeToolError(f"read_files target is not a regular file: {self.sandbox.relative_display(path)}")
            return tuple(self.sandbox.relative_display(path) for path in paths)
        if name == "write":
            path = self.sandbox.resolve_write_path(args["path"])
            return (self.sandbox.relative_display(path),)
        if name == "edit":
            if "edits" in args:
                return tuple(self.sandbox.relative_display(path) for path in self.edit_batch_paths(args["edits"]))
            path = self.sandbox.resolve_write_path(args["path"])
            if not path.exists() or not path.is_file():
                raise NativeToolError(
                    f"edit target is not an existing regular file: {self.sandbox.relative_display(path)}"
                )
            return (self.sandbox.relative_display(path),)
        if name == "delete_file":
            path = self.sandbox.resolve_write_path(args["path"])
            if not path.exists() or not path.is_file():
                raise NativeToolError(
                    f"delete_file target is not an existing regular file: {self.sandbox.relative_display(path)}"
                )
            return (self.sandbox.relative_display(path),)
        if name in {"shell", "execute_shell_process"}:
            cwd = self.sandbox.resolve_cwd(args.get("cwd", "."))
            return (self.sandbox.relative_display(cwd),)
        if name == "control_shell_process":
            # The session-local ProcessManager is the ownership boundary.
            self._processes.get(args["process_id"])
            return (args["process_id"],)
        if name == "web_fetch":
            # DNS/SSRF validation is repeated at execution and on every redirect.
            # Keep WebToolError behind the NativeToolRuntime abstraction: TurnRunner
            # knows how to turn NativeToolError into a failed tool result, whereas
            # leaking WebToolError would incorrectly abort the whole ACP prompt.
            try:
                self._web._assert_public_url(args["url"])
            except WebToolError as exc:
                raise NativeToolError(str(exc)) from exc
            return (args["url"],)
        if name == "web_search":
            return tuple(f"search:{q}" for q in [args["query"], *args.get("additional_queries", [])])

        if name == "semantic_search":
            return ("semantic:explicit-snippets",)
        if name == "consult_text":
            return ("consultation:explicit-text",)
        if name == "extract_structured":
            return ("structured:explicit-text",)
        if name == "analyze_image":
            from ..specialized_vision import image_input
            path, _, _, _ = image_input(self.sandbox, args["file_path"], inspect_only=True)
            return (path,)
        if name == "transcribe_audio":
            from ..specialized_audio import audio_input
            path, _ = audio_input(self.sandbox, args["file_path"], inspect_only=True)
            return (self.sandbox.relative_display(path),)
        if name == "media_specialist":
            from ..specialized_media import preflight_media, MediaSpecialistError
            try:
                return preflight_media(self.sandbox, **{k: v for k, v in args.items() if k != "description"})
            except MediaSpecialistError as exc:
                raise NativeToolError(str(exc)) from exc
        if name in {"generate_image", "synthesize_speech", "video_task"}:
            if name != "video_task" or args["action"] in {"submit", "download"}:
                from ..runtime.workspace_artifacts import WorkspaceArtifactError, media_output_scope
                try:
                    media_output_scope(self.sandbox)
                except WorkspaceArtifactError as exc:
                    raise NativeToolError(str(exc)) from exc
            if name == "video_task" and args["action"] == "submit" and args.get("reference_image_path"):
                from ..specialized_media_reference import read_generated_image
                try:
                    read_generated_image(self.sandbox, args["reference_image_path"], inspect_only=True)
                except ValueError as exc:
                    raise NativeToolError(str(exc)) from exc
                return (self.sandbox.relative_display(self.sandbox.resolve_read_path(args["reference_image_path"])),
                        "video:async-job")
            return ("video:async-job" if name == "video_task" else
                    "speech:workspace-output" if name == "synthesize_speech" else "image:workspace-output",)
        raise NativeToolError(f"unknown native tool during preflight: {name}")

    def required_scope_roots(self, invocation: NativeInvocation) -> tuple[Path, ...]:
        """Return out-of-scope directories required by one invocation.

        The result is advisory only: no scope is changed here. TurnRunner routes
        these roots through KiroCrew's ``session/request_permission`` surface and
        calls :meth:`grant_scope_roots` only after the user/host approves.
        """
        name = invocation.spec.name
        args = invocation.arguments
        requested: list[Path] = []

        def add(value: str, *, for_write: bool = False) -> None:
            root = self.sandbox.scope_root_for_path(value, for_write=for_write)
            if not self.sandbox.root_is_allowed(root):
                requested.append(root)

        if name in {"read", "list_directory", "glob", "grep", "code_symbols", "code_query", "transcribe_audio", "analyze_image"}:
            add(str(args.get("file_path" if name in {"transcribe_audio", "analyze_image"} else "path", ".")))
        elif name == "read_files":
            for raw in args["paths"]:
                add(str(raw))
        elif name == "write":
            add(str(args["path"]), for_write=True)
        elif name in {"edit", "delete_file"}:
            if "edits" not in args:
                add(str(args["path"]))
        elif name in {"shell", "execute_shell_process"}:
            add(str(args.get("cwd", ".")))

        deduped: list[Path] = []
        seen: set[str] = set()
        for root in requested:
            key = os.path.normcase(os.path.abspath(os.fspath(root)))
            if key in seen:
                continue
            seen.add(key)
            deduped.append(root)
        return tuple(deduped)

    def grant_scope_roots(self, roots: tuple[Path, ...]) -> tuple[Path, ...]:
        """Apply approved roots and return only roots newly added this time."""
        added: list[Path] = []
        try:
            for root in roots:
                resolved, was_added = self.sandbox.grant_root(root)
                if was_added:
                    added.append(resolved)
        except BaseException:
            self.revoke_scope_roots(tuple(added))
            raise
        return tuple(added)

    def revoke_scope_roots(self, roots: tuple[Path, ...]) -> None:
        """Undo roots created for an ``allow_once`` permission selection."""
        for root in reversed(roots):
            self.sandbox.revoke_root(root)

    @staticmethod
    def _require_nonempty_string(args: dict[str, Any], key: str) -> None:
        value = args.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ToolValidationError(f"{key} must be a non-empty string")

    @staticmethod
    def _optional_string(value: Any, key: str, default: str) -> str:
        if value is None:
            return default
        if not isinstance(value, str):
            raise ToolValidationError(f"{key} must be a string")
        return value or default

    @staticmethod
    def _bounded_int(value: Any, key: str, minimum: int, maximum: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ToolValidationError(f"{key} must be an integer")
        if value < minimum or value > maximum:
            raise ToolValidationError(f"{key} must be between {minimum} and {maximum}")
        return value

    @staticmethod
    def _bounded_number(value: Any, key: str, minimum: float, maximum: float) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ToolValidationError(f"{key} must be a number")
        number = float(value)
        if number < minimum or number > maximum:
            raise ToolValidationError(f"{key} must be between {minimum:g} and {maximum:g}")
        return number

    @staticmethod
    def _bool(value: Any, key: str) -> bool:
        if not isinstance(value, bool):
            raise ToolValidationError(f"{key} must be a boolean")
        return value

    @staticmethod
    def _validate_relative_pattern(pattern: str) -> None:
        if "\x00" in pattern:
            raise ToolValidationError("glob patterns may not contain NUL")
        # The path/search-root argument is canonicalized separately and may point
        # at another allowed root.  Keep the wildcard itself relative so the glob
        # engine cannot enumerate one drive/root and filter after the fact.
        if pattern.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", pattern):
            raise ToolValidationError("glob patterns must be relative to the search path")
        if any(part == ".." for part in re.split(r"[\\/]", pattern)):
            raise ToolValidationError("glob patterns may not contain '..'; put traversal in path instead")

    def _ignored(self, path: Path, *, is_dir: bool, matcher: GitIgnoreMatcher | None = None) -> bool:
        try:
            path.relative_to(self.sandbox.root)
        except ValueError:
            return False
        return (matcher or self._ignore).ignored(path, is_dir=is_dir)

    def _update_plan(self, args: dict[str, Any]) -> NativeToolResult:
        # One NativeToolRuntime belongs to one ACP session. This is an in-memory
        # progress board, never a second Crew task queue or permission grant.
        with self._plan_lock:
            if args["operation"] == "replace":
                expected = args.get("expected_revision")
                if expected is not None and expected != self._plan_revision:
                    raise NativeToolError("plan revision conflict; get the current plan before replacing")
                candidate = tuple(dict(s) for s in args["steps"])
                if candidate != self._plan_steps:
                    self._plan_steps = candidate
                    self._plan_revision += 1
            revision = self._plan_revision
            steps = [dict(s) for s in self._plan_steps]
        return NativeToolResult(text=json.dumps({
            "scope": "current_session_only", "durable": False,
            "scheduled_by_crew": False, "revision": revision, "steps": steps,
        }, ensure_ascii=False))

    def execute(
        self,
        invocation: NativeInvocation,
        *,
        cancel_event: threading.Event | None = None,
        interrupt_probe: Callable[[], str | None] | None = None,
        specialist_route: tuple[str, str] | None = None,
        provider_search_admitted: bool = False,
    ) -> NativeToolResult:
        name = invocation.spec.name
        self._require_tool_module(name)
        if name == "update_plan":
            return self._update_plan(invocation.arguments)
        if name in {"read", "read_files", "list_directory", "glob", "grep"}:
            def check() -> None:
                reason = self._native_interruption(cancel_event, interrupt_probe)
                if reason:
                    raise _DiscoveryInterrupted(reason)
            try:
                check()
                return {"read": self._read, "read_files": self._read_files,
                        "list_directory": self._list_directory, "glob": self._glob,
                        "grep": self._grep}[name](invocation.arguments, check=check)
            except _DiscoveryInterrupted as exc:
                return NativeToolResult(text="Discovery interrupted before completion.",
                                        exit_code=130, interruption=str(exc))
        if name == "write":
            return self._write(invocation.arguments)
        if name == "edit":
            if "edits" in invocation.arguments:
                return self.execute_edit_batch(invocation.arguments["edits"], interrupt_probe=interrupt_probe)
            return self._edit(invocation.arguments)
        if name == "delete_file":
            return self._delete_file(invocation.arguments)
        if name == "shell":
            return self._shell(
                invocation.arguments,
                cancel_event=cancel_event,
                interrupt_probe=interrupt_probe,
            )
        if name == "execute_shell_process":
            return self._execute_shell_process(
                invocation.arguments,
                cancel_event=cancel_event,
                interrupt_probe=interrupt_probe,
            )
        if name == "control_shell_process":
            return self._control_shell_process(
                invocation.arguments,
                cancel_event=cancel_event,
                interrupt_probe=interrupt_probe,
            )
        if name in {"code_symbols", "code_query"}:
            def check_code() -> None:
                reason = self._native_interruption(cancel_event, interrupt_probe)
                if reason:
                    raise _DiscoveryInterrupted(reason)
            try:
                args = invocation.arguments
                common = dict(max_results=args["max_results"], offset=args["offset"],
                              max_chars=args["max_chars"], check=check_code)
                if name == "code_symbols":
                    payload = self._code.symbols(args["path"], name=args["name"], **common)
                else:
                    payload = self._code.query(args["path"], args["query"], start_line=args["start_line"],
                                               end_line=args.get("end_line"), **common)
                check_code()
                return NativeToolResult(text=json.dumps(payload, ensure_ascii=False),
                                        touched_paths=(str(payload["path"]),))
            except _DiscoveryInterrupted as exc:
                return NativeToolResult(text="Code analysis interrupted before completion.",
                                        exit_code=130, interruption=str(exc))
            except CodeIntelligenceError as exc:
                raise NativeToolError(str(exc)) from exc
        if name == "web_fetch":
            try:
                return NativeToolResult(
                    text=self._web.fetch(invocation.arguments["url"], max_chars=invocation.arguments["max_chars"],
                                         view=invocation.arguments["view"], offset=invocation.arguments["offset"],
                                         expected_sha256=invocation.arguments["expected_sha256"],
                                         **({"find": invocation.arguments["find"]} if "find" in invocation.arguments else {})),
                    touched_paths=(invocation.arguments["url"],),
                )
            except WebToolError as exc:
                raise NativeToolError(str(exc)) from exc
        from ..cardinal.specialist_receipt_contracts import SPECIALIST_TOOLS
        if name in SPECIALIST_TOOLS:
            from ..cardinal_modules.tool_layer.execution import execute as execute_specialist
            return execute_specialist(self, invocation, specialist_route=specialist_route,
                                      interrupt_probe=interrupt_probe)
        if name == "web_search":
            try:
                args = invocation.arguments
                queries = [args["query"], *args.get("additional_queries", [])]
                if args.get("strategy") == "provider_native":
                    if self.policy.read_only:
                        raise NativeToolError("Native search paid delegation is disabled by read-only policy")
                    if not provider_search_admitted or invocation.provider_search_binding is None:
                        raise NativeToolError("Provider native search requires authorized ACP dispatch")
                    from ..models.provider_native_search import search
                    text = search(invocation.provider_search_binding, args, self._web,
                        should_interrupt=lambda: bool(self._native_interruption(cancel_event, interrupt_probe)))
                    reason = self._native_interruption(cancel_event, interrupt_probe)
                    return NativeToolResult(text=text, touched_paths=tuple(f"search:{q}" for q in queries),
                        exit_code=130 if reason else 1 if json.loads(text)["status"] == "failed" else 0,
                        interruption=reason or "")
                options = {k: args[k] for k in ("max_results", "language", "freshness", "domains", "strategy") if k in args}
                if len(queries) == 1:
                    if cancel_event is not None or interrupt_probe is not None:
                        options["should_interrupt"] = lambda: bool(self._native_interruption(cancel_event, interrupt_probe))
                    text = self._web.search(queries[0], **options)
                    reason = self._native_interruption(cancel_event, interrupt_probe)
                    return NativeToolResult(text=text, touched_paths=(f"search:{queries[0]}",),
                                            exit_code=130 if reason else 0, interruption=reason or "")
                text = self._web.search_many(queries, **options,
                    should_interrupt=lambda: bool(self._native_interruption(cancel_event, interrupt_probe)))
                reason = self._native_interruption(cancel_event, interrupt_probe)
                payload = json.loads(text)
                status = payload["status"]
                attempted = tuple(f"search:{report['query']}" for report in payload["queries"]
                                  if report["status"] in {"ok", "failed"})
                return NativeToolResult(text=text, touched_paths=attempted,
                    exit_code=130 if reason else 1 if status == "failed" else 0, interruption=reason or "")
            except WebToolError as exc:
                reason = self._native_interruption(cancel_event, interrupt_probe)
                if reason:
                    return NativeToolResult(text="Search interrupted; results unavailable.", exit_code=130, interruption=reason)
                raise NativeToolError(str(exc)) from exc
        raise NativeToolError(f"native tool has no executor: {name}")

    def _read_files(self, args: dict[str, Any], *, check: Callable[[], None]) -> NativeToolResult:
        # Allocate a fair per-file budget up front; no early file can consume the batch.
        targets = []
        for raw in args["paths"]:
            check()
            target = self.sandbox.resolve_read_path(raw)
            if not target.is_file():
                raise NativeToolError(f"read_files target is not a regular file: {self.sandbox.relative_display(target)}")
            mode = "document" if args.get("mode") == "auto" and _document_suffix(target.suffix.lower()) else "snapshot"
            targets.append((str(target), self.sandbox.relative_display(target), mode))
        documents = sum(mode == "document" for _, _, mode in targets)
        if documents > 4:
            raise NativeToolError("read_files auto mode supports at most four documents per batch; split batch")
        headers = [f"===== {display} =====\n" for _, display, _ in targets]
        budget = (args["max_chars"] - sum(map(len, headers)) - 2 * (len(headers)-1)) // len(headers)
        if budget < (1000 if documents else 256):
            raise NativeToolError("max_chars is too small for this many paths; increase budget or split batch")
        sections: list[str] = []
        touched: list[str] = []
        for (raw, _, mode), header in zip(targets, headers):
            check()
            result = self._read({"path": raw, "offset": args["offset"], "limit": args["limit"],
                                 "max_chars": budget, "mode": mode, "encoding": "auto" if mode == "document" else args.get("encoding", "auto")}, check=check)
            touched.extend(result.touched_paths)
            sections.append(header + result.text)
        return NativeToolResult(text="\n\n".join(sections), touched_paths=tuple(touched))

    def _list_directory(self, args: dict[str, Any], *, check: Callable[[], None]) -> NativeToolResult:
        path = self.sandbox.resolve_read_path(args["path"])
        display = self.sandbox.relative_display(path)
        if not path.is_dir():
            raise NativeToolError(f"list_directory target is not a directory: {display}")
        matcher = GitIgnoreMatcher(self.sandbox.root)
        def entries():
            try:
                # Resolve only after checking cancellation; do not follow redirecting entries.
                children = sorted(path.iterdir(), key=lambda p: (p.name.casefold(), p.name))
            except OSError as exc:
                raise NativeToolError(f"cannot list directory {display}: {exc}") from exc
            for child in children:
                check()
                resolved = self._discovery_child(child, matcher)
                if resolved is not None:
                    yield self.sandbox.relative_display(resolved) + ("/" if resolved.is_dir() else "")
        text = self._page_output(entries(), args["offset"], args["limit"], args["max_chars"], "empty directory")
        return NativeToolResult(text=text, touched_paths=(display,))

    @staticmethod
    def _validate_sha256(args: dict[str, Any]) -> None:
        if "expected_sha256" in args and (not isinstance(args["expected_sha256"], str)
                or not re.fullmatch(r"[0-9a-fA-F]{64}", args["expected_sha256"])):
            raise ToolValidationError("expected_sha256 must contain 64 hexadecimal characters")

    def _file_bytes(self, path: Path) -> bytes:
        with path.open("rb") as handle:
            raw = handle.read(self.MAX_TEXT_BYTES + 1)
        if len(raw) > self.MAX_TEXT_BYTES:
            raise NativeToolError("file exceeds native text/version limit")
        return raw

    @staticmethod
    def _assert_digest(raw: bytes, args: dict[str, Any]) -> None:
        expected = args.get("expected_sha256")
        if expected is not None and hashlib.sha256(raw).hexdigest() != expected.lower():
            raise NativeToolError("file changed; read the current version before retrying")

    def _assert_file_version(self, path: Path, args: dict[str, Any]) -> None:
        if "expected_sha256" in args:
            if not path.is_file():
                raise NativeToolError("file changed; expected an existing regular file")
            self._assert_digest(self._file_bytes(path), args)

    def _delete_file(self, args: dict[str, Any]) -> NativeToolResult:
        if self.policy.read_only:
            raise NativeToolError("native policy is read-only; delete_file is disabled")
        path = self.sandbox.resolve_write_path(args["path"])
        display = self.sandbox.relative_display(path)
        if not path.exists() or not path.is_file():
            raise NativeToolError(f"delete_file target is not an existing regular file: {display}")
        self._assert_file_version(path, args)
        try:
            path.unlink()
        except OSError as exc:
            raise NativeToolError(f"cannot delete {display}: {exc}") from exc
        return NativeToolResult(text=f"Deleted {display}", touched_paths=(display,))

    @staticmethod
    def _atomic_write(path: Path, content: str | bytes, *, create_parent: bool, mode: int | None = None,
                      before_commit: Callable[[], None] | None = None, create_only: bool = False) -> None:
        parent = path.parent
        if create_parent:
            parent.mkdir(parents=True, exist_ok=True)
        if not parent.is_dir():
            raise NativeToolError(f"parent directory does not exist: {parent}")
        tmp_path: Path | None = None
        try:
            fd, raw_tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=parent)
            tmp_path = Path(raw_tmp)
            with os.fdopen(fd, "wb") as handle:
                handle.write(content.encode("utf-8") if isinstance(content, str) else content)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            if mode is not None:
                tmp_path.chmod(mode)
            # Sharing/lock violations can be transient on Windows (Office,
            # antivirus, editors). Never relax ACLs or clear the target's
            # read-only flag. Revalidate the original mutation on every retry.
            for attempt in range(3):
                if before_commit is not None:
                    before_commit()
                try:
                    if create_only:
                        # Windows rename is no-replace; POSIX rename is not.
                        if os.name == "nt":
                            os.rename(tmp_path, path)
                            tmp_path = None
                        else:
                            os.link(tmp_path, path)
                    else:
                        os.replace(tmp_path, path)
                        tmp_path = None
                    break
                except OSError as exc:
                    if getattr(exc, "winerror", None) not in (32, 33):
                        raise
                    if attempt == 2:
                        raise NativeToolError(f"cannot write {path}: Windows file is in use or locked; close the application holding it and retry") from exc
                    time.sleep((0.025, 0.1)[attempt])
        except OSError as exc:
            raise NativeToolError(f"cannot write {path}: {exc}") from exc
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _write(self, args: dict[str, Any]) -> NativeToolResult:
        path = self.sandbox.resolve_write_path(args["path"])
        display = self.sandbox.relative_display(path)
        def check_target() -> None:
            if self.sandbox.resolve_write_path(args["path"]) != path:
                raise NativeToolError("write target changed")
            if args["create_only"] and path.exists():
                raise NativeToolError("destination already exists")
            self._assert_file_version(path, args)
        check_target()
        mode = stat.S_IMODE(path.stat().st_mode) if path.is_file() else None
        try:
            encoded = encode_text(args["content"], args.get("encoding", "utf-8"))
        except (ValueError, LookupError) as exc:
            raise NativeToolError(f"cannot encode file: {exc}") from exc
        self._atomic_write(path, encoded, create_parent=args["create_parent"], mode=mode,
                           before_commit=check_target, create_only=args["create_only"])
        # Re-resolve after creation so a concurrent junction/symlink swap cannot
        # silently turn a successful result into a claim about an escaped target.
        resolved = self.sandbox.resolve_read_path(path)
        if resolved != path.resolve(strict=True):
            raise NativeToolError("written path changed during canonical verification")
        size = len(encoded)
        return NativeToolResult(
            text=f"Wrote {size} bytes to {display}",
            touched_paths=(display,),
        )

    _HUNK_RE = re.compile(
        r"^@@\s+-(?P<old_start>\d+)(?:,(?P<old_count>\d+))?\s+"
        r"\+(?P<new_start>\d+)(?:,(?P<new_count>\d+))?\s+@@"
    )

    @classmethod
    def _apply_unified_patch(cls, original: str, patch: str) -> str:
        def split_ending(line: str) -> tuple[str, str]:
            text = line.rstrip("\r\n")
            return text, line[len(text):]

        original_lines = [split_ending(line) for line in io.StringIO(original, newline="")]
        fallback_ending = next((ending for _, ending in original_lines if ending), "\n")
        patch_lines = patch.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        out: list[tuple[str, str]] = []
        cursor = index = hunks = 0
        while index < len(patch_lines):
            line = patch_lines[index]
            match = cls._HUNK_RE.match(line)
            if match is None:
                if hunks and line:
                    raise NativeToolError("unexpected content after patch hunk")
                index += 1
                continue
            hunks += 1
            old_start = int(match.group("old_start"))
            old_count = int(match.group("old_count") or "1")
            new_count = int(match.group("new_count") or "1")
            target = old_start if old_count == 0 else old_start - 1
            if target < cursor or target > len(original_lines):
                raise NativeToolError(f"patch hunk starts outside current file at old line {old_start}")
            out.extend(original_lines[cursor:target])
            cursor = target
            consumed = produced = 0
            nearby = original_lines[max(0, target - 1):target + 1]
            ending = next((sep for _, sep in reversed(nearby) if sep), fallback_ending)
            index += 1
            while (consumed < old_count or produced < new_count) and index < len(patch_lines):
                body = patch_lines[index]
                prefix = body[:1]
                if prefix not in {" ", "+", "-"}:
                    break
                index += 1
                no_newline = index < len(patch_lines) and patch_lines[index] == "\\ No newline at end of file"
                if no_newline:
                    index += 1
                content = body[1:]
                if prefix in {" ", "-"}:
                    if consumed >= old_count:
                        raise NativeToolError("patch hunk old-count mismatch")
                    if cursor >= len(original_lines) or original_lines[cursor][0] != content:
                        raise NativeToolError(f"patch context or removal mismatch at line {cursor + 1}")
                    if no_newline and original_lines[cursor][1]:
                        raise NativeToolError("patch expects a source line without a newline")
                    original_line = original_lines[cursor]
                    consumed += 1
                    cursor += 1
                if prefix in {" ", "+"}:
                    if produced >= new_count:
                        raise NativeToolError("patch hunk new-count mismatch")
                    out.append(original_line if prefix == " " else (content, "" if no_newline else ending))
                    produced += 1
            if consumed != old_count:
                raise NativeToolError(f"patch hunk old-count mismatch: header says {old_count}, patch consumed {consumed}")
            if produced != new_count:
                raise NativeToolError(f"patch hunk new-count mismatch: header says {new_count}, patch produced {produced}")
        if hunks == 0:
            raise NativeToolError("patch contains no unified-diff hunks")
        out.extend(original_lines[cursor:])
        if any(not ending for _, ending in out[:-1]):
            raise NativeToolError("patch leaves a line without a newline before end of file")
        return "".join(content + ending for content, ending in out)

    @classmethod
    def _validate_edit_fields(cls, value: Any) -> dict[str, Any]:
        if not isinstance(value, dict) or set(value) - {"path", "patch", "old_text", "new_text", "expected_sha256", "encoding"}:
            raise ToolValidationError("each edit must be an object with path and one edit format")
        cls._require_nonempty_string(value, "path")
        cls._validate_sha256(value)
        if value.get("encoding", "auto") not in TEXT_ENCODINGS:
            raise ToolValidationError("invalid edit encoding")
        if "patch" in value:
            if "old_text" in value or "new_text" in value:
                raise ToolValidationError("use either patch or old_text/new_text")
            cls._require_nonempty_string(value, "patch")
            if "@@" not in value["patch"]:
                raise ToolValidationError("patch must contain at least one unified-diff @@ hunk")
        else:
            cls._require_nonempty_string(value, "old_text")
            if not isinstance(value.get("new_text"), str):
                raise ToolValidationError("new_text must be a string")
        return dict(value)

    def edit_batch_paths(self, edits: list[dict[str, Any]]) -> tuple[Path, ...]:
        paths = tuple(self.sandbox.resolve_write_path(item["path"]) for item in edits)
        identities = set()
        for path in paths:
            if not path.is_file():
                raise NativeToolError(f"edit target is not an existing regular file: {self.sandbox.relative_display(path)}")
            info = path.stat()
            identity = (info.st_dev, info.st_ino) if info.st_ino else os.path.normcase(str(path))
            if identity in identities:
                raise NativeToolError("edit batch contains duplicate targets")
            identities.add(identity)
        return paths

    @staticmethod
    def _decode_text(raw: bytes, encoding: str = "auto") -> tuple[str, str, bytes]:
        try:
            return decode_text(raw, encoding)
        except (ValueError, LookupError) as exc:
            raise NativeToolError(f"unsupported text encoding or binary content: {exc}; use explicit encoding for legacy text") from exc

    def _prepare_edit(self, args: dict[str, Any]) -> _PreparedEdit:
        path = self.sandbox.resolve_write_path(args["path"])
        if not path.exists() or not path.is_file():
            raise NativeToolError(f"edit target is not an existing regular file: {self.sandbox.relative_display(path)}")
        original = self._file_bytes(path)
        self._assert_digest(original, args)
        text, encoding, bom = self._decode_text(original, args.get("encoding", "auto"))
        # Some legacy codecs map multiple byte sequences to the same character.
        # Do not silently rewrite unrelated bytes when the decoder is lossy.
        if bom + text.encode(encoding, errors="strict") != original:
            raise NativeToolError("file encoding is not losslessly round-trippable; edit refused")
        if "patch" in args:
            rendered = self._apply_unified_patch(text, args["patch"])
        else:
            old, new = args["old_text"], args["new_text"]
            # Read displays LF. Translate model text only when original uses uniform CRLF.
            if "\r\n" in text and "\n" not in text.replace("\r\n", "") and "\r" not in text.replace("\r\n", ""):
                old = old.replace("\r\n", "\n").replace("\n", "\r\n")
                new = new.replace("\r\n", "\n").replace("\n", "\r\n")
            at = text.find(old)
            if at < 0 or text.find(old, at + 1) >= 0:
                raise NativeToolError("old_text must match exactly once")
            rendered = text[:at] + new + text[at + len(old):]
        try:
            replacement = bom + rendered.encode(encoding)
        except UnicodeError as exc:
            raise NativeToolError("edited file cannot be encoded in the original encoding") from exc
        if len(replacement) > self.MAX_TEXT_BYTES:
            raise NativeToolError("edited file would exceed the native size limit")
        return _PreparedEdit(args["path"], path, original, replacement, stat.S_IMODE(path.stat().st_mode))

    def _write_prepared_edit(self, item: _PreparedEdit, *, restore: bool = False) -> None:
        path = self.sandbox.resolve_write_path(item.raw_path)
        expected, replacement = (item.rendered, item.original) if restore else (item.original, item.rendered)
        def check_target() -> None:
            if (self.sandbox.resolve_write_path(item.raw_path) != item.path or path != item.path
                    or not path.is_file() or stat.S_IMODE(path.stat().st_mode) != item.mode
                    or self._file_bytes(path) != expected):
                raise NativeToolError(f"edit target changed: {self.sandbox.relative_display(item.path)}")
        check_target()
        if replacement != expected:
            self._atomic_write(path, replacement, create_parent=False, mode=item.mode, before_commit=check_target)

    def execute_edit_batch(self, edits: list[dict[str, Any]], *,
                           interrupt_probe: Callable[[], str] | None = None,
                           approved_paths: tuple[Path, ...] | None = None) -> NativeToolResult:
        paths = self.edit_batch_paths(edits)
        if approved_paths is not None and paths != approved_paths:
            raise NativeToolError("edit batch paths changed during Crew approval")
        prepared = [self._prepare_edit(args) for args in edits]
        if tuple(item.path for item in prepared) != paths:
            raise NativeToolError("edit batch targets changed during preparation")
        committed: list[_PreparedEdit] = []
        interrupted = ""
        try:
            for item in prepared:
                interrupted = interrupt_probe() if interrupt_probe is not None else ""
                if interrupted:
                    raise NativeToolError("edit batch interrupted")
                self._write_prepared_edit(item)
                committed.append(item)
        except (OSError, NativeToolError, SandboxError) as exc:
            failed = []
            for item in reversed(committed):
                try:
                    self._write_prepared_edit(item, restore=True)
                except (OSError, NativeToolError, SandboxError):
                    failed.append(self.sandbox.relative_display(item.path))
            if failed:
                raise NativeToolError("Edit batch rollback incomplete; verify before retrying: " + ", ".join(failed)) from exc
            if interrupted:
                return NativeToolResult("Edit batch interrupted and prior writes restored.", interruption=interrupted)
            raise NativeToolError(f"Edit batch failed and prior writes were restored: {exc}") from exc
        touched = tuple(self.sandbox.relative_display(path) for path in paths)
        return NativeToolResult(f"Edited {len(touched)} files: " + ", ".join(touched), touched_paths=touched)

    def _edit(self, args: dict[str, Any]) -> NativeToolResult:
        item = self._prepare_edit(args)
        self._write_prepared_edit(item)
        display = self.sandbox.relative_display(item.path)
        return NativeToolResult(
            text=f"Edited {display}",
            touched_paths=(display,),
        )

    @staticmethod
    def _shell_argv(command: str) -> list[str]:
        if os.name == "nt":
            executable = shutil.which("pwsh.exe") or shutil.which("powershell.exe")
            if not executable:
                raise NativeToolError("PowerShell was not found (pwsh.exe or powershell.exe)")
            # Encode the original command without wrapping it in another script
            # block; this preserves PowerShell parsing and avoids Windows quoting.
            encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
            prefix = [executable, "-NoLogo", "-NoProfile", "-NonInteractive",
                      "-ExecutionPolicy", "Bypass"]
            # CreateProcessW's limit includes the executable, quoting, and NUL.
            # Count UTF-16 units, not Python characters (emoji take two units).
            for command_args in (["-EncodedCommand", encoded], ["-Command", command]):
                argv = prefix + command_args
                if len(subprocess.list2cmdline(argv).encode("utf-16-le")) // 2 + 1 <= 32767:
                    return argv
            raise NativeToolError("PowerShell command exceeds the Windows command-line limit; write an authorized .ps1 file and invoke it with a short command")
        shell = os.environ.get("SHELL") or "/bin/sh"
        return [shell, "-lc", command]

    @staticmethod
    def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
        if os.name == "nt":
            if proc.poll() is not None:
                return
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                )
                return
            except Exception:
                pass
        else:
            # The session leader may have exited while its children still own
            # stdout/stderr. The group remains the cleanup target on timeout.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
                return
            except (OSError, ProcessLookupError):
                pass
        try:
            proc.kill()
        except OSError:
            pass

    def _format_shell_result(self, stdout: bytes, stderr: bytes, exit_code: int, *, suffix: str = "", dropped: bool = False,
                             out_context: tuple[bytes | None, int] = (None, 0),
                             err_context: tuple[bytes | None, int] = (None, 0)) -> str:
        limit = self.policy.shell_max_output_bytes
        combined_size = len(stdout) + len(stderr)
        if dropped or combined_size > limit:
            # Split the budget between channels while keeping both diagnostic tails.
            half = limit // 2
            # Give unused capacity from a quiet channel to the busy one.
            out_budget = min(len(stdout), max(half, limit - len(stderr)))
            err_budget = min(len(stderr), limit - out_budget)
            out_context = (out_context[0] if out_context[0] is not None else stdout[:4], out_context[1]+len(stdout)-out_budget)
            err_context = (err_context[0] if err_context[0] is not None else stderr[:4], err_context[1]+len(stderr)-err_budget)
            stdout = stdout[-out_budget:] if out_budget else b""
            stderr = stderr[-err_budget:] if err_budget else b""
            truncated = True
        else:
            truncated = False
        out_text = decode_terminal_output(stdout, prefix=out_context[0], offset=out_context[1]).rstrip()
        err_text = decode_terminal_output(stderr, prefix=err_context[0], offset=err_context[1]).rstrip()
        parts: list[str] = []
        if out_text:
            parts.append(out_text)
        if err_text:
            parts.append("[stderr]\n" + err_text)
        if not parts:
            parts.append("(no output)")
        if truncated:
            parts.append(f"[output truncated to approximately {limit} bytes]")
        if suffix:
            parts.append(suffix)
        parts.append(f"[exit_code={exit_code}]")
        return "\n".join(parts)

    def _shell(
        self,
        args: dict[str, Any],
        *,
        cancel_event: threading.Event | None = None,
        interrupt_probe: Callable[[], str | None] | None = None,
    ) -> NativeToolResult:
        if self.policy.read_only:
            raise NativeToolError("native policy is read-only; shell is disabled")
        cwd = self.sandbox.resolve_cwd(args["cwd"])
        display = self.sandbox.relative_display(cwd)
        argv = self._shell_argv(args["command"])
        timeout = float(args["timeout_seconds"])
        kwargs: dict[str, Any] = {
            "cwd": cwd,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "env": child_environment(),
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        try:
            proc, job = launch_owned_process(argv, kwargs)
        except OSError as exc:
            raise NativeToolError(f"failed to start shell: {exc}") from exc

        # Drain both channels concurrently into the existing bounded process
        # buffers, instead of communicate() retaining unbounded output.
        limit = self.policy.shell_max_output_bytes
        out, err = ByteRingBuffer(limit), ByteRingBuffer(limit)
        readers: list[threading.Thread] = []
        interruption = ""
        suffix = ""
        exit_code = 0
        finished = False
        try:
            for stream, buffer in ((proc.stdout, out), (proc.stderr, err)):
                reader = threading.Thread(target=ProcessManager._reader, args=(stream, buffer), daemon=True)
                reader.start()
                readers.append(reader)
            deadline = time.monotonic() + timeout
            while True:
                interruption = self._native_interruption(cancel_event, interrupt_probe)
                if interruption:
                    exit_code = 130
                    suffix = ("[interrupted by user steering]" if interruption == "steered" else "[cancelled by host]")
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    exit_code = 124
                    suffix = f"[timed out after {timeout:g}s]"
                    break
                if proc.poll() is not None:
                    if not any(reader.is_alive() for reader in readers):
                        exit_code = int(proc.returncode or 0)
                        finished = True
                        break
                    for reader in readers:
                        reader.join(timeout=min(0.025, max(0.0, deadline - time.monotonic())))
                else:
                    try:
                        proc.wait(timeout=min(0.05, remaining))
                    except subprocess.TimeoutExpired:
                        pass
        finally:
            if not finished:
                if job is not None:
                    job.terminate()
                else:
                    self._kill_process_tree(proc)
            if job is not None:
                job.close()
            # A descendant may retain a pipe. Never wait indefinitely or
            # close a pipe underneath a blocked reader on the ACP thread.
            cleanup_deadline = time.monotonic() + 0.5
            try:
                proc.wait(timeout=max(0.0, cleanup_deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
            for reader in readers:
                reader.join(timeout=max(0.0, cleanup_deadline - time.monotonic()))
            for index, stream in enumerate((proc.stdout, proc.stderr)):
                if stream is not None and (index >= len(readers) or not readers[index].is_alive()):
                    stream.close()
        stdout, stdout_dropped, out_prefix = out.snapshot_context()
        stderr, stderr_dropped, err_prefix = err.snapshot_context()
        if any(reader.is_alive() for reader in readers):
            suffix += " [output drain incomplete]"
        return NativeToolResult(
            text=self._format_shell_result(stdout, stderr, exit_code, suffix=suffix,
                                           dropped=bool(stdout_dropped or stderr_dropped),
                                           out_context=(out_prefix, stdout_dropped), err_context=(err_prefix, stderr_dropped)),
            touched_paths=(display,),
            exit_code=exit_code,
            interruption=interruption or "",
        )

    def _execute_shell_process(
        self,
        args: dict[str, Any],
        *,
        cancel_event: threading.Event | None = None,
        interrupt_probe: Callable[[], str | None] | None = None,
    ) -> NativeToolResult:
        if self.policy.read_only:
            raise NativeToolError("native policy is read-only; long-running shell processes are disabled")
        interruption = self._native_interruption(cancel_event, interrupt_probe)
        if interruption:
            return NativeToolResult(
                text=(
                    "Process launch interrupted by user steering."
                    if interruption == "steered"
                    else "Process launch cancelled by host."
                ),
                exit_code=130,
                interruption=interruption,
            )
        cwd = self.sandbox.resolve_cwd(args["cwd"])
        display = self.sandbox.relative_display(cwd)
        try:
            handle = self._processes.start(
                self._shell_argv(args["command"]),
                command=args["command"],
                cwd=cwd,
                # Wait cooperatively below so a steer does not leave the model
                # stuck for the full startup grace before it can replan.
                initial_wait_ms=0,
            )
            wait_seconds = min(max(float(args["initial_wait_ms"]) / 1000.0, 0.0), 2.0)
            deadline = time.monotonic() + wait_seconds
            while time.monotonic() < deadline:
                interruption = self._native_interruption(cancel_event, interrupt_probe)
                if interruption:
                    self._processes.terminate(handle.process_id, force=True, grace_seconds=0.05)
                    snapshot = self._processes.snapshot(handle.process_id)
                    snapshot["cwd"] = display
                    snapshot["interruption"] = interruption
                    return NativeToolResult(
                        text=json.dumps(snapshot, ensure_ascii=False, indent=2),
                        touched_paths=(display,),
                        exit_code=130,
                        interruption=interruption,
                    )
                time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
            snapshot = self._processes.snapshot(handle.process_id)
        except ProcessError as exc:
            raise NativeToolError(str(exc)) from exc
        snapshot["cwd"] = display
        return NativeToolResult(
            text=json.dumps(snapshot, ensure_ascii=False, indent=2),
            touched_paths=(display,),
            exit_code=0 if snapshot["state"] == "running" else int(snapshot.get("exit_code") or 0),
        )

    def _control_shell_process(
        self,
        args: dict[str, Any],
        *,
        cancel_event: threading.Event | None = None,
        interrupt_probe: Callable[[], str | None] | None = None,
    ) -> NativeToolResult:
        process_id = args["process_id"]
        action = args["action"]
        interruption = self._native_interruption(cancel_event, interrupt_probe)
        if interruption:
            return NativeToolResult(
                text=(
                    "Process control interrupted by user steering."
                    if interruption == "steered"
                    else "Process control cancelled by host."
                ),
                touched_paths=(process_id,),
                exit_code=130,
                interruption=interruption,
            )
        try:
            if action == "stdin":
                self._processes.send_stdin(
                    process_id, args["input"], append_newline=args["append_newline"]
                )
            elif action == "terminate":
                self._processes.terminate(
                    process_id, force=False, grace_seconds=args["grace_seconds"]
                )
            elif action == "kill":
                self._processes.terminate(process_id, force=True, grace_seconds=0.05)
            snapshot = self._processes.snapshot(process_id, max_chars=args["max_chars"])
        except ProcessError as exc:
            raise NativeToolError(str(exc)) from exc
        return NativeToolResult(
            text=json.dumps(snapshot, ensure_ascii=False, indent=2),
            touched_paths=(process_id,),
            exit_code=int(snapshot["exit_code"] or 0) if snapshot["state"] != "running" else 0,
        )

    @staticmethod
    def _native_interruption(
        cancel_event: threading.Event | None,
        interrupt_probe: Callable[[], str | None] | None,
    ) -> str:
        """Return the current ACP interruption reason, with cancel winning.

        ``cancel_event`` remains supported for callers/tests that predate the
        steer-aware probe.  A probe may return ``"cancelled"`` or ``"steered"``;
        any other truthy value is normalized to ``"cancelled"`` so tool code
        never has to understand arbitrary control-plane vocabulary.
        """
        if cancel_event is not None and cancel_event.is_set():
            return "cancelled"
        if interrupt_probe is None:
            return ""
        reason = interrupt_probe()
        if not reason:
            return ""
        normalized = str(reason).strip().lower()
        if normalized == "steered":
            return "steered"
        return "cancelled"

    def close(self) -> None:
        """Release session-owned OS resources. Safe to call repeatedly."""
        self._processes.close()

    @staticmethod
    def _page_output(rows: Any, offset: int, limit: int, budget: int, empty: str) -> str:
        """Return whole rows with truthful 1-based continuation and a hard character cap."""
        output: list[str] = []
        used = 0
        for index, row in enumerate(rows, 1):
            if index < offset:
                continue
            if len(output) >= limit or (output and used + len(row) + 1 > budget - 128):
                return "\n".join(output) + f"\n[use offset={index} to continue]"
            # A single unusually long row cannot prevent progress. Mark the omission.
            if len(row) > budget - 128:
                row = row[:budget-150] + " …[row truncated]"
            output.append(row)
            used += len(row) + 1
        return "\n".join(output) if output else f"({empty})"

    def _text_snapshot(self, path: Path, *, include_sha256: bool = False, encoding: str = "auto") -> tuple[list[str], str]:
        path = self.sandbox.resolve_read_path(path)
        if not path.is_file():
            raise NativeToolError("not a regular file")
        raw = self._file_bytes(path)
        text, _, _ = self._decode_text(raw, encoding)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        lines = (text[:-1].split("\n") if text.endswith("\n") else text.split("\n")) if text else []
        return lines, hashlib.sha256(raw).hexdigest() if include_sha256 else ""

    def _text_lines(self, path: Path) -> list[str]:
        return self._text_snapshot(path)[0]

    @staticmethod
    def _require_format_for_read(path: Path, mode: str) -> None:
        from ..cardinal_modules.catalog import installed
        if (mode in {"document", "format", "media", "package"}
                or (mode == "auto" and _document_suffix(path.suffix.lower()))):
            if not installed("format_module"):
                raise NativeToolError("Cardinal Format Module is not installed")

    def _read(self, args: dict[str, Any], *, check: Callable[[], None]) -> NativeToolResult:
        path = self.sandbox.resolve_read_path(args["path"])
        display = self.sandbox.relative_display(path)
        if path.is_dir():
            if args.get("include_sha256") or args.get("mode") in {"stream", "document", "format", "media", "package"} or args.get("encoding", "auto") != "auto":
                raise NativeToolError("stream, document, explicit encoding and include_sha256 require a regular file")
            return self._list_directory(args, check=check)
        if args.get("mode") in {"format", "media", "package"}:
            from .format_access import read_format, FormatAccessError
            try:
                if args["mode"] == "format":
                    info = read_format("inspect", path, check)
                    from .format_routes import describe_for_read
                    return NativeToolResult(text=json.dumps(describe_for_read(info), ensure_ascii=False), touched_paths=(display,))
                if args["mode"] == "package":
                    # The archive itself has passed the ordinary filesystem gate.
                    # Apply the same sensitive-path rules to logical member names.
                    def member_allowed(member):
                        return not self.sandbox._is_sensitive(path.parent.joinpath(*member.parts))
                    lines, notice = read_format("package", path, args.get("member"), args.get("encoding", "auto"), check, member_allowed)
                    header = f"[{notice} Display fragments: up to 512 characters; offset counts fragments.]\n"
                    # Fixed-size fragments keep continuation stable even when the model changes max_chars.
                    chunks = (line[pos:pos+512] for line in lines for pos in range(0, max(1, len(line)), 512))
                    rows = (f"{i}: {line}" for i, line in enumerate(chunks, 1))
                    return NativeToolResult(text=header+self._page_output(rows, args["offset"], args["limit"], args["max_chars"]-len(header), "no more package rows"), touched_paths=(display,))
                # Tool/transport owns admission and encoding; Format returns
                # original data without knowledge of model wire shapes.
                from ..runtime.mcp_result_media import MAX_INLINE_CHARS, native_media_payload
                mime, raw = read_format("media", path, check, max_bytes=(MAX_INLINE_CHARS // 4) * 3)
                images = native_media_payload(mime, raw)
                if not images:
                    raise FormatAccessError("native tool-media transport has no implemented path for this format; no automatic conversion")
                check()
                return NativeToolResult(text=f"Read original media bytes ({mime}): {display}; no conversion or separate model call.",
                                        touched_paths=(display,), inline_images=images)
            except (OSError, FormatAccessError) as exc:
                raise NativeToolError(f"cannot adapt file {display}: {exc}") from exc
        if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".heic", ".heif", ".ico", ".avif"}:
            raise NativeToolError("read is a text/document tool, not an image viewer in this mode; for PNG/JPEG/WebP use read with mode=media to forward original bytes to a compatible main model, or attach the image through Crew")
        if args.get("mode") == "stream":
            return self._stream_read(path, display, args, check=check)
        if args.get("mode") == "document" or (args.get("mode") == "auto" and _document_suffix(path.suffix.lower())):
            if args.get("encoding", "auto") != "auto":
                raise NativeToolError("document mode does not accept a text encoding")
            from .format_access import read_format, FormatAccessError
            try:
                content, notice = read_format("document", path, check)
            except (OSError, FormatAccessError) as exc:
                raise NativeToolError(f"cannot read document {display}: {exc}") from exc
            header = f"[Crew document preview: {notice} Display fragments: up to 256 characters; offset counts fragments.]\n"
            def document_rows():
                number = 0
                for line in io.StringIO(content):
                    line = line.rstrip("\r\n")
                    for pos in range(0, max(1, len(line)), 256):
                        check()
                        number += 1
                        yield f"{number}: {line[pos:pos+256]}"
            result = self._page_output(document_rows(), args["offset"], args["limit"],
                                       args["max_chars"] - len(header), "no more extracted lines")
            return NativeToolResult(text=header+result, touched_paths=(display,))
        try:
            lines, digest = self._text_snapshot(path, include_sha256=args.get("include_sha256", False), encoding=args.get("encoding", "auto"))
        except OSError as exc:
            raise NativeToolError(f"cannot read {display}: {exc}") from exc
        def rows():
            for number, line in enumerate(lines, 1):
                check()
                if len(line) > self.MAX_LINE_CHARS:
                    line = line[:self.MAX_LINE_CHARS] + " …[line truncated]"
                yield f"{number}: {line}"
        header = f"SHA-256: {digest}\n" if args.get("include_sha256") else ""
        text = header + self._page_output(rows(), args["offset"], args["limit"], args["max_chars"] - len(header),
                                 f"no lines at or after {args['offset']}")
        return NativeToolResult(text=text, touched_paths=(display,))

    def _stream_read(self, path: Path, display: str, args: dict[str, Any], *, check: Callable[[], None]) -> NativeToolResult:
        """Bounded line scan of a regular text file; no full decoded copy or persistent index."""
        from ..stream_text import stream_rows, StreamTextError
        try:
            with stream_rows(path, args.get("encoding", "auto"), self.MAX_LINE_CHARS, check) as rows:
                text = self._page_output(rows, args["offset"], args["limit"], args["max_chars"],
                                         f"no lines at or after {args['offset']}")
        except (OSError, StreamTextError) as exc:
            raise NativeToolError(f"cannot stream {display}: {exc}") from exc
        return NativeToolResult(text=text, touched_paths=(display,))

    @staticmethod
    def _match_glob(rel: str, pattern: str) -> bool:
        # Match segments, not slash-crossing fnmatch wildcards. A bare filename
        # pattern still searches any depth, like a ripgrep filename filter.
        parts = rel.replace("\\", "/").removeprefix("./").split("/")
        patterns = pattern.replace("\\", "/").removeprefix("./").split("/")
        if len(patterns) == 1 and patterns[0] != "**":
            return fnmatch.fnmatchcase(parts[-1], patterns[0])
        # Iterative dynamic programming avoids recursion on deep paths.
        reachable = {0}
        for pattern_part in patterns:
            if not reachable:
                return False
            if pattern_part == "**":
                reachable = set(range(min(reachable), len(parts)+1))
            else:
                reachable = {i+1 for i in reachable if i < len(parts)
                             and fnmatch.fnmatchcase(parts[i], pattern_part)}
        return len(parts) in reachable

    @staticmethod
    def _is_redirecting_directory(path: Path) -> bool:
        try:
            lexical = os.path.normcase(os.path.abspath(os.fspath(path)))
            physical = os.path.normcase(os.path.realpath(os.fspath(path)))
        except OSError:
            return True
        return lexical != physical

    def _discovery_child(self, child: Path, matcher: GitIgnoreMatcher) -> Path | None:
        try:
            if child.is_symlink() or self._is_redirecting_directory(child):
                return None
            resolved = child.resolve(strict=True)
            if not self.sandbox.is_allowed_resolved(resolved):
                return None
            if self._ignored(resolved, is_dir=resolved.is_dir(), matcher=matcher):
                return None
            if not (resolved.is_dir() or resolved.is_file()):
                return None
            return resolved
        except (OSError, RuntimeError):
            return None

    def _iter_discovery_paths(self, base: Path, *, include_dirs: bool,
                              check: Callable[[], None], matcher: GitIgnoreMatcher) -> Any:
        base = self.sandbox.resolve_read_path(base)
        if base.is_file():
            if not self._ignored(base, is_dir=False, matcher=matcher):
                yield base
            return
        if not base.is_dir():
            return
        for current, dirnames, filenames in os.walk(base, followlinks=False):
            check()
            current_path = Path(current)
            kept_dirs: list[str] = []
            for dirname in sorted(dirnames, key=lambda n: (n.casefold(), n)):
                check()
                resolved = self._discovery_child(current_path / dirname, matcher)
                if resolved is not None and resolved.is_dir():
                    kept_dirs.append(dirname)
                    if include_dirs:
                        yield resolved
            dirnames[:] = kept_dirs
            for filename in sorted(filenames, key=lambda n: (n.casefold(), n)):
                check()
                resolved = self._discovery_child(current_path / filename, matcher)
                if resolved is not None and resolved.is_file():
                    yield resolved

    def _glob(self, args: dict[str, Any], *, check: Callable[[], None]) -> NativeToolResult:
        base = self.sandbox.resolve_read_path(args["path"])
        if not base.is_dir():
            raise NativeToolError("glob path must be a directory")
        matcher = GitIgnoreMatcher(self.sandbox.root)
        def rows():
            for path in self._iter_discovery_paths(base, include_dirs=True, check=check, matcher=matcher):
                if self._match_glob(path.relative_to(base).as_posix(), args["pattern"]):
                    yield self.sandbox.relative_display(path) + ("/" if path.is_dir() else "")
        text = self._page_output(rows(), args["offset"], args["limit"], args["max_chars"], "no matches")
        return NativeToolResult(text=text, touched_paths=(self.sandbox.relative_display(base),))

    def _grep(self, args: dict[str, Any], *, check: Callable[[], None]) -> NativeToolResult:
        base = self.sandbox.resolve_read_path(args["path"])
        flags = 0 if args["case_sensitive"] else re.IGNORECASE
        regex = re.compile(re.escape(args["pattern"]) if args["literal"] else args["pattern"], flags)
        matcher = GitIgnoreMatcher(self.sandbox.root)
        touched: list[str] = []
        skipped = 0
        def rows():
            nonlocal skipped
            candidates = [base] if base.is_file() else self._iter_discovery_paths(
                base, include_dirs=False, check=check, matcher=matcher)
            for path in candidates:
                check()
                if self._ignored(path, is_dir=False, matcher=matcher):
                    continue
                if base.is_dir() and not self._match_glob(path.relative_to(base).as_posix(), args["glob"]):
                    continue
                display = self.sandbox.relative_display(path)
                try:
                    lines = self._text_lines(path)
                except (NativeToolError, OSError):
                    skipped += 1
                    continue
                touched.append(display)
                for i, line in enumerate(lines):
                    check()
                    if not regex.search(line):
                        continue
                    context = args["context_lines"]
                    block = []
                    for j in range(max(0, i-context), min(len(lines), i+context+1)):
                        clean = lines[j]
                        if len(clean) > self.MAX_LINE_CHARS:
                            clean = clean[:self.MAX_LINE_CHARS] + " …[line truncated]"
                        block.append(f"{display}:{j+1}: {clean}" if j == i else f"{display}-{j+1}- {clean}")
                    rendered = "\n".join(block)
                    if len(rendered) > args["max_chars"] - 228:
                        # Prefer the actual match to context when a block is oversized.
                        rendered = block[min(i, context)] + " …[context omitted: output budget]"
                    yield rendered
        text = self._page_output(rows(), args["offset"], args["max_results"], args["max_chars"]-100, "no matches")
        if skipped:
            text += f"\n[skipped {skipped} unreadable, binary, oversized or unsupported-encoding files]"
        return NativeToolResult(text=text, touched_paths=tuple(touched))
