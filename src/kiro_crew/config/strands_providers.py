"""``agent.strands_providers``: the user's own list of Strands model providers.

Each entry is one vendor with its own key, base URL and models
(``docs/request-for-change/rfc-strands-user-providers.md``, "Config shape"). A chat
picks ``<entry id>/<model>``; the Strands launch turns that into the wire's built-in
prefix (``openai``, ``anthropic``, ...) and hands only that entry's names to the
one-time key file (``acp/harness/strands.py``).

The type coercion here repairs what a hand edit can get wrong (a non-list, a field of
the wrong type) without refusing the whole config; what an entry may BE is judged by
:func:`strands_provider_entry_issue`, at dashboard save and again at spawn. The
dashboard writes the list as a KEYED change, ``{<id>: entry}`` to set and
``{<id>: None}`` to remove (:func:`merge_strands_providers_patch`, under the config
lock), so two saves of different entries cannot drop each other.

Not mirrored through the ``config.sections`` facade: its import list is frozen, so
consumers import this module directly.
"""

from __future__ import annotations

import re
from typing import Any

from kiro_crew.config.sections_agent_env import (
    STRANDS_PROVIDER_CHOICES,
    _is_loopback_host,
    strands_base_url_issue,
)
from kiro_crew.mcp_gateway.secret_uri import SECRET_URI_PREFIX

#: The config path, for refusals.
STRANDS_PROVIDERS_PATH = "agent.strands_providers"

#: How an entry talks to its vendor, and the built-in ``--model`` prefix each runs on.
STRANDS_PROVIDER_WIRE_PREFIX: dict[str, str] = {
    "openai-responses": "openai",
    "openai-chat": "openai",
    "anthropic": "anthropic",
    "bedrock": "bedrock",
    "bedrock-mantle": "bedrock-mantle",
    "google": "google",
}
STRANDS_PROVIDER_WIRES = tuple(STRANDS_PROVIDER_WIRE_PREFIX)

#: The wires that send to a base URL the user names, with the key-file name it goes
#: under. The others run on the SDK's own endpoint.
_URL_NAME: dict[str, str] = {
    "openai-responses": "OPENAI_BASE_URL",
    "openai-chat": "OPENAI_BASE_URL",
    "anthropic": "ANTHROPIC_BASE_URL",
}
#: The key-file name each wire's key goes under. The Anthropic wire's Bearer preset
#: flag moves it to ``ANTHROPIC_AUTH_TOKEN`` (:func:`strands_entry_key_names`).
_KEY_NAME: dict[str, str] = {
    "openai-responses": "OPENAI_API_KEY",
    "openai-chat": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "bedrock": "AWS_BEARER_TOKEN_BEDROCK",
    "bedrock-mantle": "AWS_BEARER_TOKEN_BEDROCK",
    "google": "GEMINI_API_KEY",
}
_REGION_WIRES = frozenset({"bedrock", "bedrock-mantle"})
#: The key a keyless loopback entry launches with; local servers ignore it.
NO_KEY_PLACEHOLDER = "no-key"

#: A slug the model picker shows as ``<id>/<model>``. Also the vault name's middle
#: (``STRANDS_P_<id>_KEY``, or the next free ``..._KEY_<n>``), so it stays short and plain.
_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
#: One model id: the ``agent.strands_model`` pattern, so a Bedrock ``:`` version
#: suffix and an Ollama tag pass.
_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@\-\[\]]{0,199}")
_MAX_MODELS = 50
#: An AWS region name (``us-west-2``, ``ap-southeast-1``, ``us-gov-west-1``).
_REGION_RE = re.compile(r"[a-z]{2}(?:-[a-z]+)+-\d{1,2}")
_PRESET_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")

_TEXT_FIELDS = ("id", "preset", "wire", "base_url", "key", "region")

