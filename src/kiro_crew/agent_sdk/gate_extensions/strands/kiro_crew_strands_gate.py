"""Kiro Crew's tool gate for the Strands harness, loaded as the Strands CLI's project.

Kiro Crew starts ``strands --agent <sealed copy of this file> --acp-server``. In that
mode the CLI sends ``session/request_permission`` only for a Strands interrupt, so
this module makes every Strands ``Agent`` ask: it patches ``Agent.__init__`` BEFORE
any project code runs, so each agent built afterwards -- by this module, by the
operator's own project, by a sub-agent tool -- carries a ``BeforeToolCallEvent`` hook
that raises one interrupt per tool call. The CLI forwards each interrupt to Kiro Crew
and answers it with the approval; anything but an approval cancels the call.

The interrupt carries Kiro Crew's gate envelope (``kiro-crew-gate``): the tool's name,
its owner (``builtin``, ``custom`` or ``mcp:<server>``, read off the tool OBJECT
Strands resolved), its ``toolUseId`` and its arguments, keyed by the nonce Kiro Crew
put in this process's environment. Kiro Crew classifies the call from the owner and
name only. The nonce, the marker path and the other
``KIROCREW_STRANDS_*`` values are removed from ``os.environ`` on import, so no tool
or shell this agent runs inherits them.

Provider keys Kiro Crew holds for this process (``agent.strands_env``) never arrive in
a launch environment: they come in a one-time owner-only file this module reads into
its own ``os.environ`` and removes before any tool can run, and the worker then makes
itself non-dumpable. They are withheld from every shell and code child the default
local sandbox starts, and the load marker records a proof of both, taken on a real
child.

The CLI's project mode parses no slash command, so this module serves ``/compact``
for the agent the CLI serves: the prompt is not sent to the model, the history is
summarized with the SDK's own summarizer, the session is saved, and the turn ends.

This file is package data. Kiro Crew verifies its digest and loads a sealed,
read-only copy; it is never imported by Kiro Crew itself.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import hashlib
import importlib.abc
import importlib.machinery
import importlib.util
import inspect
import ipaddress
import json
import os
import re
import runpy
import stat
import sys
import threading
import types
import uuid
import zipimport
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import strands_harness
from strands import Agent
from strands.hooks import HookProvider, HookRegistry
from strands.hooks.events import AfterModelCallEvent, BeforeModelCallEvent, BeforeToolCallEvent
from strands.sandbox import not_a_sandbox_local_environment as _local_sandbox
from strands.sandbox.types import ExecutionResult
from strands.session import SnapshotSessionManager
from strands.storage import LocalFileStorage
from strands.tools.mcp import MCPAgentTool

GATE_NAME = "kiro-crew-strands-gate"
ENVELOPE_MARKER = "kiro-crew-gate"

#: The key file Kiro Crew writes for this worker, and the prefix of its one-time
#: directory (``acp/harness/strands_keys.py`` on the Kiro Crew side).
_KEYS_FILE_ENV = "KIROCREW_STRANDS_KEYS_FILE"
_KEYS_DIR_PREFIX = "kirocrew-strands-keys-"


class ProviderKeysRefused(RuntimeError):
    """The provider key file is missing, unreadable or not owner-only: do not start."""


def _load_provider_keys(path: str) -> dict[str, str]:
    """Read the provider keys from Kiro Crew's one-time file, then remove it.

    Kiro Crew never puts a provider key in a launch environment, where
    ``/proc/<pid>/environ`` would show it to every shell the agent runs; it writes
    them to an owner-only file and names it here. Anything but a regular,
    non-linked file this account owns, readable by nobody else, refuses the start.
    The file is removed on every outcome, refused or not.
    """
    try:
        return _read_provider_keys(path)
    finally:
        _discard_keys_file(path)


def _read_provider_keys(path: str) -> dict[str, str]:
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise ProviderKeysRefused(f"the provider key file is unreadable ({exc})") from None
    if not stat.S_ISREG(info.st_mode):
        raise ProviderKeysRefused("the provider key file is not a regular file")
    if os.name == "posix":
        # Looked up, not called by name: this module runs in the Strands project's
        # interpreter, where kiro_crew.platform_compat is not importable, and Windows
        # has no getuid. On POSIX a missing one refuses rather than skips the check.
        own_uid = getattr(os, "getuid", None)
        if own_uid is None or info.st_uid != own_uid():
            raise ProviderKeysRefused("the provider key file belongs to another account")
        if info.st_mode & 0o077:
            raise ProviderKeysRefused("the provider key file is readable by other accounts")
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        raise ProviderKeysRefused(f"the provider key file is unreadable ({exc})") from None
    with os.fdopen(fd, "r", encoding="utf-8") as handle:
        opened = os.fstat(handle.fileno())
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise ProviderKeysRefused("the provider key file changed while it was opened")
        try:
            values = json.load(handle)
        except ValueError as exc:
            raise ProviderKeysRefused(f"the provider key file is unreadable ({exc})") from None
    if not isinstance(values, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in values.items()
    ):
        raise ProviderKeysRefused("the provider key file does not hold name/value pairs")
    return values


def _discard_keys_file(path: str) -> None:
    """Remove the key file, and refuse the start when it is still there afterwards.

    A file that outlives this call is plaintext keys the agent's shells could read
    from the scratch window, so "could not remove" is a refusal, never a pass. Already
    gone is success. The empty one-time directory is tidied best-effort: it holds
    nothing.
    """
    unlink_error = ""
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        unlink_error = f" ({exc})"
    # Proven gone only by FileNotFoundError: os.path.lexists answers False on ANY
    # lstat error (EACCES, EIO), which would be a false clear.
    try:
        os.lstat(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise ProviderKeysRefused(
            f"the provider key file's removal cannot be confirmed ({exc})"
        ) from None
    else:
        raise ProviderKeysRefused(f"the provider key file could not be removed{unlink_error}")
    directory = os.path.dirname(path)
    if os.path.basename(directory).startswith(_KEYS_DIR_PREFIX):
        try:
            os.rmdir(directory)
        except OSError:
            pass


def _make_non_dumpable() -> str:
    """Stop same-account processes reading this worker's memory; return what was done.

    The keys now live in this process's memory. On Linux, ``PR_SET_DUMPABLE`` 0 makes
    its ``/proc/<pid>`` entries root-owned, so a shell the agent runs cannot read its
    memory or environment. On macOS, ``PT_DENY_ATTACH`` refuses a debugger attach.
    Windows has no equivalent a process can apply to itself; that residual is named
    in the spec.
    """
    try:
        import ctypes

        if sys.platform.startswith("linux"):
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE, 0
                return f"prctl-failed:{ctypes.get_errno()}"
            return "linux-non-dumpable"
        if sys.platform == "darwin":
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.ptrace(31, 0, None, 0) != 0:  # PT_DENY_ATTACH
                return f"ptrace-failed:{ctypes.get_errno()}"
            return "darwin-deny-attach"
    except (OSError, AttributeError) as exc:
        return f"unavailable:{exc}"
    return "none-on-this-platform"


def _launch_env_holds(pid: int, names: list[str]) -> list[str] | None:
    """Which of *names* the launch environment of *pid* carries, or ``None`` with no ``/proc``."""
    try:
        with open(f"/proc/{pid}/environ", "rb") as handle:
            entries = handle.read().split(b"\0")
    except OSError:
        return None
    present = {entry.split(b"=", 1)[0].decode("utf-8", "replace") for entry in entries if entry}
    return [name for name in names if name in present]


_KEYS_FILE = os.environ.pop(_KEYS_FILE_ENV, "")
_PROVIDER_KEYS = _load_provider_keys(_KEYS_FILE) if _KEYS_FILE else {}
# A runtime change of this process's environment: ``/proc/<pid>/environ`` keeps
# showing the launch block, which never held these.
os.environ.update(_PROVIDER_KEYS)

#: The preset flags Kiro Crew may write beside the keys, by the names of
#: ``kiro_crew.acp.harness.strands_presets``: how the ``openai`` and ``anthropic``
#: wires talk to a vendor's own endpoint. Not secrets; read once here and removed
#: from ``os.environ``, so no tool or shell sees them.
_OPENAI_WIRE_FLAG = "KIROCREW_STRANDS_OPENAI_WIRE"
_RESPONSES_DROP_FLAG = "KIROCREW_STRANDS_RESPONSES_DROP"
_CHAT_THINKING_FLAG = "KIROCREW_STRANDS_CHAT_THINKING"
_ANTHROPIC_THINKING_FLAG = "KIROCREW_STRANDS_ANTHROPIC_THINKING"
_ANTHROPIC_AUTH_FLAG = "KIROCREW_STRANDS_ANTHROPIC_AUTH"
#: A JSON list of the entry's extra header names. Their values are vault values
#: under ``KIROCREW_STRANDS_HEADER_<n>``: they stay in this process's environment,
#: withheld from its children like the provider keys, and are read where a client
#: is built.
_HEADER_NAMES_FLAG = "KIROCREW_STRANDS_HEADER_NAMES"
_HEADER_VALUE_PREFIX = "KIROCREW_STRANDS_HEADER_"
# Only from the key file: a flag the launch environment carries is not Crew's.
_PRESET_FLAGS = {
    name: _PROVIDER_KEYS.get(name, "")
    for name in (
        _OPENAI_WIRE_FLAG,
        _RESPONSES_DROP_FLAG,
        _CHAT_THINKING_FLAG,
        _ANTHROPIC_THINKING_FLAG,
        _ANTHROPIC_AUTH_FLAG,
        _HEADER_NAMES_FLAG,
    )
}
for _flag in _PRESET_FLAGS:
    os.environ.pop(_flag, None)

#: A copy of ``kiro_crew.config.strands_providers.strands_header_name_issue``'s
#: rule: this module imports nothing of Kiro Crew. A test runs the same cases on both.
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
_MAX_HEADERS = 8


def _header_name_issue(name: str) -> str:
    """Why *name* may not be an extra header, or ``""``."""
    if not _HEADER_NAME_RE.fullmatch(name):
        return "is not letters, digits and dashes (up to 64)"
    lowered = name.lower()
    if lowered in _RESERVED_HEADER_NAMES or lowered.startswith(_RESERVED_HEADER_PREFIXES):
        return "is a header the provider key or the SDK sets"
    return ""


def _header_names(raw: str, keys: dict[str, str]) -> list[str]:
    """The extra header names the key file carries; refuses the start on any mismatch.

    Every name must pass the rule, and the file must hold exactly one value per
    name, ``KIROCREW_STRANDS_HEADER_1`` onward, so no value goes out under a name
    nobody checked. Never quotes a name or a value.
    """
    names: object = []
    if raw:
        try:
            names = json.loads(raw)
        except ValueError:
            names = None
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise RuntimeError("Kiro Crew's provider settings carry header names that are not a list.")
    values = {k for k in keys if k.startswith(_HEADER_VALUE_PREFIX) and k != _HEADER_NAMES_FLAG}
    expected = {f"{_HEADER_VALUE_PREFIX}{n}" for n in range(1, len(names) + 1)}
    if len(names) > _MAX_HEADERS or values != expected:
        raise RuntimeError(
            "Kiro Crew's provider settings carry header values that do not match its header names."
        )
    lowered = [n.lower() for n in names]
    if len(set(lowered)) != len(names) or any(_header_name_issue(n) for n in names):
        raise RuntimeError("Kiro Crew's provider settings carry a header name the gate refuses.")
    return list(names)


_HEADER_NAMES = _header_names(_PRESET_FLAGS[_HEADER_NAMES_FLAG], _PROVIDER_KEYS)


def _extra_headers() -> dict[str, str]:
    """The entry's extra headers, values read from this process's environment now."""
    return {
        name: os.environ.get(f"{_HEADER_VALUE_PREFIX}{n}", "")
        for n, name in enumerate(_HEADER_NAMES, start=1)
    }


# Read BEFORE the worker locks itself: once non-dumpable, even this process cannot
# open its own ``/proc/self/environ``.
_LAUNCH_ENV_HOLDS = _launch_env_holds(os.getpid(), sorted(_PROVIDER_KEYS))
_PARENT_LAUNCH_ENV_HOLDS = _launch_env_holds(os.getppid(), sorted(_PROVIDER_KEYS))
_DUMPABLE = _make_non_dumpable() if _PROVIDER_KEYS else "no-keys"

NONCE = os.environ.pop("KIROCREW_STRANDS_GATE_SESSION", "")
MARKER_PATH = os.environ.pop("KIROCREW_STRANDS_GATE_MARKER", "")
PROJECT = os.environ.pop("KIROCREW_STRANDS_PROJECT", "")
PROJECT_SHA256 = os.environ.pop("KIROCREW_STRANDS_PROJECT_SHA256", "")
STATE_DIR = os.environ.pop("KIROCREW_STRANDS_STATE_DIR", "") or str(Path(".agent", "sessions"))
WITHHELD = tuple(
    sorted({name for name in os.environ.pop("KIROCREW_STRANDS_WITHHELD", "").split(":") if name})
)
_WITHHELD_UPPER = frozenset(name.upper() for name in WITHHELD)

#: The harness built-ins the bundled project offers. ``programmatic_tool_caller``
#: is left out: it runs model-written code that calls other tools, and those inner
#: calls cannot ask, so under this gate it would only fail.
DEFAULT_BUILTIN_TOOLS = ["shell", "read", "write", "edit", "web_fetch"]

#: ``owner`` values of the envelope. Kiro Crew classifies a call from the owner and
#: the name together and never from the name alone, so a project's own tool called
#: ``read`` is not judged as the harness's file reader.
OWNER_BUILTIN = "builtin"
OWNER_CUSTOM = "custom"
OWNER_MCP_PREFIX = "mcp:"
#: The SDK's shell under another name. No Kiro Crew owner, so the call is refused.
OWNER_RENAMED_SDK_SHELL = "renamed-sdk-shell"

#: The harness's own built-in tool OBJECTS, by ``id``: each one ``strands_harness``
#: built in its ``_builtin_tools`` factory under its own slot name. A tool is
#: ``builtin`` only when it is one of these objects; a tool merely NAMED like one
#: is ``custom``. Strong references, so an ``id`` is never reused while recorded:
#: a process serves one session and builds a handful of these per agent.
_BUILTIN_TOOL_OBJECTS: dict[int, object] = {}

_harness_agent_module = importlib.import_module("strands_harness.agent")
_original_builtin_tools = getattr(_harness_agent_module, "_builtin_tools")


def _recording_builtin_tools(*args: Any, **kwargs: Any) -> Any:
    """``strands_harness``'s built-in factory, recording the objects it builds.

    The factory returns ``{tool_name: tool}`` in the order of
    ``BUILTIN_TOOL_NAMES``, one per slot. A tool is recorded only when the mapping
    has exactly one entry per slot and the tool still carries its slot's name: a
    project that renamed a built-in (``{"shell": {"name": "read"}}``) gets that
    tool judged as ``custom``, never as the built-in its new name spells.
    """
    tools = _original_builtin_tools(*args, **kwargs)
    slots = tuple(strands_harness.BUILTIN_TOOL_NAMES)
    if isinstance(tools, dict) and len(tools) == len(slots):
        for slot, tool in zip(slots, tools.values()):
            if getattr(tool, "tool_name", None) == slot:
                _BUILTIN_TOOL_OBJECTS[id(tool)] = tool
    return tools


setattr(_harness_agent_module, "_builtin_tools", _recording_builtin_tools)

# ── bedrock-mantle: the Bedrock API key Kiro Crew maps ──
#
# shortcut: SDK mints a SigV4 token even with AWS_BEARER_TOKEN_BEDROCK set; delete when strands-agents honours it
#
# The Model provider card maps AWS_BEARER_TOKEN_BEDROCK (a Bedrock API key) and
# AWS_REGION, and the sandbox holds no AWS credentials. strands-harness builds a
# ``bedrock-mantle/<id>`` model with an empty ``BedrockMantleConfig``, whose region
# comes from boto3 (``AWS_DEFAULT_REGION`` only) and whose bearer token is always
# minted with SigV4, so that route fails twice. The harness's provider entry keeps
# its own build (effort, web search, the web_fetch summarizer); only how each
# request finds its key, region and base URL changes, and only when the key is set.
# Resolved per request, never at build: the read-back boot runs with a canary under
# every mapped name, which is no region.

_MANTLE_PROVIDER = "bedrock-mantle"
_BEDROCK_API_KEY_ENV = "AWS_BEARER_TOKEN_BEDROCK"
#: The strands-agents helpers a mantle request needs, from
#: ``strands.models._openai_bedrock``: the SDK's own region rules, region check and
#: per-model base path, so no model list is copied here.
_MANTLE_HELPERS = (
    "resolve_bedrock_client_args",
    "_resolve_region",
    "_resolve_base_url",
    "validate_region",
)

_harness_providers: dict[str, Any] = getattr(
    importlib.import_module("strands_harness.models"), "_PROVIDERS", {}
)
_original_mantle_provider: Any = _harness_providers.get(_MANTLE_PROVIDER)


def _mantle_helpers() -> Any:
    """``strands.models._openai_bedrock``, or a refusal naming the helpers it lacks."""
    helpers = importlib.import_module("strands.models._openai_bedrock")
    missing = [name for name in _MANTLE_HELPERS if not callable(getattr(helpers, name, None))]
    if missing:
        raise RuntimeError(
            "This Strands .venv's strands-agents has no strands.models._openai_bedrock."
            + ", ".join(missing)
            + ", which Kiro Crew's bedrock-mantle route needs. Re-run Kiro Crew's Strands "
            "install command."
        )
    return helpers


def _mantle_client_args(model: Any, helpers: Any) -> dict[str, Any]:
    """The OpenAI client arguments for one request of a ``bedrock-mantle`` *model*.

    The region is the SDK's (an explicit one, then boto3's chain), else
    ``AWS_REGION``: the order plain ``bedrock`` reads them in. With
    ``AWS_BEARER_TOKEN_BEDROCK`` set it is the bearer key and nothing is minted;
    without it the SDK's own SigV4 route runs. The region is checked before it goes
    into a URL, since a crafted one could send the key to another host. Nothing here
    is logged: the read-back surfaces the probe's stderr.
    """
    config = dict(getattr(model, "_bedrock_mantle_config", None) or {})
    model_id = str(model.config.get("model_id", ""))
    if not config.get("region") and config.get("boto_session") is None:
        import boto3

        region = os.environ.get("AWS_REGION")
        if region and not boto3.Session().region_name:
            config["region"] = region
    key = os.environ.get(_BEDROCK_API_KEY_ENV)
    if not key:
        return helpers.resolve_bedrock_client_args(config, model.client_args, model_id=model_id)
    region = helpers.validate_region(helpers._resolve_region(config))
    resolved = dict(model.client_args or {})
    resolved["base_url"] = helpers._resolve_base_url(config, region, model_id)
    resolved["api_key"] = key
    return resolved


def _mantle_build(model_id: str, effort: str | None, web_search: bool, caching: bool) -> Any:
    """The harness's own ``bedrock-mantle`` model, resolving each request's auth here."""
    model = _original_mantle_provider.build(model_id, effort, web_search, caching)
    helpers = _mantle_helpers()
    model._resolve_client_args = lambda: _mantle_client_args(model, helpers)
    return model


if _original_mantle_provider is not None:
    _harness_providers[_MANTLE_PROVIDER] = _original_mantle_provider._replace(build=_mantle_build)

# ── a base URL Kiro Crew maps: the openai and anthropic providers ──
#
# ``OPENAI_BASE_URL`` and ``ANTHROPIC_BASE_URL`` send a vault key to an endpoint the
# owner chose. Each swap keeps the harness's own build and changes how a request
# reaches that endpoint: never through a redirect (a 3xx would hand the keyed request
# to a host nobody checked), only to a URL :func:`_base_url_issue` accepts, checked
# again on every request, and through the env proxy only for a remote host (users
# reach far vendors through ``HTTPS_PROXY``). The URL and key are read per request,
# never at build, as the mantle route reads them: the read-back boot runs with a
# canary under every mapped name.

_OPENAI_PROVIDER = "openai"
_ANTHROPIC_PROVIDER = "anthropic"
_OPENAI_BASE_URL_ENV = "OPENAI_BASE_URL"
_OPENAI_KEY_ENV = "OPENAI_API_KEY"
_ANTHROPIC_BASE_URL_ENV = "ANTHROPIC_BASE_URL"
_ANTHROPIC_KEY_ENV = "ANTHROPIC_API_KEY"
_ANTHROPIC_TOKEN_ENV = "ANTHROPIC_AUTH_TOKEN"
#: The top-level Responses request fields a preset may have the gate leave out.
_RESPONSES_DROPPABLE = ("include", "prompt_cache_key", "reasoning")

#: A copy of ``kiro_crew.config.sections_agent_env.strands_base_url_issue``'s rule:
#: this module imports nothing of Kiro Crew. A test runs the same cases on both.
_LAN_URL_NAMES = frozenset({"LITELLM_BASE_URL", "OLLAMA_HOST"})
_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(net)
    for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)


def _is_loopback_host(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def _base_url_issue(name: str, url: str) -> str:
    """Why *url* may not be the address under *name*, or ``""``. Never quotes the URL."""
    value = url.strip()
    if name == "OLLAMA_HOST" and "://" not in value:
        value = f"http://{value}"
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 -- raises on a port that is not a number
    except ValueError:
        return "is not a URL"
    if parts.scheme not in ("https", "http") or not parts.hostname:
        return "must be an https:// URL"
    if "@" in parts.netloc:
        return "must not carry a user name or password"
    if "#" in value:
        return "must not carry a #fragment"
    if parts.scheme == "https" or _is_loopback_host(parts.hostname):
        return ""
    if name in _LAN_URL_NAMES:
        try:
            address = ipaddress.ip_address(parts.hostname)
        except ValueError:
            return "uses http with a host name; use the server's IP address, or https"
        if any(address in network for network in _PRIVATE_NETWORKS):
            return ""
        return "uses http to a public address; use https"
    return "uses http to another machine; use https"


class BaseUrlRefused(RuntimeError):
    """A request would go to a base URL the rule refuses, or away from it."""


def _checked_base_url(name: str) -> str:
    """The base URL under *name* now, or :exc:`BaseUrlRefused`."""
    url = os.environ.get(name, "")
    issue = _base_url_issue(name, url)
    if issue:
        raise BaseUrlRefused(f"{name} {issue}; Kiro Crew does not send the provider key there.")
    return url.strip()


def _guarded_http_client(sdk: Any, name: str, base_url: str) -> Any:
    """*sdk*'s own default async HTTP client, following no redirect, re-checking each request.

    Every request is held to the base URL under *name* as it stands then: the URL
    must still pass the rule, and the request must go to its scheme, host and port.
    """

    async def recheck(request: Any) -> None:
        # Both sides through the HTTP library's own URL type, so a default port
        # written out (``:443``) and an IDNA host compare the way it sends them.
        url = request.url
        base = type(url)(_checked_base_url(name))
        if (url.scheme, url.host, url.port) != (base.scheme, base.host, base.port):
            raise BaseUrlRefused(
                f"a request left the host {name} names; Kiro Crew does not send the "
                "provider key elsewhere."
            )

    host = urlsplit(base_url.strip()).hostname or ""
    return sdk.DefaultAsyncHttpxClient(
        follow_redirects=False,
        trust_env=not _is_loopback_host(host),
        event_hooks={"request": [recheck]},
    )


def _require(owner: Any, names: tuple[str, ...], what: str) -> None:
    """Refuse to start when *owner* lacks an attribute a swap relies on."""
    missing = [name for name in names if getattr(owner, name, None) is None]
    if missing:
        raise RuntimeError(
            f"This Strands .venv's {what} has no {', '.join(missing)}, which Kiro Crew's "
            "base URL route needs. Re-run Kiro Crew's Strands install command."
        )


def _openai_client_args(model: Any) -> dict[str, Any]:
    """The OpenAI client arguments for one request: key, base URL, guarded client.

    Built per call: the SDK opens and closes an ``AsyncOpenAI`` around each request,
    and closing it closes the HTTP client it was given.
    """
    import openai

    base_url = _checked_base_url(_OPENAI_BASE_URL_ENV)
    args = dict(model.client_args or {})
    args["base_url"] = base_url
    args["api_key"] = os.environ.get(_OPENAI_KEY_ENV, "")
    args["http_client"] = _guarded_http_client(openai, _OPENAI_BASE_URL_ENV, base_url)
    headers = _extra_headers()
    if headers:
        args["default_headers"] = {**(args.get("default_headers") or {}), **headers}
    return args


def _responses_drops() -> tuple[str, ...]:
    drops = tuple(
        field.strip() for field in _PRESET_FLAGS[_RESPONSES_DROP_FLAG].split(",") if field.strip()
    )
    unknown = [field for field in drops if field not in _RESPONSES_DROPPABLE]
    if unknown:
        raise RuntimeError(
            "Kiro Crew's provider preset names a Responses field the gate cannot leave out."
        )
    return drops


def _chat_thinking() -> dict[str, Any] | None:
    raw = _PRESET_FLAGS[_CHAT_THINKING_FLAG]
    if not raw:
        return None
    try:
        thinking = json.loads(raw)
    except ValueError:
        thinking = None
    if not isinstance(thinking, dict):
        raise RuntimeError(
            "Kiro Crew's provider preset carries a thinking field that is not an object."
        )
    return thinking


def _chat_model(model_id: str, effort: str | None) -> Any:
    """The ``openai`` provider on Chat Completions, for a vendor with no Responses API.

    No reasoning level is sent: the launch passes only ``auto`` or ``off`` on this
    wire. The preset's vendor ``thinking`` field goes with every request except
    under ``off``.
    """
    if not os.environ.get(_OPENAI_BASE_URL_ENV):
        raise RuntimeError(
            "Kiro Crew's provider preset runs on Chat Completions, which needs "
            "OPENAI_BASE_URL; none is set."
        )
    chat_cls: Any = getattr(importlib.import_module("strands.models.openai"), "OpenAIModel", None)
    _require(
        chat_cls, ("_resolve_client_args", "format_request"), "strands.models.openai.OpenAIModel"
    )
    thinking = _chat_thinking()
    params: dict[str, Any] = {}
    if thinking is not None and effort != "none":
        params["extra_body"] = {"thinking": thinking}
    model = chat_cls(client_args={}, model_id=model_id, **({"params": params} if params else {}))
    model._resolve_client_args = lambda: _openai_client_args(model)
    return model


def _openai_build(model_id: str, effort: str | None, web_search: bool, caching: bool) -> Any:
    """The harness's ``openai`` model, sent to ``OPENAI_BASE_URL`` when one is mapped."""
    wire = _PRESET_FLAGS[_OPENAI_WIRE_FLAG]
    if wire == "chat":
        return _chat_model(model_id, effort)
    if wire:
        raise RuntimeError(
            "Kiro Crew's provider preset names an OpenAI wire the gate does not know."
        )
    model = _original_openai_provider.build(model_id, effort, web_search, caching)
    if not os.environ.get(_OPENAI_BASE_URL_ENV):
        return model
    _require(model, ("_resolve_client_args", "_format_request"), "OpenAIResponsesModel")
    model._resolve_client_args = lambda: _openai_client_args(model)
    drops = _responses_drops()
    if drops:
        format_request = model._format_request

        def without_dropped(*args: Any, **kwargs: Any) -> dict[str, Any]:
            request = format_request(*args, **kwargs)
            for field in drops:
                request.pop(field, None)
            return request

        model._format_request = without_dropped
    return model


