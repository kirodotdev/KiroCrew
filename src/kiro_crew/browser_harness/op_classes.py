"""What each ``browser`` op does to a page: only reads it, or acts on it.

One classifier, read by two consumers that must agree on what "reads only" means:

* the tool's hand-back wait (``mcp_tools/browser._HandbackWait``) runs a
  read-only op after the person handed the browser back with a note, and holds
  any other op back so the agent can read the note first;
* a host trust grant (``kiro_crew.browser_host_trust``) covers an op on one
  site by its class: a "read" grant covers opening and reading that site's
  pages, an "act" grant covers clicking, typing, uploading files and running a
  ``js`` script in the current tab there too.

Stdlib only, so the MCP shim can import it before it lists its tools.
"""

from __future__ import annotations

from typing import Any

#: Ops that only read the page: safe to run after a hand-back whatever the person said.
READ_ONLY_OPS = frozenset(
    {
        "snapshot",
        "read",
        "screenshot",
        "console",
        "wait_for",
        "wait_for_element",
        "wait_for_network_idle",
        "iframe_target",
    }
)

#: The ops that ask the user on an Allow card on every call, and what each can do,
#: for the card (``dashboard/handlers/browser_card_ask``). Here so the MCP shim,
#: which cannot import the dashboard, reads the same set.
CARD_OPS: dict[str, str] = {
    "js": "runs a script that can read and change anything the page shows",
    "cdp": "can read every site's cookies and control every tab",
    "http_get": "fetches a URL directly, outside the browser",
    "upload": "sends files from this computer to the page",
}

#: Browser Harness's own helpers served as ops (``browser_harness.raw_ops``). They
#: act whatever they are asked to do, so they are acting ops and never in a read class.
HARNESS_HELPER_OPS: tuple[str, ...] = ("js", "cdp", "http_get")

#: Ops no standing grant covers, a person's site grant or an app's ``browserSites``:
#: each asks on the card. A site grant names one host and covers pressing, typing
#: and picking on its pages; these reach past that. ``cdp`` can reach the whole
#: browser (every tab, every cookie); ``http_get`` fetches outside the browser.
#: ``js`` and ``upload`` are not ones: a person's "act" grant on a site covers them
#: there (``js`` only in the current tab, :func:`host_trust_class`), though an app's
#: ``browserSites`` does not (``apps.browser_sites.gate_grants``).
CARD_ONLY_OPS = frozenset({"cdp", "http_get"})
#: Ops no host grant covers: the card-only ones, ``ask`` (the person's own
#: question), ``reflex`` (a whole loop of ops) and ``iframe_target``, which answers
#: from every tab the agent owns, since one host's grant does not cover another
#: site's tab.
NO_HOST_TRUST_OPS = CARD_ONLY_OPS | {"ask", "reflex", "iframe_target"}


def card_only(op: str, op_args: dict[str, Any]) -> bool:
    """No standing grant covers this call: a :data:`CARD_ONLY_OPS` op, or ``tabs
    close``, which closes a tab whose host no grant names."""
    return op in CARD_ONLY_OPS or (op == "tabs" and op_args.get("action") == "close")


#: Ops that open or move around a page without pressing anything on it. A host
#: "read" grant covers them on that host, beside :data:`READ_ONLY_OPS`.
#: ``set_appearance`` and ``resize`` are here: like ``scroll`` they change only how
#: the agent's own tab shows the page and press, type and send nothing, though the
#: page's own script may react, so they are not :data:`READ_ONLY_OPS` either.
_OPEN_OPS = frozenset({"navigate", "scroll", "set_appearance", "resize"})


#: Ops that put nothing into a page (:func:`puts_in`), beside the ones that only read it.
_PUTS_NOTHING_IN = READ_ONLY_OPS | _OPEN_OPS | {"back", "hover", "tabs", "http_get"}


#: Ops that act on the page: a host "act" grant covers them.
_ACT_OPS = frozenset(
    {
        "back",
        "click",
        "dialog",
        "dispatch_key",
        "drag",
        "fill",
        "hover",
        "paste",
        "press_key",
        "select_option",
        "type",
        "upload",
        *HARNESS_HELPER_OPS,
    }
)

#: The two classes of :func:`host_trust_class`.
CLASS_READ = "read"
CLASS_ACT = "act"


def reads_only(op: str, op_args: dict[str, Any]) -> bool:
    """The op only reads the page (``tabs`` only when it lists)."""
    if op == "tabs":
        return str(op_args.get("action") or "list") == "list"
    return op in READ_ONLY_OPS


def puts_in(op: str) -> bool:
    """The op can leave something in a page that is lost with it (``LiveHub.note_input``). One
    that this module does not name counts."""
    return op not in _PUTS_NOTHING_IN


def host_trust_class(op: str, op_args: dict[str, Any]) -> str:
    """``"read"`` or ``"act"`` for an op a host grant may cover, ``""`` for one it never does.

    Read: :func:`reads_only`, plus opening a page (``navigate``, ``tabs new``),
    scrolling, and setting how the tab shows it (``set_appearance``, ``resize``). Act: every op that presses, types, picks or uploads files on the
    page, plus going back and switching or closing tabs, and ``js`` in the current
    tab (one that names a ``target_id`` may reach a tab or frame on another site). An
    op this module does not name gets ``""``, so a new op asks until someone classes
    it here.
    """
    if op in NO_HOST_TRUST_OPS or card_only(op, op_args):
        return ""
    if op == "js" and op_args.get("target_id") is not None:
        return ""
    if op == "tabs":
        action = str(op_args.get("action") or "list")
        if action == "new":
            return CLASS_READ
        return CLASS_ACT if action == "switch" else ""
    if reads_only(op, op_args) or op in _OPEN_OPS:
        return CLASS_READ
    return CLASS_ACT if op in _ACT_OPS else ""


#: The one object-valued argument ``cdp`` and ``http_get`` each take, shape-checked
#: by the gateway (``browser_harness.raw_ops``).
_OBJECT_ARGS = {"cdp": "params", "http_get": "headers"}


def args_are_scalar(op: str, op_args: dict[str, Any]) -> bool:
    """Reject non-scalar op arguments (e.g. an object-valued ``type.text``).

    Every browser op takes string/number/bool values (a url, a ref, text, a
    key) or a list of those; the nested objects are ``type``'s ``steps`` and the
    one :data:`_OBJECT_ARGS` names for the op. Any other object would reach the page and
    render as ``[object Object]``, so it is refused before anything runs. The chat's stub
    asks too, before it reads an ``upload``'s files (``mcp_sent_file``).
    """
    for name, value in op_args.items():
        if name == "steps" or name == _OBJECT_ARGS.get(op):
            # Shape-checked by the gateway (``type_steps``, ``raw_ops``).
            continue
        if value is None or isinstance(value, (str, int, float, bool)):
            continue
        if isinstance(value, list) and all(
            item is None or isinstance(item, (str, int, float, bool)) for item in value
        ):
            continue
        return False
    return True


__all__ = [
    "CARD_OPS",
    "CLASS_ACT",
    "CARD_ONLY_OPS",
    "CLASS_READ",
    "HARNESS_HELPER_OPS",
    "NO_HOST_TRUST_OPS",
    "card_only",
    "READ_ONLY_OPS",
    "args_are_scalar",
    "host_trust_class",
    "puts_in",
    "reads_only",
]