#: Extra request headers an entry may send, by the rules in the RFC's "Secret
#: headers": names the SDK, the transport or the key route own are refused, and
#: every value is a vault reference. The gate module carries a copy of the name
#: rule; a test runs the same cases on both.
MAX_HEADERS = 8
_HEADER_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,63}")
_RESERVED_HEADER_NAMES = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "api-key",
        "cookie",
        "host",
        "content-type",
        "content-length",
        "transfer-encoding",
        "connection",
        "keep-alive",
        "te",
        "trailer",
        "upgrade",
    }
)
_RESERVED_HEADER_PREFIXES = ("anthropic-", "openai-", "x-stainless-", "proxy-", "sec-")
#: A resolved header value: printable ASCII, so no CR or LF can split the request,
#: and no space at either end, which the HTTP library refuses with the value in its
#: error text.
_HEADER_VALUE_RE = re.compile(r"[\x21-\x7e](?:[\x20-\x7e]{0,4094}[\x21-\x7e])?")
#: The key-file names the headers travel under: the names list is a plain flag, each
#: value a vault value withheld from the agent's shells like the key.
HEADER_NAMES_FLAG = "KIROCREW_STRANDS_HEADER_NAMES"
HEADER_VALUE_PREFIX = "KIROCREW_STRANDS_HEADER_"


def strands_header_name_issue(name: str) -> str:
    """Why *name* may not be an entry's extra header, or ``""``."""
    if not _HEADER_NAME_RE.fullmatch(name):
        return "is not letters, digits and dashes (up to 64)"
    lowered = name.lower()
    if lowered in _RESERVED_HEADER_NAMES or lowered.startswith(_RESERVED_HEADER_PREFIXES):
        return "is a header the provider key or the SDK sets"
    return ""


def strands_header_value_issue(value: str) -> str:
    """Why a resolved header *value* cannot be sent, or ``""``. Never quotes it."""
    if not _HEADER_VALUE_RE.fullmatch(value):
        return (
            "is empty, longer than 4096 characters, has a space at either end, or is not "
            "printable ASCII on one line"
        )
    return ""


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def coerce_strands_provider_entry(raw: object) -> dict[str, Any] | None:
    """One entry in its canonical shape, or ``None`` for something that is not one."""
    if not isinstance(raw, dict):
        return None
    entry: dict[str, Any] = {name: _text(raw.get(name)) for name in _TEXT_FIELDS}
    models = raw.get("models")
    entry["models"] = (
        [m for m in (_text(v) for v in models) if m] if isinstance(models, list) else []
    )
    headers = raw.get("headers")
    entry["headers"] = (
        {str(k).strip(): _text(v) for k, v in headers.items()} if isinstance(headers, dict) else {}
    )
    return entry


def coerce_strands_providers(raw: object) -> list[dict[str, Any]]:
    """``agent.strands_providers`` as a list of canonical entries; type coercion only."""
    if not isinstance(raw, list):
        return []
    entries = (coerce_strands_provider_entry(item) for item in raw)
    return [e for e in entries if e is not None]


