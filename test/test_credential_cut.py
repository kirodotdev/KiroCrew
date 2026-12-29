"""A cut of text a decision request sends keeps no part of a credential.

``credential_cut`` places each cut by the spans the gate's own detector finds, so these
tests take their credentials from that detector's corpus and ask the gate about what is
kept: at every place, the kept text holds no part of a credential, or the gate refuses it.
"""

from __future__ import annotations

import json
import random
import re
import string

import pytest
from credential_cut_cases import CJK, CUT_CORPUS, spans_of
from redaction_structured_cases import (
    PEM_BEGIN,
    PEM_BEGIN_PLAIN,
    PEM_END_PLAIN,
    aws_key_id,
    aws_secret,
)

from kiro_crew import credential_patterns as cp
from kiro_crew.browser_harness import decide, frames, ops
from kiro_crew.decisions import gate
from kiro_crew.security.redaction_structured.charsets import ALPHABETS, B64URL
from kiro_crew.security.redaction_structured.stream import CONTEXT
from kiro_crew.security.redaction_structured.table import ROWS
from kiro_crew.testing.synthetic_credentials import github_classic

MARK = "\u2026"


def _cut():
    """The module under test, imported per call: this file then loads in a tree without
    it, where ``prove.py`` looks for the assertions that fail."""
    from kiro_crew import credential_cut

    return credential_cut


def cut_head(text: str, limit: int) -> str:
    return _cut().cut_head(text, limit)


def cut_tail(text: str, limit: int) -> str:
    return _cut().cut_tail(text, limit)


#: Each character a probe puts in a key: printable ASCII and what a page holds besides.
PROBES = string.printable + "\u00a0\u00e9\u2026\u3000\u4e2d"

#: A key for each of the gate's own spellings, by the label ``VENDOR_TOKEN_PATTERNS``
#: gives it (``gate._CREDENTIAL_RE`` is the AWS key ID and those).
GATE_KEYS = {
    "aws-key-id": "AKIAIOSFODNN7EXAMPLE",
    "openai-project-key": "sk-proj-" + "a1B2_c3D-e4" * 2,
    "anthropic-key": "sk-ant-" + "a1B2_c3D-e4" * 2,
    "vendor-key": "sk-" + "a1B2c3D4e5" * 3,
    "github-fine-grained-pat": "github_pat_" + "a1B2_c3D4e" * 5,
    "gitlab-pat": "glpat-" + "a1B2_c3D-e4" * 2,
    "npm-token": "npm_" + "a1B2c3D4e5" * 3,
    "pypi-token": "pypi-" + "a1B2_c3D-e4" * 2,
}


#: The characters no cut falls between two of (``credential_cut._inside_run``).
KEY_CHARS = frozenset(string.printable) - frozenset(string.whitespace)


def _in_key(pattern: re.Pattern[str], key: str) -> set[str]:
    """Every character that can stand at a place of *key* inside a match of *pattern*."""
    match = pattern.search(key)
    assert match is not None, key
    found = set()
    for place in range(match.start(), match.end()):
        for probe in PROBES:
            text = key[:place] + probe + key[place + 1 :]
            if any(m.start() <= place < m.end() for m in pattern.finditer(text)):
                found.add(probe)
    return found


def test_the_gates_own_spellings_hold_only_key_characters() -> None:
    fragments = [cp.AWS_KEY_ID] + [fragment for _label, fragment in cp.VENDOR_TOKEN_PATTERNS]
    assert gate._CREDENTIAL_RE.pattern == "|".join(fragments)
    labels = ["aws-key-id"] + [label for label, _fragment in cp.VENDOR_TOKEN_PATTERNS]
    for label, fragment in zip(labels, fragments, strict=True):
        outside = _in_key(re.compile(fragment), GATE_KEYS[label]) - KEY_CHARS
        assert not outside, f"{label} keys can hold {sorted(outside)}: add them to KEY_CHARS"


def test_every_key_format_the_gate_reads_holds_only_key_characters() -> None:
    for row in ROWS:
        if row["detector"] == "jose":
            chars = set(B64URL + ".")
        elif row["detector"] in ("token_format", "key_id_pair"):
            parts = [row, *row.get("body", [])]
            chars = set("".join(row.get("prefixes", [])))
            chars |= {
                c for part in parts if "alphabet" in part for c in ALPHABETS[part["alphabet"]]
            }
            chars |= {c for part in parts for c in "".join(part.get("literal", []))}
        else:
            continue
        assert chars <= KEY_CHARS, f"{row['id']} keys can hold {sorted(chars - KEY_CHARS)}"


