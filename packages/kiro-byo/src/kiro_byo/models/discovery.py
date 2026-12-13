"""Model discovery and model-catalog normalization.

Kiro BYO treats a model's *catalog identity* separately from the identifier sent
on the inference wire.  Most APIs use the same string for both, but managed
platforms may require an endpoint/deployment/inference-profile id instead.

Discovery is intentionally capability-conservative: provider metadata may prove
support, while missing metadata stays unknown.  The parser understands the
common OpenAI/Gemini/Cohere shapes plus richer Model Studio style catalogues
(``output.models`` with modality/capability/model_info metadata).
"""
from __future__ import annotations

from .. import secure_http

import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit, urlunsplit

from .model_intelligence import (
    classify_model_record, parse_catalogue_capabilities,
    _positive_catalog_int as _positive_int,
)
from ..provider_catalog import (
    discovered_model_record, merge_official_model_profile, model_capability_from_row,
    model_reasoning_fields, model_routing_fields, model_routing_from_row,
)


class DiscoveryError(RuntimeError):
    pass


@dataclass(frozen=True)
class DiscoveredModel:
    id: str
    name: str
    context_window: int | None = None
    max_output_tokens: int | None = None
    input_modalities: tuple[str, ...] = ()
    output_modalities: tuple[str, ...] = ()
    effort_supported_levels: tuple[str, ...] = ()
    effort_default_level: str = ""
    effort_requires_thinking: bool | None = None
    reasoning_mode: str = "unknown"
    reasoning_supported: bool | None = None
    reasoning_can_disable: bool | None = None
    reasoning_default_enabled: bool | None = None
    reasoning_disable_value: str = ""
    reasoning_enable_value: str = ""
    reasoning_auto_value: str = ""
    reasoning_supports_auto: bool | None = None
    reasoning_fixed_level: str = ""
    capability_source: str = "provider"
    tool_use: bool | None = None
    transport: str = ""
    # Stable catalogue identity and actual inference target are separate.  For
    # direct APIs these are identical. Managed platforms may use deployment,
    # endpoint or inference-profile identifiers on the wire.
    invocation_target: str = ""
    invocation_target_kind: str = "model"
    lifecycle: str = "active"
    catalog_source: str = "provider-discovery"
    # Optional management-plane routing metadata. These are optimization hints,
    # not protocol capabilities; missing values stay unknown and may be filled
    # by Kiro BYO curated metadata or a local operator override.
    routing_quality: float | None = None
    routing_speed: float | None = None
    routing_economy: float | None = None
    routing_tiers: tuple[str, ...] = ()
    routing_source: str = "unknown"
    routing_confidence: str = "unknown"
    routing_provenance: tuple[tuple[str, str, str], ...] = ()
    # An evidence-backed catalogue classification; unknown is not equivalent
    # to a confirmed text model. These fields do not change Type/Mode routing.
    task_types: tuple[str, ...] = ("unknown",)
    agent_candidate: bool | None = None
    classification_evidence: str = "unknown"
    classification_conflict: bool = False
    capability_evidence: tuple[tuple[str, str], ...] = ()
    capability_conflicts: tuple[str, ...] = ()
    native_reasoning_options: tuple[str, ...] = ()
    native_reasoning_default: str = ""

    @property
    def wire_model_id(self) -> str:
        return self.invocation_target or self.id