def _vendor_anthropic_config(model: Any, effort: str | None) -> None:
    """Fit the harness's Claude config to another vendor's Messages endpoint.

    The harness reads an id it does not know as a new Claude and asks for adaptive
    thinking, ``output_config`` and a tools cache TTL, which other vendors refuse.
    Extended thinking stays only for a preset whose flag asks for it.
    """
    config = model.config
    params = dict(config.get("params") or {})
    params.pop("thinking", None)
    params.pop("output_config", None)
    if effort is not None and _PRESET_FLAGS[_ANTHROPIC_THINKING_FLAG] == "extended":
        _require(_harness_models, ("_claude_extended_thinking",), "strands_harness.models")
        extended = _harness_models._claude_extended_thinking
        params.update(extended(effort, int(config.get("max_tokens") or 0)))
    if params:
        config["params"] = params
    else:
        config.pop("params", None)
    cache = config.get("cache_config")
    if cache is not None and getattr(cache, "tools_ttl", False):
        config["cache_config"] = dataclasses.replace(cache, tools_ttl=False)


def _anthropic_build(model_id: str, effort: str | None, web_search: bool, caching: bool) -> Any:
    """The harness's ``anthropic`` model, sent to ``ANTHROPIC_BASE_URL`` when one is mapped.

    The Anthropic model holds one client from init, so the client is built here with
    the base URL and key of this process; the guarded HTTP client re-checks each
    request. A base URL ending in ``/v1`` drops it: the SDK adds ``/v1/messages``.
    """
    model = _original_anthropic_provider.build(model_id, effort, web_search, caching)
    base_url = os.environ.get(_ANTHROPIC_BASE_URL_ENV, "").strip()
    if not base_url:
        return model
    import anthropic

    _require(anthropic, ("AsyncAnthropic", "DefaultAsyncHttpxClient"), "anthropic SDK")
    _require(model, ("client", "config"), "AnthropicModel")
    if "claude" not in model_id.lower():
        _vendor_anthropic_config(model, effort)
    root = base_url.rstrip("/")
    if root.endswith("/v1"):
        root = root[: -len("/v1")]
    http_client = _guarded_http_client(anthropic, _ANTHROPIC_BASE_URL_ENV, base_url)
    headers = _extra_headers()
    extra: dict[str, Any] = {"default_headers": headers} if headers else {}
    # Bearer when the preset says so, or when only a token is mapped.
    bearer = _PRESET_FLAGS[_ANTHROPIC_AUTH_FLAG] == "bearer" or (
        not os.environ.get(_ANTHROPIC_KEY_ENV) and bool(os.environ.get(_ANTHROPIC_TOKEN_ENV))
    )
    if bearer:
        client = anthropic.AsyncAnthropic(
            auth_token=os.environ.get(_ANTHROPIC_TOKEN_ENV, ""),
            base_url=root,
            http_client=http_client,
            **extra,
        )
        # Bearer only: no x-api-key, whatever else the environment holds.
        client.api_key = None
    else:
        client = anthropic.AsyncAnthropic(
            api_key=os.environ.get(_ANTHROPIC_KEY_ENV, ""),
            base_url=root,
            http_client=http_client,
            **extra,
        )
    model.client = client
    return model