def _lets_through(text: str) -> bool:
    """Whether the gate finds nothing in *text*, read as it is written. A request's state
    is rendered as JSON, where a line break before a key is the letters ``\\n``; that
    rendering is the gate's own subject, so the raw text is what these tests ask about."""
    return gate.scrub_reason("", [], unclipped=text) is None


@pytest.mark.parametrize("text", [t for _i, t in CUT_CORPUS], ids=[i for i, _t in CUT_CORPUS])
def test_no_cut_keeps_part_of_a_credential_the_gate_lets_through(text: str) -> None:
    assert spans_of(text), "the detector reads no credential in this case"
    after = "\nthree four five six seven eight nine ten"
    # Alone, at the start of a line, and after a tab. A few texts hold no credential after
    # a tab: the detector reads a diff line's key only at a line's start.
    for whole in (text, "one two\n" + text + after, "one two\t" + text + after):
        spans = spans_of(whole)
        if not spans:
            assert "\t" in whole
            continue
        asked: dict[str, bool] = {}
        for at in range(max(1, spans[0][0] - 3), min(len(whole), spans[-1][1] + 42)):
            head, tail = cut_head(whole, at + 1), cut_tail(whole, len(whole) - at)
            kept = head.removesuffix(MARK) if head != whole else whole
            assert len(head) <= at + 1 and whole.startswith(kept)
            assert len(tail) <= len(whole) - at and whole.endswith(tail)
            if any(start < len(kept) for start, _end in spans):
                assert not asked.setdefault(head, _lets_through(head)), f"head cut at {at}"
            if any(end > len(whole) - len(tail) for _start, end in spans):
                assert not asked.setdefault(tail, _lets_through(tail)), f"tail cut at {at}"


_SECRET, _KEY_ID = aws_secret(), aws_key_id()
_STAPLE = "correct horse battery staple9"

#: ``(id, text, the text the cut falls right after, what a head cut there keeps)``.
HEAD_CASES = (
    (
        "glued-brace",
        f'config {{"password": "{_STAPLE}"}} end',
        f'{_STAPLE}"',
        'config {"password": ',
    ),
    ("flag", f'run --password "{_STAPLE}" now', "horse", "run --password "),
    ("xml", "a <password>two words9 three</password> b", "two words", "a "),
    ("secret-before-its-id", f"key {_SECRET} then id {_KEY_ID} end", "then ", "key "),
    (
        "after-a-stray-quote",
        'a 5" pipe, "password": ".Zq8 $Xv7^Rt2" end',
        "Zq8 ",
        'a 5" pipe, "password": ',
    ),
    (
        "starts-with-a-space",
        'set "password": " Zq8!Lm3 $Xv7^Rt2" end',
        "Zq8!Lm3 ",
        'set "password": "',
    ),
    ("letters-past-ascii", "set password=p\u00e4ssw\u00f6rt1x9 end", "p\u00e4ss", "set "),
    (
        "closing-quote-after-a-colon",
        'fill the "Email:" field, then send it',
        "then ",
        'fill the "Email:" field, then ',
    ),
    (
        "closing-single-quote",
        "Don't use line.split(':') here since it",
        "here ",
        "Don't use line.split(':') here ",
    ),
)


@pytest.mark.parametrize(
    ("text", "after", "kept"), [c[1:] for c in HEAD_CASES], ids=[c[0] for c in HEAD_CASES]
)
def test_a_head_cut_ends_before_a_credential_it_would_part(
    text: str, after: str, kept: str
) -> None:
    at = text.index(after) + len(after)
    assert cut_head(text, at + 1) == kept + MARK
    assert _cut().cut_field(text[:at], text[at:]) == kept + MARK