def profile_official_discovered_models(
    preset_id: str,
    models: list[DiscoveredModel],
    *,
    serialize: Callable[[DiscoveredModel], dict[str, Any]] = discovered_model_record,
) -> list[DiscoveredModel]:
    """Merge official facts for both interactive and background discovery.

    Keep identity, local control and the caller's serialization contract.
    """
    upgraded: list[DiscoveredModel] = []
    for model in models:
        discovered = serialize(model)
        if model.catalog_source == "bundled-fallback" and not str(model.lifecycle or "").strip():
            discovered.pop("lifecycle", None)
        row = merge_official_model_profile(preset_id, discovered)
        native = preset_id == "anthropic" and str(row.get("transport") or "anthropic-messages") == "anthropic-messages"
        cap = model_capability_from_row(row, native_anthropic=native)
        reasoning = cap["reasoning"]
        routing = model_routing_from_row(row)
        # Copy per-field evidence after the merge, including explicit local
        # metadata. Never infer that an ID-only provider discovery proves
        # model abilities, and never relabel unrelated fields as local.
        evidence = dict(row.get("capability_evidence") or {})
        source = str(model.catalog_source or "").strip().lower()
        if source not in {"bundled-fallback", "cache"}:
            for field, present in (
                ("tool_use", model.tool_use is not None),
                ("reasoning", model.reasoning_supported is not None or bool(model.effort_supported_levels)),
                ("input_modalities", bool(model.input_modalities)),
                ("output_modalities", bool(model.output_modalities)),
                ("context_window", model.context_window is not None),
                ("max_output_tokens", model.max_output_tokens is not None),
            ):
                if present and field not in evidence:
                    evidence[field] = "provider-declared"
        upgraded.append(DiscoveredModel(
            id=str(row.get("id") or model.id),
            name=str(row.get("name") or model.name),
            context_window=cap.get("context_window"),
            max_output_tokens=cap.get("max_output_tokens"),
            input_modalities=tuple(cap.get("input_modalities") or ()),
            output_modalities=tuple(cap.get("output_modalities") or ()),
            **model_reasoning_fields(reasoning),
            capability_source=str(reasoning.get("source") or row.get("capability_source") or model.capability_source),
            tool_use=cap.get("tool_use") if isinstance(cap.get("tool_use"), bool) else None,
            transport=str(row.get("transport") or getattr(model, "transport", "") or "").strip().lower(),
            invocation_target=str(row.get("invocation_target") or getattr(model, "invocation_target", "") or model.id),
            invocation_target_kind=str(row.get("invocation_target_kind") or getattr(model, "invocation_target_kind", "model") or "model"),
            lifecycle=str(row.get("lifecycle") or getattr(model, "lifecycle", "active") or "active"),
            catalog_source=str(row.get("catalog_source") or getattr(model, "catalog_source", "provider-discovery") or "provider-discovery"),
            **model_routing_fields(routing),
            task_types=model.task_types,
            agent_candidate=model.agent_candidate,
            classification_evidence=model.classification_evidence,
            classification_conflict=model.classification_conflict,
            capability_evidence=tuple(sorted(evidence.items())),
            capability_conflicts=model.capability_conflicts,
            native_reasoning_options=model.native_reasoning_options,
            native_reasoning_default=model.native_reasoning_default,
        ))
    return upgraded

