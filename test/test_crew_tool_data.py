"""``dashboard/crew_tool_data.py``: a tool call's fields as the owner is shown them."""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

import pytest
from redaction_structured_cases import aws_key_id

from kiro_crew.acp.tool_call_facts import ToolCallFacts
from kiro_crew.dashboard import chat_persistence, chat_utils, crew_tool_data
from kiro_crew.dashboard.crew_tool_data import (
    DROPPED,
    FIELDS,
    redacted_input,
    shown_facts,
    shown_options,
)
from kiro_crew.security import redact
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET, github_classic

TOKEN = github_classic(seed=77)
NULLS = {name: None for name in FIELDS}


def _input(value: dict[str, Any]) -> dict[str, Any]:
    shown, _ = shown_facts(ToolCallFacts(raw_input=value))
    assert shown["input_truncated"] is False
    return shown["input"]


def test_a_plain_input_is_given_as_the_engine_sent_it() -> None:
    value = {"path": "a.py", "n": 3, "x": 1.5, "on": True, "none": None, "l": [1, {"k": "v"}, []]}
    assert _input(value) == value


@pytest.mark.parametrize(
    "value",
    [
        pytest.param({"command": f"curl -H 'Authorization: token {TOKEN}'"}, id="value"),
        pytest.param({TOKEN: "x"}, id="key"),
        pytest.param({"a": {"b": [{"c": f"x {TOKEN} y"}]}}, id="nested"),
        pytest.param({"a": [{TOKEN: 1}, TOKEN]}, id="nested-key-and-item"),
    ],
)
def test_a_credential_leaves_no_input(value: dict[str, Any]) -> None:
    shown = _input(value)
    text = json.dumps(shown)
    assert TOKEN not in text and "REDACTED" in text
    # The rest stays, and a second pass finds nothing left to redact.
    assert redact(text) == text


def test_a_password_is_known_by_the_name_beside_it() -> None:
    secret = "hunter2-Correct-Horse-9"
    text = json.dumps({"password": secret}, indent=2)
    assert secret not in redact(text)
    assert secret not in json.dumps(_input({"user": "me", "password": secret}))
    assert _input({"user": "me", "password": secret})["user"] == "me"


@pytest.mark.parametrize(
    ("value", "hidden"),
    [
        (
            {"user": "postgres", "password": "postgres", "port": 1, "database": "postgres"},
            ["password"],
        ),
        ({"password": "hunter22", "confirm": "hunter22", "url": "http://x"}, ["password"]),
        ({"token": "abc12345", "rows": ["a", None, "b"], "id": "abc12345"}, ["token"]),
        (
            {"cmd": "make", "env": {"DB_PASSWORD": "postgres", "DB_NAME": "postgres"}, "n": [1]},
            ["env", "DB_PASSWORD"],
        ),
    ],
)
def test_a_password_said_again_as_another_value_hides_only_itself(
    value: dict[str, Any], hidden: list[str]
) -> None:
    shown = _input(value)
    inner, was = shown, json.loads(json.dumps(value))
    whole = was
    for name in hidden[:-1]:
        inner, was = inner[name], was[name]
    assert "REDACTED" in inner[hidden[-1]] and was[hidden[-1]] not in inner[hidden[-1]]
    was[hidden[-1]] = inner[hidden[-1]]
    assert shown == whole


@pytest.mark.parametrize(
    "secret",
    ["http://user:hunter22@host/x", crew_tool_data.DROPPED, f"T={github_classic(seed=7)}\nmake"],
)
def test_a_value_hidden_in_part_under_a_passwords_name_hides_only_itself(secret: str) -> None:
    shown = _input({"cwd": "/w", "env": {"token": secret, "n": 1}, "last": ["x"]})
    kept = shown["env"].pop("token")
    assert shown == {"cwd": "/w", "env": {"n": 1}, "last": ["x"]}
    assert "REDACTED" in kept and "hunter22" not in kept and github_classic(seed=7) not in kept


