"""``js``, ``cdp``, ``http_get`` and ``iframe_target``: Browser Harness's own helpers as ops.

Each op calls the Harness helper of the same name as it is (``js(expression,
target_id)``, ``cdp(method, **params)``, ``http_get(url, headers, timeout)``) and
adds no browser feature of its own. The owner opened them with a card on every
call (the browser entry in ``docs/decisions/``):

* each call asks a person on its own card, which the op route opens and checks
  (``dashboard/handlers/browser_card_ask.py``), so it holds whatever the agent's
  spec or the chat's trust auto-approves; no site grant names ``cdp`` or
  ``http_get`` (``op_classes.card_only``). Later rulings lift the card from all
  three on a person's chat that trusts all tools or that YOLO reaches, and from
  ``js`` in the current tab of a site that chat trusted for acting;
* ``capabilities.browse`` is asked at the route and again on every helper call;
* the own-tab fence: a ``js`` ``target_id`` and a ``cdp`` ``params.targetId`` must
  be a tab of the caller's (``ctx.agent_targets()``, what ``tabs switch`` admits);
  ``js`` also takes an out-of-process iframe inside one of those tabs, the id
  ``iframe_target`` answers (:func:`_frames_of`). A named target's own URL must
  pass the navigate gate, which ``run_op`` asks only of the bound tab;
  Neither op takes a session id: no ledger says whose tab a session is on, so a
  call runs on the tab the op route bound, which is the caller's own;
* ``http_get`` asks the navigate gate for its URL in the shim and at the route
  (``browser_sites.browser_call_url``) and once more here. It is plain HTTP from the helper worker: the browser's
  cookies never ride along;
* one SEL row per call: the op, a ``cdp`` method or an ``http_get`` URL cut to
  scheme, host and path. Never the expression, params, headers or result;
* the result is JSON text, with cookie values masked (:func:`_mask_cookies`),
  credentials and exfiltration URLs redacted and fence look-alikes neutralized,
  cut at :data:`RESULT_CAP` characters.

``ops.py`` reaches this module by a call-time import.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from kiro_crew import browser_host_trust
from kiro_crew.browser_harness import ops as _ops
from kiro_crew.browser_harness import url_gate
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

logger = logging.getLogger(__name__)

#: The longest result text one call returns: what ``read`` returns, so the shim's
#: header and fences still fit its cap.
RESULT_CAP = _ops.READ_CONTENT_CAP
#: The longest ``js`` expression accepted.
EXPRESSION_MAX = _ops.TEXT_CAP
#: ``http_get``'s longest timeout in seconds, and its default. It stays under the
#: route's short op budget (``budgets.OP_TIMEOUT_S``), so a slow server is Harness's
#: timeout error and not the route's.
HTTP_TIMEOUT_MAX_S = 15.0
#: Most request headers one ``http_get`` sends, and the longest name or value.
HEADERS_MAX = 32
HEADER_CHARS_MAX = 8192
#: A CDP method name: ``Domain.method``.
_METHOD_RE = re.compile(r"^[A-Z][A-Za-z]{0,63}\.[a-z][A-Za-z]{0,63}$")
#: Keyword names ``helpers.cdp`` takes for itself; a param of that name would be
#: read as the helper's own argument, not sent to the browser.
_CDP_RESERVED = frozenset({"method", "session_id", "_response_timeout"})
#: CDP methods that hand the browser a path on this computer, to read
#: (``setFileInputFiles``, a drag's ``files``, ``loadNetworkResource`` of a ``file:``
#: URL) or to write (a download folder). The browser runs outside the agent's
#: sandbox, so these would reach files the agent cannot; ``upload`` is the checked
#: way to give a page a file.
_CDP_LOCAL_PATH_METHODS = frozenset(
    {
        "DOM.setFileInputFiles",
        "Input.dispatchDragEvent",
        "Network.loadNetworkResource",
        "Page.setDownloadBehavior",
        "Browser.setDownloadBehavior",
        # Tunnels: a command sent inside these is never judged by this list.
        "Target.sendMessageToTarget",
        "Target.exposeDevToolsProtocol",
    }
)

#: What a masked cookie value reads as in a result.
COOKIE_MASK = "[REDACTED: cookie]"
#: What a result becomes when masking it fails: withheld whole, never handed back raw.
MASK_FAILED = "[REDACTED: result withheld, cookie masking failed]"
#: ``Set-Cookie`` attributes whose value says where a cookie applies or when it expires.
_SET_COOKIE_ATTRIBUTES = frozenset({"domain", "path", "expires", "max-age", "samesite", "priority"})
#: Cookie metadata and CDP RemoteObject fields that cannot hold a cookie value.
_COOKIE_RECORD_METADATA = frozenset(
    {"name", "domain", "path", "sameSite", "priority", "sourceScheme"}
)
_REMOTE_OBJECT_METADATA = frozenset({"type", "subtype", "className", "objectId"})
#: Protocol ids kept at the top level of a CDP response.
_PROTOCOL_ID_KEYS = frozenset(
    {
        "searchId",
        "requestId",
        "executionContextId",
        "nodeId",
        "backendNodeId",
        "frameId",
        "loaderId",
    }
)
#: Header names whose value is cookies, as CDP and ``http_get`` spell them in any case.
_COOKIE_HEADERS = frozenset({"cookie", "set-cookie"})

_NOT_AGENT_TAB = "only a tab you opened can be named; leave it out to run on the current tab"
_NOT_AGENT_CONTEXT = "that browser context is another chat's; a chat drives only its own window"
#: Longest ``iframe_target`` substring accepted.
URL_SUBSTR_MAX = 2048


async def _browser_targets(ctx: _ops.OpContext) -> dict[str, dict[str, Any]]:
    """Every target in the browser, id to its ``Target.getTargets`` info."""
    got = await ctx.helper("cdp", method="Target.getTargets", params={})
    infos = got.get("targetInfos") if isinstance(got, dict) else None
    return {
        t["targetId"]: t
        for t in (infos if isinstance(infos, list) else [])
        if isinstance(t, dict) and isinstance(t.get("targetId"), str)
    }


def _frames_of(ctx: _ops.OpContext, by_id: dict[str, dict[str, Any]]) -> dict[str, str]:
    """The caller's out-of-process iframes in *by_id*, id to URL, in target order.

    Harness's ``iframe_target`` scans every target in the browser, the person's own
    tabs included; this keeps only an ``iframe`` target whose ``parentId`` chain
    (through other iframes) reaches a tab in ``ctx.agent_targets()``.
    """
    # Chromium's ``iframe`` TargetInfo names its owner in ``parentId`` (a target id),
    # beside ``parentFrameId``.
    tabs = set(ctx.agent_targets())
    return {
        target_id: str(info.get("url") or "")
        for target_id, info in by_id.items()
        if info.get("type") == "iframe" and _tab_of(by_id, target_id) in tabs
    }


def _tab_of(by_id: dict[str, dict[str, Any]], frame: str) -> Any:
    """The target id of the page that holds the iframe target *frame*, through other iframes."""
    parent, seen = by_id[frame].get("parentId"), {frame}
    while parent in by_id and by_id[parent].get("type") == "iframe" and parent not in seen:
        seen.add(parent)
        parent = by_id[parent].get("parentId")
    return parent


async def _gated(ctx: _ops.OpContext, url: str) -> bool:
    """Whether a tab or frame on *url* passes the navigate gate (a blank page does)."""
    return url in ("", "about:blank") or await _ops.url_passes(ctx, url)


async def _may_run_on(ctx: _ops.OpContext, by_id: dict[str, dict[str, Any]], target: str) -> bool:
    """Whether the tab or frame *target* is on a page that may be read, as *by_id* has it."""
    url, is_frame = str(by_id[target].get("url") or ""), by_id[target].get("type") == "iframe"
    tab, frame = (str(_tab_of(by_id, target)), target) if is_frame else (target, "")
    return await _gated(ctx, url) and not await ctx.landing_inward(url or "about:blank", tab, frame)


async def _refuse_named_target(ctx: _ops.OpContext, target: Any) -> dict[str, Any] | None:
    """Why ``js`` may not run on *target*, or ``None``.

    It must be one of the caller's tabs or frames, and still in the browser. Its
    URL passes the navigate gate: ``run_op`` judges only the current tab, and a
    background tab or popup can have moved to a loopback, private or link-local page.
    ``js`` asks again after the script, as ``run_op`` does for the bound tab.
    """
    if not isinstance(target, str):
        return _ops.refusal("not_agent_tab", f"js: {_NOT_AGENT_TAB}")
    by_id = await _browser_targets(ctx)
    tabs = {t for t in ctx.agent_targets() if t in by_id}
    if target not in tabs and target not in _frames_of(ctx, by_id):
        return _ops.refusal("not_agent_tab", f"js: {_NOT_AGENT_TAB}")
    if await _may_run_on(ctx, by_id, target):
        return None
    url = str(by_id[target].get("url") or "")
    from kiro_crew.browser_harness.recording import clean_url

    return _ops.refusal(
        "url_blocked",
        f"js: that tab or frame is on {clean_url(url)[:120]}, which is not a public "
        "http(s) URL other than this dashboard or a local address that is open to this chat "
        "(or, for an app's own session, not one of the pages the app may browse)",
    )


def _audit(op: str, resource: str, outcome: str = "invoked") -> None:
    """SEL row: the op and its method or URL. Never the expression, params, headers or body."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="browser",
            operation=f"browser.{op}",
            outcome=outcome,
            source="browser",
            resources=resource,
        )
    except Exception:  # noqa: BLE001 - auditing never fails the op
        logger.debug("browser %s audit failed", op, exc_info=True)


