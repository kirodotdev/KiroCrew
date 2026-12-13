"""Explicit, bounded deployment capability checks for the current BYO connection.

Never run during discovery, a Type route, or an agent turn.  One user-confirmed
request per invocation; no tools are executed.  Results are endpoint-scoped
observations, not model-identity claims or automatic routing overrides.
"""
from __future__ import annotations

from .. import secure_http

import hashlib
import ipaddress
import json
import os
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from ..resource_contracts import ConfigError
from ..config import read_raw_config, find_provider_row
from ..credential_store import default_credential_store
from ..provider_catalog import official_endpoint_for_preset
from ..provider_catalog import provider_preset
from ..credential_store import CredentialStore, CredentialStoreError, decode_provider_secrets
from ..paths import app_home
from ..state_io import _file_transaction_lock

# These adapters use a Chat Completions-shaped wire protocol. Other native
# transports require their own honest probe adapter, not a generic guess.
_CHAT_WIRE = frozenset({
    "openai-compatible", "openai-chat-completions", "moonshot-chat-v1",
    "qwen-chat-v1", "xiaomi-mimo-chat", "zhipu-chat-v4", "mistral-chat-v1",
})
_EFFORT_WIRE = frozenset({"openai-compatible", "openai-chat-completions"})
_EFFORT_VALUES = frozenset({"none", "minimal", "low", "medium", "high", "xhigh", "max"})
_MAX_RESPONSE = 65536
_TIMEOUT = 12
_MAX_COMPLETION = 24
_LOCK = threading.Lock()


def supported_probe_kinds(transport: str) -> dict[str, bool]:
    """One wire capability contract shared by probe execution and the drawer."""
    return {"chat": transport in _CHAT_WIRE, "effort": transport in _EFFORT_WIRE}


class ProbeError(ValueError):
    """Validation error with a deliberately non-sensitive message."""


def _endpoint(base_url: str, path: str = "/chat/completions") -> str:
    parts = urlsplit(base_url)
    hostname = (parts.hostname or "").lower()
    if parts.scheme not in {"http", "https"} or not hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise ProbeError("configured provider URL is not suitable for a capability check")
    if parts.scheme == "http":
        try:
            loopback = ipaddress.ip_address(hostname).is_loopback
        except ValueError:
            loopback = hostname == "localhost"
        if not loopback:
            raise ProbeError("inference checks require HTTPS or a loopback HTTP endpoint")
    path = str(path or "/chat/completions")
    if path.startswith(("http://", "https://")):
        # The runtime can be configured with absolute path overrides, but a
        # paid probe must not forward the vault key to another origin.
        override = urlsplit(path)
        if ((override.scheme, override.hostname, override.port) !=
            (parts.scheme, parts.hostname, parts.port)):
            raise ProbeError("capability check path cannot redirect to another origin")
        if override.query or override.fragment or override.username or override.password:
            raise ProbeError("invalid capability check path")
        return path
    if not path.startswith("/") or "?" in path or "#" in path or "\\" in path:
        raise ProbeError("invalid capability check path")
    if base_url.rstrip("/").endswith(path):
        return base_url.rstrip("/")
    return base_url.rstrip("/") + path


def _observation_path() -> Path:
    return app_home() / "data" / "model_probe_observations.json"


def _transport(provider: dict[str, Any], model: dict[str, Any]) -> str:
    base_url = str(provider.get("base_url") or "")
    raw_type = str(provider.get("type") or "openai-compatible").lower()
    preset = provider_preset(str(provider.get("preset_id") or "custom"))
    if (preset is not None and official_endpoint_for_preset(preset, base_url)
            and raw_type in {"openai-compatible", "openai-chat-completions", preset.transport}):
        raw_type = preset.transport
    elif (preset is not None and preset.id != "custom" and not official_endpoint_for_preset(preset, base_url)
          and raw_type == preset.transport and raw_type not in {"openai-compatible", "openai-chat-completions"}):
        raw_type = "openai-compatible"
    from ..bailian_contract import effective_chat_transport
    return effective_chat_transport(base_url, str(provider.get("chat_completions_path") or "/chat/completions"),
        raw_type, str(model.get("transport") or "").strip().lower(), str(model.get("invocation_target") or model.get("id") or ""))


def _connection_fingerprint(base_url: str, wire_id: str, transport: str, credential: str,
                            *, chat_path: str = "/chat/completions", revision: str = "") -> str:
    # Hash the credential *inside* the endpoint-scoped digest. Never persist
    # or expose the secret, even as a standalone reusable API-key fingerprint.
    # v2: path/revision changes invalidate earlier observations even if the
    # provider, wire model and API key remain the same. Never store secrets.
    scope = ["v2", base_url.rstrip("/"), wire_id, transport, credential, chat_path, revision]
    return hashlib.sha256(json.dumps(scope, separators=(",", ":")).encode()).hexdigest()[:24]


