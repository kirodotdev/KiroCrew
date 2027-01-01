"""Counts read from the browser's own view of a tab's DOM (``DOM.getDocument`` with
``pierce``), for the guards that page script cannot fool or hide from.

The helper worker carries its own copy of this logic (``helper_worker.py`` imports
nothing from ``kiro_crew``); ``test/test_browser_guard_isolated_count.py`` keeps
the two equal.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from itertools import takewhile
from typing import Any

#: ``autocomplete`` tokens that name a secret (the replay mask's rule).
SECRET_AUTOCOMPLETE = ("current-password", "new-password", "one-time-code", "cc-csc")
#: Input types that are only pressed or ticked. They hold no typed value, so a secret
#: name does not make one a secret field (the walker's ``NO_VALUE_TYPES``).
NO_VALUE_TYPES = ("checkbox", "radio", "submit", "button", "reset", "image")
#: What a ``name`` or ``id`` can be and say nothing (the walker's ``EMPTY_NAMES``).
EMPTY_NAMES = ("", "value", "input", "field")
#: The roles of a box that is typed or chosen in (the walker's ``EDITABLE_ROLES`` and a listbox).
FIELD_ROLES = frozenset({"textbox", "searchbox", "spinbutton", "combobox", "listbox"})
#: The roles the walker knows (its ``explicitRole``), kept equal by a test.
KNOWN_ROLES = frozenset(
    "button link checkbox radio switch tab menuitem menuitemradio option gridcell combobox"
    " textbox searchbox spinbutton slider heading listbox".split()
)
#: A character that draws something: an empty editor keeps some that do not (``boxTexts``).
DRAWN_RE = re.compile(r"[^\s\u200b-\u200d\u2060\ufeff]")
#: The walker's ``SECRET_NAME_RE`` (snapshot_walker.js), kept equal by a test.
SECRET_NAME_RE = re.compile(
    r"(^|[^a-z])(pass[-_ ]?(word|wd|code|phrase)|pwd|otp|totp|mfa|cvv|cvc|secret|token|api[-_ ]?key|one[-_ ]?time[-_ ]?code)([^a-z]|$)",
    re.IGNORECASE,
)


def split_camel(text: str) -> str:
    """*text* with camelCase words split (``otpCode`` -> ``otp Code``), as the
    walker's ``splitCamel`` splits them before the name rule is tested."""
    text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", text)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)


class MalformedDocument(ValueError):
    """The browser's DOM reply is not the shape a census can trust."""


def walk(root: Any) -> Iterator[tuple[dict[str, Any], bool]]:
    """Every node under *root*, with whether it sits inside a closed shadow root."""
    pending: list[tuple[Any, bool]] = [(root, False)]
    while pending:
        node, closed = pending.pop()
        if not isinstance(node, dict) or not isinstance(node.get("nodeName"), str):
            raise MalformedDocument("malformed node")
        yield node, closed
        kids = node.get("children")
        if kids is not None:
            if not isinstance(kids, list):
                raise MalformedDocument("malformed node")
            pending.extend((k, closed) for k in reversed(kids))
        roots = node.get("shadowRoots")
        if roots is not None:
            if not isinstance(roots, list):
                raise MalformedDocument("malformed node")
            for r in roots:
                inner = closed or (isinstance(r, dict) and r.get("shadowRootType") == "closed")
                pending.append((r, inner))
        doc = node.get("contentDocument")
        if doc is not None:
            pending.append((doc, closed))


def _attributes(node: dict[str, Any]) -> dict[str, str]:
    flat = node.get("attributes") or []
    if not isinstance(flat, list):
        raise MalformedDocument("malformed node")
    return {str(flat[i]).lower(): str(flat[i + 1]) for i in range(0, len(flat) - 1, 2)}


def _secret_name(attrs: dict[str, str]) -> bool:
    auto = attrs.get("autocomplete", "").lower()
    if any(word in auto.split() for word in SECRET_AUTOCOMPLETE):
        return True
    named = "|".join((attrs.get("name", ""), attrs.get("id", ""), attrs.get("autocomplete", "")))
    # As written, and split: ``otpCode`` matches only once split. The bar keeps the end
    # of one attribute and the start of the next from reading as one name.
    return bool(SECRET_NAME_RE.search(named) or SECRET_NAME_RE.search(split_camel(named)))


