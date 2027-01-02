"""With the fabric on, a text the credential search found nothing in is not searched again.

``security.clean_text_fabric`` answers in front of the search in
``redaction._credential_redaction_plan``, so every redactor gains and every answer has to be
the one a search would give now: for the whole text, and for all else its verdict turns on.
Each part of the digest and each scope nothing is kept in has a text here whose answer turns
on it, and :func:`test_every_answer_is_the_one_a_search_gives` asks several thousand texts
three times each while all of it changes between the asks.
"""

from __future__ import annotations

import ast
import asyncio
import contextvars
import importlib
import logging
import random
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, NamedTuple

import pytest
from redaction_clean_text_corpus import APPROVE, OTHER, corpus
from redaction_structured_cases import secret_cases

from kiro_crew import atomic_write, edition_locks, redaction_seams, sel
from kiro_crew.dashboard import display_battery
from kiro_crew.platform import context
from kiro_crew.security import redact, redaction, redaction_switch
from kiro_crew.security.redaction_structured import compat, headers, known_key, readings
from kiro_crew.testing import synthetic_credentials as synthetic

MEMORY = "kiro_crew.security.clean_text_fabric"
V = synthetic.synth(24, seed=9)
TEXT = "Open the session list of the gateway and read the third row."
PLANTED = f"{TEXT} password={V}"
#: Clean only while the companion's prefix is approved, and only while a value is deferred.
LINK = f"Approve here: {APPROVE}?token={V} and reply."
AWAY = f"see {OTHER}?token={V}"
#: A credential only once its JSON string is decoded.
DECODED = '{"a": "pass\\u0077ord=' + V + '"}'

ASKERS: dict[str, Callable[[str], str]] = {
    "redact": redact,
    "credentials": lambda text: redaction.redact_credentials(text)[0],
    "records": lambda text: redaction.redact_credentials_with_records(text)[0],
    "spans": lambda text: redaction.redact_credentials_and_spans(text, [], "")[0],
    "audit": lambda text: sel._redact_text(text),
}


def ask(text: str, **how: Any) -> str:
    return redaction.redact_credentials(text, **how)[0]


def inside(scope: contextvars.ContextVar, value: object, text: str) -> str:
    outside = scope.get()
    scope.set(value)
    try:
        return ask(text)
    finally:
        scope.set(outside)


