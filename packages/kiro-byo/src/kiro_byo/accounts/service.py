"""Provider-neutral account-status facade for the management UI.

Account-specific endpoints and projections are owned by this package,
separate from the inference protocol layer.
"""
from __future__ import annotations

from .. import secure_http

import json
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import urllib.error
import urllib.request
from typing import Any

from ..credential_store import CredentialStore
from .resolver import query_account_status, _base_result, official_account_connection


def _fetch_json(endpoint: str, api_key: str, *, timeout_seconds: float, raw_auth: bool = False) -> tuple[dict[str, Any] | None, str]:
    headers = {"Accept": "application/json", "Authorization": api_key if raw_auth else f"Bearer {api_key}"}
    return _request_json(endpoint, headers=headers, timeout_seconds=timeout_seconds)


def _request_json(endpoint, *, headers, timeout_seconds, data=None):
    try:
        request = urllib.request.Request(endpoint, headers=headers, data=data, method="POST" if data is not None else "GET")
        with secure_http.open_request(request, timeout=timeout_seconds) as response:
            payload = response.read(2_000_001)
            if len(payload) > 2_000_000:
                return None, "账户响应超出大小限制。"
    except urllib.error.HTTPError as exc:
        return None, f"账户查询失败：HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, UnicodeError):
        return None, "账户查询连接失败。"
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, "账户接口返回了无效 JSON。"
    if not isinstance(data, dict):
        return None, "账户接口返回了无法识别的数据结构。"
    return data, ""


def account_status_for_provider(
    provider: dict[str, Any],
    store: CredentialStore,
    *,
    timeout_seconds: float = 8.0,
) -> dict[str, Any]:
    result = query_account_status(
        provider,
        store,
        timeout_seconds=timeout_seconds,
        fetch_json=_fetch_json,
    )
    # Only the configured inference credential may be used. Legacy management
    # configuration is deliberately never read, even when it is still present.
    if official_account_connection(provider) and result.get("state") == "ok":
        from .reports import enrich
        result = enrich(provider, store, result, _fetch_json, timeout_seconds=timeout_seconds)
    return _account_evidence(result)


def _account_evidence(result):
    # A selected connection profile is a routing fact, not proof of balances,
    # active subscriptions or personal/team rights.
    result["billing_evidence"] = ("provider-response" if result.get("state") == "ok"
                                  and result.get("billing_type") not in (None, "unknown") else "unverified")
    return result


def account_statuses(
    providers: list[dict[str, Any]],
    store: CredentialStore,
    *,
    timeout_seconds: float = 8.0,
) -> list[dict[str, Any]]:
    # Account endpoints can each wait for network timeouts. Parallelise only
    # when the user opens Accounts; never block Gateway startup or probe from
    # the global /status route. map() preserves the provider display order.
    # Keep concurrency bounded and the existing endpoint/credential whitelist.
    if not providers:
        return []
    def inspect(provider: dict[str, Any]) -> dict[str, Any]:
        try:
            return account_status_for_provider(provider, store, timeout_seconds=timeout_seconds)
        except Exception:
            row = _base_result(provider)
            row.update(state="error", note="账户查询失败。")
            return row
    with ThreadPoolExecutor(max_workers=min(4, len(providers)), thread_name_prefix="byo-account-read") as pool:
        futures = [pool.submit(copy_context().run, inspect, provider) for provider in providers]
        return [future.result() for future in futures]


def account_status_payload(providers: list[dict[str, Any]], accounts: list[dict[str, Any]]) -> dict[str, Any]:
    """Shared legacy management response; no secrets and no account probes."""
    accounts = [row for row in accounts if row.get("state") != "unsupported" and row.get("query_capability") != "unsupported"]
    if accounts:
        from .usage import local_usage_snapshot
        local = local_usage_snapshot([row.get("provider_id") for row in accounts])
        usage = local["usage"]
        accounts = [{**row, "local_usage": usage.get(row.get("provider_id"), {"source": "retained_trace", "recording_enabled": False})} for row in accounts]
    return {
        "accounts": accounts,
        **({"local_usage_revision": local["revision"], "local_usage_unstable": local["unstable"]} if accounts else {}),
        "providers": [
            {
                "id": str(row.get("id") or ""),
                "name": str(row.get("name") or row.get("id") or ""),
                "base_url": str(row.get("base_url") or ""),
            }
            for row in providers if any(account.get("provider_id") == row.get("id") for account in accounts)
        ],
        "summary": {
            "configured_providers": len(providers),
            "capable_providers": sum(row.get("query_capability") != "unsupported" for row in accounts),
            "ok": sum(1 for row in accounts if row.get("state") == "ok"),
            "errors": sum(1 for row in accounts if row.get("state") == "error"),
        },
    }