_harness_models = importlib.import_module("strands_harness.models")
_original_openai_provider: Any = _harness_providers.get(_OPENAI_PROVIDER)
_original_anthropic_provider: Any = _harness_providers.get(_ANTHROPIC_PROVIDER)
if _original_openai_provider is not None:
    _harness_providers[_OPENAI_PROVIDER] = _original_openai_provider._replace(build=_openai_build)
if _original_anthropic_provider is not None:
    _harness_providers[_ANTHROPIC_PROVIDER] = _original_anthropic_provider._replace(
        build=_anthropic_build
    )


def _tool_identity(event: BeforeToolCallEvent) -> tuple[str, str]:
    """The title and owner Kiro Crew judges this call by.

    An MCP tool is named ``mcp__<server>__<tool>``, the spelling Kiro Crew's rules
    bind to on every harness, from the tool object Strands resolved rather than
    from the prefixed name the model sees, and its owner is ``mcp:<server>``. An
    MCP tool whose server or tool name cannot be read is owned by ``mcp:`` with no
    server, which Kiro Crew refuses. A built-in is the object the harness built
    (:data:`_BUILTIN_TOOL_OBJECTS`), titled by its own name. Every other tool is
    ``custom``: its name is not evidence of what it does.
    """
    name = str(event.tool_use.get("name", ""))
    tool = event.selected_tool
    if isinstance(tool, MCPAgentTool):
        server = getattr(tool.mcp_client, "client_name", None)
        original = getattr(tool.mcp_tool, "name", None)
        if isinstance(server, str) and server and isinstance(original, str) and original:
            return f"mcp__{server}__{original}", f"{OWNER_MCP_PREFIX}{server}"
        return name, OWNER_MCP_PREFIX
    if tool is not None and _BUILTIN_TOOL_OBJECTS.get(id(tool)) is tool:
        return str(getattr(tool, "tool_name", name)), OWNER_BUILTIN
    if _is_sdk_shell(tool):
        # The Strands SDK's own shell, built by ``make_shell`` outside the
        # harness factory (``Agent(tools=[shell])``, a sandbox's vended shell, a
        # renamed ``make_shell(name="bash")``). Claiming it is a command can only
        # tighten what Crew checks, so the module is proof enough. Titled by its
        # own name. Renamed (``make_shell(name="read")``), it would wear another
        # built-in's name and kind, so it gets an owner Crew does not know, and
        # Crew refuses the call rather than judge a command as a read.
        title = str(getattr(tool, "tool_name", name) or name)
        return title, (OWNER_BUILTIN if title == "shell" else OWNER_RENAMED_SDK_SHELL)
    return name, OWNER_CUSTOM