def test_a_tail_cut_starts_after_a_long_key_and_after_a_value_that_lost_its_label() -> None:
    for prefix, size in (("sk-ant-oat01-", 95), ("sk-ant-sid02-", 118)):
        text = "head words " + prefix + ("a1B2c3D4e5" * 12)[:size] + " tail words"
        for limit in range(12, len(text) - 11):
            assert cut_tail(text, limit) == " tail words"
    text = f'run --password "{_STAPLE}" now'
    assert cut_tail(text, len(text) - text.index("horse")) == " now"
    assert cut_tail(text, len(text) - text.index("correct")) == " now"
    block = PEM_BEGIN_PLAIN + "\n" + ("QUJD" * 16 + "\n") * 40 + PEM_END_PLAIN
    assert cut_tail(block + "\nafter it", 700) == "\n" + PEM_END_PLAIN + "\nafter it"


def test_the_two_rules_run_until_the_cut_stops_moving() -> None:
    """The run rule backs over ``"}`` into the value; the value's span then moves the cut
    to its start, inside the run ``{"password":"``, which the run rule leaves out."""
    text = f'config {{"password":"{_STAPLE}"}}}} end'
    at = text.index("}} end") + 1
    assert cut_head(text, at + 1) == "config " + MARK


def test_a_credential_that_ends_at_the_cut_is_not_kept_short_by_the_marker() -> None:
    """The marker stands where the value's last character was: a scan that reads it as part
    of the value must not count the value as whole."""
    text = "password: Zq8Lm3Xv7\u4e2d\u6587\nnext line"
    ((start, end),) = spans_of(text)
    assert spans_of(text[: end - 1] + MARK) == [(start, end)]
    assert cut_head(text, end) == "password: " + MARK


def test_a_scan_reads_only_the_kept_text_and_the_detectors_own_look_behind(monkeypatch) -> None:
    """Ordinary text is decided from the kept text and a word past it; text that leaves a key
    open is read as far as the detector's own stream looks behind."""
    from kiro_crew.security.redaction_structured import engine

    read = []
    scan = engine.scan
    monkeypatch.setattr(engine, "scan", lambda t, *a, **k: read.append(len(t)) or scan(t, *a, **k))
    assert cut_head("word " * 20_000, 101) == "word " * 20 + MARK
    assert read == [100 + _cut().NEAR]
    read.clear()
    assert cut_head("password: " + _SECRET + " word" * 20_000, 101).startswith("password: ")
    assert max(read) <= 101 + CONTEXT + len(MARK)
    # The pairing window (300) and the longest quoted value (512) are inside it.
    far = f"key {_SECRET} " + "x " * 120 + f"{_KEY_ID} end"
    assert cut_head(far, 60) == "key " + MARK


def test_a_unit_longer_than_the_scan_reads_is_dropped_from_its_start() -> None:
    block = PEM_BEGIN_PLAIN + "\n" + ("QUJD" * 16 + "\n") * 60 + PEM_END_PLAIN
    assert cut_head("my key:\n" + block, 400) == "my key:\n" + MARK
    # A URL password whose "@", which the detector reads it by, stands past the scan.
    text = "db postgres://admin:Ab" + CJK * 400 + "9@db.example.com/x"
    assert len(spans_of(text)) == 1
    assert cut_head(text, 200) == "db " + MARK


def test_a_text_with_many_credentials_costs_a_bounded_number_of_scans(monkeypatch) -> None:
    """Each rescan loses one more credential; past the bound all of them are left out."""
    text = "start\n" + "password: Zq8Lm3Xv7Rt2\n" * 60 + "end"
    spans = spans_of(text)
    assert len(spans) == 60
    scans = []

    def one_lost(value: str):
        scans.append(1)
        found = spans_of(value)
        if len(scans) == 1:
            return found
        return found[1:] if value.endswith("end") else found[:-1]

    monkeypatch.setattr(_cut(), "_spans", one_lost)
    assert cut_head(text, 1000) == "start\npassword: " + MARK
    assert len(scans) == 1 + _cut().MAX_LAPS
    scans.clear()
    assert cut_tail(text, 1000) == "\nend"
    assert len(scans) == 1 + _cut().MAX_LAPS


def test_a_cut_of_text_with_no_credential_keeps_all_that_fits() -> None:
    assert cut_head("short", 5) == cut_tail("short", 5) == "short"
    assert cut_head("short text", 0) == cut_tail("short text", 0) == ""
    assert cut_head("w " * 100, 61) == "w " * 30 + MARK
    assert cut_head("\u4e2d\u6587" * 100, 61) == "\u4e2d\u6587" * 30 + MARK
    assert cut_tail("w " * 100, 60) == "w " * 30
    assert cut_head("see https://example.com/" + "a" * 300, 200) == "see " + MARK


