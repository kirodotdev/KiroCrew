"""A key the gate reads in a text on its own and not in the browser request that holds it.

Some keys are read only at the start of a line or after a command word that starts one.
The page script folds each run of white space in an element's name to one space, and the
browser does so in an option's label and the title; a request puts a JSON quote before
each text, and ``button "..."`` around a name. Each hides such a key, and the gate lets the
request through with the key in it.

Each test starts at the walker's answer or the agent's call and ends at the request the
provider is handed, past the real gate, for every such key of the credential detector's
corpus and every place a browser request carries text. The other half is ordinary labels:
none loses a word.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
import test_browser_decisions as _pick
import test_browser_judge as _judge
import test_browser_reflex as _reflex
from credential_cut_cases import CUT_CORPUS, spans_of

from kiro_crew.browser_harness import decide, frames
from kiro_crew.decisions import consent, gate

MARK = "\u2026"
#: The gate over a consented keystone, once for the outline's ops and once for the loop.
pick_seam = _pick.seam
seam = _reflex.seam
notes = _judge.notes


def fold(text: str) -> str:
    """What ``labelText`` in ``snapshot_walker.js`` makes of an element's text."""
    return " ".join(text.split())


def _folded_keys() -> list[tuple[str, str, str]]:
    """``(id, name, key)`` for each corpus text, on its own and on a line after words, in
    which the fold hides a key from the detector."""
    out = []
    for case, text in CUT_CORPUS:
        for lead, words in (("start", ""), ("later", "Open the panel\n")):
            name = fold(words + text)
            read = [name[start:end] for start, end in spans_of(name)]
            for start, end in spans_of(words + text):
                key = fold((words + text)[start:end])
                if not any(key in part for part in read):
                    out.append((f"{case}-{lead}", name, key))
    return out


FOLDED = _folded_keys()


def _unread_keys() -> list[tuple[str, str, str]]:
    """:data:`FOLDED`, and ``(id, text, key)`` for each corpus text, folded and as written,
    at the start and after words, whose key the gate lets through once the text is a JSON
    field, on its own or as a name in quotes."""
    out = {name: (case, name, key) for case, name, key in FOLDED}
    for case, text in CUT_CORPUS:
        for lead, words in (("start", ""), ("later", "Open the panel ")):
            for form, name in (("folded", fold(words + text)), ("written", words + text)):
                fields = (name, f'button "{name}"', f"Looking at it: {name}")
                if not any(gate.scrub_reason({"name": f}, []) is None for f in fields):
                    continue
                for start, end in spans_of(name):
                    out.setdefault(name, (f"{case}-{lead}-{form}", name, name[start:end]))
    return list(out.values())


UNREAD = _unread_keys()
#: One short enough to be the name the agent gives a ``read`` answer.
SHORT = "mysql -u root -pZq8Lm3Xv7Rt2 shop"
UNREAD.append(("cli.mysql-short", SHORT, "Zq8Lm3Xv7Rt2"))
#: Those whose key the gate reads in the text itself: what no text sent as it is may hide.
UNREAD_TEXT = [
    (case, text, key)
    for case, text, key in UNREAD
    if any(key in text[start:end] for start, end in spans_of(text))
]


def _cases(where: str, long: bool = False) -> list[tuple[str, str, str]]:
    if where in (*OUTLINE, *LOOP, "judge"):
        return UNREAD
    if not long:
        return UNREAD_TEXT
    # Words come first: some keys are then read by no one, in any request.
    return [
        (case, text, key)
        for case, text, key in UNREAD_TEXT
        if any(key in part for part in _read_parts("".join(_over_cap(text, key).values())))
    ]


def _read_parts(text: str) -> list[str]:
    return [text[start:end] for start, end in spans_of(text)]