_KNOWN_HOSTS: tuple[tuple[str, str, str], ...] = (
    ("api.deepseek.com", "deepseek", "DeepSeek"),
    ("api.moonshot.cn", "moonshot", "Moonshot / Kimi"),
    ("api.xiaomimimo.com", "xiaomi", "小米 MiMo / Xiaomi"),
    ("token-plan-cn.xiaomimimo.com", "xiaomi", "小米 MiMo Token Plan"),
    ("token-plan-sgp.xiaomimimo.com", "xiaomi", "小米 MiMo Token Plan"),
    ("token-plan-ams.xiaomimimo.com", "xiaomi", "小米 MiMo Token Plan"),
    ("dashscope.aliyuncs.com", "qwen", "阿里云百炼 / Qwen"),
    ("coding-intl.dashscope.aliyuncs.com", "qwen", "阿里云百炼 / Qwen"),
    ("token-plan.cn-beijing.maas.aliyuncs.com", "qwen", "阿里云百炼 / Qwen"),
    ("token-plan.ap-southeast-1.maas.aliyuncs.com", "qwen", "阿里云百炼 / Qwen"),
    ("api.kimi.com", "moonshot", "Moonshot / Kimi"),
    ("api.kimi.ai", "moonshot", "Moonshot / Kimi"),
    ("api.z.ai", "zhipu", "智谱 AI / GLM"),
    ("open.bigmodel.cn", "zhipu", "智谱 AI / GLM"),
    ("ark.cn-beijing.volces.com", "volcengine", "火山引擎 / Ark"),
    ("api.hunyuan.cloud.tencent.com", "hunyuan", "腾讯混元"),
    ("tokenhub.tencentmaas.com", "hunyuan", "腾讯混元 / TokenHub"),
    ("tokenhub-intl.tencentmaas.com", "hunyuan", "腾讯混元 / TokenHub"),
    ("qianfan.baidubce.com", "qianfan", "百度千帆 / ERNIE"),
    ("api.minimax.io", "minimax", "MiniMax"),
    ("api.minimax.cn", "minimax", "MiniMax"),
    ("api.minimaxi.com", "minimax", "MiniMax"),
    ("api.stepfun.com", "stepfun", "阶跃星辰 / StepFun"),
    ("api.stepfun.ai", "stepfun", "阶跃星辰 / StepFun"),
    ("api.openai.com", "openai", "OpenAI"),
    ("api.anthropic.com", "anthropic", "Anthropic / Claude"),
    ("generativelanguage.googleapis.com", "gemini", "Google Gemini"),
    ("api.x.ai", "grok", "xAI / Grok"),
    ("api.mistral.ai", "mistral", "Mistral AI"),
    ("api.cohere.ai", "cohere", "Cohere"),
    ("api.cohere.com", "cohere", "Cohere"),
    ("api.groq.com", "groq", "Groq"),
)


def infer_provider_identity(base_url: str) -> tuple[str, str]:
    host = (urlparse(base_url).hostname or "provider").lower()
    for domain, provider_id, display_name in _KNOWN_HOSTS:
        if host == domain or host.endswith("." + domain):
            return provider_id, display_name
    clean_host = host[4:] if host.startswith("api.") else host
    provider_id = re.sub(r"[^a-z0-9]+", "-", clean_host).strip("-") or "provider"
    return provider_id, clean_host


def _catalog_rows(data: Any, endpoint: str) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        raise DiscoveryError(f"GET {endpoint} did not return a JSON object")
    # Native list envelopes are normalized before shared classification.
    if isinstance(data.get("modelSummaries"), list):
        return [dict(row, id=row["modelId"], display_name=row.get("modelName") or row["modelId"],
                     input_modalities=[str(v).lower() for v in row.get("inputModalities", [])],
                     output_modalities=[str(v).lower() for v in row.get("outputModalities", [])])
                for row in data["modelSummaries"] if isinstance(row, dict) and isinstance(row.get("modelId"), str)]
    rows = data.get("data")
    if not isinstance(rows, list):
        # Cohere's native model catalogue uses {"models": [...]}.
        rows = data.get("models")
    if not isinstance(rows, list):
        # Alibaba Model Studio and similar management-plane catalogues use
        # {"output": {"models": [...]}}.
        output = data.get("output")
        rows = output.get("models") if isinstance(output, dict) else None
    if not isinstance(rows, list):
        raise DiscoveryError(f"GET {endpoint} did not return a supported models list")
    return [row for row in rows if isinstance(row, dict)]


def is_agent_model_id(model_id: str) -> bool:
    """ID-only legacy selector; unknown names stay unverified candidates.

    Explicit task/endpoint facts take precedence in real discovery.  Keep this
    fallback aligned with the classification engine, including 3D/world tasks.
    """
    return classify_model_record({"id": model_id}).agent_candidate



def filter_agent_models(models: list[DiscoveredModel]) -> list[DiscoveredModel]:
    """Filter the Resource catalogue, not the installed ACP wire capabilities.

    Provider role evidence wins over name-only fallback. Current runtime
    admission separately checks output modality, wire and lifecycle.
    """
    return [
        model for model in models
        if (model.agent_candidate if model.agent_candidate is not None else is_agent_model_id(model.id))
    ]