def strands_provider_entry_issue(entry: dict[str, Any]) -> str:
    """Why *entry* cannot run, or ``""``. Names fields, never the URL or the key."""
    entry_id = entry.get("id", "")
    if not _ID_RE.fullmatch(entry_id):
        return "has an id that is not lowercase letters, digits and dashes (up to 32)"
    if entry_id in STRANDS_PROVIDER_CHOICES:
        return f"is named {entry_id!r}, a built-in Strands provider; pick another name"
    preset = entry.get("preset", "")
    if preset and not _PRESET_RE.fullmatch(preset):
        return "has a preset that is not a preset id"
    wire = entry.get("wire", "")
    if wire not in STRANDS_PROVIDER_WIRE_PREFIX:
        return "has a wire that is not one of: " + ", ".join(STRANDS_PROVIDER_WIRES)
    base_url = entry.get("base_url", "")
    if wire in _URL_NAME:
        if not base_url:
            return "needs a base URL"
        issue = strands_base_url_issue(_URL_NAME[wire], base_url)
        if issue:
            return f"has a base URL that {issue}"
    elif base_url:
        return f"has a base URL, which the {wire} wire does not take"
    region = entry.get("region", "")
    if wire in _REGION_WIRES:
        if not _REGION_RE.fullmatch(region):
            return "needs an AWS region, for example us-east-1"
    elif region:
        return f"has a region, which the {wire} wire does not take"
    key = entry.get("key", "")
    if key:
        name = key[len(SECRET_URI_PREFIX) :] if key.startswith(SECRET_URI_PREFIX) else ""
        if not key.startswith(SECRET_URI_PREFIX):
            return "holds its key in plain text; save it under Settings > Secrets"
        if not name or name != name.strip():
            return "names no usable vault entry for its key"
    elif not (wire in _URL_NAME and _is_loopback_host(_url_host(base_url))):
        return "has no key; only a server on this machine may run without one"
    models = entry.get("models", [])
    if not isinstance(models, list) or len(models) > _MAX_MODELS:
        return f"lists more than {_MAX_MODELS} models"
    if not all(isinstance(m, str) and _MODEL_RE.fullmatch(m) for m in models):
        return "lists a model id with a space or a character a model id never has"
    return _headers_issue(wire, entry.get("headers") or {})


def _headers_issue(wire: str, headers: object) -> str:
    """Why an entry's ``headers`` cannot run, or ``""``. Names a header, never a value."""
    if not isinstance(headers, dict):
        return "has headers that are not an object of names and vault references"
    if not headers:
        return ""
    if wire not in _URL_NAME:
        return f"has headers, which the {wire} wire does not take"
    if len(headers) > MAX_HEADERS:
        return f"has more than {MAX_HEADERS} headers"
    seen: set[str] = set()
    for name, ref in headers.items():
        issue = strands_header_name_issue(name) if isinstance(name, str) else "is not a name"
        if issue:
            return f"has a header name that {issue}"
        if name.lower() in seen:
            return f"names the header {name!r} twice"
        seen.add(name.lower())
        vault = ref[len(SECRET_URI_PREFIX) :] if isinstance(ref, str) else ""
        if not isinstance(ref, str) or not ref.startswith(SECRET_URI_PREFIX):
            return f"holds the value of header {name!r} in plain text; save it under Settings > Secrets"
        if not vault or vault != vault.strip():
            return f"names no usable vault entry for header {name!r}"
    return ""


def _url_host(url: str) -> str:
    from urllib.parse import urlsplit

    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def validate_strands_providers_patch(value: object) -> dict[str, dict[str, Any] | None]:
    """A dashboard change to the list: ``{<id>: entry}`` sets, ``{<id>: None}`` removes.

    Refused, not repaired: every entry must pass :func:`strands_provider_entry_issue`
    and sit under its own id. Raises :exc:`ValueError` naming the id only.
    """
    if not isinstance(value, dict) or not value:
        raise ValueError(f"{STRANDS_PROVIDERS_PATH} must be an object of entries by id")
    out: dict[str, dict[str, Any] | None] = {}
    for entry_id, raw in value.items():
        if not isinstance(entry_id, str) or not _ID_RE.fullmatch(entry_id):
            raise ValueError(f"{STRANDS_PROVIDERS_PATH} names an id that is not a slug")
        if raw is None:
            out[entry_id] = None
            continue
        entry = coerce_strands_provider_entry(raw)
        if entry is None or entry["id"] != entry_id:
            raise ValueError(f"{STRANDS_PROVIDERS_PATH} entry {entry_id!r} is not an entry")
        issue = strands_provider_entry_issue(entry)
        if issue:
            raise ValueError(f"{STRANDS_PROVIDERS_PATH} entry {entry_id!r} {issue}")
        out[entry_id] = entry
    return out