def _read_history() -> dict[str, Any]:
    path = _observation_path()
    try:
        if path.stat().st_size > 256000:
            return {}
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def probe_observations(provider_id: str, model_id: str, *, store: CredentialStore | None = None) -> list[dict[str, Any]]:
    """Show prior observations only if connection and actual wire target match."""
    provider, model, secret = _connection(provider_id, model_id, store=store, require_bare=False)
    if secret is None:
        return []  # The bare probe does not describe the current deployment.
    fp = _connection_fingerprint(str(provider.get("base_url") or ""),
                                 str(model.get("invocation_target") or model_id),
                                 _transport(provider, model), secret,
                                 chat_path=str(provider.get("chat_completions_path") or "/chat/completions"),
                                 revision=str(provider.get("connection_revision") or ""))
    history = _read_history().get("observations", {})
    return list(history.get(f"{provider_id}/{model_id}/{fp}", [])) if isinstance(history, dict) else []



# Read-only view of *one currently configured deployment*, not model capability
# certification. These observations are already endpoint/credential/wire scoped
# by probe_observations; the projection may never promote manual declarations.
_PROBE_KINDS = ("chat", "tools", "effort", "thinking_off")
_VERIFIED_REASONS = {
    "chat": "assistant_text_observed",
    "tools": "structured_tool_call_observed",
}


def summarize_probe_evidence(records: Any, *, now: int | None = None) -> dict[str, Any]:
    """A conservative, bounded UI projection of saved deployment probe results.

    A later inconclusive/error result for a kind supersedes earlier success.
    Evidence is scoped to the *current* connection by the caller, expires after
    seven days, and never certifies Agent quality or Crew permissions.
    """
    clock = int(time.time()) if now is None else int(now)
    latest: dict[str, dict[str, Any]] = {}
    for row in (records[-64:] if isinstance(records, list) else []):
        if not isinstance(row, dict) or row.get("kind") not in _PROBE_KINDS:
            continue
        latest[row["kind"]] = row
    tasks: dict[str, dict[str, Any]] = {}
    for kind in _PROBE_KINDS:
        state, observed_at = "unverified", None
        row = latest.get(kind)
        if row is not None:
            ts = row.get("timestamp")
            if (row.get("source") == "deployment-observation"
                    and row.get("protocol") == "chat-completions"
                    and type(ts) is int and 0 <= ts <= clock + 300):
                observed_at = ts
                if clock - ts > 7 * 86400:
                    state = "stale"
                elif (kind in _VERIFIED_REASONS and row.get("status") == "verified"
                      and row.get("reason") == _VERIFIED_REASONS[kind]):
                    state = "verified"
                elif (kind in {"effort", "thinking_off"}
                      and row.get("status") == "accepted_unverified"
                      and row.get("reason") == "request_accepted_effect_not_proven"):
                    state = "accepted_unverified"
        tasks[kind] = {"state": state, "observed_at": observed_at}
    return {
        "scope": "current_provider_connection",
        "source": "deployment-observation",
        "host_e2e": "not_assessed",
        "quality": "not_assessed",
        "tasks": tasks,
    }


def verified_tool_models(config: Any, *, now: int | None = None) -> frozenset[tuple[str, str]]:
    """Return scoped, recent, structured tool-call evidence for a route preview.

    This function is read-only. A 200 response, user override, reasoning-effort
    acceptance, error, or anonymous model-name resemblance is never promoted.
    It may only fill an *unknown* Tools flag, never override explicit False.
    A route opts in separately; this function is safe for offline diagnostics.
    """
    clock = int(time.time()) if now is None else int(now)
    observations = _read_history().get("observations")
    if not isinstance(observations, dict):
        return frozenset()
    result: set[tuple[str, str]] = set()
    for provider in config.providers:
        # The P2 probe does not send provider custom headers/extra_body. Such
        # deployments are not comparable to a bare probe request.
        if provider.headers or provider.extra_body:
            continue
        for model in provider.models:
            if (model.tool_use is not None or model.manual_tool_override_present
                    or model.lifecycle != "active"):
                continue
            from ..providers.transport_binding import _effective_provider
            from ..providers.base import ProviderError
            try:
                transport = _effective_provider(provider, model).type
            except ProviderError:
                continue
            if transport not in _CHAT_WIRE:
                continue
            wire_id = model.wire_model_id
            fingerprint = _connection_fingerprint(
                provider.base_url, wire_id, transport, provider.api_key,
                chat_path=provider.chat_completions_path,
                revision=provider.connection_revision,
            )
            records = observations.get(f"{provider.id}/{model.model_id}/{fingerprint}")
            if not isinstance(records, list):
                continue
            # A later non-verification for Tools requires a fresh probe: do not
            # reuse an earlier success through an intervening inconclusive run.
            recent_tools = next((row for row in reversed(records)
                                 if isinstance(row, dict) and row.get("kind") == "tools"), None)
            if not isinstance(recent_tools, dict):
                continue
            timestamp = recent_tools.get("timestamp")
            if (type(timestamp) is not int or timestamp > clock + 300
                    or not 0 <= clock - timestamp <= 7 * 86400):
                continue
            if (recent_tools.get("status") == "verified"
                    and recent_tools.get("reason") == "structured_tool_call_observed"
                    and recent_tools.get("source") == "deployment-observation"
                    and recent_tools.get("protocol") == "chat-completions"):
                result.add((provider.id, model.model_id))
    return frozenset(result)