def _mask_set_cookie(text: str) -> str:
    """A ``Set-Cookie`` value with its cookie masked and its scope and expiry kept.

    CDP joins several ``Set-Cookie`` headers with newlines, so each line is one header.
    A line's first piece is the cookie, masked as a ``document.cookie`` entry is. A later
    ``Domain``, ``Path``, ``Expires``, ``Max-Age``, ``SameSite`` or ``Priority`` keeps a
    value with no ``=``; any other value is masked, so a second cookie that fetch joined
    on with a comma (``a=1; Path=/, b=2``) is masked too. A bare attribute such as
    ``HttpOnly`` is kept.
    """
    lines = []
    for line in text.split("\n"):
        first, *rest = line.split(";")
        name, eq, value = first.partition("=")
        masked_first = (
            first if eq and name.strip() and not value.strip() else _mask_document_cookie(first)
        )
        pieces = [masked_first]
        for piece in rest:
            name, eq, value = piece.partition("=")
            if eq and name.strip().lower() in _SET_COOKIE_ATTRIBUTES and "=" not in value:
                pieces.append(piece)
            elif eq and value.strip():
                pieces.append(f"{name}={COOKIE_MASK}")
            else:
                pieces.append(piece)
        lines.append(";".join(pieces))
    return "\n".join(lines)