def merge_strands_providers_patch(
    stored: object, change: dict[str, dict[str, Any] | None]
) -> list[dict[str, Any]]:
    """The list as *stored*, with a validated *change* applied in place, by id.

    A changed entry keeps its position; a new one goes last. Entries the change does
    not name are kept exactly as stored.
    """
    merged = [dict(e) for e in stored if isinstance(e, dict)] if isinstance(stored, list) else []
    for entry_id, entry in change.items():
        at = next((i for i, e in enumerate(merged) if e.get("id") == entry_id), None)
        if entry is None:
            if at is not None:
                del merged[at]
        elif at is None:
            merged.append(entry)
        else:
            merged[at] = entry
    return merged


def _is_plaintext(value: object) -> bool:
    return (
        isinstance(value, str) and bool(value.strip()) and not value.startswith(SECRET_URI_PREFIX)
    )


def strands_providers_plaintext_ids(raw: object) -> tuple[str, ...]:
    """The ids of entries whose ``key`` or a header value is plain text, for the publish floor."""
    if not isinstance(raw, list):
        return ()
    return tuple(
        str(e.get("id", ""))
        for e in raw
        if isinstance(e, dict)
        and (
            _is_plaintext(e.get("key"))
            or (
                isinstance(e.get("headers"), dict)
                and any(_is_plaintext(v) for v in e["headers"].values())
            )
        )
    )


def strands_provider_entry(entries: list[dict[str, Any]], entry_id: str) -> dict[str, Any] | None:
    """The entry *entry_id* names, or ``None``."""
    return next((e for e in entries if e.get("id") == entry_id), None)


def strands_entry_key_names(entry: dict[str, Any], *, bearer: bool) -> dict[str, str]:
    """The entry's settings by the key-file names the Strands CLI and gate read.

    The key stays a ``secret://`` reference here; base URL and region are plain text.
    *bearer* (the preset's Anthropic auth flag) moves the key to
    ``ANTHROPIC_AUTH_TOKEN``.
    """
    wire = entry["wire"]
    names: dict[str, str] = {}
    if entry.get("key"):
        key_name = _KEY_NAME[wire]
        if bearer and wire == "anthropic":
            key_name = "ANTHROPIC_AUTH_TOKEN"
        names[key_name] = entry["key"]
    elif wire in _URL_NAME:
        # A keyless server on this machine (the save rules allow no key only there):
        # the vendor SDKs refuse to build a client with no key at all, so the wire
        # gets a placeholder that names no credential.
        names[_KEY_NAME[wire]] = NO_KEY_PLACEHOLDER
    if wire in _URL_NAME:
        names[_URL_NAME[wire]] = entry["base_url"]
    if wire in _REGION_WIRES:
        # Both: boto3 reads AWS_DEFAULT_REGION first, so an inherited default would
        # otherwise win over the entry's own region.
        names["AWS_REGION"] = entry["region"]
        names["AWS_DEFAULT_REGION"] = entry["region"]
    for n, ref in enumerate((entry.get("headers") or {}).values(), start=1):
        names[f"{HEADER_VALUE_PREFIX}{n}"] = ref
    return names


def strands_entry_header_names(entry: dict[str, Any]) -> list[str]:
    """The entry's header names, in the order :func:`strands_entry_key_names` numbers them."""
    return list((entry.get("headers") or {}).keys())


def strands_provider_model_rows(
    entries: list[dict[str, Any]], rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Model-picker rows for every ``<entry id>/<model>`` not already in *rows*."""
    seen = {str(row.get("model_name", "")) for row in rows}
    out: list[dict[str, Any]] = []
    for entry in entries:
        for model in entry.get("models", []):
            name = f"{entry.get('id', '')}/{model}"
            if name in seen:
                continue
            seen.add(name)
            out.append({"model_name": name, "display_name": name, "description": "Your provider"})
    return out