@pytest.fixture(autouse=True)
def no_log_line_is_searched(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a test's own texts reach the search: a dashboard built earlier in this process
    leaves its live log handler behind, and that one redacts every line logged."""
    _floor_monkeypatch.setattr(logging.getLogger("kiro_crew"), "handlers", [])


@pytest.fixture
def memory(runtime_fabric_on: None) -> ModuleType:
    """The memory, with the rule table loaded as it is in a gateway that has redacted once."""
    compat._load()
    return importlib.import_module(MEMORY)


@pytest.fixture
def searched(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every text the rule table reads from here on."""
    compat._load()
    real, texts = compat.credential_plan, []

    def counted(text: str, *args: object) -> object:
        texts.append(text)
        return real(text, *args)

    monkeypatch.setattr(compat, "credential_plan", counted)
    return texts


@pytest.fixture
def companion(monkeypatch: pytest.MonkeyPatch) -> list[Callable[[], tuple[str, ...]]]:
    """The installed companion's prefix source, in its one element."""
    source: list[Callable[[], tuple[str, ...]]] = [lambda: ()]
    policy = SimpleNamespace(token_param_exempt_url_prefixes=lambda: source[0]())
    installed = SimpleNamespace(credentials=policy)
    monkeypatch.setattr(context, "installed_context", lambda: installed)
    return source


def held(memory: ModuleType) -> set[bytes]:
    return memory._young | memory._old


# -- What it does


def test_a_text_that_held_nothing_is_searched_once_whoever_asks(memory, searched) -> None:
    assert {name: asker(TEXT) for name, asker in ASKERS.items()} == dict.fromkeys(ASKERS, TEXT)
    assert searched == [TEXT]


def test_with_the_fabric_off_every_ask_searches_and_loads_no_memory(
    runtime_fabric_off, searched, monkeypatch
) -> None:
    monkeypatch.setitem(sys.modules, MEMORY, None)  # an import of it raises
    assert {name: asker(TEXT) for name, asker in ASKERS.items()} == dict.fromkeys(ASKERS, TEXT)
    assert searched == [TEXT] * len(ASKERS)


def test_a_text_that_holds_a_credential_is_searched_each_time_and_not_held(
    memory, searched
) -> None:
    for name, text, *_ in secret_cases():
        first = redaction.redact_credentials_with_records(text)
        assert first[0] != text, name
        searched.clear()
        assert redaction.redact_credentials_with_records(text) == first, name
        assert text in searched, name
    assert held(memory) == set()


def test_an_answer_is_the_callers_to_change(memory) -> None:
    for _ in range(3):
        spans, warnings, rules = redaction._credential_redaction_plan(TEXT)
        assert (spans, warnings, rules) == ([], [], {})
        spans.append((0, 1, "x"))
        warnings.append("x")
        rules[0] = ("x", "")


def test_what_is_no_plain_text_is_searched(memory, searched) -> None:
    class Text(str):
        pass

    for _ in range(2):
        assert ask(Text(TEXT)) == TEXT
        assert redaction._credential_redaction_plan(None)[1]  # type: ignore[arg-type]
    assert searched == [TEXT, None] * 2
    assert held(memory) == set()


# -- What the digest covers


@pytest.mark.parametrize("at", ("head", "middle", "tail"))
@pytest.mark.parametrize("size", (60, 2_046, 2_047, 2_048, 4_094, 4_095, 9_000))
def test_every_character_of_the_text_counts(memory, size, at) -> None:
    clean = ("a plain line of words\n" * (size // 22 + 1))[:size]
    secret = f" password={V} "
    start = {"head": 0, "middle": (size - len(secret)) // 2, "tail": size - len(secret)}[at]
    planted = clean[:start] + secret + clean[start + len(secret) :]
    assert len(planted) == len(clean)
    assert ask(clean) == clean
    assert ask(planted) != planted


def test_a_text_one_character_away_is_another_text(memory, searched) -> None:
    """A blank, a line end, a letter's case or width, a mark no reader sees: one of them
    alone can make a credential of what was none."""
    ask(TEXT)
    for at in (0, TEXT.index(" "), len(TEXT)):
        for mark in (*" \n\t\r\x07\u200b\ud800.12Oo\uff2f\u00e9", "e\u0301"):
            text = TEXT[:at] + mark + TEXT[at:]
            searched.clear()
            ask(text)
            assert text in searched, ascii(text)


def test_the_companion_prefixes_in_force_count(memory, companion) -> None:
    for prefixes, kept in (((APPROVE,), True), ((), False), ((APPROVE,), True), ((OTHER,), False)):
        companion[0] = lambda prefixes=prefixes: prefixes
        assert (ask(LINK) == LINK) is kept, prefixes


def test_a_callers_snapshot_of_the_prefixes_counts(memory, companion) -> None:
    companion[0] = lambda: (APPROVE,)
    assert ask(LINK, token_param_prefixes=()) != LINK
    assert ask(LINK) == LINK
    companion[0] = lambda: ()
    assert ask(LINK, token_param_prefixes=(APPROVE,)) == LINK
    assert ask(LINK) != LINK


def test_the_search_runs_under_the_prefixes_the_digest_names(memory, companion) -> None:
    reads = iter([(), (APPROVE,), ()])
    companion[0] = lambda: next(reads)
    assert ask(LINK) != LINK  # the set the first read gave, not a later one
    companion[0] = lambda: ()
    assert ask(LINK) != LINK


def test_a_value_left_to_a_later_run_is_not_a_clean_one(memory) -> None:
    approved = {"token_param_prefixes": (APPROVE,)}
    assert ask(AWAY, defer_token_param=True, **approved) == AWAY
    assert ask(AWAY, **approved) != AWAY


def test_how_this_thread_reads_a_long_text_counts(memory, monkeypatch) -> None:
    monkeypatch.setattr(redaction, "_DECODED_TEXT_MAX", 8)

    async def on_a_loop() -> str:
        return ask(DECODED)

    for _ in range(2):
        assert asyncio.run(on_a_loop()) == DECODED  # read as written there
        assert ask(DECODED) != DECODED


def test_the_digests_are_salted(memory, monkeypatch) -> None:
    ask(TEXT)
    first = held(memory)
    memory._young.clear()
    monkeypatch.setattr(memory, "_KEYS", ("a" * 32, "b" * 32))
    ask(TEXT)
    assert len(first) == len(held(memory)) == 1
    assert not first & held(memory)
    for digest in first | held(memory):
        assert digest >> 64 != digest & memory._HALF, "the two halves are two hashes"


def test_texts_of_the_same_bytes_have_two_digests(memory) -> None:
    """The interpreter hashes the bytes a text is held in, and those of two Latin letters are
    those of one wider character."""
    letters = "ab"
    wide = letters.encode().decode(f"utf-16-{sys.byteorder[0]}e")
    assert hash(letters) == hash(wide) and letters != wide
    assert memory._digest(letters) != memory._digest(wide)


# -- Where nothing is looked up or kept

#: A value each scope takes inside, for a text it does not read otherwise.
SCOPES: dict[contextvars.ContextVar, object] = {
    redaction._TOKEN_PARAM_EXEMPT_SUSPENDED: True,
    compat._LOOK_BEHIND: ("before it", "another window", 0, "", ""),
    headers.RAW_OFFSETS: ("another window", int),
    headers._WRITTEN: ("another window", ""),
    known_key.ESCAPED_QUOTES: True,
    readings.JSON_READING: False,
}


@pytest.mark.parametrize("scope", SCOPES, ids=lambda scope: scope.name)
def test_inside_a_scope_nothing_is_looked_up_or_kept(memory, searched, scope) -> None:
    ask(TEXT)
    before = held(memory)
    for text in (TEXT, "another line of words"):
        searched.clear()
        assert inside(scope, SCOPES[scope], text) == text
        assert text in searched
    assert held(memory) == before


#: A text each scope reads otherwise: clean on one side of it and a credential on the other.
TURNS: dict[str, tuple[contextvars.ContextVar, object, str]] = {
    "window": (compat._LOOK_BEHIND, ("password=", V, 0, "", ""), V),
    "suspended": (redaction._TOKEN_PARAM_EXEMPT_SUSPENDED, True, LINK),
    "quotes": (known_key.ESCAPED_QUOTES, True, f"DB_PASSWORD='ab'\\''{V}'"),
    "as-written": (readings.JSON_READING, False, DECODED),
}


@pytest.mark.parametrize("name", TURNS)
@pytest.mark.parametrize("first", ("outside", "inside"))
def test_a_scopes_answer_stays_in_it(memory, companion, monkeypatch, name, first) -> None:
    companion[0] = lambda: (APPROVE,)
    scope, value, text = TURNS[name]
    asks = {"outside": lambda: ask(text), "inside": lambda: inside(scope, value, text)}
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    want = {side: asked() for side, asked in asks.items()}
    assert sorted(answer == text for answer in want.values()) == [False, True]
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    for side in sorted(asks, key=lambda side: side != first) * 2:
        assert asks[side]() == want[side], side


def test_a_pass_that_stood_down_leaves_no_verdict(memory, searched) -> None:
    with redaction_switch.owner_view():
        assert ask(PLANTED) == PLANTED
    assert (searched, held(memory)) == ([], set())
    assert ask(PLANTED) != PLANTED


def test_a_setting_turned_off_under_a_search_leaves_no_verdict(memory, companion) -> None:
    redaction_seams.publish(True)
    with redaction_seams.output_seam(redaction_seams.CHAT):
        redaction_seams.publish(False)
        # The prefixes are read after the plan has seen redaction on.
        companion[0] = lambda: redaction_seams.publish(True) or ()
        ask(PLANTED)
    companion[0] = lambda: ()
    assert ask(PLANTED) != PLANTED


def test_a_rule_table_that_failed_still_answers_closed(memory, monkeypatch) -> None:
    assert ask(TEXT) == TEXT
    monkeypatch.setattr(compat, "_LOAD_FAILED", True)
    assert ask(TEXT) == redaction.REDACTION_UNAVAILABLE_TAG


def test_until_the_rule_table_has_loaded_the_plan_answers_as_main(
    runtime_fabric_on, monkeypatch
) -> None:
    def broken() -> None:
        raise ValueError("a bad row")

    monkeypatch.setattr(compat, "_LOADED", False)
    monkeypatch.setattr(compat, "_load", broken)
    monkeypatch.setitem(sys.modules, MEMORY, None)  # an import of it raises
    assert ask(TEXT) == redaction.REDACTION_UNAVAILABLE_TAG


def test_all_a_verdict_turns_on_is_in_the_digest_or_a_scope(memory) -> None:
    """A rule source that gains a scope, a process-wide flag or an environment variable
    turns this red: decide here whether the digest must cover it."""
    scopes, flags, environment = set(), set(), set()
    package = Path(edition_locks.__file__).parent
    for source in (rel for rel in display_battery.RULE_SOURCES if rel.endswith(".py")):
        name = source[: -len(".py")].replace("/", ".").removesuffix(".__init__")
        values = vars(importlib.import_module(f"kiro_crew.{name}")).values()
        scopes |= {value for value in values if isinstance(value, contextvars.ContextVar)}
        for node in ast.walk(ast.parse((package / source).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Global):
                flags |= set(node.names)
            elif isinstance(node, ast.Attribute) and node.attr in ("environ", "getenv"):
                environment.add(source)
    # These three say whether the plan stands down, which it decides before it asks.
    setting = {redaction_switch._ALWAYS_SCAN, redaction_switch._OWNER_VIEW_BYPASS}
    setting.add(redaction_seams._IN_SEAM)
    assert scopes == setting | set(SCOPES)
    assert {scope for scope, _ in memory._SCOPES} == set(SCOPES) | {memory._SEARCHING}
    for scope, outside in memory._SCOPES:
        assert contextvars.Context().run(scope.get) is outside, scope.name
    # The setting's two, and the table's: loaded once, and a failed load answers closed.
    assert flags == {"_redaction_off", "_generation", "_LOADED", "_LOAD_FAILED"}
    # The matcher of the gates that refuse a request; the plan does not read it.
    assert environment == {"security/redaction_patterns.py"}


# -- Its bound, and its threads


def test_it_holds_no_more_than_its_bound(memory, monkeypatch) -> None:
    assert memory.MAX_ENTRIES * memory.ENTRY_BYTES <= memory.MEMORY_BYTES
    most = 0
    for number in range(memory.MAX_ENTRIES * 3 // 2 - 1):
        memory._keep(number.to_bytes(16, "big"))
        if number % 4_096 == 4_094:
            assert len(memory._young) + len(memory._old) <= memory.MAX_ENTRIES
            size = sys.getsizeof(memory._young) + sys.getsizeof(memory._old)
            most = max(most, size + sum(map(sys.getsizeof, held(memory))))
    assert memory.MEMORY_BYTES // 2 < most <= memory.MEMORY_BYTES


def test_a_text_asked_about_again_outlives_the_ones_that_are_not(
    memory, searched, monkeypatch
) -> None:
    monkeypatch.setattr(memory, "MAX_ENTRIES", 8)
    ask(TEXT)
    for number in range(40):
        ask(f"line {number}")
        ask(TEXT)
        assert len(memory._young) + len(memory._old) <= 8
    assert searched.count(TEXT) == 1
    searched.clear()
    ask("line 0")
    assert searched == ["line 0"]


def test_threads_get_the_answers_one_thread_gets(memory, monkeypatch) -> None:
    monkeypatch.setattr(memory, "MAX_ENTRIES", 32)
    texts = [PLANTED + str(n) if n % 4 == 0 else f"{TEXT} {n}" for n in range(60)]
    want = {text: ask(text) for text in texts}

    def asks(seed: int) -> list[str]:
        order = texts * 5
        random.Random(seed).shuffle(order)
        return [text for text in order if ask(text) != want[text]]

    with ThreadPoolExecutor(8) as pool:
        assert list(pool.map(asks, range(8))) == [[]] * 8
    # A thread between the last look at the size and its own store may add one.
    assert len(memory._young) + len(memory._old) <= 32 + 8


def test_an_answer_at_the_end_of_the_stack_leaves_no_verdict(memory) -> None:
    """A token's JSON read that lacks a frame there answers "no token" for that one call."""

    def under(frames: int) -> str:
        return under(frames - 1) if frames else ask(TEXT)

    kept = []
    for frames in range(sys.getrecursionlimit() - 200, sys.getrecursionlimit()):
        memory._young.clear()
        try:
            clean = under(frames) == TEXT
        except RecursionError:
            break
        if clean:
            kept.append(bool(held(memory)))
    assert kept[0] and not kept[-1]


# -- The audit log


def test_the_audit_logs_own_pattern_runs_on_a_text_known_clean(memory) -> None:
    key_id = "akia" + synthetic.synth(16, alphabet="abcdefghij", seed=4)
    assert ask(key_id) == key_id  # an identifier, which only the audit log masks
    assert held(memory)
    for _ in range(2):
        assert key_id not in sel._redact_text(f"{key_id}")


# -- Side by side


class World(NamedTuple):
    """All that the answer for one text may turn on, besides the text."""

    live: tuple[str, ...]
    snapshot: tuple[str, ...] | None
    defer: bool
    on_a_loop: bool
    setting: str
    scope: contextvars.ContextVar | None
    before: str

    @classmethod
    def drawn(cls, rng: random.Random) -> World:
        """Each part as usual, or one time in six another."""

        def part(usual: Any, *others: Any) -> Any:
            return rng.choice(others) if rng.random() < 1 / 6 else usual

        sets = ((), (OTHER,), (APPROVE, OTHER))
        return cls(
            live=part((APPROVE,), *sets),
            snapshot=part(None, (APPROVE,), *sets),
            defer=part(False, True),
            on_a_loop=part(False, True),
            setting=part("on", "off in the chat", "off in the chat, scanned", "owner's view"),
            scope=part(None, *SCOPES),
            before=rng.choice(("password=", "Authorization: Bearer ", "a word ")),
        )

    def plan(self, text: str) -> object:
        """The plan for *text* in this world; the caller patches in what is no scope."""
        with ExitStack() as scopes:
            if self.setting == "owner's view":
                scopes.enter_context(redaction_switch.owner_view())
            elif self.setting != "on":
                redaction_seams.publish(True)
                scopes.callback(redaction_seams.publish, False)
                scopes.enter_context(redaction_seams.output_seam(redaction_seams.CHAT))
                if self.setting.endswith("scanned"):
                    scopes.enter_context(redaction_switch.always_scan())
            if self.scope is not None:
                inside = SCOPES[self.scope]
                if self.scope is compat._LOOK_BEHIND:
                    inside = (self.before, text, 0, "", "")
                scopes.callback(self.scope.reset, self.scope.set(inside))
            return redaction._credential_redaction_plan(
                text, defer_token_param=self.defer, token_param_prefixes=self.snapshot
            )


def test_every_answer_is_the_one_a_search_gives(memory, companion, searched, monkeypatch) -> None:
    """Each text three times, in random order, each time in a world of its own."""
    rng = random.Random(27)
    world, fabric = [World.drawn(rng)], [False]
    companion[0] = lambda: world[0].live
    monkeypatch.setattr(atomic_write, "on_event_loop", lambda: world[0].on_a_loop)
    monkeypatch.setattr(redaction, "_DECODED_TEXT_MAX", 120)
    monkeypatch.setattr(edition_locks, "runtime_fabric_on", lambda document=None: fabric[0])

    texts = corpus()
    asks = texts * 3
    rng.shuffle(asks)
    spared, answers = 0, {text: set() for text in texts}
    for text in asks:
        world[0], fabric[0] = World.drawn(rng), False
        searched.clear()
        want = world[0].plan(text)
        searches, fabric[0] = len(searched), True
        searched.clear()
        assert world[0].plan(text) == want, (text, world[0])
        spared += searches > 0 and not searched
        answers[text].add(bool(want[0]))
    # Not vacuous: thousands of answers came without a search, and hundreds of texts held
    # a credential in one world and none in another.
    assert len(texts) > 4_000
    assert spared > 1_500, spared
    assert sum(len(seen) == 2 for seen in answers.values()) > 300