def _record(provider_id: str, model_id: str, fp: str, result: dict[str, Any]) -> None:
    path = _observation_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _file_transaction_lock(path):
        raw = _read_history()
        history = raw.get("observations") if isinstance(raw.get("observations"), dict) else {}
        key = f"{provider_id}/{model_id}/{fp}"
        previous = history.pop(key, [])
        history[key] = ((previous if isinstance(previous, list) else []) + [result])[-6:]
        # Keep a bounded number of deployment identities and enforce the file
        # size before writing, so the next read never silently loses history.
        if len(history) > 100:
            history = dict(list(history.items())[-100:])
        payload = json.dumps({"schema_version": 1, "observations": history}, separators=(",", ":"))
        while len(payload.encode("utf-8")) > 200000 and len(history) > 1:
            history.pop(next(iter(history)))
            payload = json.dumps({"schema_version": 1, "observations": history}, separators=(",", ":"))
        fd, temporary = tempfile.mkstemp(prefix=".probe-", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


def _connection(provider_id: str, model_id: str, *, store: CredentialStore | None = None,
                resolve_secret: bool = True, require_bare: bool = True) -> tuple[dict[str, Any], dict[str, Any], str | None]:
    raw = read_raw_config()
    provider = find_provider_row(raw, provider_id)
    if not isinstance(provider, dict):
        raise ConfigError("unknown provider")
    rows = provider.get("models") if isinstance(provider.get("models"), list) else []
    model = next((r for r in rows if isinstance(r, dict) and str(r.get("id") or "") == model_id), None)
    if model is None:
        raise ConfigError("unknown model for provider")
    if model.get("agent_candidate") is False or model.get("classification_conflict") is True:
        raise ProbeError("this model is not eligible for an Agent chat capability check")
    if str(model.get("lifecycle") or "active") not in {"active", ""}:
        raise ProbeError("inactive model cannot be tested")
    # The probe deliberately sends a bare request, never arbitrary custom
    # request data. Do not report it as evidence for a different deployment.
    bare = not (provider.get("headers") or provider.get("extra_body"))
    secret = ""
    if resolve_secret:
        ref = str(provider.get("credential_ref") or "")
        if ref:
            value = (store or default_credential_store()).get(ref)
            if value is None:
                raise CredentialStoreError("provider credential is unavailable")
            credentials = decode_provider_secrets(value)
            secret = credentials.api_key
            bare = bare and not credentials.headers
    if not bare:
        if require_bare:
            raise ProbeError("custom request headers or parameters require a dedicated capability check")
        return provider, model, None
    return provider, model, secret


def _request_body(wire_id: str, kind: str, level: str) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": wire_id,
        "messages": [{"role": "user", "content": "Reply with OK only."}],
        "stream": False,
        "max_tokens": _MAX_COMPLETION,
    }
    if kind == "tools":
        body["messages"][0]["content"] = (
            "Call the byo_probe_echo function with token set to BYO-PROBE. "
            "Do not answer in plain text."
        )
        body["tools"] = [{
            "type": "function", "function": {
                "name": "byo_probe_echo", "description": "A no-op capability check; never executed.",
                "parameters": {"type": "object", "properties": {"token": {"type": "string"}},
                               "required": ["token"], "additionalProperties": False},
            },
        }]
        body["tool_choice"] = "auto"
    elif kind in {"effort", "thinking_off"}:
        # A generic compatibility endpoint only has this portable *candidate*
        # switch. Acceptance is not proof the gateway actually disables thought.
        body["reasoning_effort"] = "none" if kind == "thinking_off" else level
    return body


