"""The browser calls that tell the page walker of the slots in closed shadow roots.

The helper worker and the gateway send the same ones from two equal copies. What they make the
walker withhold is asked of real pages in ``test_browser_walker_code_boxes.py``.
"""

from __future__ import annotations

import ast
import inspect
import json
import textwrap
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.browser_harness import closed_slots, dom_census, frames, helper_worker, ops


def _tree(*roots: dict[str, Any]) -> dict[str, Any]:
    hosts = [{"nodeName": "X-A", "shadowRoots": [root]} for root in roots]
    return {"root": {"nodeName": "#document", "children": hosts}}


def _closed(number: int, *inner: dict[str, Any], kind: str = "closed") -> dict[str, Any]:
    return {
        "nodeName": "#document-fragment",
        "shadowRootType": kind,
        "backendNodeId": number,
        "children": list(inner),
    }


SLOT = {"nodeName": "SLOT"}
CODE = {"nodeName": "DIV", "attributes": ["id", "otp"], "children": [SLOT]}


class _Browser:
    """Answers each call from a table, an exception raised; keeps what was sent."""

    def __init__(self, found: int, reached: int, tree: Any, **more: Any) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.known: set[str] = set()
        self.answers: dict[str, Any] = {
            "DOM.performSearch": {"searchId": "s", "resultCount": found},
            "Runtime.evaluate": {"result": {"value": reached}},
            "DOM.getDocument": tree,
            **more,
        }

    def cdp(self, method: str, **params: Any) -> Any:
        self.sent.append((method, params))
        if method == "DOM.resolveNode":
            if params["backendNodeId"] == 13:
                raise RuntimeError("No node with given id found")
            return {"object": {"objectId": f"o{params['backendNodeId']}"}}
        if method == "Runtime.callFunctionOn":
            new = {arg["objectId"] for arg in params["arguments"]} - self.known
            self.known |= new
            return {"result": {"value": len(new)}}
        answer = self.answers.get(method, {})
        if isinstance(answer, BaseException):
            raise answer
        return answer

    async def send(self, method: str, params: dict[str, Any]) -> Any:
        return self.cdp(method, **params)

    def kept(self) -> list[str]:
        calls = [p for m, p in self.sent if m == "Runtime.callFunctionOn"]
        return [arg["objectId"] for call in calls for arg in call["arguments"]]


async def _learn(browser: _Browser, copy: str) -> bool:
    if copy == "worker":
        return helper_worker._learn_closed_slots(browser, 7)
    return await closed_slots.learn(browser.send, 7)


@pytest.mark.asyncio
@pytest.mark.parametrize("copy", ["worker", "gateway"])
@pytest.mark.parametrize(
    ("found", "reached", "read"), [(0, 0, False), (3, 3, False), (3, 2, True), (2, 3, True)]
)
async def test_the_whole_document_is_read_only_for_a_slot_no_script_reaches(
    copy: str, found: int, reached: int, read: bool
) -> None:
    browser = _Browser(found, reached, _tree(_closed(11, CODE)))
    assert await _learn(browser, copy) is read
    # The same root is no news the second time.
    assert await _learn(browser, copy) is False
    sent = [method for method, _ in browser.sent]
    assert ("DOM.getDocument" in sent) is read
    assert browser.kept() == (["o11", "o11"] if read else [])
    # After that the DOM domain is off, so the session gets no event for each change of the page.
    # Else it stays on: turning it off ends the node ids that a raw `cdp` call was given.
    assert sent.count("DOM.disable") == sent.count("DOM.getDocument")


@pytest.mark.asyncio
@pytest.mark.parametrize("copy", ["worker", "gateway"])
async def test_every_closed_root_with_a_slot_is_kept_and_no_other(copy: str) -> None:
    """One left out can be the first step up from a field to its secret name."""
    plain = [_closed(100 + n, SLOT) for n in range(200)]
    inner = {"nodeName": "X-B", "shadowRoots": [_closed(14, SLOT, kind="open")]}
    tree = _tree(
        *plain,
        _closed(9),
        _closed(10, SLOT, kind="open"),
        _closed(13, SLOT),
        _closed(11, CODE),
        # Its slot is in an open root in it, which no script reaches either.
        _closed(12, inner),
    )
    browser = _Browser(1, 0, tree)
    await _learn(browser, copy)
    # One that is gone by then (13) is passed over.
    assert set(browser.kept()) == {"o11", "o12", *(f"o{100 + n}" for n in range(200))}