def test_a_text_without_its_credentials_holds_none_and_keeps_the_rest() -> None:
    without = _cut().without_credentials
    for case, text in CUT_CORPUS:
        spans, clean = spans_of(text), without(text)
        first = text[: spans[0][0]]
        assert clean.startswith(without(first) + MARK), case
        outside = "".join(
            text[a:b] for (_s, a), (b, _e) in zip([(0, 0), *spans], [*spans, (len(text), 0)])
        )
        for start, end in spans:
            parts = {text[i : i + 6] for i in range(start, max(start + 1, end - 5))}
            assert not [part for part in parts if part in clean and part not in outside], case
    assert without("a sk-" + "a1B2c3D4e5" * 3 + "-tail b") == f"a {MARK} b"
    assert without("no key here") == "no key here"


def test_a_credential_a_rendering_hides_is_told_from_one_it_shows() -> None:
    hides = _cut().hides
    key = f"docker login -u me -p {github_classic()[4:24]} registry.example.com"
    assert hides(key, f'link "{key}"') and not hides(key, f"link {key}")
    assert not hides("no key here", "anything")
    # One key still read does not speak for the other.
    both = f"{key} {github_classic(seed=7)}"
    assert hides(both, f'link "{both}"') and not hides(both, f"link {both}")


DOCKER = f"docker login -u me -p {github_classic()[4:24]} registry.example.com"


def test_a_key_the_gate_would_not_read_in_a_field_is_replaced() -> None:
    unread = _cut().without_unread_keys
    assert unread(DOCKER) == f"docker login -u me -p {MARK} registry.example.com"
    # A key the gate reads there stays, so the gate refuses the request.
    seen = f"see {github_classic(seed=7)} in the log"
    assert unread(seen) == seen and gate.scrub_reason({"text": seen}, []) is not None
    assert unread(f"{DOCKER}\n{seen}") == f"{unread(DOCKER)}\n{seen}"
    assert unread("no key here") == "no key here"


def test_quotes_around_a_name_are_read_even_where_a_field_is_read_as_written(monkeypatch) -> None:
    """A gate that reads each string of the state itself still reads no command word inside
    ``button "..."``."""
    monkeypatch.setattr(_cut(), "_as_field", lambda text: text)
    assert _cut().without_unread_keys(DOCKER) == DOCKER
    assert MARK in _cut().without_unread_keys(DOCKER, quoted=True)


@pytest.mark.asyncio
async def test_a_name_whose_key_has_spaces_in_quotes_is_read_for_a_request() -> None:
    """Such a key is read in the name as it is, by no reading that breaks its spaces."""
    name = 'docker login -u me -p "Zq8 Lm3$Xv7^Rt2" registry.example.com'
    sent = await frames.cut_text({"elements": [{"name": name}, {"name": "Save"}]})
    names = [row["name"] for row in sent["elements"]]
    assert names[0].startswith(f'docker login -u me -p "{MARK}') and "Lm3" not in names[0]
    assert names[1] == "Save"


def test_a_page_cut_inside_a_surrogate_pair_keeps_no_half_of_it() -> None:
    assert _cut().cut_field("ab \ud83d", "\ude00 cd") == "ab " + MARK


# -- what a cut may send -------------------------------------------------------