def _interpret(kind: str, raw: Any) -> tuple[str, str]:
    if not isinstance(raw, dict):
        return "inconclusive", "response_not_json_object"
    choices = raw.get("choices")
    if not isinstance(choices, list) or not choices:
        return "inconclusive", "missing_choices"
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(message, dict):
        return "inconclusive", "missing_assistant_message"
    if kind == "tools":
        for call in message.get("tool_calls") or []:
            if not isinstance(call, dict) or not isinstance(call.get("function"), dict):
                continue
            fn = call["function"]
            if fn.get("name") != "byo_probe_echo":
                continue
            args = fn.get("arguments")
            try:
                args = json.loads(args) if isinstance(args, str) else args
            except ValueError:
                continue
            if isinstance(args, dict) and args.get("token") == "BYO-PROBE":
                return "verified", "structured_tool_call_observed"
        return "inconclusive", "expected_tool_call_not_observed"
    if kind in {"effort", "thinking_off"}:
        # Many gateways silently ignore the parameter. HTTP success can NEVER
        # prove an effort knob actually changes reasoning behaviour.
        return "accepted_unverified", "request_accepted_effect_not_proven"
    content = message.get("content")
    if isinstance(content, str) and content.strip():
        return "verified", "assistant_text_observed"
    return "inconclusive", "assistant_text_not_observed"


def check_deployment_capability(
    provider_id: str, model_id: str, kind: str, *, level: str = "",
    confirm_paid: bool = False, store: CredentialStore | None = None,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """One explicitly authorized, bounded request to the saved deployment.

    No capability/Type profile is overwritten; evidence remains diagnostic
    until a separate reviewed promotion path exists.
    """
    if confirm_paid is not True:
        raise ProbeError("explicit cost consent is required for each inference check")
    if kind not in {"chat", "tools", "effort", "thinking_off"}:
        raise ProbeError("unsupported capability check")
    if kind == "effort" and level not in _EFFORT_VALUES:
        raise ProbeError("unknown reasoning effort value")
    provider, model, key = _connection(provider_id, model_id, store=store)
    transport = _transport(provider, model)
    support = supported_probe_kinds(transport)
    if not support["chat"] or (kind in {"effort", "thinking_off"} and not support["effort"]):
        raise ProbeError("this transport needs a dedicated native capability check adapter")
    endpoint = _endpoint(str(provider.get("base_url") or ""),
                         str(provider.get("chat_completions_path") or "/chat/completions"))
    wire_id = str(model.get("invocation_target") or model_id)
    if not wire_id or len(wire_id) > 512:
        raise ProbeError("invalid configured invocation target")
    if not _LOCK.acquire(blocking=False):
        raise ProbeError("another capability check is in progress")
    try:
        req = urllib.request.Request(
            endpoint, data=json.dumps(_request_body(wire_id, kind, level)).encode("utf-8"),
            headers={"Accept": "application/json", "Content-Type": "application/json",
                     **({"Authorization": "Bearer " + key} if key else {})},
            method="POST",
        )
        status, reason, reported_tokens = "inconclusive", "no_response", None
        try:
            with (opener or secure_http.open_request)(req, timeout=_TIMEOUT) as response:
                content = response.read(_MAX_RESPONSE + 1)
                if len(content) > _MAX_RESPONSE:
                    status, reason = "inconclusive", "response_size_limit"
                else:
                    parsed = json.loads(content.decode("utf-8"))
                    status, reason = _interpret(kind, parsed)
                    usage = parsed.get("usage") if isinstance(parsed, dict) else None
                    if isinstance(usage, dict) and type(usage.get("total_tokens")) is int:
                        reported_tokens = min(max(usage["total_tokens"], 0), 1000000)
        except urllib.error.HTTPError as exc:
            status, reason = "error", "http_" + str(exc.code)
        except (urllib.error.URLError, TimeoutError, OSError):
            status, reason = "error", "network_or_timeout"
        except (UnicodeError, ValueError, TypeError):
            status, reason = "inconclusive", "invalid_json_response"
        result = {
            "kind": kind, "level": level if kind == "effort" else "",
            "status": status, "reason": reason,
            "reported_total_tokens": reported_tokens,
            "timestamp": int(time.time()),
            "source": "deployment-observation",
            "protocol": "chat-completions",
            "max_tokens_requested": _MAX_COMPLETION,
        }
        fp = _connection_fingerprint(
            str(provider.get("base_url") or ""), wire_id, transport, key,
            chat_path=str(provider.get("chat_completions_path") or "/chat/completions"),
            revision=str(provider.get("connection_revision") or ""),
        )
        try:
            _record(provider_id, model_id, fp, result)
        except OSError:
            # A read-only data directory must not disguise the fact a real
            # inference request was already sent and may have incurred cost.
            result["persistence"] = "unavailable"
        return result
    finally:
        _LOCK.release()