@pytest.mark.asyncio
@pytest.mark.parametrize("copy", ["worker", "gateway"])
async def test_many_roots_go_in_requests_the_daemon_takes(copy: str) -> None:
    """It refuses one of more than 64 KiB, and a page can have thousands of components."""
    browser = _Browser(1, 0, _tree(*(_closed(100_000 + n, SLOT) for n in range(3_000))))
    assert await _learn(browser, copy) is True
    asked = [p for m, p in browser.sent if m == "Runtime.callFunctionOn"]
    assert len(browser.kept()) == 3_000 == len(set(browser.kept()))
    # An id of the browser's own is some 40 characters long.
    assert all(len(json.dumps(p)) + 40 * len(p["arguments"]) < 60_000 for p in asked)


@pytest.mark.asyncio
@pytest.mark.parametrize("copy", ["worker", "gateway"])
async def test_a_search_that_fails_reads_the_document_and_an_unread_one_ends_the_call(
    copy: str,
) -> None:
    gone = {"DOM.performSearch": RuntimeError("DOM agent is not enabled")}
    browser = _Browser(0, 0, _tree(_closed(11, CODE)), **gone)
    await _learn(browser, copy)
    assert browser.kept() == ["o11"]
    # What cannot be told is not taken for a page with no closed root.
    browser = _Browser(1, 0, RuntimeError("no document"))
    with pytest.raises(RuntimeError, match="no document"):
        await _learn(browser, copy)