def test_a_secret_said_again_in_a_list_leaves_the_values_between() -> None:
    pair = [aws_key_id(), SAMPLE_AWS_SECRET]
    shown = _input({"args": [*pair, "one", "two", SAMPLE_AWS_SECRET, "end"]})
    assert SAMPLE_AWS_SECRET not in json.dumps(shown["args"][:2])
    assert [v for v in shown["args"] if v in ("one", "two", "end")] == ["one", "two", "end"]


def test_a_secret_is_known_by_the_key_id_or_the_header_beside_it() -> None:
    pair = _input({"id": aws_key_id(), "secret": SAMPLE_AWS_SECRET})
    assert SAMPLE_AWS_SECRET not in json.dumps(pair)
    assert TOKEN not in json.dumps(_input({"header": ["Authorization: Bearer", TOKEN]}))


@pytest.mark.parametrize("where", ["items", "fields", "names", "name-and-value"])
def test_a_token_cut_over_two_values_is_shown_as_the_text_form_shows_it(where: str) -> None:
    # shortcut: no reading joins two values, so neither form knows such a token. This
    # holds the limit where the text form has it; join values when the text form does.
    one, two = TOKEN[:20], TOKEN[20:]
    value: dict[str, Any] = {
        "items": {"l": [one, two]},
        "fields": {"a": one, "b": two},
        "names": {one: 1, two: 2},
        "name-and-value": {one: two},
    }[where]
    assert _input(value) == value
    assert redact(json.dumps(value, indent=2)) == json.dumps(value, indent=2)


def test_the_options_of_an_approval_are_redacted() -> None:
    held, cut = shown_options([dict.fromkeys(("id", "kind", "label"), f"x {TOKEN}")])
    assert held and TOKEN not in json.dumps(held) and "REDACTED" in held[0]["label"]
    assert cut is False


def test_what_the_redactor_cannot_settle_is_dropped_and_marked(monkeypatch) -> None:
    def odd(text: str) -> str:
        # Fires only on the two values side by side: no single value holds it.
        return text.replace("left", "gone") if "left" in text and "right" in text else text

    monkeypatch.setattr(crew_tool_data, "scan", odd)
    shown = redacted_input({"keep": "me", "both": {"a": "left", "b": "right"}})
    assert shown == {"keep": "me", "both": {"a": DROPPED, "b": "right"}}


KEY_BEGIN, KEY_END = (f"-----{word} RSA {'PRIVATE'} KEY-----" for word in ("BEGIN", "END"))
KEY_BODY = [base64.b64encode(hashlib.sha384(b"%d" % n).digest()).decode() for n in range(12)]
KEY_LINES = [KEY_BEGIN, *KEY_BODY, KEY_END]


@pytest.mark.parametrize(
    "value",
    [
        pytest.param({"lines": KEY_LINES}, id="a-list-of-lines"),
        pytest.param({"edits": [{"insert": line} for line in KEY_LINES]}, id="one-edit-a-line"),
        pytest.param(
            {"header": KEY_BEGIN, "body": "\n".join(KEY_BODY), "footer": KEY_END}, id="three-fields"
        ),
        pytest.param({line: n for n, line in enumerate(KEY_LINES)}, id="keys"),
        pytest.param({"a": {"b": KEY_LINES[:7]}, "c": [KEY_LINES[7:]]}, id="two-branches"),
    ],
)
def test_a_private_key_split_over_values_is_shown_no_more_than_the_text_shows(value: Any) -> None:
    value = {"path": "/k", **value, "after": "ok"}
    assert not any(line in redact(json.dumps(value, indent=2)) for line in KEY_BODY)
    shown = _input(value)
    assert not any(line in json.dumps(shown) for line in KEY_BODY)
    assert (shown["path"], shown["after"]) == ("/k", "ok")