def _mask_header_value(item: Any, header: str, cookie_read: bool) -> Any:
    """A cookie header's value, one string or a list of them, masked.

    A ``Cookie`` value has ``document.cookie``'s shape, so every entry is masked, named or not.
    """
    if isinstance(item, str):
        return _mask_document_cookie(item) if header == "cookie" else _mask_set_cookie(item)
    if isinstance(item, list):
        return [_mask_header_value(entry, header, cookie_read) for entry in item]
    return _mask_cookies(item, cookie_read)


def _mask_document_cookie(text: str) -> str:
    """*text* read as ``document.cookie``: every ``;`` entry's value masked, named or not.

    A cookie set without a name reads back as a bare ``value`` entry, so an entry with no
    ``=``, or whose ``=`` ends it or is doubled (Base64 padding such as ``abc=``), is
    masked whole; a named entry with a value keeps its name. Nothing is parsed further,
    so a space in a value or an odd name cannot let the jar through.
    """
    pieces = []
    for piece in text.split(";"):
        name, eq, value = piece.partition("=")
        if eq and value.strip() and not value.startswith("="):
            pieces.append(f"{name}={COOKIE_MASK}")
        elif piece.strip():
            pieces.append(piece[: len(piece) - len(piece.lstrip())] + COOKIE_MASK)
        else:
            pieces.append(piece)
    return ";".join(pieces)