def _code(function: Any) -> str:
    """*function* without its docstring, with the names the worker spells its own way."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    tree.body[0].body = [n for n in tree.body[0].body if not isinstance(n, ast.Expr)]
    text = ast.unparse(tree)
    for own in (
        "FRAME_OWNERS",
        "FIELD_ROLES",
        "KNOWN_ROLES",
        "NO_VALUE_TYPES",
        "EMPTY_NAMES",
        "DRAWN_RE",
    ):
        text = text.replace(f"_{own}", own)
    return text.replace("_walk_dom(root, 'closed_secret_count')", "walk(root)")


def test_the_words_a_filled_slot_does_not_draw_fill_no_box() -> None:
    def counted(*given: dict[str, Any]) -> int:
        slot = {"nodeName": "SLOT", "children": [TEXT], "distributedNodes": list(given)}
        doc = _tree(_closed(5, _node("DIV", slot, contenteditable="", id="otp")))
        doc["root"]["children"][0]["children"] = [{**_node("B"), "backendNodeId": 21}]
        out = dom_census.closed_secret_count(doc["root"])
        assert helper_worker._local_closed_secret_count(_Browser(0, 0, doc)) == out
        return out

    assert counted({"nodeName": "B", "backendNodeId": 21}) == 0
    assert counted() == 1


def test_what_is_handed_into_a_closed_root_counts_for_the_replay_alone() -> None:
    """The walker sees whether it is drawn: a hidden hint in an empty box is no reason to refuse."""
    hint = {**_node("I", TEXT), "backendNodeId": 31}
    slot = {"nodeName": "SLOT", "distributedNodes": [{"backendNodeId": 31}]}
    for name, count in (("otp", 1), ("note", 0)):
        box = _node("X-A", hint, contenteditable="", id=name)
        doc = {"nodeName": "#document", "children": [{**box, "shadowRoots": [_closed(6, slot)]}]}
        assert dom_census.closed_secret_count(doc, handed=True) == count
        assert dom_census.closed_secret_count(doc) == 0
        assert helper_worker._local_closed_secret_count(_Browser(0, 0, {"root": doc})) == 0
    for field, count in (
        (_node("INPUT", id="otp"), 1),
        (_node("INPUT", type="PASSWORD"), 0),
        ({**_node("IFRAME"), "contentDocument": _tree(_closed(8))["root"]}, 0),
        ({**_node("IFRAME"), "contentDocument": _node("#document", _node("INPUT", id="otp"))}, 1),
        (_node("IFRAME"), 1),
        (_node("INPUT", type="hidden", name="csrf_token"), 0),
    ):
        host = _node("X-A", {**field, "backendNodeId": 31})
        doc = {"nodeName": "#document", "children": [{**host, "shadowRoots": [_closed(6, slot)]}]}
        assert dom_census.closed_secret_count(doc, handed=True) == count
        assert dom_census.closed_secret_count(doc) == 0


def test_of_a_list_that_a_slot_fills_the_options_it_is_given_count() -> None:
    """What the slot itself has in it is not drawn then."""

    def counted(given: dict[str, Any], own: dict[str, Any]) -> int:
        slot = {**_node("SLOT", own), "distributedNodes": [{"backendNodeId": 51}]}
        offers = _node("DIV", slot, id="part", role="listbox")
        host = _node("X-A", {**given, "backendNodeId": 51})
        host["shadowRoots"] = [_closed(5, OWNER, offers)]
        doc = {"nodeName": "#document", "children": [host]}
        out = dom_census.closed_secret_count(doc)
        assert helper_worker._local_closed_secret_count(_Browser(0, 0, {"root": doc})) == out
        return out

    assert counted(CHOSEN, OPTION) == 1
    assert counted(OPTION, CHOSEN) == 0


def test_what_an_open_component_hands_on_into_a_closed_root_counts_too() -> None:
    code = {**TEXT, "backendNodeId": 41}
    open_slot = {**SLOT, "backendNodeId": 42, "distributedNodes": [{"backendNodeId": 41}]}
    shut = _closed(6, {**SLOT, "distributedNodes": [{"backendNodeId": 42}]})
    inner = {**_node("X-A", open_slot), "shadowRoots": [shut]}
    box = _node("X-B", code, contenteditable="", id="otp")
    box["shadowRoots"] = [_closed(7, inner, kind="open")]
    doc = {"nodeName": "#document", "children": [box]}
    assert dom_census.closed_secret_count(doc, handed=True) == 1
    assert dom_census.closed_secret_count(doc) == 0


def test_a_placeholder_that_a_component_does_not_draw_fills_no_box() -> None:
    root = {**_closed(6), "children": [_node("I")]}
    box = {**_node("X-A", TEXT, contenteditable="", id="otp"), "shadowRoots": [root]}
    assert dom_census.closed_secret_count(_tree(_closed(5, box))["root"]) == 0


@pytest.mark.parametrize("names", ["a b", "b a", "a b a b"])
def test_a_choice_that_one_part_passes_over_counts_where_another_has_it_as_active(
    names: str,
) -> None:
    offers = _node("DIV", _node("DIV", TEXT, role="option", id="o"), id="list", role="listbox")
    for active, count in (("o", 1), ("none", 0)):
        parts = [
            _node("DIV", id="a", **{"aria-owns": "list"}),
            _node("DIV", id="b", **{"aria-activedescendant": active}),
        ]
        doc = _tree(_closed(5, _points(owns=names), *parts, offers))
        assert dom_census.closed_secret_count(doc["root"]) == count
        assert helper_worker._local_closed_secret_count(_Browser(0, 0, doc)) == count


@pytest.mark.parametrize("key", ["owns", "activedescendant", "controls"])
@pytest.mark.parametrize("shape", ["one id many times", "many parts of one id", "many boxes"])
def test_a_page_that_names_parts_without_end_is_refused_and_not_followed(
    monkeypatch: pytest.MonkeyPatch, shape: str, key: str
) -> None:
    """The page writes the ids, and the gateway's own loop waits for the answer."""
    many = 300
    named = {f"aria-{key}": "x"}
    page = {
        "one id many times": lambda: [
            _node("DIV", role="textbox", id="otp", **{f"aria-{key}": "x " * many}),
            _node("DIV", *(_node("I") for _ in range(many)), id="x"),
        ],
        "many parts of one id": lambda: [
            _node("DIV", *(_node("I", **named) for _ in range(many)), role="textbox", id="otp"),
            *(_node("I", id="x", **named) for _ in range(many)),
        ],
        "many boxes": lambda: [
            *(_node("DIV", role="textbox", name="otp", **named) for _ in range(many)),
            _node("DIV", *(_node("I") for _ in range(many)), id="x"),
        ],
    }[shape]()
    doc = _tree(_closed(5, *page))
    looks: list[int] = []
    for module in (dom_census, helper_worker):
        real = module._below
        monkeypatch.setattr(module, "_below", lambda *a, real=real: looks.append(1) or real(*a))
        monkeypatch.setattr(module, "LOOKS", 3 * many, raising=False)
    counts = (
        dom_census.closed_secret_count(doc["root"]),
        helper_worker._local_closed_secret_count(_Browser(0, 0, doc)),
    )
    # An id named again, or had by many, is no more work: no page needs to be refused for it.
    assert counts[0] == counts[1] and bool(counts[0]) is (shape == "many boxes")
    assert len(looks) < 2 * 12 * many