def test_a_private_key_split_over_edits_is_not_shown() -> None:
    body = "\n".join(KEY_BODY)
    facts = ToolCallFacts(
        diffs=(("z", "1", "2"), ("a", None, KEY_BEGIN), ("a", "x", body), ("a", None, KEY_END))
    )
    shown, _ = shown_facts(facts)
    assert not any(line in json.dumps(shown) for line in KEY_BODY)
    assert shown["diffs"][0] == {"path": "z", "old_text": "1", "new_text": "2"}
    assert len(shown["diffs"]) == 4


def test_an_input_of_too_many_values_is_null_and_says_so() -> None:
    fits = {"l": list(range(crew_tool_data.MAX_VALUES - 3))}
    assert _input(fits) == fits
    shown, _ = shown_facts(ToolCallFacts(raw_input={"l": [*fits["l"], 1]}))
    assert shown == {"input": None, "input_truncated": True}


def test_two_keys_redacted_to_one_keep_both_values() -> None:
    shown = _input({TOKEN: 1, github_classic(seed=78): 2, "z": 3})
    assert sorted(shown.values()) == [1, 2, 3]


def test_a_value_json_cannot_hold_is_dropped() -> None:
    assert _input({"n": float("nan"), "m": 1}) == {"n": DROPPED, "m": 1}


def test_an_input_deeper_than_its_bound_is_null_and_says_so() -> None:
    value: Any = "deep"
    for _ in range(crew_tool_data.MAX_DEPTH):
        value = {"k": value}
    assert _input(value) == value
    shown, _ = shown_facts(ToolCallFacts(raw_input={"k": value}))
    assert shown == {"input": None, "input_truncated": True}


def test_an_input_past_the_string_forms_bound_is_null_and_says_so(monkeypatch) -> None:
    monkeypatch.setattr(chat_utils, "_MAX_TOOL_FIELD", 100)
    fits = {"c": "x" * (100 - len(json.dumps({"c": ""})))}
    assert _input(fits) == fits
    shown, size = shown_facts(ToolCallFacts(raw_input={"c": fits["c"] + "x"}))
    assert (shown, size) == ({"input": None, "input_truncated": True}, {})


def test_edits_share_the_bound_and_one_past_it_keeps_its_path(monkeypatch) -> None:
    monkeypatch.setattr(chat_persistence, "_ENTRY_MAX_CACHEABLE_BYTES", 200)
    facts = ToolCallFacts(diffs=(("a", None, "new"), ("b", "o" * 150, "n" * 150), ("c", "1", "2")))
    shown, _ = shown_facts(facts)
    assert shown["diffs"] == [
        {"path": "a", "old_text": None, "new_text": "new"},
        {"path": "b", "old_text": None, "new_text": None},
        {"path": "c", "old_text": "1", "new_text": "2"},
    ]


def test_a_path_has_the_parsers_own_bound() -> None:
    from kiro_crew.acp._dispatch_parts.tool_call_provenance import TOOL_CALL_CACHE_MAX_PATH_CHARS

    assert crew_tool_data.MAX_PATH_CHARS == TOOL_CALL_CACHE_MAX_PATH_CHARS


def test_only_the_locations_that_do_not_fit_are_left_out(monkeypatch) -> None:
    long, fits = ("p" * (crew_tool_data.MAX_PATH_CHARS + 1), 1), {"path": "p" * 40, "line": 1}
    monkeypatch.setattr(chat_persistence, "_ENTRY_MAX_CACHEABLE_BYTES", 100)
    for places, want in (
        ([("p" * 40, 1)], ([fits], False)),
        ([], ([], False)),
        ([("p" * 40, 1)] * 5, ([fits], True)),
        ([long, ("p" * 40, 1)], ([fits], True)),
        ([long], (None, True)),
    ):
        shown, _ = shown_facts(ToolCallFacts(locations=tuple(places)))
        assert (shown["locations"], shown["locations_truncated"]) == want