def _mask_cookies(
    value: Any,
    cookie_read: bool,
    cookie_record: bool = False,
    kept_keys: frozenset[str] = frozenset(),
    kept_children: dict[str, tuple[frozenset[str], dict[str, Any]]] | None = None,
) -> Any:
    """*value* with every cookie value masked; anything else is kept as it is.

    A cookie is a ``name``/``value`` object with ``domain`` and ``path`` (what CDP's
    ``Network.getCookies``, ``Storage.getCookies`` or a page's ``cookieStore`` return),
    a ``name``/``value`` object in a ``cookies`` list, or a ``Cookie`` or
    ``Set-Cookie`` header value, under that key or as a ``{name, value}`` header entry
    (HAR and fetch-style header arrays). When *cookie_read* (the call's own script
    names ``cookie``), every string is read as ``document.cookie`` unless its key is
    explicitly kept at this protocol position. Elsewhere a ``name=value`` string is a
    form body, a query or config text, and is kept. Credential redaction reads none of
    these shapes as a credential, whatever the value's length.
    """
    if isinstance(value, str):
        return _mask_document_cookie(value) if cookie_read else value
    if isinstance(value, list):
        return [_mask_cookies(item, cookie_read) for item in value]
    if not isinstance(value, dict):
        return value
    name = value.get("name")
    is_cookie = cookie_record or (
        isinstance(name, str)
        and isinstance(value.get("value"), str)
        and "domain" in value
        and "path" in value
    )
    header = name.lower() if isinstance(name, str) and name.lower() in _COOKIE_HEADERS else ""
    masked: dict[Any, Any] = {}
    children = kept_children or {}
    for key, item in value.items():
        child_keys, grandchildren = children.get(str(key), (frozenset(), {}))
        if is_cookie and key == "value" and item:
            masked[key] = COOKIE_MASK
        elif header and key == "value":
            masked[key] = _mask_header_value(item, header, cookie_read)
        elif isinstance(key, str) and key.lower() in _COOKIE_HEADERS:
            masked[key] = _mask_header_value(item, key.lower(), cookie_read)
        elif isinstance(key, str) and key.lower() == "cookies" and isinstance(item, list):
            masked[key] = [
                _mask_cookies(
                    entry,
                    cookie_read,
                    cookie_record=(
                        isinstance(entry, dict)
                        and isinstance(entry.get("name"), str)
                        and isinstance(entry.get("value"), str)
                    ),
                    kept_keys=child_keys,
                    kept_children=grandchildren,
                )
                for entry in item
            ]
        elif (
            cookie_read
            and isinstance(item, str)
            and not ("=" in item or ";" in item)
            and key in kept_keys
        ):
            masked[key] = item
        else:
            masked[key] = _mask_cookies(
                item,
                cookie_read,
                kept_keys=child_keys,
                kept_children=grandchildren,
            )
    return masked


def _mask_cookie_values(value: Any, cookie_read: bool, protocol: bool = False) -> Any:
    """*value* with cookie values masked, unless the credential pass stands down here.

    A mask fails closed: if the walk raises for any reason (a value nested past the
    recursion limit among them), the whole result is withheld rather than returned raw.
    """
    from kiro_crew.security.redaction_switch import credential_pass_bypassed

    if credential_pass_bypassed():
        return value
    try:
        if not protocol:
            return _mask_cookies(value, cookie_read)
        return _mask_cookies(
            value,
            cookie_read,
            kept_keys=_PROTOCOL_ID_KEYS,
            kept_children={
                "result": (_REMOTE_OBJECT_METADATA, {}),
                "object": (_REMOTE_OBJECT_METADATA, {}),
                "exceptionDetails": (
                    frozenset(),
                    {"exception": (_REMOTE_OBJECT_METADATA, {})},
                ),
                "cookies": (_COOKIE_RECORD_METADATA, {}),
            },
        )
    except Exception as exc:  # noqa: BLE001 - any failure withholds the result
        # The type only: a traceback or message could quote the value being masked.
        logger.warning("browser result withheld: cookie masking failed (%s)", type(exc).__name__)
        return MASK_FAILED


def _reads_cookies(script: Any) -> bool:
    """Whether a call's script or params name ``cookie``, as a ``document.cookie`` read does."""
    text = script if isinstance(script, str) else json.dumps(script, default=str)
    return "cookie" in text.lower()


def _answer(value: Any, cookie_read: bool = False, protocol: bool = False) -> dict[str, Any]:
    """The helper's return value as redacted, neutralized, capped text."""
    # Imported here: the MCP server loads ``ops`` before it answers the tool list,
    # and test_mcp_listing_import_budget caps what that list may load.
    from kiro_crew.context_assembly.markers import _neutralize_fence_markers

    value = _mask_cookie_values(value, cookie_read, protocol)
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    # Redacted whole before the cut, so a token at the cut is still caught.
    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)
    text = _neutralize_fence_markers(text)
    out: dict[str, Any] = {"ok": True, "result": text[:RESULT_CAP]}
    if len(text) > RESULT_CAP:
        out["truncated"] = True
        out["total"] = len(text)
    return out


#: What :func:`_js_on_host` answers, and what its check throws, on another host.
_MOVED = object()
_MOVED_THROW = "kc-page-moved"