def test_a_part_that_many_boxes_lead_to_is_read_once() -> None:
    """One part can hold any amount of names, attributes and text."""
    many = 60
    reads: dict[int, int] = {}

    class Counted(dict[str, Any]):
        def get(self, key: str, default: Any = None) -> Any:
            if key in ("attributes", "nodeValue"):
                reads[id(self)] = reads.get(id(self), 0) + 1
            return super().get(key, default)

        def __getitem__(self, key: str) -> Any:
            if key == "nodeName":
                reads[id(self)] = reads.get(id(self), 0) + 1
            return super().__getitem__(key)

    gone = " ".join(f"gone{number}" for number in range(many))
    held = [
        Counted(BLANK),
        Counted(_node("DIV", Counted(BLANK), role="option")),
        Counted(_node("INPUT", type="hidden")),
    ]
    links = {"aria-owns": gone, "aria-controls": gone, "aria-activedescendant": gone}
    big = Counted(_node("X-BIG", *held, id="x", **links))
    boxes = [_node("DIV", role="textbox", name="otp", **{"aria-owns": "x"}) for _ in range(many)]
    doc = _tree(_closed(5, *boxes, big))
    assert dom_census.closed_secret_count(doc["root"]) == 0
    assert helper_worker._local_closed_secret_count(_Browser(0, 0, doc)) == 0
    assert len(reads) == 5 and max(reads.values()) < many, reads


def test_the_worker_keeps_an_equal_copy() -> None:
    assert inspect.getsource(helper_worker.closed_slot_calls) == inspect.getsource(
        closed_slots.closed_slot_calls
    )
    assert helper_worker.LOOKS == dom_census.LOOKS
    for name in ("SLOTS_SEEN_JS", "KEEP_ROOTS_JS", "READS", "REREADS"):
        assert getattr(helper_worker, name) == getattr(closed_slots, name)
    for name in (
        "_typed_box",
        "_edited",
        "_chosen",
        "_listed",
        "_role",
        "_part",
        "_nameless",
        "_below",
        "_shell_fields",
        "_boxed_secrets",
    ):
        ours, theirs = (_code(getattr(m, name)) for m in (helper_worker, dom_census))
        assert ours == theirs, name
    assert helper_worker._FIELD_ROLES == dom_census.FIELD_ROLES
    assert helper_worker._KNOWN_ROLES == dom_census.KNOWN_ROLES
    table = ops.WALKER_SOURCE.split("TABLE_ROLES = {")[1].split("}")[0]
    known = {part.split(":")[0].strip(' "\n') for part in table.split(",")}
    assert dom_census.KNOWN_ROLES == known | {"heading", "listbox"}
    assert helper_worker._DRAWN_RE.pattern == dom_census.DRAWN_RE.pattern


def _node(tag: str, *kids: dict[str, Any], **attrs: str) -> dict[str, Any]:
    flat = [part for pair in attrs.items() for part in pair]
    return {"nodeName": tag, "attributes": flat, "children": list(kids)}