def is_secret_field(node: dict[str, Any]) -> bool:
    """Whether a DOM node is a field the walker's ``secretNamed`` names a secret."""
    tag = node["nodeName"].upper()
    if tag not in ("INPUT", "TEXTAREA"):
        return False
    attrs = _attributes(node)
    # Only an input has a type: a page can write the attribute on a textarea too.
    kind = attrs.get("type", "").lower() if tag == "INPUT" else ""
    if kind == "password" or "data-kc-asked" in attrs:
        return True
    return kind not in NO_VALUE_TYPES and _secret_name(attrs)


def _role(node: dict[str, Any]) -> str:
    """The role in use: ``role`` can list several, and the first one known here counts."""
    roles = _attributes(node).get("role", "").lower().split()
    return next((r for r in roles if r in KNOWN_ROLES), (roles or [""])[0])


def _typed_box(node: dict[str, Any]) -> bool:
    """Whether *node* is a box a person types or chooses in that is no native field: the host of
    an editable region or an editable role (the walker's ``editingHost`` and ``fieldRole``)."""
    attrs = _attributes(node)
    if node["nodeName"].upper() in ("INPUT", "TEXTAREA", "SELECT"):
        return False
    return _edited(attrs) or not FIELD_ROLES.isdisjoint(attrs.get("role", "").lower().split())


def _listed(node: dict[str, Any]) -> bool:
    """Whether *node* is a list to choose from or a choice in one."""
    return (_role(node) or node["nodeName"].lower()) in ("listbox", "option")


def _chosen(node: dict[str, Any]) -> bool:
    attrs = _attributes(node)
    said = {attrs.get(key, "").lower() for key in ("aria-selected", "aria-checked")}
    native = node["nodeName"].upper() == "OPTION" and "selected" in attrs
    return native or bool(said - {"", "false", "undefined"})


def _edited(attrs: dict[str, str]) -> bool:
    return attrs.get("contenteditable", "no").lower() in ("", "true", "plaintext-only")


def _nameless(node: dict[str, Any]) -> bool:
    """Whether a person types into *node* and it has no name of its own, or takes one letter."""
    attrs, tag = _attributes(node), node["nodeName"].upper()
    native = tag in ("INPUT", "TEXTAREA")
    kinds = ("hidden", *NO_VALUE_TYPES) if tag == "INPUT" else ()
    if attrs.get("type", "").lower() in kinds or not (native or _typed_box(node)):
        return False
    # A number as HTML reads one: "01" and " 1" are 1.
    length = attrs.get("maxlength", "").strip(" \t\n\f\r").removeprefix("+")
    digits = takewhile("0123456789".__contains__, length)
    if "".join(digits).lstrip("0") == "1":
        return True
    if not native and _role(node) == "listbox":
        return False
    empty = EMPTY_NAMES if native else ("",)
    named = any(attrs.get(k, "").strip().lower() not in empty for k in ("name", "id"))
    return not named and attrs.get("autocomplete", "").strip().lower() in ("", "on", "off")


def _below(node: dict[str, Any], by_id: dict[Any, dict[str, Any]]) -> list[dict[str, Any]]:
    """What is drawn in *node*: its children, its roots and what is handed to it as a slot.
    The children of a host are drawn where a slot of its root is given them, and those of a slot
    where it is given nothing."""
    given = [by_id.get(d.get("backendNodeId")) for d in node.get("distributedNodes") or []]
    roots = node.get("shadowRoots") or []
    slots = given or any(root.get("shadowRootType") != "user-agent" for root in roots)
    return [*([] if slots else node.get("children") or []), *roots, *filter(None, given)]


def _shell_fields(nodes: list[tuple[dict[str, Any], bool]]) -> dict[int, bool]:
    """The ``id`` of each field that a custom element around it gives its secret name, the
    walker's ``inShell`` on the browser's DOM, and whether a closed root hides one of them."""
    by_id = {node.get("backendNodeId"): node for node, _ in nodes}
    closed, out = {id(node) for node, inside in nodes if inside}, dict[int, bool]()
    above: dict[int, list[dict[str, Any]]] = {}
    for node, _ in nodes:
        for kid in _below(node, by_id):
            above.setdefault(id(kid), []).append(node)
    for field, _ in nodes:
        seen: set[int] = set()
        pending = [field] if _nameless(field) else []
        while pending:
            for node in above.get(id(pending.pop()), []):
                if id(node) in seen:
                    continue
                seen.add(id(node))
                pending.append(node)
                named = "-" in node["nodeName"] and _secret_name(_attributes(node))
                if named:
                    hidden = id(field) in closed or id(node) in closed
                    out[id(field)] = hidden or out.get(id(field), False)
    return out