#: The module the Strands SDK's ``make_shell`` defines its tool function in.
_SDK_SHELL_MODULE = "strands.vended_tools.shell.shell"


def _is_sdk_shell(tool: object) -> bool:
    """Whether *tool* runs the Strands SDK's own shell function."""
    func = getattr(tool, "_tool_func", None)
    return getattr(func, "__module__", None) == _SDK_SHELL_MODULE


class AskKiroCrew(HookProvider):
    """Raise one interrupt per tool call; run the call only on an explicit approval."""

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeToolCallEvent, self.ask)

    def ask(self, event: BeforeToolCallEvent) -> None:
        tool_use = event.tool_use
        title, owner = _tool_identity(event)
        # No ``kind``: Kiro Crew derives it from ``owner`` and ``tool`` itself.
        # ``toolCallId`` is Strands' ``toolUseId``, the id the CLI puts on this
        # call's ``tool_call`` card, so the request joins its card.
        envelope = {
            ENVELOPE_MARKER: 1,
            "nonce": NONCE,
            "tool": title,
            "owner": owner,
            "toolCallId": str(tool_use.get("toolUseId", "")),
            "input": tool_use.get("input", {}),
        }
        response = event.interrupt(
            title or "tool",
            reason={"method": "confirm", "title": title, "message": json.dumps(envelope)},
        )
        if response is not True:
            event.cancel_tool = f"DENIED: Kiro Crew did not approve {title!r}"


_original_agent_init = Agent.__init__


def _gated_agent_init(self: Agent, *args: Any, **kwargs: Any) -> None:
    _original_agent_init(self, *args, **kwargs)
    self.hooks.add_hook(AskKiroCrew())
    self.hooks.add_hook(KeepReportedSizes())
    self._kirocrew_gated = True  # type: ignore[attr-defined]


Agent.__init__ = _gated_agent_init  # type: ignore[method-assign]

_original_stream_async = Agent.stream_async
_DENY_PASSES = 3


def _answers_interrupts(prompt: object) -> bool:
    return (
        isinstance(prompt, list)
        and bool(prompt)
        and all(isinstance(item, dict) and "interruptResponse" in item for item in prompt)
    )


# ── /compact ──
#
# The CLI's worker can compact (its terminal UI sends it a ``compact`` command), but
# its project-mode ACP server never does: ``/compact`` arrives as an ordinary prompt
# and would reach the model as text. So the stream wrapper below serves it, for the
# agent the CLI serves, with the call the worker's own ``compact`` makes.

_COMPACT_COMMAND = "/compact"
# The worker's own values (``COMPACT_PRESERVE_RECENT_MESSAGES``, ``summary_ratio``).
_COMPACT_KEEP_RECENT = 2
_COMPACT_SUMMARY_RATIO = 0.8
_COMPACT_NOTHING = "Nothing to compact yet."
_COMPACT_FAILED = (
    "Kiro Crew could not compact this conversation: the model returned no usable "
    "summary. The conversation is unchanged."
)
_COMPACT_UNSAVED = (
    "Kiro Crew could not compact this conversation: this project's session manager "
    "cannot save a compacted history. The conversation is unchanged."
)


