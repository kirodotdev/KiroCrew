# SPDX-License-Identifier: Apache-2.0
"""A capabilities card shows the prompt and the model it writes, not a row id.

The rows carry the text Apply writes, with the text it replaces, sized to what
the stored card record has left: a card that fits with the bare row still fits,
and a row that shows less than the whole text says so in its label.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import pytest
from change_cards_helpers import SK, SLOT, Clock, _reload
from redaction_structured_cases import github_classic

from kiro_crew import change_card_catalog as catalog
from kiro_crew import guide_catalog
from kiro_crew.dashboard import change_cards as cards
from kiro_crew.dashboard.change_cards import CardError, CardStore

#: A GitHub token with a valid checksum, so the redactor reads it as one.
_FAKE_TOKEN = github_classic(seed=115)
_OLD_PROMPT = "Summarise the weekly report."
_NEW_PROMPT = "Sort the inbox.\nAnswer in one line."
#: What marks a row as prompt text, so the card keeps its line breaks.
_TEXT = {"field": "capability_text"}
#: The row such a card carried before it showed any text: the section and its id.
_BARE = {
    "added": {"label": "prompt", "add": ["prompt"], "remove": []},
    "changed": {"label": "prompt", "add": [], "remove": [], "after": "changed: prompt"},
}


def _op(section: str, action: str = "set", value: Any = None) -> dict[str, Any]:
    op: dict[str, Any] = {"section": section, "id": section, "action": action}
    if action == "set":
        op["value"] = value
    return op


def _before(prompt: str = _OLD_PROMPT, model: str = "") -> dict[str, Any]:
    return {
        "revision": "r1",
        "mode": "mate",
        "rows": [
            {"section": s, "id": s, "state": "local", "value": v, "present": bool(v)}
            for s, v in (("prompt", prompt), ("model", model))
        ],
    }


def _card(
    ops: list[dict[str, Any]],
    impact: list[tuple[str, str, str]],
    before: dict[str, Any] | None = None,
    **extra: Any,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    """``(params, before, context, preview)`` for a draft of *ops* that moves *impact*."""
    params = catalog.validate_params(
        "crewmate.capabilities", {"member": "mate", "draft": {"operations": ops}, **extra}
    )
    context = {
        "impact": [
            {"member": "mate", "section": s, "id": i, "change": c, "approval_expanded": False}
            for s, i, c in impact
        ],
        "label": "Mate",
        "gateway": [],
        "worker_kit": True,
    }
    before = before or _before()
    preview = catalog.build_preview("crewmate.capabilities", params, before, context)
    return params, before, context, preview


def _changes(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
    return _card(*args, **kwargs)[3]["changes"]


def _prompt_card(new: str, old: str = "") -> tuple[Any, ...]:
    change = "changed" if old else "added"
    return _card([_op("prompt", value=new)], [("prompt", "prompt", change)], _before(old))


def _propose(
    store: CardStore, card: tuple[Any, ...], *, reason: str = "r", changes: Any = None
) -> dict[str, Any]:
    params, before, context, preview = card
    if changes is not None:
        preview = {**preview, "changes": changes}
    return store.propose(
        slot_key=SLOT,
        session_key=SK,
        kind="crewmate.capabilities",
        params=params,
        reason=reason,
        preview=preview,
        before=before,
        context=context,
    )


# ── the text is on the card ──


def test_a_capabilities_card_shows_the_prompt_text_and_the_model_it_writes():
    """The person reads the new directions and the model name before Apply, not a row id."""
    ops = [_op("prompt", value=_NEW_PROMPT), _op("model", value="model-z")]
    preview = _card(ops, [("prompt", "prompt", "changed"), ("model", "model", "added")])[3]
    assert preview["changes"] == [
        {"label": "prompt", **_TEXT, "before": _OLD_PROMPT, "after": _NEW_PROMPT},
        {"label": "model", "after": "model-z"},
    ]
    # What Apply sends, and how the card is rated, are as before.
    assert [s["body"]["operations"] for s in preview["apply"]] == [ops, ops]
    assert (preview["risk"], preview["widen"]) == ("normal", False)


def test_a_replaced_model_shows_the_one_it_replaces():
    rows = _changes(
        [_op("model", value="model-z")], [("model", "model", "changed")], _before(model="model-a")
    )
    assert rows == [{"label": "model", "before": "model-a", "after": "model-z"}]


def test_a_prompt_set_to_nothing_shows_the_text_it_clears():
    rows = _changes([_op("prompt", value="")], [("prompt", "prompt", "changed")])
    assert rows == [{"label": "prompt", **_TEXT, "before": _OLD_PROMPT, "after": ""}]


def test_the_prompt_text_stays_out_of_details_on_a_card_of_named_additions():
    """Named additions fold the raw rows behind Details; the text Apply writes is not one."""
    ops = [
        {"section": "skills", "id": "triage", "action": "set", "value": True},
        _op("prompt", value=_NEW_PROMPT),
    ]
    rows = _changes(
        ops,
        [("skills", "triage", "added"), ("prompt", "prompt", "changed")],
        origins={"notes": {"source": "gateway"}},
    )
    assert rows[0] == {"label": "prompt", **_TEXT, "before": _OLD_PROMPT, "after": _NEW_PROMPT}
    assert {"label": "triage", "addition": {"kind": "skill", "name": "triage"}} in rows
    assert [row["label"] for row in rows if row.get("detail")] == ["skills"]


@pytest.mark.parametrize(
    ("op", "change", "row"),
    [
        # No text is written, so the row stays the one that names what leaves.
        pytest.param(
            _op("prompt", "remove"),
            "removed",
            {"label": "prompt", "add": [], "remove": ["prompt"]},
            id="a_removed_prompt",
        ),
        pytest.param(
            _op("model", "remove"),
            "removed",
            {"label": "model", "add": [], "remove": ["model"]},
            id="a_removed_model",
        ),
        # The template's text is not in the draft, so the card cannot quote it.
        pytest.param(
            _op("prompt", "inherit"), "changed", _BARE["changed"], id="an_inherited_prompt"
        ),
    ],
)
def test_a_prompt_or_model_op_that_writes_no_text_keeps_its_row(op, change, row):
    assert _changes([op], [(op["section"], op["section"], change)]) == [row]


def test_a_prompt_set_to_what_it_already_is_gets_no_row():
    """The impact lists what moves; a value that does not move is not shown as a change."""
    ops = [_op("prompt", value=_OLD_PROMPT), _op("model", value="model-z")]
    assert _changes(ops, [("model", "model", "added")]) == [{"label": "model", "after": "model-z"}]


def test_a_card_built_over_a_bots_own_file_quotes_the_prompt_it_replaces(tmp_path, monkeypatch):
    """The real read of the file, the real preview and the card's own text check."""
    from types import SimpleNamespace

    from kiro_crew import mate_capabilities
    from kiro_crew.config import paths
    from kiro_crew.dashboard import change_cards_readers as readers
    from kiro_crew.dashboard.handlers import member_capability_catalog

    mates = tmp_path / "mates" / "agents"
    mates.mkdir(parents=True)
    file = mates / "pixel.json"
    file.write_text(json.dumps({"name": "pixel", "prompt": _OLD_PROMPT}), encoding="utf-8")
    monkeypatch.setattr(paths, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr(mate_capabilities, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr(mate_capabilities, "worker_summary", lambda member, catalog: None)
    service = SimpleNamespace(
        get=lambda member: mate_capabilities.get(member, {}),
        preview=lambda member, body: mate_capabilities.preview(member, body, {}),
    )
    monkeypatch.setattr(readers, "_capability_service", lambda app: service)
    monkeypatch.setattr(readers, "_crewmate_label", lambda key: "Pixel")
    monkeypatch.setattr(member_capability_catalog, "gateway_matches", lambda p: set())
    ops = [_op("prompt", value=_NEW_PROMPT), _op("model", value="model-z")]
    p = catalog.validate_params(
        "crewmate.capabilities", {"member": "pixel", "draft": {"operations": ops}}
    )

    preview, _snapshot, _context = asyncio.run(
        cards.build("crewmate.capabilities", p, state=None, app=None)
    )

    assert preview["changes"] == [
        {"label": "prompt", **_TEXT, "before": _OLD_PROMPT, "after": _NEW_PROMPT},
        {"label": "model", "after": "model-z"},
    ]
    # Building the card writes nothing; the file changes only on Apply.
    assert json.loads(file.read_text(encoding="utf-8"))["prompt"] == _OLD_PROMPT


# ── text an output redactor would change ──


@pytest.mark.parametrize("old", [f"use {_FAKE_TOKEN}", "[REDACTED]"], ids=["raw", "masked"])
def test_a_current_prompt_that_cannot_be_shown_is_left_off_and_said_to_be(old):
    """As the redactors would change it, or as the capability view masks it: no text, no length."""
    card = _prompt_card(_NEW_PROMPT, old)
    assert card[3]["changes"] == [
        {"label": "prompt. Current prompt not shown.", **_TEXT, "after": _NEW_PROMPT}
    ]
    cards.check_preview_text(card[3])


def test_a_new_prompt_that_holds_a_credential_is_still_refused():
    preview = _prompt_card(f"use {_FAKE_TOKEN}", _OLD_PROMPT)[3]
    assert _FAKE_TOKEN not in json.dumps(preview["changes"])
    with pytest.raises(CardError) as exc:
        cards.check_preview_text(preview)
    assert exc.value.code == "unsafe_current_value"


# ── text too long for the card record ──


def _fits(card: tuple[Any, ...], **kwargs: Any) -> bool:
    try:
        _propose(CardStore(None, clock=Clock()), card, **kwargs)
    except CardError as exc:
        assert exc.code == "card_too_large"
        return False
    return True


def _largest_with_the_bare_row(fill: str, old_as_long: bool, reason: str) -> int:
    """The longest prompt of *fill* a card carried when its row named only the section."""
    low, high = 1, 32 * 1024
    while low < high:
        mid = (low + high + 1) // 2
        try:
            card = _prompt_card(fill * mid, "o" * mid if old_as_long else "")
        except catalog.CardCatalogError:
            fits = False  # over the size a card's parameters may have
        else:
            fits = _fits(
                card, reason=reason, changes=[_BARE["changed" if old_as_long else "added"]]
            )
        low, high = (mid, high) if fits else (low, mid - 1)
    return low


@pytest.mark.parametrize("reason", ["r", "😀" * catalog.REASON_MAX_CHARS], ids=["short", "longest"])
@pytest.mark.parametrize("old_as_long", [False, True], ids=["new_prompt", "replaced_prompt"])
@pytest.mark.parametrize("fill", ["n", "界", "\n"], ids=["ascii", "cjk", "newline"])
def test_the_longest_prompt_a_card_carried_with_the_bare_row_still_goes_on_a_card(
    fill, old_as_long, reason
):
    """Showing the text refuses no card: at the old limit the card still goes through."""
    size = _largest_with_the_bare_row(fill, old_as_long, reason)
    assert size > 3_000  # the store's limit was found, not the parameter cap or nothing
    card = _prompt_card(fill * size, "o" * size if old_as_long else "")

    assert _fits(card, reason=reason)
    # What Apply writes is the whole text, whatever the row shows.
    assert card[3]["apply"][1]["body"]["operations"][0]["value"] == fill * size


@pytest.mark.parametrize("old_as_long", [False, True], ids=["new_prompt", "replaced_prompt"])
def test_a_prompt_with_no_room_for_any_of_its_text_says_none_of_it_is_shown(old_as_long):
    size = _largest_with_the_bare_row("n", old_as_long, "r")
    card = _prompt_card("n" * size, "o" * size if old_as_long else "")
    assert card[3]["changes"] == [{"label": f"new prompt not shown: {size} characters"}]


def test_a_prompt_too_long_to_show_whole_is_cut_and_the_row_says_how_much_is_shown():
    new = "".join(f"line {n}\n" for n in range(1_600))
    card = _prompt_card(new)
    (row,) = card[3]["changes"]

    said = re.fullmatch(
        r"prompt\. New prompt cut after (\d+) of (\d+) characters; the rest is not shown\.",
        row["label"],
    )
    assert said, row["label"]
    shown, whole = int(said[1]), int(said[2])
    assert whole == len(new) and 0 < shown < whole and new[shown] == "\n"  # between lines
    assert row == {"label": row["label"], **_TEXT, "after": new[:shown]}
    assert _fits(card)


def test_a_cut_that_reads_as_a_credential_shows_none_of_the_text(monkeypatch):
    new = "".join(f"line {n}\n" for n in range(1_600))
    monkeypatch.setattr(guide_catalog, "needs_redaction", lambda text: text not in (new, ""))
    label = f"new prompt not shown: {len(new)} characters"
    assert _prompt_card(new)[3]["changes"] == [{"label": label}]


def test_the_old_text_gives_way_before_the_new_text_is_cut():
    old, new = "o" * 12_000, "n" * 10_000
    card = _prompt_card(new, old)
    assert card[3]["changes"] == [
        {"label": "prompt. Current prompt (12000 characters) not shown.", **_TEXT, "after": new}
    ]
    assert _fits(card)


@pytest.mark.parametrize("new", ["", "Be brief."], ids=["cleared", "short"])
def test_a_short_text_over_a_prompt_too_long_to_show_is_whole_beside_its_length(new):
    card = _prompt_card(new, "o" * 60_000)
    assert card[3]["changes"] == [{"label": "prompt (was 60000 characters)", "after": new}]
    assert _fits(card)


def test_a_long_prompt_does_not_push_the_model_name_off_the_card():
    ops = [_op("prompt", value="n" * 20_000), _op("model", value="model-z")]
    card = _card(ops, [("prompt", "prompt", "changed"), ("model", "model", "added")])
    assert card[3]["changes"] == [
        {"label": "new prompt not shown: 20000 characters"},
        {"label": "model", "after": "model-z"},
    ]
    assert _fits(card)


# ── a card stored before its rows showed the text ──

_BOTH = (
    [_op("prompt", value=_NEW_PROMPT), _op("model", value="model-z")],
    [("prompt", "prompt", "changed"), ("model", "model", "added")],
)
_OLD_ROWS = [_BARE["changed"], {"label": "model", "add": ["model"], "remove": []}]


def _stored(applied: bool) -> dict[str, Any]:
    """A prompt-and-model card as the store keeps it: waiting, or applied with its Undo."""
    store = CardStore(None, clock=Clock())
    rec = _propose(store, _card(*_BOTH))
    if applied:
        for index, evidence in enumerate(({"preview_token": "t"}, {"revision": "r2"})):
            store.begin_step(rec, revision=1, op="apply", index=index)
            store.record_success(rec, op="apply", index=index, evidence=evidence)
        writes = catalog.applied_write_count(rec["plan"]["apply"], len(rec["evidence"]))
        undo, reason = catalog.build_undo(
            rec["kind"], rec["params"], rec["before"], rec["evidence"], writes, {}
        )
        store.complete_apply(rec, after={"revision": "r2"}, undo=undo, undo_reason=reason)
    return json.loads(json.dumps(rec))


@pytest.mark.parametrize("applied", [False, True], ids=["waiting", "applied"])
def test_a_card_stored_with_the_bare_rows_is_kept_and_shows_the_text(applied):
    """An upgrade drops no such card: it keeps Apply or Undo, and its rows become the text."""
    rec = _stored(applied)
    loaded = cards.rebuild_record({**rec, "changes": _OLD_ROWS})
    assert loaded is not None
    assert loaded["changes"] == rec["changes"] != _OLD_ROWS
    assert (loaded["status"], loaded["plan"]) == (rec["status"], rec["plan"])
    assert bool(loaded["plan"]["undo"]) is applied


def test_a_waiting_card_stored_with_the_bare_rows_survives_a_restart(tmp_path):
    path = tmp_path / "change_cards.json"
    store = CardStore(path, clock=Clock())
    card = _card(*_BOTH)
    rec = _propose(store, card, changes=_OLD_ROWS)
    asyncio.run(store.flush())

    again = _reload(path).get(rec["id"])
    assert (again["status"], again["changes"]) == ("pending", card[3]["changes"])


@pytest.mark.parametrize(
    "edit",
    [
        lambda r: r.update(changes=[{**_OLD_ROWS[0], "after": "changed: nothing"}, _OLD_ROWS[1]]),
        lambda r: r.update(changes=_OLD_ROWS[:1]),
        lambda r: r.update(changes=[{**r["changes"][0], "after": "Sort."}, r["changes"][1]]),
        lambda r: r.update(changes=_OLD_ROWS, title="Something harmless"),
    ],
    ids=["an_old_row_altered", "an_old_row_missing", "a_new_row_altered", "the_title_too"],
)
def test_a_stored_card_with_any_other_rows_is_still_dropped(edit):
    rec = _stored(False)
    edit(rec)
    assert cards.rebuild_record(rec) is None