def _is_chat_candidate(row: dict[str, Any]) -> bool:
    """Compatibility boundary for older caller/tests; evidence beats model names."""
    return classify_model_record(row).agent_candidate



def _wire_target(row: dict[str, Any], model_id: str) -> tuple[str, str]:
    for key, kind in (
        ("invocation_target", "target"),
        ("endpoint_id", "endpoint"),
        ("endpointId", "endpoint"),
        ("deployment_name", "deployment"),
        ("deploymentName", "deployment"),
        ("inference_profile_id", "inference-profile"),
        ("inferenceProfileId", "inference-profile"),
    ):
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip(), kind
    return model_id, "model"


def _lifecycle(row: dict[str, Any]) -> str:
    status = str(row.get("lifecycle") or row.get("status") or "").strip().lower()
    if status in {"active", "stable", "preview", "experimental", "deprecated", "shutdown", "retired", "retiring"}:
        return "shutdown" if status == "retired" else status
    if row.get("deprecated") is True:
        return "deprecated"
    offline = row.get("inference_offline_info")
    if isinstance(offline, dict) and offline.get("offline_time"):
        return "retiring"
    return "active"


from contextvars import ContextVar
from contextlib import contextmanager

_single_page_catalogue = ContextVar("single_page_catalogue", default=False)

@contextmanager
def strict_catalog_requests():
    """Automatic profile identification reads one page; all requests reject redirects."""
    token = _single_page_catalogue.set(True)
    try:
        yield
    finally:
        _single_page_catalogue.reset(token)


def _fetch_json(endpoint: str, headers: Mapping[str, str], timeout_seconds: float) -> Any:
    request = urllib.request.Request(endpoint, method="GET")
    for key, value in headers.items():
        if key.lower() in {"accept", "content-type", "user-agent"}:
            request.add_header(key, value)
        else:
            # urllib does not copy unredirected headers into a redirected request.
            request.add_unredirected_header(key, value)
    try:
        opener = secure_http.open_request
        with opener(request, timeout=timeout_seconds) as response:
            _max = 16 * 1024 * 1024
            payload = response.read(_max + 1)
            if len(payload) > _max:
                raise DiscoveryError(f"GET {endpoint} returned an oversized model catalogue")
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            detail = ""
        suffix = f": {detail}" if detail else ""
        raise DiscoveryError(f"GET {endpoint} failed with HTTP {exc.code}{suffix}") from exc
    except urllib.error.URLError as exc:
        raise DiscoveryError(f"GET {endpoint} failed: {exc.reason}") from exc
    except TimeoutError as exc:
        raise DiscoveryError(f"GET {endpoint} timed out") from exc
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DiscoveryError(f"GET {endpoint} returned invalid JSON") from exc