def _kept_range_cases() -> list[tuple[str, int, int]]:
    """``(text, start, end)``: words in Latin letters in the range a cut may keep, and in
    Greek ones outside it, with keys inside the range, across its edges and past them."""
    rng = random.Random(5)
    keys = [text for _case, text in CUT_CORPUS if len(text) < 90]
    folded = [f"diff +AWS_SECRET_ACCESS_KEY={aws_secret(3)}", f"db: password: {'Zq8Lm3Xv' * 3}"]
    out = []
    for _ in range(400):
        parts = []
        for _word in range(rng.randrange(20, 60)):
            pick = rng.random()
            word = "".join(rng.choice("abcdefgh") for _c in range(rng.randrange(1, 9)))
            parts.append(
                rng.choice(folded) if pick < 0.05 else rng.choice(keys) if pick < 0.1 else word
            )
        text = " ".join(parts)
        start = rng.randrange(0, len(text) // 2)
        end = rng.randrange(start + 1, len(text))
        out.append((text, start, end))
    return out


def _outside(text: str) -> str:
    """*text* with each letter of its plain words moved to Greek: no key is changed."""
    words = {ch: chr(0x3B1 + number) for number, ch in enumerate("abcdefgh")}
    return " ".join(
        "".join(words[ch] for ch in word) if set(word) <= set(words) else word
        for word in text.split(" ")
    )


def test_a_cut_sends_only_text_of_the_range_it_keeps() -> None:
    """The text past a cut is read to find keys and never sent, whatever a replacement
    before the cut took out."""
    module = _cut()
    greek = {chr(0x3B1 + number) for number in range(8)}
    for text, start, end in _kept_range_cases():
        ahead = text[:end] + _outside(text[end:])
        behind = _outside(text[:start]) + text[start:]
        limit = len(behind) - start
        sent = {
            "field": module.cut_field(ahead[:end], ahead[end:]),
            "folded field": module.cut_field(ahead[:end], ahead[end:], True),
            "head": module.cut_head(ahead, end),
            "noting": module.cut_head_noting(ahead, end)[0],
            "tail": module.cut_tail(behind, limit),
        }
        for how, kept in sent.items():
            inside = behind[start:] if how == "tail" else ahead[:end]
            assert not greek & set(kept), (how, text, start, end)
            assert len(kept) <= len(inside) + len(MARK), (how, text, start, end)
            at = 0
            for piece in kept.split(MARK):
                at = inside.find(piece, at)
                assert at >= 0, (how, text, start, end)
                at += len(piece)


def test_a_key_replaced_before_the_cut_brings_no_later_words_into_the_name() -> None:
    head = f"Copy the diff +AWS_SECRET_ACCESS_KEY={aws_secret(3)} into the settings of the page"
    after = " then words from past the cap that only the scan may read"
    kept = _cut().cut_field(head, after, True)
    words = "into the settings of the page"
    assert kept == f"Copy the diff +AWS_SECRET_ACCESS_KEY={MARK} {words}{MARK}"
    # The cap falls inside the key: the mark alone stands for it.
    at = head.index("KEY=") + 20
    kept = _cut().cut_field(head[:at], head[at:] + after, True)
    assert kept == f"Copy the diff +AWS_SECRET_ACCESS_KEY={MARK}"


# -- a cut decided from its first characters, and one scan of many texts -------

#: Fragments that open something the detector could read on past the end of a text.
OPENERS = (
    'say "',
    'password: "',
    PEM_BEGIN,
    'curl -H "Authorization: Bearer ',
    "data:image/png;base64,",
    "https://u:",
    "Cookie: a=",
    '{"password": "',
    "[REDACTED: ",
    "AWS_SECRET_ACCESS_KEY=",
)


@pytest.mark.parametrize("folded", [False, True])
def test_a_cut_decided_early_is_the_cut_of_the_whole_text(folded: bool, monkeypatch) -> None:
    """Where the start of a text settles a cut, reading all of it moves the cut nowhere."""
    module = _cut()
    far = f"the secret is {aws_secret(3)} {'some words here ' * 20}{aws_key_id(seed=3)}"
    quoted = [f'password: "{"Zq8 Lm3 " * count}" end' for count in (10, 30, 60)]
    # The detector reads full-width letters as plain ones, and no run rule holds them.
    wide = [
        "".join(chr(ord(ch) + 0xFEE0) if "!" <= ch <= "~" else ch for ch in text)
        for _case, text in CUT_CORPUS
        if len(text) < 80
    ]
    settled = 0
    corpus = [text for _case, text in CUT_CORPUS]
    for number, text in enumerate([far, *quoted, *wide, *corpus]):
        for lead in ("", "Some plain words of a label, then\n"):
            whole = lead + text + " and some words after it" * 4
            whole = " ".join(whole.split()) if folded else whole
            for end in range(1 + number % 7, len(lead) + len(text), 7):
                run = module._run_start(whole, end)
                if not module._settled(whole, run, folded):
                    continue
                settled += 1
                kept = whole[:run] + MARK
                with monkeypatch.context() as patched:
                    patched.setattr(module, "_settled", lambda *_a, **_k: False)
                    assert module.cut_field(whole[:end], whole[end:], folded) == kept, (text, end)
    assert settled > 1000


#: Ordinary names that start with a label, which can stand after a key on a page.
LABELLED = ("Password: required", "database: host: db.internal", "Name: a", "https://a.example: b")


def test_one_scan_of_many_texts_misses_none_whatever_stands_beside_it() -> None:
    module = _cut()
    for _case, text in CUT_CORPUS:
        folded = " ".join(text.split())
        for form in (text, folded, f"Small app: {folded}"):
            raw, line = bool(module._found(form)), bool(module._line_start_keys(form))
            for opener in (*OPENERS, *LABELLED):
                for texts in ([opener, form], [form, opener], [opener + form[:40], form, opener]):
                    assert not raw or form in module.texts_with_keys(texts), (form, texts)
                    if raw or line:
                        assert form in module.texts_with_keys(texts, folded=True), (form, texts)
    assert module.texts_with_keys(["Save", "Password: required", ""], folded=True) == set()


def test_a_page_of_many_names_hides_no_key_from_their_one_scan() -> None:
    """A dozen names together, in several orders, an ordinary label after each: each one
    read alone is read there too. No more, since a private key with no end takes the rest."""
    module = _cut()
    folded = [" ".join(text.split()) for _case, text in CUT_CORPUS]
    names = [*folded, *(f"Small app: {name}" for name in folded)]
    alone = {name for name in names if module._found(name) or module._line_start_keys(name)}
    assert len(alone) > 200
    for seed in range(4):
        order = random.Random(seed)
        order.shuffle(names)
        for at in range(0, len(names), 12):
            some = names[at : at + 12]
            page = [text for name in some for text in (name, order.choice(LABELLED))]
            missed = alone.intersection(some) - module.texts_with_keys(page, folded=True)
            assert not missed, (seed, missed)


def test_a_label_on_the_next_line_leaves_a_value_with_its_own_label() -> None:
    value = "Zq8Lm3Xv7Rt2Wq9"
    for text in (f"Small app: password: {value}\nhost: x", f"db: password: {value}\n\nName: a"):
        assert value not in _cut().without_folded_keys(text), text


def test_a_name_in_a_mapping_is_read_as_a_string_of_the_request() -> None:
    """The gate reads the request as JSON, where the name of an entry has a quote before it."""
    module = _cut()
    for _case, text in CUT_CORPUS:
        for name in (text, " ".join(text.split())):
            state = {"goal": "g", "read": {"name_0": "taken", name: "42", "status": "ok"}}
            sent = module.state_without_unread_keys(state)
            assert list(sent["read"].values()) == ["taken", "42", "ok"]
            if gate.scrub_reason(sent, []) is None:
                held = json.dumps(sent, ensure_ascii=False)
                for start, end in spans_of(name):
                    assert name[start:end] not in held, name
    sent = module.state_without_unread_keys({"read": {"name_1": "a", DOCKER: "42"}})
    assert sent == {"read": {"name_1": "a", "name_2": "42"}}
    # An alias takes neither a name the agent gave nor one given before it.
    other = DOCKER.replace("-u me", "-u you")
    sent = module.state_without_unread_keys({"read": {DOCKER: "1", other: "2", "name_0": "3"}})
    assert sorted(sent["read"].values()) == ["1", "2", "3"] and sent["read"]["name_0"] == "3"


# -- the walker's answers -----------------------------------------------------


def test_the_walker_sends_the_look_behind_the_cut_reads() -> None:
    source = ops.WALKER_PATH.read_text(encoding="utf-8")
    assert re.search(r"var CUT_AFTER = (\d+);", source).group(1) == str(CONTEXT)


def _long(head: str, after: str) -> dict[str, str]:
    """A field over its cap, as the walker sends it."""
    return {"cutHead": head, "cutAfter": after}


_FIELD = _long('page "password": "two', ' words9 xx" more')
_CUT, _SHOWN = 'page "password": ' + MARK, 'page "password": "two' + MARK


@pytest.mark.asyncio
async def test_a_walker_answer_is_cut_for_a_request_and_shown_as_the_page_wrote_it() -> None:
    def answer(name: str) -> dict:
        return {"nodes": [{"name": name, "ref": "e1"}], "read": {"r0": name, "n": 3}, "t": "x"}

    assert await frames.walker_answer(answer(_FIELD), False) == answer(_CUT)
    held = await frames.walker_answer(answer(_FIELD), True)
    assert await frames.cut_text(held) == answer(_CUT)
    assert frames.shown_text(held) == answer(_SHOWN)
    assert await frames.walker_answer(None, False) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["cutHead", "cutAfter", "name", "value", "title", "read"])