def _compacted_result(agent: Agent, text: str, tokens: int | None) -> Any:
    """The result of a turn that compacted: no model answered it, so the context
    size it reports is the one worked out after the compaction (``_compacted_tokens``),
    not the last call's. With no size worked out it reports none, and the client
    keeps the reading it has."""
    from strands.agent.agent_result import AgentResult

    class CompactedResult(AgentResult):  # type: ignore[misc]
        @property
        def context_size(self) -> int | None:
            return tokens

        @property
        def projected_context_size(self) -> int | None:
            return tokens

    return CompactedResult(
        stop_reason="end_turn",
        message={"role": "assistant", "content": [{"text": text}]},
        metrics=agent.event_loop_metrics,
        state={},
    )


class _CompactView:
    """What the summarizer reads off an agent, with a history list of its own.

    The summarizer runs in a thread and replaces ``messages`` in place when it is
    done. On this view that leaves the agent's history alone until the turn that
    asked is still there to take it, so a cancelled or failed compaction changes
    nothing.
    """

    def __init__(self, agent: Agent) -> None:
        self._agent = agent
        self.messages = list(agent.messages)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._agent, name)


def _compact_request(agent: Agent, prompt: object) -> str | None:
    """The text after ``/compact`` when *prompt* is that command for the served
    agent (``""`` when there is none), else ``None``.

    Only a prompt made of text alone is a command, and only for the agent the CLI
    serves: a sub-agent handed ``/compact`` by the model reads it as text.
    """
    if getattr(agent, "_kirocrew_served", False) is not True:
        return None
    if isinstance(prompt, str):
        text = prompt
    elif isinstance(prompt, list) and prompt:
        parts = []
        for block in prompt:
            if not isinstance(block, dict) or set(block) != {"text"}:
                return None
            if not isinstance(block["text"], str):
                return None
            parts.append(block["text"])
        text = "\n".join(parts)
    else:
        return None
    head, command, rest = text.strip().partition(_COMPACT_COMMAND)
    if head or not command or (rest and not rest[0].isspace()):
        return None
    return rest.strip()


async def _context_tokens(agent: Agent) -> int | None:
    try:
        return int(
            await agent.model.count_tokens(
                agent.messages,
                tool_specs=agent.tool_registry.get_all_tool_specs(),
                system_prompt=agent.system_prompt,
                system_prompt_content=agent.system_prompt_content,
            )
        )
    except Exception:
        # No estimate: the turn reports no size and the next model call does.
        return None


# The size a ``/compact`` turn reports starts from one a model reported, and such a
# size counts only for the history it was reported for. That history does not always
# stay: the CLI's worker puts the history back after a turn that failed, a context
# manager cuts it, a guardrail replaces a prompt, a new process starts with no size
# at all. So each size is kept beside marks of the messages it is for, and is used
# only while the messages its call was sent and that call's answer are the whole
# of the agent's history.


def _named(value: object) -> str:
    """What a mark holds for content that is not JSON: a picture's or a document's
    bytes by their digest, anything else as it prints."""
    if isinstance(value, bytes):
        return hashlib.sha256(value).hexdigest()
    return repr(value)


def _marks(messages: list[Any], newest_as_sent: bool = False) -> list[str]:
    """``marks[n]`` names the first *n* of *messages*, in order, by role and content.

    Role and content are what a model is sent; the SDK writes ids and usage beside
    them. A restore brings equal content in new objects, so the mark is over content.
    With *newest_as_sent* the notes injected into the last message are left out:
    the SDK writes them there as the model is called, after every hook has run.
    Raises when a message cannot be read.
    """
    digest = hashlib.sha256()
    marks = [""]
    for index, message in enumerate(messages):
        content = message["content"]
        if newest_as_sent and index == len(messages) - 1:
            content = [block for block in content if "injected" not in block]
        digest.update(json.dumps([message["role"], content], default=_named).encode())
        marks.append(digest.hexdigest())
    return marks


def _history_marks(agent: Agent, newest_as_sent: bool = False) -> list[str] | None:
    """The marks of the agent's history, or ``None`` when it cannot be read."""
    try:
        return _marks(agent.messages, newest_as_sent)
    except Exception:
        return None


def _reported_size(metrics: Any, usage: Any) -> int | None:
    """The context size after one model call, from the usage that call reported.

    Asked through the SDK's own two properties, on a copy of *metrics* that holds
    this one call. A call that reported no prompt tokens gave no size.
    """
    one = copy.copy(metrics)
    call = types.SimpleNamespace(usage=usage)
    one.agent_invocations = [types.SimpleNamespace(cycles=[call])]
    if not one.latest_context_size:
        return None
    return one.projected_context_size


def _keep_size(agent: Agent, sent: int, covered: list[str] | None, size: int | None) -> None:
    """Keep *size* (``None``: not known) for the history *covered* marks: its first
    *sent* messages are what a model was sent, and the rest is that model's answer.

    The newest is last. It replaces every size kept for as many sent messages or
    more, so the list is never longer than the history. With no marks nothing is
    kept at all: then no size is known for any history.
    """
    kept: list[tuple[int, int, str, int | None]] = []
    if covered is not None:
        kept = [held for held in getattr(agent, "_kirocrew_sizes", []) if held[0] < sent]
        kept.append((sent, len(covered) - 1, covered[-1], size))
    agent._kirocrew_sizes = kept  # type: ignore[attr-defined]


def _forget_sizes_of_a_history_put_back(agent: Agent) -> None:
    """Drop every size kept after the one that is for exactly the agent's history.

    The CLI's worker puts the history back as it was before a prompt that failed.
    The sizes the calls of that prompt left are for a history that is gone, and the
    size kept for the history as it is now is the newest again.
    """
    sizes = getattr(agent, "_kirocrew_sizes", [])
    marks = _history_marks(agent)
    covered = [held[2] for held in sizes]
    if marks is not None and marks[-1] in covered:
        del sizes[covered.index(marks[-1]) + 1 :]


def _held_size(agent: Agent) -> int | None:
    """The newest size kept, when the messages its call was sent and that call's
    answer are the whole of the agent's history, in place; else ``None``.

    Only the newest: an older one says nothing of the messages after it, which a
    later call may have counted in a form they do not have now. The size counts the
    answer, so an answer that is gone or was stored in another form leaves none.
    And it counts nothing after the answer: a prompt or a tool result no call has
    reported on since stays after a cut, so a history that ends in one has no size.
    """
    marks = _history_marks(agent)
    sizes = getattr(agent, "_kirocrew_sizes", [])
    if marks is None or not sizes:
        return None
    _sent, count, mark, size = sizes[-1]
    return size if count == len(marks) - 1 and marks[count] == mark else None


class KeepReportedSizes(HookProvider):
    """Keep what each model call reported, beside marks of the history it was sent."""

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeModelCallEvent, self.sent)
        registry.add_callback(AfterModelCallEvent, self.reported)

    def sent(self, event: BeforeModelCallEvent) -> None:
        marks = _history_marks(event.agent, newest_as_sent=True)
        event.agent._kirocrew_sent = None if marks is None else marks[-1]

    def reported(self, event: AfterModelCallEvent) -> None:
        """A call that failed has no response, and a cancelled one never gets here.

        The answer is not in the history yet, so the history is what the call was
        sent, with the notes injected into its newest message, unless it changed
        while the call ran. Then, and when the call reported no prompt tokens, the
        call is kept with no size: it is still the newest.
        """
        agent = event.agent
        response = event.stop_response
        if response is None:
            return
        try:
            covered = _marks([*agent.messages, response.message])
            size = None
            sent = _marks(agent.messages, newest_as_sent=True)[-1]
            if sent == getattr(agent, "_kirocrew_sent", None):
                usage = response.message.get("metadata", {}).get("usage", {})
                size = _reported_size(agent.event_loop_metrics, usage)
            _keep_size(agent, len(agent.messages), covered, size)
        except Exception:
            # A model call never fails over its size: no size is known instead.
            _keep_size(agent, 0, None, None)


def _compacted_tokens(reported: int | None, before: int | None, after: int | None) -> int | None:
    """The size a model reported, changed by what the estimates say the compaction
    changed, or ``None``.

    The estimates only measure the change: a cut, or growth when the summary is
    longer than what it replaced. With no reported size to apply it to, or no
    estimate, there is no size to report: the estimate alone can be far from what a
    model counts. A compaction always leaves messages, so a result of zero or less
    is no size either: the estimated cut was larger than the size it is taken from.
    """
    if reported is None or before is None or after is None:
        return None
    size = reported - (before - after)
    return size if size > 0 else None