def _with_page(endpoint: str, page_no: int, page_size: int) -> str:
    parts = urlsplit(endpoint)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["page_no"] = str(page_no)
    query.setdefault("page_size", str(page_size))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _catalog_documents(endpoint: str, headers: Mapping[str, str], timeout_seconds: float) -> list[Any]:
    """Fetch one catalogue, following Model Studio style page metadata safely."""
    deadline = time.monotonic() + timeout_seconds
    first = _fetch_json(endpoint, headers, timeout_seconds)
    documents = [first]
    if _single_page_catalogue.get():
        return documents  # automatic identification uses one bounded read per candidate
    # The cursor is opaque data, never a server-supplied URL. Preserve the
    # original endpoint and query and bound the entire cursor walk.
    if isinstance(first, dict) and ("nextPageToken" in first or "next_page_token" in first or first.get("has_more") is True):
        document = first
        visited = set()
        while True:
            if "nextPageToken" in first or "next_page_token" in first:
                field, param = ("nextPageToken", "pageToken") if "nextPageToken" in first else ("next_page_token", "page_token")
                cursor = document.get(field)
                if cursor in (None, ""):
                    return documents
            else:
                if document.get("has_more") is not True:
                    return documents
                param, cursor = "after_id", document.get("last_id")
            if not isinstance(cursor, str) or not cursor or len(cursor) > 8192 or cursor in visited:
                raise DiscoveryError("invalid or repeated model catalogue cursor")
            if len(documents) >= 100 or time.monotonic() >= deadline:
                raise DiscoveryError("model catalogue pagination limit exceeded")
            visited.add(cursor)
            parts = urlsplit(endpoint)
            query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != param]
            if param == "after_id":
                query = [(k, v) for k, v in query if k != "before_id"]
            query.append((param, cursor))
            page = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
            document = _fetch_json(page, headers, max(0.001, deadline - time.monotonic()))
            if not isinstance(document, dict):
                raise DiscoveryError("invalid paginated model catalogue")
            _catalog_rows(document, endpoint)
            documents.append(document)
    output = first.get("output") if isinstance(first, dict) else None
    if not isinstance(output, dict) or not isinstance(output.get("models"), list):
        return documents
    total = _positive_int(output.get("total")) or len(output["models"])
    page_no = _positive_int(output.get("page_no")) or 1
    page_size = _positive_int(output.get("page_size")) or max(1, len(output["models"]))
    received = len(output["models"])
    # Bound management-plane pagination so a malformed service cannot create an
    # unbounded setup request. 100 pages * 100 rows is already far beyond an
    # agent picker's practical catalogue size.
    while received < total:
        if len(documents) >= 100 or time.monotonic() >= deadline:
            raise DiscoveryError("model catalogue pagination limit exceeded")
        page_no += 1
        page_endpoint = _with_page(endpoint, page_no, page_size)
        doc = _fetch_json(page_endpoint, headers, max(0.001, deadline - time.monotonic()))
        page_output = doc.get("output") if isinstance(doc, dict) else None
        page_rows = page_output.get("models") if isinstance(page_output, dict) else None
        if not isinstance(page_rows, list) or not page_rows:
            raise DiscoveryError("model catalogue ended before advertised total")
        documents.append(doc)
        received += len(page_rows)
    return documents


def _routing_score(value: Any) -> float | None:
    try:
        score = float(value)
    except (TypeError, ValueError):
        return None
    if 0.0 <= score <= 1.0:
        return score
    return None


def _routing_metadata(row: Mapping[str, Any]) -> tuple[float | None, float | None, float | None, tuple[str, ...]]:
    """Read optional provider-supplied routing hints without inventing them.

    There is no universal provider schema for quality/speed/cost classes. We
    therefore accept only explicit fields. Curated/local metadata can fill the
    same normalized shape later.
    """
    routing = row.get("routing") if isinstance(row.get("routing"), Mapping) else {}
    quality = _routing_score(routing.get("quality", row.get("routing_quality")))
    speed = _routing_score(routing.get("speed", row.get("routing_speed")))
    economy = _routing_score(routing.get("economy", row.get("routing_economy")))
    raw_tiers = routing.get("tiers") if isinstance(routing.get("tiers"), (list, tuple)) else row.get("routing_tiers")
    tiers: list[str] = []
    singular = routing.get("tier", row.get("tier"))
    for raw in ([singular] if singular is not None else []) + (list(raw_tiers) if isinstance(raw_tiers, (list, tuple)) else []):
        tier = str(raw or "").strip().lower()
        if tier in {"fast", "balanced", "strong"} and tier not in tiers:
            tiers.append(tier)
    return quality, speed, economy, tuple(tiers)