async def _js_on_host(ctx: _ops.OpContext, expression: str, host: str) -> Any:
    """Run *expression* on the current tab only if the page is on *host*, else ``_MOVED``.

    The check is the first statement of the script itself, so the page cannot move
    between the two. It reads ``this.location``: a script with a top-level ``return`` runs
    inside Harness's own function, where a ``location`` it declares hides the page's, and
    ``this`` is the one name no script can declare. ``this`` is empty in there for a
    ``"use strict"`` script, which reads ``window``. A page can replace neither ``window``
    nor its ``location``. A host may be written with a trailing dot, which
    :func:`browser_host_trust.page_host` drops.
    """
    from kiro_crew.browser_harness.supervisor import HelperError

    name, colon, port = host.partition(":") if not host.startswith("[") else (host, "", "")
    spelled = json.dumps(host), json.dumps(f"{name}.{colon}{port}")
    check = "if({})throw{};".format(
        "&&".join(f"(this||window).location.host!=={s}" for s in spelled), json.dumps(_MOVED_THROW)
    )
    if re.match(r"""\s*(["'])use strict\1""", expression):
        # The script's own directive counts only as its first statement.
        check = '"use strict";' + check
    try:
        return await ctx.helper("js", expression=check + expression, target_id=None)
    except HelperError as exc:
        # The helper's text is what was thrown, then the script: the check is in both.
        thrown, sep, script = str(exc).partition("; expression: ")
        if thrown.endswith(": " + _MOVED_THROW):
            return _MOVED
        if check not in script:
            raise
        raise HelperError(thrown + sep + script.replace(check, "", 1)) from exc


async def js(ctx: _ops.OpContext, args: dict[str, Any]) -> dict[str, Any]:
    """``js {expression, target_id?}``: Harness ``js`` on the current tab or one of the caller's."""
    expression = args.get("expression")
    if not isinstance(expression, str) or not expression.strip():
        return _ops.refusal("bad_expression", "js needs an `expression` string")
    if len(expression) > EXPRESSION_MAX:
        return _ops.refusal("bad_expression", f"`expression` is over {EXPRESSION_MAX} characters")
    target = args.get("target_id")
    if target is not None:
        refused = await _refuse_named_target(ctx, target)
        if refused is not None:
            return refused
    await _ops._step(ctx, "Run a script on the page")
    _audit("js", "")
    if target is None and ctx.approved_host:
        value = await _js_on_host(ctx, expression, ctx.approved_host)
        if value is _MOVED:
            return browser_host_trust.scope_changed(ctx.approved_host)
    else:
        value = await ctx.helper("js", expression=expression, target_id=target)
    if target is not None:
        # The target may have moved while the script ran; a target the script closed
        # is nobody's page now, so only a refused URL withholds the value.
        after = await _refuse_named_target(ctx, target)
        if after is not None and after.get("code") == "url_blocked":
            return after
    return _answer(value, _reads_cookies(expression))


async def cdp(ctx: _ops.OpContext, args: dict[str, Any]) -> dict[str, Any]:
    """``cdp {method, params?}``: one raw CDP command through Harness ``cdp``."""
    method = args.get("method")
    if not isinstance(method, str) or not _METHOD_RE.match(method):
        return _ops.refusal("bad_method", "cdp needs a `method` like Runtime.evaluate")
    if method in _CDP_LOCAL_PATH_METHODS:
        return _ops.refusal(
            "local_path",
            f"cdp {method} hands the browser a path on this computer; use the upload op "
            "to give a page a file",
        )
    params = args.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, dict) or not all(isinstance(k, str) for k in params):
        return _ops.refusal("bad_params", "`params` must be an object")
    reserved = sorted(_CDP_RESERVED & set(params))
    if reserved:
        return _ops.refusal("bad_params", f"`params` may not carry {', '.join(reserved)}")
    if args.get("session_id") is not None or "sessionId" in params:
        return _ops.refusal("not_agent_tab", "cdp runs on the current tab; it takes no session id")
    target = params.get("targetId")
    if target is not None and (not isinstance(target, str) or target not in ctx.agent_targets()):
        return _ops.refusal("not_agent_tab", f"cdp targetId: {_NOT_AGENT_TAB}")
    context = params.get("browserContextId")
    if isinstance(context, str) and context in ctx.other_contexts():
        # No chat drives another chat's window: its context is named like its tabs.
        _audit("cdp", f"method={method} code=not_agent_tab", "denied")
        return _ops.refusal("not_agent_tab", f"cdp browserContextId: {_NOT_AGENT_CONTEXT}")
    await _ops._step(ctx, f"Send {method} to the browser")
    _audit("cdp", f"method={method}")
    return _answer(
        await ctx.helper("cdp", method=method, params=params),
        _reads_cookies(params),
        protocol=True,
    )