def test_edits_say_when_any_of_them_is_left_out() -> None:
    new_file, long = ("a", None, "x"), "p" * (crew_tool_data.MAX_PATH_CHARS + 1)
    many = (new_file,) * (crew_tool_data.MAX_ENTRIES + 1)
    for edits, count, cut in (
        ((new_file,), 1, False),
        ((new_file, (long, None, "x")), 2, True),
        (many[1:], crew_tool_data.MAX_ENTRIES, False),
        (many, crew_tool_data.MAX_ENTRIES, True),
    ):
        shown, _ = shown_facts(ToolCallFacts(diffs=edits))
        assert (len(shown["diffs"]), shown["diffs_truncated"]) == (count, cut)
        assert shown["diffs"][0] == {"path": "a", "old_text": None, "new_text": "x"}


def test_edits_locations_and_words_are_redacted() -> None:
    facts = ToolCallFacts(
        kind=TOKEN,
        diffs=((f"/x/{TOKEN}", TOKEN, TOKEN),),
        locations=((f"/y/{TOKEN}", 4),),
    )
    shown, _ = shown_facts(facts)
    assert TOKEN not in json.dumps(shown)
    assert [place["line"] for place in shown["locations"]] == [4]
    assert crew_tool_data.stop_word(TOKEN) != TOKEN
    assert crew_tool_data.stop_word("") is None
    assert [crew_tool_data.stop_word("x" * n) for n in (64, 65)] == ["x" * 64, "x" * 63 + "\u2026"]


def test_a_field_the_frame_left_out_is_not_in_the_answer() -> None:
    assert shown_facts(ToolCallFacts()) == ({}, {})
    # Nothing is left out of what was never given; of a call nothing is held of, none can say.
    unsaid = {**NULLS, **dict.fromkeys(crew_tool_data.FLAGS, False)}
    assert crew_tool_data.fields({"kind": "read"}) == {**unsaid, "kind": "read"}
    assert crew_tool_data.fields(None) == NULLS


def test_a_status_with_no_acp_name_takes_the_earlier_one_away() -> None:
    shown, _ = shown_facts(ToolCallFacts(status=""))
    assert crew_tool_data.merged({"status": "in_progress"}, shown)["status"] is None


def test_an_empty_input_repeated_later_keeps_the_real_one() -> None:
    held = {"input": {"a": 1}, "input_truncated": False}
    assert crew_tool_data.merged(held, {"input": {}, "input_truncated": False}) == held
    too_large = {"input": None, "input_truncated": True}
    assert crew_tool_data.merged(too_large, {"input": {}, "input_truncated": False}) == too_large


@pytest.mark.parametrize(
    "row", [None, "text", [], {"status": "exploded"}, {"status": 1}, {"kind": ["read"]}, {}]
)
def test_a_row_of_another_shape_gives_nulls(row: Any) -> None:
    assert crew_tool_data.saved_fields(row) == {name: None for name in FIELDS}


def test_a_row_edited_on_disk_is_redacted_again_and_gives_only_what_a_row_keeps() -> None:
    row = {"kind": TOKEN, "status": "failed", "input": {"a": 1}, "output_bytes": 3, "more": TOKEN}
    shown = crew_tool_data.saved_fields({**row, "diffs": [], "locations": []})
    assert TOKEN not in json.dumps(shown) and "REDACTED" in shown["kind"]
    assert shown == {**{name: None for name in FIELDS}, "kind": shown["kind"], "status": "failed"}