async def test_a_probe_the_agent_named_like_a_field_is_one_answer(name: str) -> None:
    """The keys of a ``read`` answer are the agent's own words, never the walker's."""
    page = {"read": {name: "42", "status": _FIELD}, "text": _FIELD}
    held = await frames.walker_answer(page, True)
    assert await frames.cut_text(held) == {"read": {name: "42", "status": _CUT}, "text": _CUT}
    assert frames.shown_text(held)["read"] == {name: "42", "status": _SHOWN}
    # Its text is no folded name either: it is read as under any other name.
    text = "db: password: Zq8Lm3Xv7Rt2Wq9"
    sent = await frames.cut_text({"read": {name: text, "r0": text}, "name": "Save"})
    assert sent["read"][name] == sent["read"]["r0"]
    alone = await frames.walker_answer({"read": {name: _FIELD}}, True)
    assert await frames.cut_text(alone) == {"read": {name: _CUT}}


@pytest.mark.asyncio
async def test_a_field_sent_without_the_text_after_it_is_left_out_of_a_request() -> None:
    held = await frames.walker_answer({"name": {"cutHead": "the first words"}}, True)
    assert await frames.cut_text(held) == {"name": MARK}
    assert frames.shown_text(held) == {"name": "the first words" + MARK}


def test_a_long_text_put_in_a_request_as_it_is_shows_nothing_of_it() -> None:
    long = frames.LongText(_FIELD["cutHead"], _FIELD["cutAfter"])
    assert not isinstance(long, str)
    body = json.dumps({"name": long}, ensure_ascii=False, default=str)
    assert body == '{"name": "' + MARK + '"}'
    assert f"{long}" == str([long])[1:-1] == MARK