TEXT = {"nodeName": "#text", "nodeValue": "493021"}
BLANK = {"nodeName": "#text", "nodeValue": "\u200b\n"}
INPUT = _node("INPUT", type="text")
OPTION = _node("DIV", TEXT, role="option")
CHOSEN = _node("DIV", TEXT, role="option", **{"aria-selected": "true"})
PART = _node("SPAN", TEXT, id="part")


def _points(**by: str) -> dict[str, Any]:
    """An empty secret box that names ``part`` by each of *by*, ``aria-`` left out."""
    return _node("DIV", role="textbox", id="otp", **{f"aria-{k}": v for k, v in by.items()})


def _choice(role: str, **attrs: str) -> dict[str, Any]:
    return _node("DIV", TEXT, role=role, **attrs)


def _list(*kids: dict[str, Any], role: str = "listbox") -> dict[str, Any]:
    return _node("DIV", *kids, id="part", role=role)


TAKEN = {"aria-selected": "true"}
OWNER = _node("DIV", role="textbox", id="otp", **{"aria-owns": "part"})
FRAME = {**_node("IFRAME"), "contentDocument": {"nodeName": "#document", "children": []}}


@pytest.mark.parametrize(
    ("box", "count"),
    [
        (_node("DIV", TEXT, contenteditable="", id="otp"), 1),
        (_node("DIV", _node("P", TEXT), contenteditable="TRUE", id="otp"), 1),
        (_node("DIV", TEXT, role="textbox", id="otp"), 1),
        (_node("DIV", BLANK, contenteditable="", id="otp"), 0),
        (_node("DIV", _node("STYLE", TEXT), contenteditable="", id="otp"), 0),
        (_node("DIV", TEXT, contenteditable="", id="note"), 0),
        (_node("DIV", TEXT, contenteditable="false", id="otp"), 0),
        (_node("DIV", TEXT, id="otp"), 0),
        # A list that is only chosen from; what is typed into it counts.
        (_node("DIV", TEXT, role="combobox", id="token"), 0),
        (_node("DIV", INPUT, role="combobox", id="otp"), 1),
        (_node("DIV", _node("INPUT", type="checkbox"), role="textbox", id="otp"), 0),
        # Editable as a part of what is around it, which is typed into like any other.
        (_node("DIV", _node("DIV", TEXT, role="combobox", id="otp"), contenteditable=""), 1),
        (
            _node(
                "DIV",
                _node("DIV", TEXT, role="combobox", id="otp", contenteditable="false"),
                contenteditable="",
            ),
            0,
        ),
        # What it owns by an id is in it, and a list it offers is not.
        (_node("DIV", OWNER, _node("SPAN", TEXT, id="part")), 1),
        (_node("DIV", OWNER, _node("DIV", INPUT, id="part")), 1),
        (_node("DIV", OWNER, _node("DIV", TEXT, id="part", role="listbox")), 0),
        (_node("DIV", OWNER, _node("SPAN", TEXT, id="other")), 0),
        (_node("DIV", OWNER, _node("DIV", OPTION, id="part", role="listbox")), 0),
        (_node("DIV", OWNER, _node("DIV", CHOSEN, id="part", role="listbox")), 1),
        (_node("DIV", OWNER, _node("DIV", _node("DIV", OPTION, role="listbox"), id="part")), 0),
        (_node("DIV", OWNER, _node("DIV", _node("DIV", CHOSEN, role="listbox"), id="part")), 1),
        # What it has as active is its value, a choice in a list too.
        (_node("DIV", _points(activedescendant="part"), PART), 1),
        (_node("DIV", _points(activedescendant="o"), PART), 0),
        (_node("DIV", _points(activedescendant="o"), _list(_choice("option", id="o"))), 1),
        (_node("DIV", _points(activedescendant="o"), _list(_choice("option", id="p"))), 0),
        (
            _node(
                "DIV",
                _points(owns="part", activedescendant="o"),
                _list(OPTION, _choice("option", id="o")),
            ),
            1,
        ),
        # Of what it only controls, what is chosen or active.
        (_node("DIV", _points(controls="part"), PART), 0),
        (_node("DIV", _points(controls="part"), _list(OPTION)), 0),
        (_node("DIV", _points(controls="part"), _list(CHOSEN)), 1),
        (_node("DIV", _points(owns="part", controls="part"), _list(OPTION)), 0),
        (
            _node(
                "DIV",
                _points(controls="part", activedescendant="o"),
                _list(_choice("option", id="o")),
            ),
            1,
        ),
        # The first known of several roles is the one in use.
        (_node("DIV", OWNER, _list(_choice("option listitem"), role="listbox group")), 0),
        (_node("DIV", OWNER, _list(_choice("OPTION"), role=" ListBox")), 0),
        (_node("DIV", OWNER, _list(_choice("option listitem", **TAKEN), role="listbox group")), 1),
        (_node("DIV", OWNER, _list(TEXT, role="x-picker listbox")), 0),
        (_node("DIV", TEXT, role="x-picker listbox", id="token"), 0),
        # A field to search in a list it only offers is no part of it.
        (_node("DIV", OWNER, _list(INPUT, OPTION)), 0),
        # A field it only controls can have a choice as active.
        (
            _node(
                "DIV",
                _points(controls="part"),
                _node("INPUT", id="part", **{"aria-activedescendant": "o"}),
                _choice("option", id="o"),
            ),
            1,
        ),
        # A native list, where it says what is chosen.
        (_node("DIV", _points(controls="part"), _node("SELECT", CHOSEN, id="part")), 1),
        # A native list does not say what is chosen: the browser takes the first by itself.
        (_node("DIV", _points(owns="part"), _node("SELECT", _node("OPTION", TEXT), id="part")), 1),
        (
            _node(
                "DIV", _points(controls="part"), _node("SELECT", _node("OPTION", TEXT), id="part")
            ),
            1,
        ),
        # Nor what was chosen since: the attribute stays on the first.
        (
            _node(
                "DIV",
                _points(controls="part"),
                _node(
                    "SELECT",
                    _node("OPTION", selected=""),
                    _node("OPTGROUP", _node("OPTION", TEXT)),
                    id="part",
                ),
            ),
            1,
        ),
        (
            _node(
                "DIV",
                _points(controls="part"),
                _node("SELECT", _node("OPTION", label="493021"), id="part"),
            ),
            1,
        ),
        (
            _node(
                "DIV",
                _points(controls="part"),
                _node("SELECT", _node("OPTION", TEXT, role="menuitem"), id="part"),
            ),
            1,
        ),
        # An option of no `select` is only offered, and a list of suggestions is looked into.
        (_node("DIV", OWNER, _list(_node("OPTION", TEXT))), 0),
        (
            _node(
                "DIV",
                _points(controls="part"),
                _node("DATALIST", _node("OPTION", TEXT, id="part")),
            ),
            0,
        ),
        (_node("DIV", OWNER, _node("DATALIST", _node("SPAN", TEXT), id="part")), 1),
        # One that shows nothing, and one that no secret box leads to.
        (_node("DIV", _points(controls="part"), _node("SELECT", _node("OPTION"), id="part")), 0),
        (_node("DIV", _points(controls="other"), _node("SELECT", _node("OPTION", TEXT))), 0),
        (_node("DIV", _node("SELECT", _node("OPTION", TEXT), id="part")), 0),
        (
            _node(
                "DIV",
                _node("DIV", role="textbox", id="note", **{"aria-controls": "part"}),
                _node("SELECT", _node("OPTION", TEXT), id="part"),
            ),
            0,
        ),
        (_node("DIV", _node("SELECT", CHOSEN), role="textbox", id="otp"), 0),
        (
            _node(
                "DIV",
                _points(controls="part"),
                _node("SELECT", _node("OPTION", TEXT, selected=""), id="part"),
            ),
            1,
        ),
        # What is chosen where a part only offered leads is no choice of the box.
        (
            _node(
                "DIV",
                _points(controls="part"),
                _node("DIV", _node("BUTTON", **{"aria-controls": "f"}), id="part", role="grid"),
                _node("DIV", CHOSEN, id="f", role="listbox"),
            ),
            0,
        ),
        (_node("DIV", TEXT, role="textbox combobox", id="otp"), 1),
        (_node("DIV", TEXT, role="combobox textbox", id="otp"), 0),
        # An id names the first that has it.
        (_node("DIV", OWNER, _node("SPAN", id="part"), PART), 0),
        (_node("DIV", OWNER, PART, _node("SPAN", id="part")), 1),
        (_node("DIV", OWNER, _node("SPAN", PART, id="part")), 1),
        (_node("DIV", OWNER, _node("SPAN", _node("B", id="part"), TEXT, id="part")), 1),
        # An id names nothing in another component.
        (_node("DIV", OWNER, {**_node("X-B"), "shadowRoots": [_closed(8, PART)]}), 0),
        (_node("DIV", {**_node("X-B"), "shadowRoots": [_closed(8, PART, OWNER, kind="open")]}), 1),
        # A document in such a box is part of what it holds.
        (_node("DIV", FRAME, role="textbox", id="otp"), 1),
        (_node("DIV", FRAME, role="textbox", id="note"), 0),
    ],
)
def test_the_census_counts_a_filled_editable_box_in_a_closed_root(
    box: dict[str, Any], count: int
) -> None:
    def counted(*kids: dict[str, Any], kind: str) -> int:
        doc = _tree(_closed(5, *kids, kind=kind))
        out = dom_census.closed_secret_count(doc["root"])
        browser = _Browser(0, 0, doc)
        assert helper_worker._local_closed_secret_count(browser) == out
        return out

    assert counted(box, kind="closed") == count
    # In an open root the walker counts it itself.
    assert counted(box, kind="open") == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("copy", ["worker", "gateway"])