@pytest.mark.parametrize(
    ("kind", "kept"),
    [
        ("k" * 64, "k" * 64),
        ("\u00e9" * 12, "\u00e9" * 12),
        ("\u00e9" * 13, "\u00e9" * 11 + "\u2026"),
        ("\U0001f600" * 64, "\U0001f600" * 5 + "\u2026"),
    ],
)
def test_what_a_row_keeps_takes_at_most_its_bound_in_the_file(kind: str, kept: str) -> None:
    long = {"input": {"a": "x" * 9000}, "input_truncated": False, "output_bytes": 7}
    saved = crew_tool_data.to_save({"kind": kind, "status": "in_progress", **long})
    assert saved == {"kind": kept, "status": "in_progress"}
    row = {"meta": {"mid": "m"}}
    grown = {"meta": {"mid": "m", crew_tool_data.META_KEY: saved}}
    assert len(json.dumps(grown)) - len(json.dumps(row)) <= crew_tool_data.MAX_SAVED_BYTES == 128
    assert crew_tool_data.saved_fields(saved)["kind"] == kept
    assert crew_tool_data.to_save({**long, "kind": None, "status": None}) == {}


def test_the_saved_value_is_taken_out_of_a_rows_meta() -> None:
    meta = {"tool_call_id": "c", crew_tool_data.META_KEY: {"kind": "read"}}
    assert crew_tool_data.without_tool_data(meta) == {"tool_call_id": "c"}
    assert crew_tool_data.META_KEY in meta
    row, plain = {"role": "tool", "meta": meta}, {"role": "user", "content": "hi"}
    assert crew_tool_data.rows_without_tool_data([row, plain, "odd"]) == [
        {"role": "tool", "meta": {"tool_call_id": "c"}},
        plain,
        "odd",
    ]
    assert row["meta"] is meta


def test_a_transcript_line_is_given_without_the_saved_value() -> None:
    line = json.dumps({"meta": {crew_tool_data.META_KEY: {"kind": "read"}, "a": 1}}) + "\n"
    assert json.loads(crew_tool_data.line_without_tool_data(line)) == {"meta": {"a": 1}}
    assert crew_tool_data.line_without_tool_data('{"a": 1}\n') == '{"a": 1}\n'
    assert crew_tool_data.line_without_tool_data(line[:-4]) == '{"meta": {"a": '
    assert crew_tool_data.line_without_tool_data(line[:30]) == '{"meta": {'
    # The rest of the line stays as it is, wherever the value sits, damage too.
    saved = f'"{crew_tool_data.META_KEY}": ' + json.dumps({"kind": "a}, b", "status": "failed"})
    for held, left in ((saved, ""), (f'"a": 1, {saved}', '"a": 1'), (f'{saved}, "a": 1', '"a": 1')):
        assert (
            crew_tool_data.line_without_tool_data(f'{{"x": "\udcff", "meta": {{{held}}}}}')
            == f'{{"x": "\udcff", "meta": {{{left}}}}}'
        )
    odd = json.dumps({"meta": {crew_tool_data.META_KEY: {"kind": 'a"}\\'}, "output": "x"}})
    assert crew_tool_data.line_without_tool_data(odd[:-3]) == '{"meta": {"output": "x'


# ── the whole is scanned before a part is left out ───────────────────────────


def _no_key_line(value: Any) -> bool:
    return not any(line in json.dumps(value) for line in KEY_BODY)


@pytest.fixture
def small(monkeypatch) -> None:
    """The bound of the edits and of the locations, small enough to pass in a test."""
    monkeypatch.setattr(chat_persistence, "_ENTRY_MAX_CACHEABLE_BYTES", 2000)


def _edits(*edits: Any) -> Any:
    shown, _ = shown_facts(ToolCallFacts(diffs=edits))
    return shown["diffs"]


@pytest.mark.parametrize("where", ["later-text", "later-path"])
def test_a_dropped_edit_that_opens_a_key_leaves_no_line_of_it(small, where: str) -> None:
    lines = [("k", None, x) if where == "later-text" else (x, None, "1") for x in KEY_BODY]
    shown = _edits(("k", None, KEY_BEGIN + "\n" + "x " * 2000), *lines, ("k", None, KEY_END))
    assert _no_key_line(shown)
    assert (shown[0]["path"], shown[0]["new_text"]) == ("k", DROPPED)