def _headers(raw: Any) -> dict[str, str] | None | str:
    """*raw* as a header map, ``None`` when absent, or the refusal text."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or len(raw) > HEADERS_MAX:
        return f"`headers` must be an object of at most {HEADERS_MAX} names"
    for name, value in raw.items():
        if not isinstance(name, str) or not isinstance(value, str):
            return "each header name and value must be a string"
        if len(name) > HEADER_CHARS_MAX or len(value) > HEADER_CHARS_MAX:
            return f"a header name or value is over {HEADER_CHARS_MAX} characters"
        if any(c in "\r\n" for c in name + value):
            return "a header may not contain a line break"
    return dict(raw)


async def http_get(ctx: _ops.OpContext, args: dict[str, Any]) -> dict[str, Any]:
    """``http_get {url, headers?, timeout?}``: plain HTTP GET, no browser.

    A redirect is not followed: the answer is its ``status`` and ``location``, and
    the next hop is another ``http_get``, judged and asked like this one.
    """
    from kiro_crew.browser_harness.recording import clean_url

    url = args.get("url")
    if not isinstance(url, str) or not url or len(url) > _ops._URL_MAX:
        return _ops.refusal("bad_url", "http_get needs a `url` string")
    url = url.strip()
    allowed = await asyncio.to_thread(ctx.url_allowed, url)  # it reads the settings file
    if not url.lower().startswith(("http://", "https://")) or not allowed:
        return _ops.refusal("url_blocked", "http_get opens public http(s) URLs only")
    # A host name is resolved here and the worker connects only to what was approved,
    # so the name cannot be pointed somewhere else between this check and the socket.
    # A name that did not resolve here goes with no address: the worker looks it up
    # itself and holds its answers to the same rule (``helper_worker._checked_answers``).
    # An IP literal goes with the address the gate judged it as, so the worker never
    # dials the host text, which ``http.client`` and the OS resolver can read otherwise.
    # A request urllib sends to a proxy keeps no pin and no worker lookup
    # (``helper_worker._PinnedOpen``): the proxy looks the name up itself, so the
    # inward rule binds it only as far as the proxy's own destination rules.
    check = await ctx.check_host(url)
    if check is not None and check.inward:
        return _ops.refusal("url_blocked", "http_get opens public http(s) URLs only")
    literal = url_gate.literal_address(url)
    if check is not None:
        pin = {"addresses": list(check.addresses)}
    elif literal is not None:
        pin = {"addresses": [literal]}
    else:
        pin = {}
    headers = _headers(args.get("headers"))
    if isinstance(headers, str):
        return _ops.refusal("bad_headers", headers)
    timeout = args.get("timeout", HTTP_TIMEOUT_MAX_S)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        return _ops.refusal("bad_timeout", "`timeout` must be a number of seconds")
    shown = clean_url(url)
    await _ops._step(ctx, f"Fetch {shown}")
    _audit("http_get", f"url={shown}")
    text = await ctx.helper(
        "http_get",
        url=url,
        headers=headers,
        timeout=float(min(timeout, HTTP_TIMEOUT_MAX_S)),
        **pin,
    )
    if isinstance(text, dict) and text.get("inward"):
        return _ops.refusal("url_blocked", "http_get opens public http(s) URLs only")
    return _answer(text)


async def iframe_target(ctx: _ops.OpContext, args: dict[str, Any]) -> dict[str, Any]:
    """``iframe_target {url_substr}``: Harness ``iframe_target``, held to the caller's tabs.

    Answers the first out-of-process iframe inside one of the caller's tabs whose
    URL contains ``url_substr`` and passes the navigate gate (``target_id``, for
    ``js``), or ``target_id: null``.
    A same-site frame has no target of its own; the snapshot's frame refs reach it.
    """
    from kiro_crew.browser_harness.recording import clean_url

    sub = args.get("url_substr")
    if not isinstance(sub, str) or len(sub) > URL_SUBSTR_MAX:
        return _ops.refusal("bad_url_substr", "iframe_target needs a `url_substr` string")
    by_id = await _browser_targets(ctx)
    for target_id, url in _frames_of(ctx, by_id).items():
        if sub in url and await _may_run_on(ctx, by_id, target_id):
            return {"ok": True, "target_id": target_id, "url": clean_url(url)}
    return {"ok": True, "target_id": None}


__all__ = ["COOKIE_MASK", "RESULT_CAP", "cdp", "http_get", "iframe_target", "js"]