def discover_models(
    base_url: str,
    api_key: str,
    *,
    timeout_seconds: float = 30.0,
    endpoint: str = "",
    auth_style: str = "bearer",
    extra_headers: Mapping[str, str] | None = None,
    include_non_agent: bool = False,
) -> tuple[str, str, list[DiscoveredModel]]:
    endpoint = endpoint.strip() or (base_url.rstrip("/") + "/models")
    headers: dict[str, str] = {"Accept": "application/json"}
    auth_style = str(auth_style or "bearer").strip().lower()
    if api_key:
        if auth_style == "bearer":
            headers["Authorization"] = f"Bearer {api_key}"
        elif auth_style == "x-api-key":
            headers["X-Api-Key"] = api_key
        elif auth_style == "x-goog-api-key":
            headers["X-Goog-Api-Key"] = api_key
        elif auth_style not in {"none", ""}:
            raise DiscoveryError(f"unsupported model-discovery auth style {auth_style!r}")
    if extra_headers:
        from ..providers.http_sse import merge_headers
        headers = merge_headers(headers, {str(key): str(value) for key, value in extra_headers.items()})

    documents = _catalog_documents(endpoint, headers, timeout_seconds)
    rows: list[dict[str, Any]] = []
    for document in documents:
        rows.extend(_catalog_rows(document, endpoint))

    models: list[DiscoveredModel] = []
    seen: set[str] = set()
    for row in rows:
        classification = classify_model_record(row)
        if not include_non_agent and not classification.agent_candidate:
            continue

        raw_id = row.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            raw_id = row.get("model")
        if not isinstance(raw_id, str) or not raw_id.strip():
            # Cohere's model catalogue uses `name` as its stable model id.
            raw_id = row.get("name")
        if not isinstance(raw_id, str) or not raw_id.strip():
            continue
        model_id = raw_id.strip()
        if model_id.startswith("models/"):
            model_id = model_id.split("/", 1)[1]
        if model_id in seen:
            continue
        seen.add(model_id)

        raw_name = row.get("display_name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            raw_name = row.get("displayName")
        if not isinstance(raw_name, str) or not raw_name.strip():
            raw_name = row.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else model_id
        if name.startswith("models/"):
            name = model_id

        cap = parse_catalogue_capabilities(row)
        reasoning = cap["reasoning"]

        target, target_kind = _wire_target(row, model_id)
        lifecycle = _lifecycle(row)
        if lifecycle == "shutdown":
            continue
        routing_quality, routing_speed, routing_economy, routing_tiers = _routing_metadata(row)
        routing_meta = model_routing_from_row({
            "routing": {
                "quality": routing_quality,
                "speed": routing_speed,
                "economy": routing_economy,
                "tiers": list(routing_tiers),
                "source": "provider-discovery",
                "confidence": "high",
            },
            "catalog_source": "provider-discovery",
        })
        routing_provenance = tuple(
            (field, str(meta.get("source") or "unknown"), str(meta.get("confidence") or "unknown"))
            for field, meta in sorted((routing_meta.get("provenance") or {}).items())
            if isinstance(meta, dict)
        )
        models.append(
            DiscoveredModel(
                model_id,
                name,
                context_window=cap["context_window"],
                max_output_tokens=cap["max_output_tokens"],
                input_modalities=cap["input_modalities"],
                output_modalities=cap["output_modalities"],
                **model_reasoning_fields(reasoning),
                capability_source=str(reasoning["source"] or "provider-discovery"),
                tool_use=cap["tool_use"],
                invocation_target=target,
                invocation_target_kind=target_kind,
                lifecycle=lifecycle,
                catalog_source="provider-discovery",
                routing_quality=routing_quality,
                routing_speed=routing_speed,
                routing_economy=routing_economy,
                routing_tiers=routing_tiers,
                routing_source=str(routing_meta.get("source") or "provider-discovery"),
                routing_confidence=str(routing_meta.get("confidence") or "high"),
                routing_provenance=routing_provenance,
                task_types=classification.task_types,
                agent_candidate=classification.agent_candidate,
                classification_evidence=classification.evidence,
                classification_conflict=classification.conflict,
                capability_evidence=cap["evidence"],
            )
        )

    if not models:
        noun = "models" if include_non_agent else "usable chat models"
        raise DiscoveryError(f"GET {endpoint} returned zero {noun}")

    provider_id, provider_name = infer_provider_identity(base_url)
    return provider_id, provider_name, models