def test_a_key_opened_in_a_path_too_long_to_show_leaves_no_line_of_it() -> None:
    long = "p/" * crew_tool_data.MAX_PATH_CHARS + KEY_BEGIN
    assert _no_key_line(_edits((long, None, "1"), *((line, None, "1") for line in KEY_BODY)))
    places = tuple((line, 1) for line in (long, *KEY_BODY, KEY_END))
    shown, _ = shown_facts(ToolCallFacts(locations=places))
    assert _no_key_line(shown["locations"])
    too_long = (("a", 1), ("p" * (crew_tool_data.MAX_PATH_CHARS + 1), 1))
    shown, _ = shown_facts(ToolCallFacts(locations=too_long))
    assert shown == {"locations": [{"path": "a", "line": 1}], "locations_truncated": True}


def test_a_key_that_goes_on_past_the_most_entries_leaves_no_line_of_it() -> None:
    count = crew_tool_data.MAX_ENTRIES
    for texts in (["x"] * count, [*["x"] * (count - 6), KEY_BEGIN, *KEY_BODY, KEY_END]):
        edits = tuple(("k", None, text) for text in texts)
        places = tuple((text, 1) for text in texts)
        shown, size = shown_facts(ToolCallFacts(diffs=edits, locations=places))
        assert _no_key_line(shown) and set(size) == {"diffs", "locations"}
        assert len(shown["diffs"]) == len(shown["locations"]) == count
        cut = len(texts) > count
        assert (shown["diffs_truncated"], shown["locations_truncated"]) == (cut, cut)


@pytest.mark.parametrize("paths", [["a", "b"], KEY_BODY])
def test_edits_too_large_to_scan_show_their_paths_only_when_they_are_safe(paths) -> None:
    big = "x" * crew_tool_data.max_bytes()
    plain = _edits(*((path, None, big) for path in ["a", "b"]))
    assert plain == [{"path": p, "old_text": None, "new_text": None} for p in "ab"]
    shown = _edits(("k", None, KEY_BEGIN + big), *((path, None, "1") for path in paths))
    assert shown == [{"path": None, "old_text": None, "new_text": None}] * (len(paths) + 1)


def test_a_key_block_of_another_format_hides_the_paths_too() -> None:
    block = f"-----BEGIN PGP {'PRIVATE'} KEY BLOCK-----" + "x" * crew_tool_data.max_bytes()
    assert _no_key_line(_edits(("k", None, block), *((line, None, "1") for line in KEY_BODY)))


@pytest.mark.parametrize("mark", ["[REDACTED\n", "[redacted: x "])
def test_an_unclosed_mark_ends_at_the_next_one(mark: str) -> None:
    # So a text full of them is read once, not again from each to the end.
    text = mark * 50
    assert _input({"content": text}) == {"content": text}
    assert crew_tool_data._MARK.sub("", f"{mark}[REDACTED: x] b") == f"{mark} b"