def _part(node: dict[str, Any]) -> str:
    """What *node* is in a box: a filled ``field``, a ``text``, what to look ``into``, a ``select``, or nothing."""
    tag = node["nodeName"].upper()
    if tag == "#TEXT":
        return "text" if DRAWN_RE.search(str(node.get("nodeValue") or "")) else ""
    if tag in ("INPUT", "TEXTAREA", *FRAME_OWNERS):
        kind = _attributes(node).get("type", "").lower() if tag == "INPUT" else ""
        return "" if kind in ("hidden", *NO_VALUE_TYPES) else "field"
    if tag == "SELECT":
        return "select"
    # An option can show its label, and not the text in it.
    if tag == "OPTION" and DRAWN_RE.search(_attributes(node).get("label", "")):
        return "text"
    return "" if tag in ("SCRIPT", "STYLE", "TEMPLATE") else "into"


#: How many nodes the boxes of one page are followed through. A page can name one part from
#: anywhere, so without an end it could hold the gateway; past it, each box counts as filled.
LOOKS = 200_000


def _boxed_secrets(nodes: list[tuple[dict[str, Any], bool]], named: dict[int, bool]) -> set[int]:
    """The ``id`` of each secret box with a text in it, and of each field or frame in one, where a closed
    root hides the box or what it holds from the walker (its ``filledSecret``). The DOM gives no
    field's value, so a field counts filled or not; a box with no text in it does not. Of a list
    that is only chosen from, the fields in it count and its words do not. What the box names by an id
    as its own or as active (``aria-owns``, ``aria-activedescendant``) is in it. Of a list there, or
    of one it controls (``aria-controls``), what is chosen or active is."""
    by_id = {node.get("backendNodeId"): node for node, _ in nodes}
    closed, out = {id(node) for node, inside in nodes if inside}, set[int]()
    # What is editable, by itself or as a part of what is around it, and what an id names.
    edits, ids, roots_of = set[int](), dict[Any, dict[str, Any]](), dict[int, int]()
    if not closed:
        return out
    native = set[int]()  # what stands in a native `select`
    for node, _ in nodes:  # what is around a node comes before it
        if node["nodeName"].upper() == "SELECT" or id(node) in native:
            native.update(id(n) for n in node.get("children") or [])
        attrs, inside = _attributes(node), id(node) in edits
        edits.discard(id(node))
        if _edited(attrs) or (inside and attrs.get("contenteditable", "").lower() != "false"):
            held = [node, *(node.get("children") or []), *(node.get("shadowRoots") or [])]
            edits.update(id(n) for n in held)
        # An id names the first that has it, in its own document or root alone.
        top_id = roots_of.setdefault(id(node), id(node))
        roots_of.update((id(n), top_id) for n in node.get("children") or [])
        ids.setdefault((top_id, attrs.get("id")), node)
    # What the browser builds inside a field is no box of the page.
    roots = [root for node, _ in nodes for root in node.get("shadowRoots") or []]
    built = [root for root in roots if root.get("shadowRootType") == "user-agent"]
    inner = {id(node) for root in built for node, _ in walk(root)}
    # Each node is read once: many boxes can lead to one that holds very much.
    part = {id(node): _part(node) for node, _ in nodes}
    lists = {id(node) for node, _ in nodes if _listed(node)}
    # Each option of a `select` counts as taken: the browser picks one by itself, a person or a
    # script another, and the DOM tree tells of neither.
    picked = {id(node) for node, _ in nodes if _chosen(node)}
    picked |= {id(n) for n, _ in nodes if id(n) in native and n["nodeName"].upper() == "OPTION"}
    links = dict[int, list[list[dict[str, Any]]]]()
    for node, _ in nodes:
        attrs = _attributes(node)
        said = [attrs.get(f"aria-{k}", "") for k in ("owns", "activedescendant", "controls")]
        found = [[(roots_of[id(node)], n) for n in dict.fromkeys(s.split())] for s in said]
        links[id(node)] = [[ids[key] for key in keys if key in ids] for keys in found]
    looks = 0
    for box, _ in nodes:
        secret = id(box) in named or _secret_name(_attributes(box))
        if not secret or id(box) in inner or not _typed_box(box):
            continue
        blind = id(box) in closed or named.get(id(box), False)
        typed = id(box) in edits or _role(box) not in ("combobox", "listbox")
        # How a node is met: 0 in the box, 1 as a part it names, 2 as one only offered, in a
        # list there or by what it controls. What is chosen or active is a part (`boxTexts`).
        seen, pending = [set[int]() for _ in range(3)], [(box, 0)]
        while pending and looks < LOOKS:
            at, how = pending.pop()
            if id(at) in seen[how] or at.get("shadowRootType") == "user-agent":
                continue
            seen[how].add(id(at))
            hidden, what = blind or id(at) in closed, "into" if at is box else part[id(at)]
            if what == "field" and hidden and how < 2:
                out.add(id(at))
            elif what == "text" and hidden and typed and how < 2:
                out.add(id(box))
            owned, active, controlled = links[id(at)]
            into = what == "into" or (what == "select" and how)
            met = [(n, how) for n in _below(at, by_id)] if into else []
            met += [(n, how or 1) for n in owned] + [(n, 2) for n in controlled if how < 2]
            looks += len(met) + len(active)
            pending += [(n, 1) for n in active]
            for n, by in met:
                offered = 2 if by and id(n) in lists else by
                pending.append((n, min(by, 1) if id(n) in picked else offered))
        if looks >= LOOKS:
            out.add(id(box))
    return out