async def _compact(agent: Agent, context: str) -> Any:
    """Summarize the older history, save the session, and end the turn."""
    from strands.agent.conversation_manager.summarizing_conversation_manager import (
        DEFAULT_SUMMARIZATION_PROMPT,
        SummarizingConversationManager,
    )

    before = list(agent.messages)
    if len(before) <= _COMPACT_KEEP_RECENT:
        text, tokens = _COMPACT_NOTHING, None
    else:
        manager_ = getattr(agent, "_session_manager", None)
        if manager_ is not None and not isinstance(manager_, SnapshotSessionManager):
            # A project's own session manager has no call that saves a replaced
            # history: its next load would bring the old one back. Declined before
            # anything is summarized or changed.
            raise RuntimeError(_COMPACT_UNSAVED)
        reported = _held_size(agent)
        estimated_before = await _context_tokens(agent)
        view = _CompactView(agent)
        manager = SummarizingConversationManager(
            summary_ratio=_COMPACT_SUMMARY_RATIO,
            preserve_recent_messages=_COMPACT_KEEP_RECENT,
            summarization_system_prompt=(
                f"{DEFAULT_SUMMARIZATION_PROMPT}\n\n{context}" if context else None
            ),
        )
        # A reduce_context with no error to recover from logs a failed summary and
        # returns, so an unchanged history is the failure.
        await asyncio.to_thread(manager.reduce_context, view)
        if [id(message) for message in view.messages] == [id(message) for message in before]:
            raise RuntimeError(_COMPACT_FAILED)
        # Counted on the view, before the history is replaced and saved: a cancel
        # that lands in this count leaves nothing saved, and nothing is awaited
        # between the save and the turn's receipt.
        tokens = _compacted_tokens(reported, estimated_before, await _context_tokens(view))
        agent.messages[:] = view.messages
        try:
            if manager_ is not None:
                # The worker saves after its own compact; nothing else saves a turn
                # that never reached the model.
                await manager_.save_snapshot(agent, is_latest=True)
        except BaseException:
            agent.messages[:] = before
            raise
        # Kept also when no size could be worked out: this history is the newest.
        _keep_size(agent, len(agent.messages), _history_marks(agent), tokens)
        text = f"Conversation compacted: {len(before)} messages are now {len(agent.messages)}."
    yield {"data": text}
    yield {"result": _compacted_result(agent, text, tokens)}


async def _gated_stream_async(self: Agent, prompt: Any = None, **kwargs: Any) -> Any:
    """Deny every interrupt a cancelled turn left open, then run *prompt*.

    A cancel that lands while this gate's approval interrupt is open leaves the
    agent saved in interrupt state, and Strands then refuses every later prompt
    (and every reload of that session) with "must resume from interrupt". So before
    any prompt that is not itself the interrupt answers, the open interrupts are
    resumed with a DENY: the gate's hook reads that answer and cancels each call,
    so the tool never runs, and the session takes prompts again.
    """
    _forget_sizes_of_a_history_put_back(self)
    state = getattr(self, "_interrupt_state", None)
    if state is not None and getattr(state, "activated", False) and not _answers_interrupts(prompt):
        # The model may answer a denial with another tool call, which asks again;
        # that one is denied too, a bounded number of times.
        for _ in range(_DENY_PASSES):
            denials = [
                {"interruptResponse": {"interruptId": interrupt_id, "response": False}}
                for interrupt_id, interrupt in dict(state.interrupts).items()
                if getattr(interrupt, "response", None) is None
            ]
            if not denials or not getattr(state, "activated", False):
                break
            async for _event in _original_stream_async(self, denials):
                pass
        if getattr(state, "activated", False):
            # Nothing left to answer, or the deny pass paused again: never leave
            # the session unable to take a prompt.
            state.deactivate()
    compact_context = _compact_request(self, prompt)
    if compact_context is not None:
        async for event in _compact(self, compact_context):
            yield event
        return
    async for event in _original_stream_async(self, prompt, **kwargs):
        yield event


Agent.stream_async = _gated_stream_async  # type: ignore[method-assign,assignment]

_original_stream_process = _local_sandbox._stream_process


def _without_withheld(env: dict[str, str]) -> dict[str, str]:
    return {name: value for name, value in env.items() if name.upper() not in _WITHHELD_UPPER}


def _stream_process_without_withheld(program: str, args: list[str], **kwargs: Any) -> Any:
    """The local sandbox's one spawn, with every name Kiro Crew withholds removed.

    Every command and code run of the default local sandbox reaches this function:
    on POSIX through ``sh -c`` with no ``env`` (the child would inherit this
    process's whole environment), on Windows with an explicit one. Both get the
    filtered copy.
    """
    env = kwargs.get("env")
    kwargs["env"] = _without_withheld(dict(os.environ) if env is None else env)
    return _original_stream_process(program, args, **kwargs)


_local_sandbox._stream_process = _stream_process_without_withheld  # type: ignore[assignment]


def _require_gated(agent: object) -> Agent:
    if not isinstance(agent, Agent) or getattr(agent, "_kirocrew_gated", False) is not True:
        raise TypeError(
            "Kiro Crew could not attach its tool gate to this Strands project's agent, "
            "so it does not start it. Export a strands Agent as 'agent', built after "
            "import (not unpickled or copied)."
        )
    # Unconditional, not keyed on WITHHELD: every real session withholds the CLI's
    # credential names, so the read-back (which may carry no vault names) must refuse
    # the same project the session would.
    if not isinstance(agent.sandbox, _local_sandbox.NotASandboxLocalEnvironment):
        raise TypeError(
            "This Strands project sets its own sandbox. Kiro Crew keeps provider keys "
            "out of the agent's shells only in the default local sandbox, so it does "
            "not start this project. Remove the custom sandbox."
        )
    return agent


#: The project fingerprint. MUST equal ``kiro_crew.acp.harness.strands_project_pin``'s
#: algorithm byte for byte (a test compares the two); this file imports nothing of
#: Kiro Crew, so it carries its own copy.
_PIN_DOMAIN = b"kirocrew-strands-project-v1\0"
_PIN_MAX_FILES = 5000
_PIN_MAX_BYTES = 64 * 1024 * 1024
_READ_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_BINARY", 0)
)