def _nested(depth: int, fill: int) -> dict[str, Any]:
    value: Any = {
        "b": "word " * (fill // 5),
        "a": KEY_BEGIN + KEY_BODY[0],
        "c": KEY_END,
    }
    for _ in range(depth):
        value = {"in": value}
    return value


@pytest.mark.parametrize(("depth", "fill"), [(1, 100), (28, 100), (1, 200_000), (28, 200_000)])
def test_a_deep_value_is_not_scanned_again_at_every_level(
    depth: int, fill: int, monkeypatch
) -> None:
    value, scanned = _nested(depth, fill), []
    real = crew_tool_data.scan
    monkeypatch.setattr(
        crew_tool_data, "scan", lambda text: scanned.append(len(text)) or real(text)
    )
    shown = crew_tool_data.redacted_input(value)
    assert KEY_BODY[0] not in json.dumps(shown)
    size = len(json.dumps(value, indent=2))
    bound = max(crew_tool_data.SETTLE_TIMES * size, crew_tool_data.SETTLE_CHARS)
    # The whole, each value and a value beside its key are scanned too.
    assert sum(scanned) <= bound + 4 * size


def test_many_names_redacted_to_one_keep_every_value() -> None:
    value = {github_classic(seed=1000 + n): n for n in range(40)}
    shown = _input(value)
    assert len(value) > 20 and list(shown.values()) == list(value.values())
    name = next(iter(shown))
    assert list(shown) == [name, *(f"{name} ({n})" for n in range(2, len(value) + 1))]


def test_a_word_too_long_to_be_one_is_not_scanned(monkeypatch) -> None:
    monkeypatch.setattr(crew_tool_data, "scan", lambda text: pytest.fail("scanned"))
    assert crew_tool_data.stop_word("x" * 5000) == DROPPED


def test_edits_and_paths_too_many_to_scan_say_so() -> None:
    edits = tuple((TOKEN, None, "1") for _ in range(crew_tool_data.MAX_VALUES))
    shown, _ = shown_facts(ToolCallFacts(diffs=edits))
    empty = {"path": None, "old_text": None, "new_text": None}
    assert shown == {"diffs": [empty] * crew_tool_data.MAX_ENTRIES, "diffs_truncated": True}
    places, size = shown_facts(ToolCallFacts(locations=((TOKEN, 1),) * crew_tool_data.MAX_VALUES))
    assert (places, size) == ({"locations": None, "locations_truncated": True}, {})


def test_a_key_opened_deeper_than_the_bound_leaves_no_line_of_it() -> None:
    deep: Any = KEY_BEGIN
    for _ in range(40):
        deep = {"k": deep}
    shown, _ = shown_facts(ToolCallFacts(raw_input={"a": deep, "b": KEY_BODY, "c": KEY_END}))
    assert shown == {"input": None, "input_truncated": True}


def test_each_name_of_an_input_counts() -> None:
    # The object itself, then a name and a value for each.
    fits = {f"k{n}": n for n in range((crew_tool_data.MAX_VALUES - 1) // 2)}
    assert _input(fits) == fits
    shown, _ = shown_facts(ToolCallFacts(raw_input={**fits, "more": 1}))
    assert shown == {"input": None, "input_truncated": True}


def test_with_no_room_an_empty_value_still_takes_the_held_one_away() -> None:
    empty, sizes = shown_facts(ToolCallFacts(raw_input={}, diffs=(), locations=()))
    assert (empty["input"], empty["diffs"], empty["locations"]) == ({}, [], [])
    assert crew_tool_data.fitted(empty, sizes, 0) == (empty, 0)


def test_only_a_part_that_does_not_fit_is_left_out_the_smallest_first() -> None:
    facts = ToolCallFacts(
        raw_input={"a": "x" * 900}, diffs=(("a.py", "o" * 300, "n"),), locations=(("a.py", 7),)
    )
    patch, sizes = shown_facts(facts)
    paths = [{"path": "a.py", "old_text": None, "new_text": None}]
    all_of_it = sum(sizes.values())
    left = {"input": None, "input_truncated": True}
    for room, changed in (
        (all_of_it, {}),
        (all_of_it - 1, left),
        (sizes["locations"] + _size(paths), {**left, "diffs": paths, "diffs_truncated": True}),
        (sizes["locations"], {**left, "diffs": None, "diffs_truncated": True}),
    ):
        shown, used = crew_tool_data.fitted(patch, sizes, room)
        assert shown == {**patch, **changed} and used <= room
        assert used == sum(_size(shown[name]) for name in crew_tool_data.LONG if shown[name])


# ── an approval's options ────────────────────────────────────────────────────

LIMIT = crew_tool_data.MAX_OPTIONS_BYTES


def _option(kind: str | None, label: str | None = "x", id: str | None = "i") -> dict[str, Any]:
    return {"id": id, "kind": kind, "label": label}


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode())


def test_options_that_fit_are_given_whole() -> None:
    options = [_option("allow_once"), _option(None, None), _option("odd"), _option("reject_once")]
    assert shown_options(options) == (options, False)
    assert shown_options([]) == shown_options(None) == (None, False)


def test_past_the_bound_long_labels_go_first_and_the_pairs_last() -> None:
    options = [
        _option("allow_always", "s" * 3000),
        _option("allow_once", "a" * 6000, "yes"),
        _option("odd", "o" * 8000),
        _option("reject_once", "short", "no"),
        _option("reject_always", "short"),
    ]
    shown, cut = shown_options(options)
    assert cut is True and shown is not None and _size(shown) <= LIMIT
    assert [o["label"] for o in shown] == ["s" * 3000, "a" * 6000, None, "short", "short"]
    options[1]["label"], options[3]["label"] = "a" * 12_001, "b" * 12_000
    shown, cut = shown_options(options)
    # Of the pair too the longest goes first, and only as many as it takes.
    assert cut is True and shown is not None
    assert [o["label"] for o in shown] == [None, None, None, "b" * 12_000, None]
    assert [o["id"] for o in shown] == ["i", "yes", "i", "no", "i"]


def test_past_the_bound_options_go_from_the_end_and_the_pair_stays() -> None:
    many = [_option("odd", None, f"{n:0100}") for n in range(300)]
    options = [*many, _option("reject_once", "No", "no"), _option("allow_once", "Yes", "yes")]
    shown, cut = shown_options(options)
    assert cut is True and shown is not None and LIMIT - 200 < _size(shown) <= LIMIT
    # A label as short as the null in its place stays.
    kept = [_option("reject_once", "No", "no"), _option("allow_once", None, "yes")]
    assert shown == [*many[: len(shown) - 2], *kept]


def test_an_answer_past_the_most_entries_is_kept() -> None:
    options = [_option("odd", None, "") for _ in range(1024)] + [_option("allow_once", None, "yes")]
    shown, cut = shown_options(options)
    assert cut is True and shown is not None and shown[-1] == options[-1]
    assert _size(shown) <= LIMIT


def test_the_pair_fits_whatever_its_ids_are() -> None:
    options = [_option("allow_once", "y", "a" * 20_000), _option("reject_once", "n", "b" * 9_000)]
    shown, cut = shown_options(options)
    assert cut is True
    assert shown == [_option("allow_once", "y", None), _option("reject_once", "n", "b" * 9_000)]


def test_a_label_is_not_read_for_a_kind() -> None:
    options = [_option(None, "Allow", "a" * 20_000), _option("odd", "Reject", "b" * 20_000)]
    assert shown_options(options) == (None, True)


@pytest.mark.parametrize("why", ["bytes", "count"])
def test_options_too_large_to_scan_give_only_the_kinds_that_answer(why: str) -> None:
    more = [_option("odd", TOKEN)] * 2000 if why == "count" else [_option("odd", "x" * 1_000_001)]
    options = [_option(TOKEN, TOKEN), _option("allow_always", TOKEN, TOKEN), *more]
    options += [_option("reject_once", TOKEN, TOKEN), _option("allow_once", TOKEN, TOKEN)]
    want = [_option("reject_once", None, None), _option("allow_once", None, None)]
    assert shown_options(options) == (want, True)


def test_a_key_split_over_options_leaves_no_line_of_it() -> None:
    long = _option("odd", "x" * 20_000 + KEY_BEGIN)
    options = [long, *(_option("odd", line) for line in KEY_BODY), _option("allow_once", KEY_END)]
    shown, _ = shown_options(options)
    assert shown and _no_key_line(shown)
    assert shown[-1]["kind"] == "allow_once"