#: The elements that can hold a document of their own.
FRAME_OWNERS = frozenset({"IFRAME", "FRAME", "OBJECT", "EMBED"})


def uninspected_frame(node: dict[str, Any]) -> bool:
    """Whether *node* owns a document the browser did not hand back inline."""
    return node["nodeName"].upper() in FRAME_OWNERS and node.get("contentDocument") is None


def _handed_in(nodes: list[tuple[dict[str, Any], bool]]) -> set[int]:
    """The ``id`` of each text, and of each field that shows its value, in a slot of a closed
    root, also where a slot of another component hands it on, and in a frame there. A frame that
    cannot be read counts as such a field."""
    by_id = {node.get("backendNodeId"): node for node, _ in nodes}
    given = [d for node, inside in nodes if inside for d in node.get("distributedNodes") or []]
    pending = [*filter(None, (by_id.get(d.get("backendNodeId")) for d in given))]
    seen, out = set[int](), set[int]()
    while pending:
        node = pending.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        inside = node.get("contentDocument")
        pending += [*_below(node, by_id), *([inside] if inside else [])]
        tag = node["nodeName"].upper()
        kind = _attributes(node).get("type", "").lower() if tag == "INPUT" else ""
        blank = ("password", "hidden", *NO_VALUE_TYPES)
        shows = tag in ("#TEXT", "INPUT", "TEXTAREA") and kind not in blank
        if shows or uninspected_frame(node):
            out.add(id(node))
    return out


def closed_secret_count(root: Any, handed: bool = False) -> int:
    """How many secret-looking fields sit inside closed shadow roots under *root*, editable
    boxes with a text in them included (:func:`_boxed_secrets`).

    A frame owner in a closed root with no document handed back inline runs out of
    process and nothing looked inside it, so it counts as one secret field.

    With *handed*, a text or field of the page that a closed root is handed counts as one in
    it. The walker reads it and the guards need no more, but no script can tell where, and
    how often, the root draws it, which is what the turn replay has to know.
    """
    nodes = list(walk(root))
    given = _handed_in(nodes) if handed else set[int]()
    nodes = [(node, closed or id(node) in given) for node, closed in nodes]
    named = _shell_fields(nodes)
    found = {
        id(node)
        for node, closed in nodes
        if (named.get(id(node)) and not _typed_box(node))
        or (closed and (is_secret_field(node) or uninspected_frame(node)))
    }
    return len(found | _boxed_secrets(nodes, named))