@pytest.mark.parametrize(
    ("method", "arg", "asked"),
    [("snapshot", "", 2), ("focus", "e1", 1), ("paste", "})().read(1)", 1)],
)
async def test_a_read_is_made_again_where_a_closed_root_came_meanwhile(
    copy: str, method: str, arg: str, asked: int
) -> None:
    """A component can take over a field between the question and the read. What acts on the
    page is never done twice."""
    tree = _tree(_closed(11, CODE))
    browser = _Browser(0, 0, tree)
    answers = ["before", "after"]
    real = browser.cdp

    def cdp(name: str, **params: Any) -> Any:
        if name == "Runtime.evaluate" and ops.WALKER_SOURCE in params["expression"]:
            browser.answers["DOM.performSearch"] = {"searchId": "s", "resultCount": 1}
            return {"result": {"value": answers.pop(0)}}
        if name == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "TOP"}}}
        if name == "Page.createIsolatedWorld":
            return {"executionContextId": 7}
        return real(name, **params)

    browser.cdp = cdp  # type: ignore[method-assign]
    if copy == "worker":
        call = f"{ops.WALKER_SOURCE}.{method}({json.dumps(arg)})"
        said = helper_worker._local_js_isolated(browser, call)
    else:
        relay = SimpleNamespace(send=lambda m, p, sid: browser.send(m, p))
        ops_ = frames.FrameOps(relay, "TOP", frames.FrameRegistry(), ops.WALKER_SOURCE)
        said = await ops_._walker(("S", 7), method, arg)
    assert said == ("after" if asked == 2 else "before")
    assert len(answers) == 2 - asked
    if asked == 2:
        # A page that never stops gives no answer, and never the last one it had.
        answers[:], roots = ["old"] * 9, iter(range(500, 600))

        def grows(name: str, **params: Any) -> Any:
            if name == "DOM.getDocument":
                return _tree(_closed(next(roots), CODE))
            return cdp(name, **params)

        browser.cdp = grows  # type: ignore[method-assign]
        if copy == "worker":
            with pytest.raises(RuntimeError, match="keeps changing"):
                helper_worker._local_js_isolated(browser, call)
        else:
            assert await ops_._walker(("S", 7), method, arg) is None
        assert answers
    # Nothing in the walker itself reads as the call that follows it.
    assert "})()." not in ops.WALKER_SOURCE