class _Relay:
    """A cross-origin frame that answers every walker call with *value*."""

    def __init__(self, value) -> None:
        self.value = value

    async def send(self, _method, _params, _sid):
        return {"result": {"value": self.value}}


def _page_ctx(value, **more) -> ops.OpContext:
    async def helper(_name, **_kwargs):
        return value

    where = ops.WALKER_PATH.parent
    return ops.OpContext(helper=helper, step=lambda _l: None, screenshot_dir=where, **more)


@pytest.mark.asyncio
async def test_a_page_call_and_a_frame_call_both_cut_the_answer() -> None:
    walker = frames.FrameOps(_Relay({"name": _FIELD}), "s", None, "w")
    assert await walker._walker(("s", None), "observe") == {"name": _CUT}
    assert await ops._page(_page_ctx({"name": _FIELD}), "state") == {"name": _CUT}


@pytest.mark.asyncio
async def test_the_agents_own_outline_tells_long_links_apart(monkeypatch) -> None:
    """In the page and in a cross-origin frame, while a request's outline stays cut."""

    def link(ref: str, page: str) -> dict:
        name = _long(f"https://example.com/{page}/" + "a" * 90, "a" * 50)
        return {"depth": 0, "role": "link", "name": name, "ref": ref}

    page = {"nodes": [link("e1", "one"), {"depth": 0, "role": "iframe", "name": "f", "slot": 0}]}
    frame = frames.FrameOps(
        _Relay({"nodes": [link("e1", "two")]}), "s", frames.FrameRegistry(), "w"
    )

    async def ready(*_args):
        return "https://frame.example/"

    for name in ("url", "frame_url", "where", "adopt"):
        monkeypatch.setattr(frame, name, ready)
    monkeypatch.setattr(frame, "where", lambda _f: _done(("s", None)))
    monkeypatch.setattr(frame, "slot_frames", lambda _n: _done(["F"]))
    monkeypatch.setattr(frame, "held", lambda _f: _done(False))
    monkeypatch.setattr(ops, "_frame_url_allowed", lambda *_a: _done(True))
    own = await ops._snapshot(_page_ctx(page, frames=lambda: frame), {})
    links = [line for line in own["snapshot"].splitlines() if "link" in line]
    assert ["/one/" in line for line in links] == [True, False]
    assert ["/two/" in line for line in links] == [False, True]
    sent = await decide._snapshot(_page_ctx(page))
    assert sent is not None and "example.com" not in sent[0]


async def _done(value):
    return value