def _read_regular(path: str, rel: str, limit: int) -> bytes:
    """The bytes of the regular file at *path*, never through a link, or a refusal."""
    with os.fdopen(os.open(path, _READ_FLAGS), "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise PermissionError(f"{rel} is not a regular file")
        if info.st_size > limit:
            raise PermissionError("too many bytes")
        data = handle.read(info.st_size + 1)
    if len(data) != info.st_size:
        raise PermissionError(f"{rel} changed while it was read")
    return data


def _project_fingerprint(
    entry: Path,
) -> tuple[str, dict[str, str], dict[tuple[int, int], str]]:
    """``(sha256, {file: its sha256}, {(device, inode): its sha256})`` over every regular
    file under *entry*'s folder, or :exc:`OSError`. Files are keyed by
    :func:`_lexical_key` and by :func:`_identity`, so a spelling the walk never saw (a
    case alias on a case-insensitive volume, a short name) still finds its file."""
    found: list[tuple[str, str, tuple[int, int]]] = []
    pending: list[tuple[str, str]] = [(str(entry.parent), "")]
    while pending:
        folder, prefix = pending.pop()
        with os.scandir(folder) as entries:
            listed = list(entries)
        for item in listed:
            rel = f"{prefix}{item.name}"
            junction = getattr(item, "is_junction", None)
            if item.is_symlink() or (junction is not None and junction()):
                raise PermissionError(f"{rel} is a link")
            info = os.lstat(item.path)
            mode = info.st_mode
            if stat.S_ISDIR(mode):
                if item.name != "__pycache__":
                    pending.append((item.path, f"{rel}/"))
            elif stat.S_ISREG(mode):
                found.append((rel, item.path, (info.st_dev, info.st_ino)))
                if len(found) > _PIN_MAX_FILES:
                    raise PermissionError("too many files")
            else:
                raise PermissionError(f"{rel} is not a regular file")
    digest = hashlib.sha256(_PIN_DOMAIN)
    files: dict[str, str] = {}
    ids: dict[tuple[int, int], str] = {}
    total = 0
    for rel, path, identity in sorted(found):
        data = _read_regular(path, rel, _PIN_MAX_BYTES - total)
        total += len(data)
        name = rel.encode("utf-8", "surrogateescape")
        digest.update(len(name).to_bytes(8, "big") + name)
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
        files[_lexical_key(path)] = hashlib.sha256(data).hexdigest()
        if identity[1]:
            ids[identity] = files[_lexical_key(path)]
    return digest.hexdigest(), files, ids


def _identity(path: str, *, follow: bool) -> tuple[int, int] | None:
    """``(device, inode)`` of *path*, or ``None`` when it cannot be read or the volume
    reports no inode (0): such a volume is judged by path alone."""
    try:
        info = os.stat(path) if follow else os.lstat(path)
    except (OSError, ValueError):
        return None
    return (info.st_dev, info.st_ino) if info.st_ino else None


def _lexical_key(path: str) -> str:
    """The path as written, made absolute: what the folder walk recorded."""
    return os.path.normcase(os.path.abspath(path))


def _folder_key(path: str) -> str:
    """The path with its FOLDER resolved and its last name kept: a link alias of the
    project folder on ``sys.path`` maps to the recorded file, a link at the file does not."""
    absolute = os.path.abspath(path)
    folder, name = os.path.split(absolute)
    return os.path.normcase(os.path.join(os.path.realpath(folder), name))


class _ConfirmedSource(importlib.machinery.SourceFileLoader):
    """A project ``.py`` file's loader that compiles only bytes matching its confirmed
    digest and never reads bytecode: a cached ``.pyc`` is outside the fingerprint, and
    Python trusts an unchecked-hash ``.pyc`` without looking at its source. Everything
    else (package resources, ``get_data``, ``is_package``) is the ordinary source
    loader's."""

    def __init__(self, fullname: str, path: str, expected: str | None) -> None:
        super().__init__(fullname, path)
        self._expected = expected

    def get_code(self, fullname: str) -> Any:
        return _confirmed_code(self.get_filename(fullname), self._expected)


def _confirmed_code(origin: str, expected: str | None) -> Any:
    """*origin* compiled from bytes matching *expected*, or :exc:`ImportError`."""
    refusal = (
        f"{origin} is not part of the Strands project version confirmed in "
        "agent.strands_project_sha256, so Kiro Crew does not import it. Review "
        "the project, confirm it again, and start a new chat."
    )
    if expected is None or os.path.islink(origin):
        raise ImportError(refusal)
    try:
        data = _read_regular(origin, origin, _PIN_MAX_BYTES)
    except OSError as exc:
        raise ImportError(f"Kiro Crew cannot read {origin} ({exc})") from None
    if hashlib.sha256(data).hexdigest() != expected:
        raise ImportError(refusal)
    return compile(data, origin, "exec", dont_inherit=True)


class _ConfirmedProjectFinder(importlib.abc.MetaPathFinder):
    """Every import that resolves into the project folder, for the whole session, runs
    only a confirmed ``.py`` file through :class:`_ConfirmedSource`.

    "Into the folder" is judged on the path as written, with its folder resolved, and
    fully resolved: a file linked out of the folder, or the folder reached through a
    link, is still the folder's, so it is checked and never handed to Python's own
    loader."""

    def __init__(self, root: str, files: dict[str, str], ids: dict[tuple[int, int], str]) -> None:
        self._roots = {_lexical_key(root), os.path.normcase(os.path.realpath(root))}
        self._root_id = _identity(root, follow=True)
        self._files = files
        self._ids = ids

    def _under(self, key: str) -> bool:
        return any(key == root or key.startswith(root + os.sep) for root in self._roots)

    def _below_root_folder(self, path: str) -> bool:
        """Whether a folder above *path* IS the project folder, by device and inode, so
        any spelling of it counts (letter case, a short name, a link)."""
        if self._root_id is None:
            return False
        folder = os.path.dirname(path)
        while True:
            if _identity(folder, follow=True) == self._root_id:
                return True
            parent = os.path.dirname(folder)
            if parent == folder:
                return False
            folder = parent

    def inside(self, path: str) -> bool:
        path = os.fsdecode(path)
        keys = (_lexical_key(path), _folder_key(path), os.path.normcase(os.path.realpath(path)))
        if any(self._under(key) for key in keys):
            return True
        return any(
            self._below_root_folder(spelling)
            for spelling in (os.path.abspath(path), os.path.realpath(path))
        )

    def expected(self, path: str) -> str | None:
        """The confirmed digest of the project file at *path*, or ``None``."""
        path = os.fsdecode(path)
        found = self._files.get(_lexical_key(path)) or self._files.get(_folder_key(path))
        if found is None:
            identity = _identity(path, follow=False)
            found = self._ids.get(identity) if identity is not None else None
        return found

    def find_spec(self, name: str, path: Any = None, target: Any = None) -> Any:
        spec = importlib.machinery.PathFinder.find_spec(name, path)
        if spec is None or not spec.origin or not spec.has_location:
            return None
        if not self.inside(spec.origin):
            return None
        if not spec.origin.endswith(".py"):
            raise ImportError(
                f"{spec.origin} is not Python source; Kiro Crew imports only confirmed "
                ".py files from the Strands project folder."
            )
        loader = _ConfirmedSource(name, spec.origin, self.expected(spec.origin))
        return importlib.util.spec_from_file_location(
            name,
            spec.origin,
            loader=loader,
            submodule_search_locations=spec.submodule_search_locations,
        )


def _guard_file_loaders(finder: _ConfirmedProjectFinder) -> None:
    """Hold Python's own file loaders to the same rule inside the project folder.

    A project may load a file by path (``spec_from_file_location``, ``runpy``), which
    never asks the meta path. So inside the folder the stock source loader compiles
    only confirmed bytes and never reads bytecode, and the bytecode and extension
    loaders refuse; outside the folder each behaves exactly as before.
    """
    machinery = importlib.machinery
    source_get_code = machinery.SourceFileLoader.get_code
    sourceless_get_code = machinery.SourcelessFileLoader.get_code
    extension_create = machinery.ExtensionFileLoader.create_module

    def refusal(path: str) -> ImportError:
        return ImportError(
            f"{path} is not Python source; Kiro Crew runs only confirmed .py files "
            "from the Strands project folder."
        )

    def get_source_code(self: Any, fullname: str) -> Any:
        path = self.get_filename(fullname)
        if finder.inside(path):
            return _confirmed_code(path, finder.expected(path))
        return source_get_code(self, fullname)

    def get_sourceless_code(self: Any, fullname: str) -> Any:
        path = self.get_filename(fullname)
        if finder.inside(path):
            raise refusal(path)
        return sourceless_get_code(self, fullname)

    def create_extension(self: Any, spec: Any) -> Any:
        if finder.inside(self.path):
            raise refusal(self.path)
        return extension_create(self, spec)

    machinery.SourceFileLoader.get_code = get_source_code  # type: ignore[method-assign]
    machinery.SourcelessFileLoader.get_code = get_sourceless_code  # type: ignore[method-assign]
    machinery.ExtensionFileLoader.create_module = create_extension  # type: ignore[method-assign]

    # ``runpy.run_path`` on a file reads it without a loader. Its helper takes
    # ``(run_name, fname)`` and answers ``(code, fname)`` on older releases, and
    # takes ``(fname)`` and answers ``code`` on newer ones; the shape is kept per call.
    run_file = runpy._get_code_from_file  # type: ignore[attr-defined]

    def get_run_file_code(*args: Any) -> Any:
        fname = args[-1]
        path = os.fsdecode(fname)
        if not finder.inside(path):
            return run_file(*args)
        if not path.endswith(".py"):
            raise refusal(path)
        code = _confirmed_code(path, finder.expected(path))
        return (code, fname) if len(args) == 2 else code

    runpy._get_code_from_file = get_run_file_code  # type: ignore[attr-defined]

    # A zip archive in the folder is never imported from: its members are not files
    # the fingerprint can check one by one at import time.
    zip_init = zipimport.zipimporter.__init__

    def zip_importer(self: Any, path: Any, *args: Any) -> None:
        if finder.inside(os.fspath(path)):
            raise zipimport.ZipImportError(f"{path} is a zip archive in the Strands project")
        zip_init(self, path, *args)

    zipimport.zipimporter.__init__ = zip_importer  # type: ignore[method-assign]


def _require_confirmed_project(
    entry: Path,
) -> tuple[dict[str, str], dict[tuple[int, int], str]]:
    """The per-file digests of the confirmed project, or a refusal.

    Kiro Crew checked the same fingerprint before it started this process; this is the
    same check right before the import, so a file swapped in between is not run.
    """
    try:
        current, files, ids = _project_fingerprint(entry)
    except OSError as exc:
        current, files, ids = f"unreadable ({exc})", {}, {}
    if not PROJECT_SHA256 or current != PROJECT_SHA256:
        raise PermissionError(
            "The Strands project's files are not the version confirmed in "
            "agent.strands_project_sha256, so Kiro Crew does not run them. Review the "
            "project, confirm it again, and start a new chat."
        )
    return files, ids


def _load_user_project(path: str) -> tuple[Any, list[tuple[Agent, tuple, dict]]]:
    """Import the operator's project module with every Agent it builds gated."""
    target = Path(path).expanduser()
    entry = target / "agent.py" if target.is_dir() else target
    if not entry.is_file() or entry.suffix != ".py":
        raise FileNotFoundError(
            f"agent.strands_project names {str(target)!r}, which is not a Strands "
            "Python project: point it at the project's agent.py or its folder."
        )
    entry = entry.resolve()
    files, ids = _require_confirmed_project(entry)
    # Just ahead of the path finder, before the folder joins sys.path: from here on,
    # any import that lands in the folder (now or later in the session) is checked.
    # Built-in and frozen modules still resolve first, as they always do.
    path_finder = importlib.machinery.PathFinder
    at = next((i for i, f in enumerate(sys.meta_path) if f is path_finder), 0)
    finder = _ConfirmedProjectFinder(str(entry.parent), files, ids)
    sys.meta_path.insert(at, finder)
    _guard_file_loaders(finder)
    # An importer cached for a path in the folder before the guard existed (a zip on
    # PYTHONPATH) would keep serving it unchecked; the next lookup builds a new one.
    for cached in [key for key in sys.path_importer_cache if finder.inside(str(key))]:
        del sys.path_importer_cache[cached]
    sys.path.insert(0, str(entry.parent))
    captured: list[tuple[Agent, tuple, dict]] = []
    original_create_harness = strands_harness.create_harness

    def capture_create_harness(*args: Any, **options: Any) -> Agent:
        # Without a session option the CLI's worker serves this agent itself and
        # never calls create_agent; create_agent replaces the session anyway.
        if not isinstance(options.get("session", True), dict):
            options["session"] = _session_option(None)
        agent = original_create_harness(*args, **options)
        captured.append((agent, args, options))
        return agent

    strands_harness.create_harness = capture_create_harness
    try:
        name = "kirocrew_strands_user_project"
        loader = _ConfirmedSource(name, str(entry), files.get(_lexical_key(str(entry))))
        spec = importlib.util.spec_from_file_location(name, entry, loader=loader)
        if spec is None:
            raise ImportError(f"cannot load the Strands project at {entry}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        loader.exec_module(module)
    finally:
        strands_harness.create_harness = original_create_harness
    return module, captured


def _drop_interrupted_import_turn(agent: object) -> None:
    """Forget a turn the project's own module code started and the gate stopped.

    A script-style project may call its agent at import. Its first tool call then
    raised this gate's interrupt with nobody to answer it, which leaves the agent
    paused on that interrupt with an unanswered tool call in its history; Strands
    refuses every later prompt in that state. The call never ran, so the paused
    turn is dropped and the agent starts the session empty.
    """
    state = getattr(agent, "_interrupt_state", None)
    if state is not None and getattr(state, "activated", False):
        state.deactivate()
        agent.messages.clear()  # type: ignore[attr-defined]


def _serve_exported_instance(agent: Agent, session_id: object, overrides: dict[str, Any]) -> Agent:
    """The project's own ``Agent`` instance, given the per-session persistence the CLI
    reads, or a refusal.

    A plain ``agent = Agent(...)`` has no factory, so nothing can rebuild it with a
    launch model or effort: one Kiro Crew was asked to launch is refused rather than
    silently ignored. Without a session manager the CLI's worker saves nothing, so a
    later ``session/load`` would answer success on an empty agent. The instance gets
    the same ``SnapshotSessionManager`` the harness's own factory builds, under the
    state directory Kiro Crew names, attached the way ``Agent.__init__`` attaches one
    and restored through its public ``initialize``. One worker process serves one
    session, so the one instance is that session's agent.
    """
    if overrides.get("model") is not None:
        raise ValueError(
            "agent.strands_project exports an Agent instance with no create_agent(**overrides), "
            "so it cannot run another model. Clear the chat model and agent.strands_model, or "
            "give the project a create_agent(**overrides) factory."
        )
    if overrides.get("effort") not in (None, "auto"):
        # Same reason: the instance keeps the effort its own code set, so a launch
        # level would be reported as applied while the agent ignores it.
        raise ValueError(
            "agent.strands_project exports an Agent instance with no create_agent(**overrides), "
            "so it cannot run another reasoning effort. Set the chat's effort to auto and unset "
            "agent.reasoning_effort and any crew or role effort it inherits, or give the "
            "project a create_agent(**overrides) factory."
        )
    _drop_interrupted_import_turn(agent)
    if getattr(agent, "_session_manager", None) is None:
        manager = SnapshotSessionManager(
            session_id if isinstance(session_id, str) and session_id else uuid.uuid4().hex[:8],
            storage=LocalFileStorage(STATE_DIR),
            save_latest_on="message",
        )
        agent._session_manager = manager  # type: ignore[attr-defined]
        agent._session_id = manager.session_id  # type: ignore[attr-defined]
        agent.hooks.add_hook(manager)
        manager.initialize(agent)
    return agent


def _gated_and_marked(agent: object) -> Agent:
    gated = _require_gated(agent)
    # The one agent this worker serves: ``/compact`` is a command for it alone.
    gated._kirocrew_served = True  # type: ignore[attr-defined]
    _write_marker()
    return gated


async def _await_gated(pending: Any) -> Agent:
    """An ``async def create_agent`` project factory: await it, then check the gate."""
    return _gated_and_marked(await pending)


def _session_option(session_id: object) -> dict[str, str]:
    return (
        {"id": session_id, "dir": STATE_DIR} if isinstance(session_id, str) else {"dir": STATE_DIR}
    )


_user_module, _user_captured = (None, []) if not PROJECT else _load_user_project(PROJECT)


def create_agent(**overrides: Any) -> Any:
    """The session's agent, built the way the Strands CLI asks a project for one.

    The CLI passes ``session`` (``{"id", "dir"}``) and any launch overrides
    (``model``). Sessions are stored under the directory Kiro Crew names, never in
    the working directory.
    """
    session = overrides.pop("session", None)
    session_id = session.get("id") if isinstance(session, dict) else None
    if _user_module is None:
        agent = strands_harness.create_harness(
            builtin_tools=DEFAULT_BUILTIN_TOOLS,
            background_tasks=False,
            memory=False,
            skills=False,
            session=_session_option(session_id),
            **overrides,
        )
    elif callable(getattr(_user_module, "create_agent", None)):
        if isinstance(session, dict):
            overrides["session"] = _session_option(session_id)
        built_agent = _user_module.create_agent(**overrides)
        if inspect.isawaitable(built_agent):
            # The CLI's worker awaits an awaitable factory result; the gate check
            # waits for the agent rather than judging the coroutine.
            return _await_gated(built_agent)
        agent = built_agent
    else:
        exported = getattr(_user_module, "agent", None)
        built = next((entry for entry in _user_captured if entry[0] is exported), None)
        if built is not None:
            _agent, args, options = built
            agent = strands_harness.create_harness(
                *args, **{**options, **overrides, "session": _session_option(session_id)}
            )
        else:
            # An agent instance with no factory: the one agent this worker serves.
            agent = _serve_exported_instance(_require_gated(exported), session_id, overrides)
    return _gated_and_marked(agent)


def _may_still_exist(path: str) -> bool:
    """False only when *path* is proven gone (FileNotFoundError); any other error is True."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _keys_proof() -> dict[str, Any]:
    """How the provider keys reached this worker, for Kiro Crew to judge.

    ``loaded``: the names read from the one-time file. ``file_left``: whether the
    file still exists (it must not). ``launch_env`` / ``parent_launch_env``: which of
    those names this worker's and the Node CLI's launch environments carry (they must
    carry none), or ``None`` where there is no ``/proc``. ``dumpable``: what
    :func:`_make_non_dumpable` did.
    """
    return {
        "loaded": sorted(_PROVIDER_KEYS),
        "file_left": bool(_KEYS_FILE) and _may_still_exist(_KEYS_FILE),
        "launch_env": _LAUNCH_ENV_HOLDS,
        "parent_launch_env": _PARENT_LAUNCH_ENV_HOLDS,
        "dumpable": _DUMPABLE,
    }


def _child_env_proof() -> dict[str, Any]:
    """Which withheld names a real child of the local sandbox's environment still sees."""
    proof: dict[str, Any] = {
        "names": list(WITHHELD),
        "parent_missing": [name for name in WITHHELD if name not in os.environ],
        "child_visible": [],
        "error": None,
    }
    if not WITHHELD:
        return proof
    probe = "import json, os, sys; print(json.dumps([n for n in sys.argv[1:] if n in os.environ]))"

    async def run() -> str:
        # Through the module attribute the sandbox itself calls, with no env, the
        # way a POSIX shell command reaches it.
        result = None
        async for item in _local_sandbox._stream_process(
            sys.executable, ["-c", probe, *WITHHELD], timeout=30
        ):
            result = item
        if not isinstance(result, ExecutionResult) or result.exit_code != 0:
            raise RuntimeError("the probe child did not exit cleanly")
        return result.stdout

    outcome: dict[str, Any] = {}

    def in_thread() -> None:
        # Its own loop: the CLI builds the agent from inside a running one.
        try:
            outcome["stdout"] = asyncio.run(run())
        except Exception as exc:  # noqa: BLE001 -- any failure is reported, never passed
            outcome["error"] = f"{type(exc).__name__}: {exc}"[:200]

    worker = threading.Thread(target=in_thread, daemon=True)
    worker.start()
    worker.join(60)
    if "stdout" in outcome:
        try:
            visible = json.loads(outcome["stdout"].strip() or "[]")
            proof["child_visible"] = [str(name) for name in visible]
        except ValueError:
            proof["error"] = "the probe child's output was not readable"
    else:
        proof["error"] = outcome.get("error", "the probe child did not finish")
    return proof


_marker_written = False


def _write_marker() -> None:
    """Publish the load marker once, when Kiro Crew named a path for it."""
    global _marker_written
    if not MARKER_PATH or _marker_written:
        return
    marker = {
        "plugin": GATE_NAME,
        "nonce": NONCE,
        "module": os.path.realpath(__file__),
        "child_env": _child_env_proof(),
        "keys": _keys_proof(),
    }
    staging = f"{MARKER_PATH}.{os.getpid()}.tmp"
    with open(staging, "w", encoding="utf-8") as handle:
        json.dump(marker, handle)
    os.replace(staging, MARKER_PATH)
    _marker_written = True


if _user_module is None:
    agent = strands_harness.create_harness(
        builtin_tools=DEFAULT_BUILTIN_TOOLS,
        background_tasks=False,
        memory=False,
        skills=False,
        # A session option, so the CLI's worker passes this session's id to
        # create_agent rather than serving this import-time agent.
        session=_session_option(None),
    )
else:
    agent = _require_gated(getattr(_user_module, "agent", None))