#: Labels that name a credential and hold none, at a name's start and after other words.
LABELS = (
    "Password: required",
    "Token: 5 of 10",
    "API key: none",
    "Secret santa: Friday",
    "password: must be 8 characters or more",
    "Access token: valid until Friday",
    "Session token: 3 active",
    "Token limit: 200000",
    "Secret name: production-database",
    "Client secret: shown once",
    "Auth token: refreshed 5 minutes ago",
    "Username: admin Password: required",
    "Token: ABC-123 (sample)",
    "password: see-the-handbook",
    "Wi-Fi password: ask-the-front-desk",
    "Secret: team-only-channel",
    "Password: \u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022",
    "Callback https://example.com/cb?token=[REDACTED: credential]",
)
ORDINARY = [
    lead + label
    for label in LABELS
    for lead in ("", "Settings Sign in ")
    if not spans_of(lead + label)
]


def _over_cap(name: str, key: str) -> dict[str, str]:
    """*name* after words, over the walker's cap, with the cap inside *key*."""
    at = name.index(key) + len(key) // 2
    whole = "w " * ((120 - at) // 2) + name if at < 120 else name
    cap = whole.index(key) + len(key) // 2
    return {"cutHead": whole[:cap], "cutAfter": whole[cap:] + " more"}


def _sent(calls: list[dict]) -> str:
    """Every text of the requests, their questions with them."""
    asked = [[gate.question_texts(q) for q in call["questions"]] for call in calls]
    states = [call["state"] for call in calls]
    return json.dumps([states, asked], ensure_ascii=False, default=str)


def _parts(key: str, sent: str) -> list[str]:
    """Each 5-character part of a word of *key* that *sent* holds."""
    parts = {word[i : i + 5] for word in key.split() for i in range(len(word) - 4)}
    return sorted(part for part in parts if part in sent)


class _Shop(_pick.FakePage):
    """The outline's page: *name* on a link, on the heading above one, or in the title. The
    ``target`` is the agent's own words."""

    def __init__(self, where: str, name: Any) -> None:
        super().__init__()
        self.where, self.name = where, name

    def _walker(self, method: str, args: list) -> Any:
        out = super()._walker(method, args)
        if method != "snapshot":
            return out
        link = {"depth": 0, "role": "link", "name": "Docs", "ref": "e9"}
        if self.where == "target":
            return out
        if self.where == "title":
            return {**out, "title": self.name}
        named = {**link, "name": self.name}
        if self.where == "heading":
            named = {"depth": 0, "role": "heading", "name": self.name}
        return {**out, "nodes": [named, link, *_pick.NODES_BEFORE]}


class _Form(_judge.Site):
    """The loop's page: *name* on a button, a field, an option, or in the title, the visible
    text, a ``read`` answer or a grid cell."""

    def __init__(self, where: str, name: Any) -> None:
        super().__init__()
        self.where, self.name = where, name

    def _walker(self, method: str, args: list) -> Any:
        if args and args[0] == "e3" and method in ("check", "selectOption"):
            return {"ok": True, "value": "v", "selected": ["v"]}
        out = super()._walker(method, args)
        if method in ("observe", "snapshot") and self.where == "title":
            out["title"] = self.name
        if method == "observe" and self.where == "text" and "text" in out:
            out["text"] = self.name
        if method == "observe" and args[0].get("read"):
            names = [read["name"] for read in args[0]["read"]]
            out["read"] = {name: self.name if self.where == "read" else "4" for name in names}
        if method == "cells" and self.where == "grid":
            out["cells"][0]["t"] = self.name[:40]
        if "elements" not in (out if isinstance(out, dict) else {}):
            return out
        button, field = out["elements"]
        button["name"] = self.name if self.where in ("click", "judge") else "Open"
        field["name"] = self.name if self.where == "type" else "City: required"  # A label too.
        picked = {"ref": "e3", "role": "combobox", "name": "Size", "ops": ["select"], "g": "g3"}
        picked["options"] = [{"i": 0, "label": self.name if self.where == "select" else "L"}]
        picked["value"] = self.name if self.where == "chosen" else "M"
        out["elements"].append(picked)
        return out


OUTLINE = ("link", "heading", "title")
LOOP = ("click", "type", "select", "chosen", "title")
#: Places a browser request carries text in that is no element's name.
OUTLINE_MORE = ("target",)
LOOP_MORE = ("text", "read", "read_name", "grid", "goal", "fact", "until")
JUDGE = ("judge", "title", "text", "note", "goal")


def _outline_calls(seam, tmp_path, where: str, name: Any) -> list[dict]:
    seam.provider = _pick.FakeProvider()
    ctx = _pick._ctx(_Shop(where, name), tmp=tmp_path)
    target = name if where == "target" else "add the red kettle"
    _pick._run("click", {"target": target}, ctx)
    return seam.provider.calls


def _loop_calls(seam, tmp_path, where: str, name: Any) -> tuple[list[dict], dict]:
    pick = {"select": "SELECT", "type": "TYPE_TEXT"}.get(where, "CLICK")
    seam.provider = _reflex.Provider(_reflex.judge(pick=pick, done_after=3))
    args = {"goal": "Fill it", "targets": ["click", "select", "type"], "values": ["Fill"]}
    args |= {
        "text": {"text": True},
        "read": {"read": ["#answer"]},
        "read_name": {"read": [{"name": name, "sel": "#answer"}]},
        "grid": {"grid": ".cell"},
        "goal": {"goal": name, "facts": ["Fill"]},
        "fact": {"facts": [name]},
        "until": {"until_noul": name},
    }.get(where, {})
    result = _reflex._run(args, _reflex._ctx(_Form(where, name), tmp_path)[0])
    return seam.provider.calls, result


def test_the_corpus_has_keys_the_fold_hides() -> None:
    kinds = {case.split("/")[0].rsplit("-", 1)[0] for case, _name, _key in FOLDED}
    assert {"aws.label.diff_plus", "aws.session.diff_plus"} <= kinds
    assert "labelled.shape.yaml_lower_case" in kinds
    assert len(UNREAD) > len(FOLDED), "a command word behind a quote is one of them"


def _held(cases: list[tuple[str, str, str]], calls_of) -> list[str]:
    """The cases whose key is in a request that passed the gate. A key the gate reads
    refuses the request, so nothing reached the provider."""
    held = [case for case, name, key in cases if _parts(key, _sent(calls_of(name, key)))]
    return sorted(set(held))


@pytest.mark.parametrize("long", [False, True], ids=["whole", "over_cap"])
@pytest.mark.parametrize("where", [*OUTLINE, *OUTLINE_MORE])
def test_no_outline_or_pick_request_passes_the_gate_with_a_key(pick_seam, tmp_path, where, long):
    if long and where == "target":
        pytest.skip("the agent's own words are no walker field")

    def calls(name: str, key: str) -> list[dict]:
        return _outline_calls(pick_seam, tmp_path, where, _over_cap(name, key) if long else name)

    assert _held(_cases(where), calls) == []


@pytest.mark.parametrize("long", [False, True], ids=["whole", "over_cap"])
@pytest.mark.parametrize("where", [*LOOP, *LOOP_MORE])
def test_no_request_of_the_loop_passes_the_gate_with_a_key(seam, tmp_path, where, long):
    """The element table, the targets' options, the risk questions, the page's own text and
    the agent's words."""
    if long and where in ("read_name", "grid", "goal", "fact", "until"):
        pytest.skip("no walker field that is sent over its cap")

    def calls(name: str, key: str) -> list[dict]:
        given = _over_cap(name, key) if long else name
        return _loop_calls(seam, tmp_path, where, given)[0]

    assert _held(_cases(where, long), calls) == []


def _judge_calls(seam, tmp_path, monkeypatch, where: str, name: str) -> list[dict]:
    seam.write(**{consent.STATE_KEY_MEMORY_TEXT: True})
    seam.provider = _reflex.Provider(_judge.answers())
    kept = [name] if where == "note" else []
    monkeypatch.setattr(_judge.judge, "recall", lambda *_a: kept)
    args = {"goal": name if where == "goal" else "Open it", "targets": ["click"]}
    _reflex._run(args, _reflex._ctx(_Form(where, name), tmp_path)[0])
    return seam.provider.calls


@pytest.mark.parametrize("where", JUDGE)
def test_no_request_of_the_judge_passes_the_gate_with_a_key(
    seam, notes, tmp_path, monkeypatch, where
):
    def calls(name: str, _key: str) -> list[dict]:
        return _judge_calls(seam, tmp_path, monkeypatch, where, name)

    assert _held(_cases(where), calls) == []


@pytest.mark.parametrize("where", [*OUTLINE, *OUTLINE_MORE])
def test_each_place_of_a_pick_does_send_its_text(pick_seam, tmp_path, where):
    assert "Save it" in _sent(_outline_calls(pick_seam, tmp_path, where, "Save it"))


@pytest.mark.parametrize("where", [*LOOP, *LOOP_MORE])
def test_each_place_of_the_loop_does_send_its_text(seam, tmp_path, where):
    assert "Save it" in _sent(_loop_calls(seam, tmp_path, where, "Save it")[0])


@pytest.mark.parametrize("where", JUDGE)
def test_each_place_of_the_judge_does_send_its_text(seam, notes, tmp_path, monkeypatch, where):
    calls = _judge_calls(seam, tmp_path, monkeypatch, where, "Save it")
    judged = [call for call in calls if any(q.id == "success" for q in call["questions"])]
    assert "Save it" in _sent(judged)


def test_a_read_name_with_a_key_has_an_alias_in_the_request_alone(seam, tmp_path):
    calls, result = _loop_calls(seam, tmp_path, "read_name", SHORT)
    assert calls and all(call["state"]["read"] == {"name_0": "4"} for call in calls)
    assert result["state"] == {SHORT: "4"}


@pytest.mark.parametrize("where", [*LOOP, *LOOP_MORE])
def test_no_text_is_the_id_of_a_question_or_of_an_option(seam, tmp_path, where):
    """An id goes out with no scan of its own, so each is made here."""
    for call in _loop_calls(seam, tmp_path, where, "Save it")[0]:
        for question in call["questions"]:
            assert "Save it" not in question.id
            assert not any("Save it" in str(option) for option in getattr(question, "options", ()))


class _Labels(_pick.FakePage):
    def __init__(self, nodes: list[dict]) -> None:
        super().__init__()
        self.nodes = nodes

    def _walker(self, method: str, args: list) -> Any:
        out = super()._walker(method, args)
        return {**out, "nodes": self.nodes} if method == "snapshot" else out


def _product(i: int, words: str = "") -> dict[str, str]:
    """A long product label with no key in it, no two alike."""
    parts = (
        f"{i}. Norrland stainless kettle, model KX-{i * 37 % 9973}/B, {i % 7 + 1}.7 l",
        f'"Matt black" edition | \u4e0d\u9508\u94a2\u6c34\u58f6\uff0c{i % 9} \u5347 - ${i % 90}.99 (was $129.00)',
        f"https://shop.example/p/kettle-{i}?color=black&size={i % 40}&ref=list",
        f"SKU: {10_000_000 + i * 7919} EAN {4_000_000_000_000 + i}; delivery by Tue, 14 Jan",
    )
    text = (words + " ".join(parts * 5))[:1144]
    return {"cutHead": text[:120], "cutAfter": text[120:]}


def _counted(monkeypatch) -> list[int]:
    """The characters each detector call is given."""
    from kiro_crew.security.redaction_structured import engine

    seen: list[int] = []
    scan = engine.scan

    def counted(text: str, *args: Any, **kwargs: Any) -> Any:
        seen.append(len(text))
        return scan(text, *args, **kwargs)

    monkeypatch.setattr(engine, "scan", counted)
    return seen


@pytest.mark.parametrize("count", [250, 1500])
def test_a_page_of_long_labels_costs_a_pick_a_bounded_scan(pick_seam, tmp_path, monkeypatch, count):
    """The names a request holds are scanned, not every name of the page, and each from its
    first characters: the text past the cap is read only where they leave a key open."""
    nodes = [
        {"depth": 0, "role": "link", "name": _product(i), "ref": f"e{i}", "state": {}}
        for i in range(count)
    ]
    seen = _counted(monkeypatch)
    pick_seam.provider = _pick.FakeProvider()
    ctx = _pick._ctx(_Labels(nodes), tmp=tmp_path)
    result = _pick._run("click", {"target": f"kettle {count - 1}"}, ctx)
    asked, *_checks = pick_seam.provider.calls
    options = asked["state"]["pick_options"]
    assert result.get("picked") and len(options) == decide.MAX_OPTIONS
    assert not any('"\u2026"' in option for option in options.values())
    assert f"e{count - 1}" in options, "the options are chosen from the whole page"
    # The request itself is scanned as well: once here and once by the gate.
    assert sum(seen) < 700_000, sum(seen)


def test_past_the_budget_a_name_is_left_out_and_the_pick_still_runs(
    pick_seam, tmp_path, monkeypatch
):
    """Each name opens a quoted password, so its first characters settle nothing."""
    nodes = [
        {
            "depth": 0,
            "role": "link",
            "name": _product(i, f'set password: "kettle {i} '),
            "ref": f"e{i}",
            "state": {},
        }
        for i in range(1500)
    ]
    seen = _counted(monkeypatch)
    pick_seam.provider = _pick.FakeProvider()
    _pick._run("click", {"target": "kettle"}, _pick._ctx(_Labels(nodes), tmp=tmp_path))
    options = pick_seam.provider.calls[0]["state"]["pick_options"].values()
    assert len(options) == decide.MAX_OPTIONS
    left_out = [option for option in options if option == 'link "\u2026"']
    assert 0 < len(left_out) < len(options)
    assert sum(seen) < 3 * frames.SCAN_CHARS


def test_a_short_name_past_the_budget_is_left_out_too(monkeypatch):
    monkeypatch.setattr(frames, "SCAN_CHARS", 300)
    names = [f"Save the draft {i}" for i in range(20)]
    sent = asyncio.run(frames.cut_text({"nodes": [{"name": name} for name in names]}))["nodes"]
    kept = [row["name"] for row in sent if row["name"] != MARK]
    assert 0 < len(kept) < 20 and kept == names[: len(kept)]


def test_a_name_the_page_repeats_is_read_once(monkeypatch):
    seen = _counted(monkeypatch)
    page = {"nodes": [{"name": _product(1)} for _ in range(300)]}
    held = asyncio.run(frames.walker_answer(page, True))
    sent = asyncio.run(frames.cut_text(held))["nodes"]
    assert len({row["name"] for row in sent}) == 1 and sum(seen) < 5_000


def test_a_link_with_a_folded_key_is_still_asked_about(pick_seam, tmp_path):
    for case, name, _key in FOLDED:
        assert MARK in _sent(_outline_calls(pick_seam, tmp_path, "link", name)), case


def test_a_button_with_a_folded_key_is_asked_about_and_shown_to_the_agent(seam, tmp_path):
    """Only the key is replaced: the request goes out, and the agent's own result keeps the
    name as the page wrote it."""
    for case, name, _key in FOLDED:
        calls, result = _loop_calls(seam, tmp_path, "click", name)
        assert calls and MARK in _sent(calls), case
        assert name[:100] in json.dumps(result, ensure_ascii=False).replace('\\"', '"'), case


@pytest.mark.parametrize("where", OUTLINE)
def test_an_ordinary_label_reaches_the_outline_whole(pick_seam, tmp_path, where):
    for name in ORDINARY:
        assert name in _sent(_outline_calls(pick_seam, tmp_path, where, name)), name


@pytest.mark.parametrize("where", LOOP)
def test_an_ordinary_label_reaches_the_loop_whole(seam, tmp_path, where):
    for name in ORDINARY:
        assert name in _sent(_loop_calls(seam, tmp_path, where, name)[0]), name


def test_a_key_the_gate_reads_in_the_folded_name_still_refuses_the_request(seam, tmp_path):
    name = "Open the panel password=Zq8!Lm3$Xv7^Rt2&Wq9#"
    assert spans_of(name)
    assert _loop_calls(seam, tmp_path, "click", name)[0] == []


def test_one_name_with_a_key_changes_no_other_name() -> None:
    key = next(name for case, name, _key in FOLDED if case == "aws.label.diff_plus-later")
    page = {"elements": [{"name": name} for name in [*ORDINARY, key]]}
    sent = asyncio.run(frames.cut_text(page))["elements"]
    assert [row["name"] for row in sent[:-1]] == ORDINARY
    assert MARK in sent[-1]["name"] and sent[-1]["name"] != key
