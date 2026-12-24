"""Stream/whole parity and linear-time tests for the structured credential detector."""

from __future__ import annotations

import random
from collections.abc import Callable
from typing import Any

import pytest
from redaction_structured_cases import (
    B64,
    PEM_BEGIN,
    PEM_BEGIN_PLAIN,
    PEM_BODY,
    PEM_END,
    PGP_BEGIN,
    PGP_BLOCK,
    PGP_END,
    assert_linear_work,
    aws_key_id,
    aws_secret,
    b64url_json,
    benign_cases,
    escaped_quote_values,
    escaped_quotes,
    github_classic,
    jwt,
    link_token,
    secret_cases,
    session_token,
    synth,
)

from kiro_crew import security
from kiro_crew.security.redaction_structured import TAG, StreamRedactor, redact
from kiro_crew.security.redaction_structured.stream import CONTEXT
from kiro_crew.testing.synthetic_credentials import ALNUM

ALL_TEXTS = [(n, t) for n, t, _, _ in secret_cases()] + benign_cases()
ALL_TEXTS += [
    ("mixed", "\n".join(t for _, t in ALL_TEXTS[:12])),
    ("pair_across", f"{aws_secret()} " + "y" * 250 + f" {aws_key_id()} tail text"),
    # A backslash and a line end 512 characters past a shell value's close, where the shell
    # quote reader's look-ahead stops: a window ending on the backslash waits for the rest.
    (
        "shell_escape_at_lookahead_bound",
        'DB_PASSWORD="ab\\"' + synth(12, ALNUM, 77) + '" -c "' + "y" * 507 + '\\\nmore" end',
    ),
]


def run_stream(chunks: list[str]) -> tuple[str, list[tuple[int, int, str, str]]]:
    s = StreamRedactor()
    out = "".join(s.feed(c) for c in chunks) + s.flush()
    return out, s.spans


def split_at(text: str, cuts: list[int]) -> list[str]:
    bounds = [0, *sorted(cuts), len(text)]
    return [text[a:b] for a, b in zip(bounds, bounds[1:], strict=False)]


@pytest.mark.parametrize("text", [pytest.param(t, id=n) for n, t in ALL_TEXTS])
def test_chunked_equals_whole_at_every_split_point(text: str) -> None:
    whole = redact(text)
    for cut in range(len(text) + 1):
        assert run_stream([text[:cut], text[cut:]]) == whole, f"split at {cut}"


@pytest.mark.parametrize("text", [pytest.param(t, id=n) for n, t in ALL_TEXTS])
def test_chunked_equals_whole_at_random_multi_splits(text: str) -> None:
    whole = redact(text)
    rng = random.Random(len(text))
    for _ in range(25):
        cuts = [rng.randrange(len(text) + 1) for _ in range(rng.randrange(2, 12))]
        assert run_stream(split_at(text, cuts)) == whole, cuts


@pytest.mark.parametrize("text", [pytest.param(t, id=n) for n, t in ALL_TEXTS[:20]])
def test_one_character_feeds(text: str) -> None:
    assert run_stream(list(text)) == redact(text)


_TAIL = synth(14, ALNUM, 71)


@pytest.mark.parametrize("text", [t for t, _ in escaped_quote_values("ab", _TAIL)])
def test_a_value_holding_an_escaped_quote_is_masked_whole_in_a_stream(text: str) -> None:
    # No surface streams with this reading; the reader still gives a stream the whole text's
    # output under it.
    with escaped_quotes():
        whole, shown = redact(text), security.redact(text)
        assert _TAIL not in whole[0] and _TAIL not in shown
        for cut in range(len(text) + 1):
            assert run_stream([text[:cut], text[cut:]]) == whole, f"split at {cut}"
            s = security.StreamRedactor()
            assert s.feed(text[:cut]) + s.feed(text[cut:]) + s.flush() == shown, f"split at {cut}"


def _long_cases() -> list[tuple[str, str]]:
    sess = session_token(6000, seed=7)
    return [
        ("pem_past_max_block", f"a {PEM_BEGIN}\n" + "B" * 17000 + "\nafter " * 20),
        ("pgp_unterminated_long", f"{PGP_BEGIN}\n" + PEM_BODY * 300),
        ("session_run_fail_closed", f"AWS_SESSION_TOKEN={sess}=\nnext {github_classic()}"),
        ("session_run_padded", f'{{"SessionToken": "{sess}=="}} ok'),
        ("long_jose_run", "eyJ" + "A" * 20000 + " " + jwt()),
        ("long_benign", ("plain words, a://b and arn:aws:s3:::bkt " * 600)),
        ("context_reach", "x" * (CONTEXT * 3) + f" {aws_key_id()} {aws_secret()}"),
    ]


@pytest.mark.parametrize("text", [pytest.param(t, id=n) for n, t in _long_cases()])
def test_long_units_match_whole_text(text: str) -> None:
    whole = redact(text)
    step = max(1, len(text) // 300)
    for cut in range(0, len(text) + 1, step):
        assert run_stream([text[:cut], text[cut:]]) == whole, f"split at {cut}"
    rng = random.Random(7)
    for _ in range(10):
        cuts = [rng.randrange(len(text) + 1) for _ in range(rng.randrange(5, 40))]
        assert run_stream(split_at(text, cuts)) == whole
    assert run_stream([text[i : i + 997] for i in range(0, len(text), 997)]) == whole


def test_session_run_tail_is_discarded_not_resumed() -> None:
    sess = session_token(9000, seed=3)
    text = f"AWS_SESSION_TOKEN={sess}\nafter"
    s = StreamRedactor()
    pieces = [s.feed(text[i : i + 512]) for i in range(0, len(text), 512)]
    out = "".join(pieces) + s.flush()
    assert out == f"AWS_SESSION_TOKEN={TAG}\nafter"
    assert sess[-50:] not in out


def test_pending_text_stays_bounded() -> None:
    s = StreamRedactor()
    longest = 0
    rng = random.Random(1)
    corpus = [t for _, t in ALL_TEXTS] + ["word " * 50, synth(400, B64, 3), "eyJ" + "Q" * 3000]
    for _ in range(400):
        s.feed(rng.choice(corpus) + "\n")
        longest = max(longest, len(s._pending))  # noqa: SLF001
    s.flush()
    # The largest hold is a private-key block (16,000 plus its END line) or a JOSE run.
    assert longest < 20_000


@pytest.mark.parametrize("unit", ["x", "X", "*"])
def test_a_mask_run_fed_in_pieces_is_not_held_past_its_bound(unit: str) -> None:
    s = StreamRedactor()
    longest = 0
    for _ in range(64):
        s.feed(unit * 4096)
        longest = max(longest, len(s._pending))  # noqa: SLF001
    s.flush()
    assert longest < 20_000


_HELD_LEADS = [
    "Cookie: session=",
    "X-Api-Key: ",
    "Authorization: Basic ",
    "curl -u admin:",
    "mysql -p",
    "machine h login u password ",
    'mysql --password="',
    "docker login -p '",
]
_ENTRIES = ["structured", "production"]
_ALNUM = "abcdefghijkLMNOP0123456789"
#: The longest chunk the held-value tests feed: a value of 4096 + this many characters
#: is still running past the bound at some chunk end, so it is always dropped.
_CHUNK_MAX = 900


def _held_value(n: int, rng: random.Random | None = None) -> str:
    rng = rng or random.Random(n)
    return "".join(rng.choice(_ALNUM) for _ in range(n))


def _new_stream(entry: str) -> Any:
    import kiro_crew.security as production

    return StreamRedactor() if entry == "structured" else production.StreamRedactor()


def _held_back(s: Any) -> int:
    """Characters a stream holds back."""
    return len(s._pending if isinstance(s, StreamRedactor) else s._buf)


def _fed(entry: str, chunks: list[str]) -> str:
    s = _new_stream(entry)
    return "".join(s.feed(c) for c in chunks) + s.flush()


def _pieces(text: str, size: int) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)]


def _shows(out: str, value: str) -> bool:
    """Whether any 12-character piece of *value* is in *out*."""
    return any(value[k : k + 12] in out for k in range(0, len(value) - 12, 7))


@pytest.mark.parametrize("entry", _ENTRIES)
@pytest.mark.parametrize("lead", _HELD_LEADS)
def test_an_unfinished_header_value_is_masked_at_its_bound_not_held(entry: str, lead: str) -> None:
    value = _held_value(60_000)
    quote = lead[-1] if lead[-1] in "\"'" else ""
    text = f"{lead}{value}{quote} theme=dark\nafter"
    s = _new_stream(entry)
    out, longest = "", 0
    for piece in _pieces(text, 1024):
        out += s.feed(piece)
        longest = max(longest, _held_back(s))
    out += s.flush()
    assert longest <= 4096 + 1024
    # The mask, then nothing more of that line.
    assert out == f"{lead}{TAG}\nafter"


@pytest.mark.parametrize("entry", _ENTRIES)
@pytest.mark.parametrize("lead", ["Cookie: session=", "X-Api-Key: "])
def test_a_secret_split_across_the_hold_bound_never_streams_in_clear(entry: str, lead: str) -> None:
    value = _held_value(6000)
    text = f"{lead}{value}\nafter"
    bound = len(lead) + 4096
    for cut in range(bound - 40, bound + 40):
        assert _fed(entry, [text[:cut], text[cut:]]) == f"{lead}{TAG}\nafter", f"split at {cut}"


@pytest.mark.parametrize("entry", _ENTRIES)
@pytest.mark.parametrize("lead", ["Cookie: session=", "X-Api-Key: ", "curl -u admin:"])
@pytest.mark.parametrize("length", [4095, 4096, 4097])
def test_a_value_ending_at_the_hold_bound_is_masked_at_every_split(
    entry: str, lead: str, length: int
) -> None:
    # One character under the bound, at it and one over; the value's last character,
    # its end and the text after it each arrive in their own chunk. The value is
    # masked either way; the rest of its line stays only where the value ended before
    # a chunk end found it past the bound.
    text = f"{lead}{_held_value(length)} theme=dark\nafter"
    whole = redact(text)[0]
    assert whole == f"{lead}{TAG} theme=dark\nafter"
    end = len(lead) + length
    for cut in range(end - 4, end + 5):
        for chunks in (
            [text[:cut], text[cut:]],
            [text[:cut], text[cut : cut + 1], text[cut + 1 :]],
        ):
            assert _fed(entry, chunks) in (whole, f"{lead}{TAG}\nafter"), f"split at {cut}"


@pytest.mark.parametrize("entry", _ENTRIES)
def test_the_rest_of_a_held_value_s_line_goes_with_the_value(entry: str) -> None:
    # A session pair after the oversized value is never sent, at every chunk end that
    # leaves the value running past the bound; the next line streams as usual.
    later = session_token(64, seed=4)
    text = "Cookie: session=" + _held_value(5000) + f"; session_id={later}; theme=dark\nok\n"
    bound = len("Cookie: session=") + 4096
    end = len("Cookie: session=") + 5000
    cuts = [*range(bound, bound + 40), *range(bound + 40, end - 40, 13), *range(end - 40, end + 1)]
    for chunks in [[text[:cut], text[cut:]] for cut in cuts] + [
        _pieces(text, size) for size in (1, 7, 64, 256, 900)
    ]:
        assert _fed(entry, chunks) == f"Cookie: session={TAG}\nok\n", [len(c) for c in chunks[:3]]


def test_a_value_held_from_the_buffer_start_does_not_reread_the_batch_plan_per_feed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The detectors hold the header from the buffer's start on every feed of its value,
    # and no batch span can straddle that cut, so the plan is not read for it.
    from kiro_crew.security import text_redaction

    reads = 0
    batch_spans = text_redaction._batch_spans

    def counted(buf: str) -> list[tuple[int, int]]:
        nonlocal reads
        reads += 1
        return batch_spans(buf)

    monkeypatch.setattr(text_redaction, "_batch_spans", counted)
    text = "Cookie: session=" + _held_value(1000) + "; theme=dark\nok\n"
    assert _fed("production", list(text)) == f"Cookie: session={TAG}; theme=dark\nok\n"
    assert reads <= 2, reads


@pytest.mark.parametrize("entry", _ENTRIES)
@pytest.mark.parametrize("lead", _HELD_LEADS)
def test_a_stream_that_ends_inside_a_held_value_sends_only_the_mask(entry: str, lead: str) -> None:
    for size in (1024, 4096, 9100):
        assert _fed(entry, _pieces(lead + _held_value(9000), size)) == lead + TAG


def _through(block: str, at: int, mark: str = "\u200b") -> str:
    """*block* with *mark*, a default-ignorable character, inside its BEGIN marker."""
    return block[:at] + mark + block[at:]


def _whole_masks(text: str, secret: str) -> bool:
    """Whether the whole text masks *secret*: the detectors' own reading, or the
    credential plan's, which also reads the text without default-ignorable characters."""
    import kiro_crew.security as production

    return secret not in redact(text)[0] or secret not in production.redact(text)


def _pinned() -> list[tuple[str, str, str]]:
    """``(id, text, secret)``: lines the review of this change broke an earlier design
    with. *secret* follows a value past the bound and the whole text masks it."""
    v = [_held_value(5100 + k) for k in range(3)]
    w = _held_value(30)
    block = f"{PEM_BEGIN}\n{PEM_BODY}\n{PEM_END}\n"
    return [
        ("session_cookie", f"Cookie: session={v[0]}; session_id={w}; theme=dark\n", w),
        ("curl_after_header", f"X-Api-Key: {v[0]} curl -u admin:{w} tail\n", w),
        ("inner_quoted_value", f"mysql --password=\"x curl -u 'admin:{v[0]}\" {w}' tail\n", w),
        ("two_values", f"X-Api-Key: {v[0]} curl -u admin:{v[1]} -u user:{w} tail\n", w),
        ("far_command_word", f"curl -u {'u' * 1200}:{v[0]} -u user:{w} tail\n", w),
        ("words_in_value", f'mysql --password="foo curl {v[0]} z" | curl -u user:{w} tail\n', w),
        ("pipes_in_value", f"mysql -pfoo|curl|{v[0]} -u user:{w} tail\n", w),
        ("long_word", f"env VAR={'v' * 2300} curl -u user:{v[0]} -u user:{w} tail\n", w),
        ("key_block", f"X-Api-Key: {v[0]}{block}tail\n", PEM_BODY[:40]),
        (
            "key_block_far",
            f"X-Api-Key: {v[0]} {PEM_BEGIN}{' ' * 1100}\n{PEM_BODY}\n",
            PEM_BODY[:40],
        ),
        # A unit decided from the end of the dropped line, its secret on the next one.
        (
            "pair_next_line",
            f"X-Api-Key: {v[0]} id {aws_key_id()}\nkey {aws_secret()}\n",
            aws_secret(),
        ),
        (
            "header_next_line",
            f"X-Api-Key: {v[0]} Authorization: Basic\n{session_token(64)}\n",
            session_token(64),
        ),
        # A BEGIN marker written through characters that draw as nothing.
        ("key_block_ignorable", f"X-Api-Key: {v[0]}{_through(block, 7)}tail\n", PEM_BODY[:40]),
        ("key_block_ignorable_far", f"X-Api-Key: {v[0]} x {_through(block, 10)}\n", PEM_BODY[:40]),
        (
            "pgp_block_ignorable",
            f"curl -u a:{v[0]} {_through(PGP_BLOCK, 3)}\ntail\n",
            PEM_BODY[:40],
        ),
        ("token", f"X-Api-Key: {v[0]}.{github_classic()} tail\n", github_classic()[4:]),
        ("pair", f"X-Api-Key: {v[0]}.{aws_key_id()} then {aws_secret()} tail\n", aws_secret()),
    ]


@pytest.mark.parametrize("entry", _ENTRIES)
@pytest.mark.parametrize("text,secret", [pytest.param(t, s, id=n) for n, t, s in _pinned()])
def test_a_secret_after_a_held_value_is_never_sent(entry: str, text: str, secret: str) -> None:
    text += "next line, plain words\n"
    assert _whole_masks(text, secret)
    start = text.index(_held_value(5100))
    for chunks in [[text[: start + 4500], text[start + 4500 :]]] + [
        _pieces(text, size) for size in (_CHUNK_MAX, 333, 64, 7)
    ]:
        assert secret not in _fed(entry, chunks), [len(c) for c in chunks[:3]]


#: Leads whose value the production stream's older pass reads too (a Bearer value, a
#: JWT-shaped value, a token parameter): its own ceiling drops them, as on main.
_OWNED_LEADS = [
    "Authorization: Bearer ",
    "X-Api-Key: " + jwt().split(".")[0] + ".",
    "Cookie: a=" + _held_value(30) + "&token=",
]


def _fuzz_line(rng: random.Random, secrets: list[str], dropped: list[str]) -> str:
    """One command or header line. Every credential value on it is short (the whole
    line stays inside the stream's look-behind, where stream and whole text agree) or
    long enough to be dropped at the bound; a value in between, and a value the older
    pass owns, is followed only by secrets that need no label on the line."""

    def secret() -> str:
        secrets.append(_held_value(rng.randrange(20, 40), rng))
        return secrets[-1]

    def value(quoted: bool) -> tuple[str, bool]:
        n = rng.choice(
            [6, 40, 150, 2500, 4090, 4095, 4096, 4097, 4200, 5000, 5003, 5100, 7000, 17_000]
        )
        text = _held_value(n, rng)
        if quoted and n > 40 and rng.random() < 0.7:
            at = rng.choice([3, 3, n // 2])
            text = text[:at] + rng.choice([" curl ", " /bin/curl ", "|curl|", " a b "]) + text[at:]
        return text, n <= 150 or n >= 4096 + _CHUNK_MAX

    free = [
        lambda: f"password={secret()}",
        lambda: f"{github_classic(seed=rng.randrange(99))[:4]}{secret()}{_held_value(6, rng)}",
        lambda: "plain words",
    ]
    scoped = [
        lambda: f"-u user:{secret()}",
        lambda: f"| curl -u user:{secret()}",
        lambda: f"; session_id={secret()}; theme=dark",
        lambda: f"--password={secret()}",
    ]
    lead = rng.choice(
        [
            "Cookie: a=",
            "X-Api-Key: ",
            "Authorization: Basic ",
            "curl -u user:",
            f"env VAR={_held_value(rng.choice([4, 900, 2300, 2300]), rng)} curl -u user:",
            f"env VAR={_held_value(2300, rng)} curl -u user:",
            "mysql -p",
            "mysql --password=",
            "mysql --password=",
            "docker login -p ",
            *_OWNED_LEADS,
        ]
    )
    quote = rng.choice(["", '"', "'"]) if lead.endswith(("password=", "-p ")) else ""
    held, exact = value(bool(quote))
    exact = exact and lead not in _OWNED_LEADS
    if exact and len(held) > 4096:
        dropped.append(held)
    lead, held = lead + quote, held + quote
    tail = [rng.choice(scoped if exact else free)() for _ in range(rng.randrange(1, 4))]
    return " ".join([lead + held, *tail])


def _random_chunks(rng: random.Random, text: str, at: int, end: int) -> list[str]:
    chunks = []
    while at < end:
        size = rng.choice([1, 7, 64, 64, 300, 300, _CHUNK_MAX, _CHUNK_MAX])
        chunks.append(text[at : min(end, at + rng.randrange(1, size + 1))])
        at += len(chunks[-1])
    return chunks


def _stream_run(entry: str, chunks: list[str]) -> tuple[str, int]:
    """The stream's output for *chunks*, and the most characters it held back."""
    s = _new_stream(entry)
    out, longest = "", 0
    for chunk in chunks:
        out += s.feed(chunk)
        longest = max(longest, _held_back(s))
    return out + s.flush(), longest


@pytest.mark.parametrize("entry", _ENTRIES)
@pytest.mark.parametrize("seed", range(60))
def test_a_stream_sends_no_secret_the_whole_text_masks_after_a_held_value(
    entry: str, seed: int
) -> None:
    # Differential, 25 texts a seed: random lines, values on both sides of the bound
    # and far past it, random chunks.
    rng = random.Random(seed)
    for _ in range(25):
        secrets: list[str] = []
        dropped: list[str] = []
        lines = [_fuzz_line(rng, secrets, dropped) for _ in range(rng.randrange(1, 4))]
        text = "".join(line + "\n" for line in lines)
        whole = redact(text)[0]
        chunks, at = [], 0
        if dropped and rng.random() < 0.4:
            # One chunk up to a point past the bound inside the first dropped value.
            at = text.index(dropped[0]) + rng.randrange(4096, len(dropped[0]))
            chunks.append(text[:at])
        chunks += _random_chunks(rng, text, at, len(text))
        out, longest = _stream_run(entry, chunks)
        assert longest <= 4096 + 2 * _CHUNK_MAX + CONTEXT
        for value in secrets:
            if value not in whole:
                assert value not in out, (seed, text[:200], [len(c) for c in chunks[:4]])


_BLANK_FILL = [" ", "\t", "\u00a0", "\u3000"]
_IGNORABLE_FILL = ["\u200b", "\u2060", "\ufeff", "\u00ad", "\u200d"]


def _entry_masks(entry: str, text: str, secret: str) -> bool:
    """Whether *entry*'s own whole-text redaction masks *secret*."""
    import kiro_crew.security as production

    whole = redact(text)[0] if entry == "structured" else production.redact(text)
    return secret not in whole


def _paired_next_line() -> list[tuple[str, str, str]]:
    """``(id, text, secret)``: text a dropped line ends in, a run longer than the
    look-behind that the whole text reads through, and its credential on the next line."""
    basic = session_token(64)
    blanks, ignorable, mixed, tabs = " " * 1500, "\u200b" * 1100, "\u200b " * 750, "\t" * 6000
    breaks = "\n" * 1500
    out = []
    for lead in ("X-Api-Key: ", "Cookie: session=", "curl -u admin:"):
        for scheme in (
            "Authorization: Basic",
            "Authorization: Bearer",
            "Proxy-Authorization: Basic",
        ):
            name = f"{lead.split(':')[0].split()[0]}|{scheme}"
            out.append((name, f"{lead}{'aB5nQ7' * 900} {scheme}{blanks}\n{basic}\n", basic))
    held = "X-Api-Key: " + "Zq8vLm5P" * 700
    out += [
        ("key_id", f"{held} id {aws_key_id()}{ignorable}\nkey {aws_secret()}\n", aws_secret()),
        ("name_blanks", f"{held} Authorization{blanks}:{blanks}Basic{blanks}\n{basic}\n", basic),
        ("tabs", f"{held} Authorization: Basic{tabs}\r\n\r\n   {basic}\n", basic),
        ("mixed", f"{held} Authorization: Basic{mixed}\n{basic}\n", basic),
        ("scheme_ignorable", f"{held} Authorization: Basic{ignorable}\n{basic}\n", basic),
        (
            "netrc",
            f"{held} machine example.com login bob{ignorable}\npassword {basic[:32]}\n",
            basic[:32],
        ),
        # The run sits after the line break, which the open header holds.
        ("blanks_after_break", f"{held} Authorization: Basic\n{blanks}{basic}\n", basic),
        ("line_breaks", f"{held} Authorization: Basic{breaks}{basic}\n", basic),
        ("all_runs", f"{held} Authorization: Basic{blanks}{breaks}{blanks}{basic}\n", basic),
        # The paired value itself runs past the bound: it is dropped in its turn.
        (
            "long_value",
            f"{held} Authorization: Basic{blanks}\n{_held_value(9000)}\n",
            _held_value(9000)[100:164],
        ),
    ]
    return out


@pytest.mark.parametrize("entry", _ENTRIES)
@pytest.mark.parametrize(
    "text,secret", [pytest.param(t, s, id=n) for n, t, s in _paired_next_line()]
)
def test_a_line_drop_keeps_what_the_next_line_is_paired_with(
    entry: str, text: str, secret: str
) -> None:
    text += "plain words " * 100 + "\n"
    assert _whole_masks(text, secret)
    for chunks in [[text[:4500], text[4500:]]] + [_pieces(text, size) for size in (_CHUNK_MAX, 64)]:
        out, longest = _stream_run(entry, chunks)
        assert secret not in out, [len(c) for c in chunks[:3]]
        assert longest <= 4096 + 2 * _CHUNK_MAX + CONTEXT


def test_a_line_drop_keeps_a_key_id_through_a_run_on_the_next_line() -> None:
    # Only the production stream reads its window without default-ignorable characters.
    held = "X-Api-Key: " + "Zq8vLm5P" * 700
    text = f"{held} id {aws_key_id()}\n" + "\u200b" * 1100 + f"key {aws_secret()}\n"
    text += "plain words " * 100 + "\n"
    assert _entry_masks("production", text, aws_secret())
    for chunks in [[text[:4500], text[4500:]]] + [_pieces(text, size) for size in (_CHUNK_MAX, 64)]:
        assert aws_secret() not in _fed("production", chunks), [len(c) for c in chunks[:3]]


@pytest.mark.parametrize("entry", _ENTRIES)
def test_what_a_line_drop_keeps_is_bounded_and_forgotten(entry: str) -> None:
    # The second look-behind never passes the first one's length, stays while only runs
    # the whole text reads through follow, and is gone once that much other text has.
    s = _new_stream(entry)
    s.feed("X-Api-Key: " + _held_value(5000))
    s.feed(" Authorization: Basic" + " " * 9000)
    assert 0 < len(s._kept) <= CONTEXT and "Authorization: Basic" in s._kept
    for run in ("\n", "\u200b" * 3000, "\n" * 3000, "\t" * 3000):
        s.feed(run)
        assert 0 < len(s._kept) <= CONTEXT and "Authorization: Basic" in s._kept
    s.feed("\n" + "plain words " * 200)
    assert s._kept == ""
    assert session_token(64) in s.feed(session_token(64) + "\n" + "plain words " * 9) + s.flush()


@pytest.mark.parametrize("entry", _ENTRIES)
def test_a_run_after_a_kept_scheme_is_sent_not_held(entry: str) -> None:
    # The kept scheme waits for its value. The line breaks and blanks before that
    # value are sent as they come, and the value is still masked after them.
    basic = session_token(64)
    chunks = ["X-Api-Key: " + "aB5nQ7" * 900, " Authorization: Basic" + " " * 1500, "\n"]
    runs = ["\n" * 5000] * 10 + [" " * 5000] * 10 + ["\t" * 5000] * 10
    if entry == "production":  # the one that reads through default-ignorable characters
        runs += ["\u200b" * 5000] * 10
    last = basic + "\n" + "plain words " * 9
    assert _entry_masks(entry, "".join([*chunks, *runs, last]), basic)
    s = _new_stream(entry)
    out = "".join(s.feed(chunk) for chunk in chunks)
    for run in runs:
        out += s.feed(run)
        assert _held_back(s) <= 64
    out += s.feed(last) + s.flush()
    assert basic not in out and out.count(" ") >= 50_000


def _fill(rng: random.Random, kinds: str) -> str:
    """A run the whole text reads through: blanks (``b``), default-ignorable characters
    (``i``), the two mixed (``m``), or none, on both sides of the look-behind's length."""
    n = rng.choice([0, 0, 1, 10, 64, 65, 300, 900, CONTEXT, 1100, 1500, 6000])
    kind = rng.choice(kinds)
    if kind == "b":
        return rng.choice(_BLANK_FILL) * n
    if kind == "i":
        return rng.choice(_IGNORABLE_FILL) * n
    return ((rng.choice(_IGNORABLE_FILL) + rng.choice(_BLANK_FILL)) * n)[:n] if kind == "m" else ""


def _fuzz_paired(rng: random.Random) -> tuple[str, str, str]:
    """``(text, secret, held)``: a value past the bound, then on its line text a later
    value is read with, a line break, and that value, with runs between them."""
    held = _held_value(rng.choice([5000, 5100, 7000, 17_000]), rng)
    kind = rng.choice(["scheme", "scheme", "pair", "netrc"])
    if kind == "scheme":
        name = rng.choice(
            ["Authorization", "Proxy-Authorization", "authorization", "X-Authorization"]
        )
        secret = session_token(rng.choice([40, 64, 200]), seed=rng.randrange(99))
        pairing = name + _fill(rng, "-bm") + rng.choice([":", ":", "=", '":']) + _fill(rng, "-bim")
        pairing += rng.choice(["Basic", "Bearer", "basic"]) + _fill(rng, "-bim")
        after = _fill(rng, "-bi") + secret
    elif kind == "pair":
        secret = aws_secret(seed=rng.randrange(99))
        pairing = f"id {aws_key_id()}" + _fill(rng, "-bim")
        after = _fill(rng, "-i") + rng.choice(["key ", "", "secret: "]) + secret
    else:
        secret = "s3cr" + session_token(28, seed=rng.randrange(99))
        pairing = "machine example.com" + _fill(rng, "-i") + " login bob" + _fill(rng, "-bim")
        after = _fill(rng, "-i") + "password " + secret
    lead = rng.choice([lead for lead in _HELD_LEADS if not lead.startswith("Authorization")])
    line = f"{lead}{held} {rng.choice(['', '', 'note ', 'x' * 700 + ' '])}{pairing}"
    text = line + rng.choice(["\n", "\n", "\r\n", "\n\n", "\r", "\n\r\n"]) + after + "\n"
    return text + "plain words " * rng.randrange(1, 40) + "\n", secret, held


@pytest.mark.parametrize("entry", _ENTRIES)
@pytest.mark.parametrize("seed", range(40))
def test_a_stream_sends_no_secret_the_whole_text_pairs_with_a_dropped_line(
    entry: str, seed: int
) -> None:
    # Differential, 10 texts a seed, each fed four ways.
    rng = random.Random(seed)
    for _ in range(10):
        text, secret, held = _fuzz_paired(rng)
        at = text.index(held) + rng.randrange(4096 + 1, len(held))
        ways = [
            [text[:at], text[at:]],
            _pieces(text, _CHUNK_MAX),
            _pieces(text, 64),
            [text[:at], *_random_chunks(rng, text, at, len(text))],
        ]
        if not _entry_masks(entry, text, secret):
            continue
        for way, chunks in enumerate(ways):
            out, longest = _stream_run(entry, chunks)
            assert secret not in out, (seed, way, text[len(held) :][:120])
            assert longest <= 4096 + 2 * _CHUNK_MAX + CONTEXT, (seed, way)


def _fuzz_block(rng: random.Random) -> tuple[str, int, int]:
    """``(text, line start, cut)``: a private-key block with no END around one header
    or command line. *cut* is a point inside the line's value where the block is past
    its bound, or the line's end when the value is too short for that."""
    lead = rng.choice(["X-Api-Key: ", "Cookie: session=", "curl -u user:", *_OWNED_LEADS])
    before = rng.choice([0, 2000, 9000, 15_000])
    n = rng.choice([100, 4000, 4096, 4200, 6000, 17_000, 20_000])
    body = "\n".join(synth(64, B64, rng.randrange(999)) for _ in range(before // 65))
    later = "\n".join(synth(64, B64, 1000 + rng.randrange(999)) for _ in range(30))
    head = f"{PEM_BEGIN}\n{body}\n"
    line = lead + _held_value(n, rng)
    past = max(16_100 - len(body), len(lead) + 4200)  # the block's bound, and the value's
    cut = len(head) + (rng.randrange(past, len(line)) if past < len(line) else len(line) + 1)
    return f"{head}{line}\n{later}\n", len(head), cut


@pytest.mark.parametrize("entry", _ENTRIES)
@pytest.mark.parametrize("seed", range(20))
def test_a_value_inside_a_key_block_never_ends_the_block_s_drop(entry: str, seed: int) -> None:
    # Differential, 10 texts a seed: the block runs to the end of the text, so nothing
    # after its BEGIN line is sent, whatever reads the value inside it. The line
    # arrives in one chunk up to *cut*; the rest in random chunks.
    rng = random.Random(seed)
    for _ in range(10):
        text, start, cut = _fuzz_block(rng)
        chunks = _random_chunks(rng, text, 0, start) + [text[start:cut]]
        chunks += _random_chunks(rng, text, cut, len(text))
        out, _longest = _stream_run(entry, chunks)
        whole = redact(text)[0]
        assert whole.startswith(PEM_BEGIN) and TAG in whole and len(whole) < 70
        assert out == whole, (seed, start, cut, text[start:][:40])


@pytest.mark.parametrize("entry", _ENTRIES)
@pytest.mark.parametrize("seed", range(30))
def test_a_key_block_named_on_a_dropped_line_takes_the_rest_of_the_text(
    entry: str, seed: int
) -> None:
    # Differential, 10 texts a seed: a BEGIN marker after a held value on its line,
    # written through runs of default-ignorable characters (some longer than the
    # look-behind), split anywhere. The whole text masks the body; so does the stream.
    rng = random.Random(seed)
    marks = ["\u200b", "\u00ad", "\ufeff", "\u2060", "\u200d"]
    for _ in range(10):
        marker = rng.choice([PEM_BEGIN, PGP_BEGIN, PEM_BEGIN_PLAIN])
        for _ in range(rng.randrange(0, 4)):
            at = rng.randrange(1, len(marker))
            run = rng.choice(marks) * rng.choice([1, 1, 2, 30, CONTEXT + 500])
            marker = marker[:at] + run + marker[at:]
        lead = rng.choice(["X-Api-Key: ", "Cookie: session=", "curl -u user:", "mysql -p"])
        value = _held_value(rng.choice([5000, 5003, 7000]), rng)
        gap = rng.choice(["", " ", " then words ", "; a=b; "])
        body = (PEM_BODY * 3)[: rng.choice([200, 644])]
        text = f"{lead}{value}{gap}{marker}\n{body}\n{PEM_END}\nafter the block\n"
        assert _whole_masks(text, body[:40])
        at = len(lead) + rng.randrange(4096, len(value)) if rng.random() < 0.4 else 0
        chunks = ([text[:at]] if at else []) + _random_chunks(rng, text, at, len(text))
        out, _longest = _stream_run(entry, chunks)
        assert body[:40] not in out, (seed, repr(marker[:60]), [len(c) for c in chunks[:4]])
        assert out.startswith(f"{lead}[REDACTED")


@pytest.mark.parametrize("prefix", ["", "a note\u200b line\n"], ids=["in_marker", "earlier_line"])
def test_a_line_drop_begun_on_the_ignorable_read_keeps_a_split_begin_marker(prefix: str) -> None:
    # The production stream reads a buffer that holds a default-ignorable character
    # twice, as written and without them, and joins the two reads. A line drop begun
    # on that read carries the start of a BEGIN marker split at the chunk's end; the
    # rest of the marker comes after a run longer than the look-behind.
    body = (PEM_BODY * 3)[:644]
    for split in range(2, len(PEM_BEGIN) - 1, 3):
        head = PEM_BEGIN[:split] if prefix else PEM_BEGIN[:1] + "\u200b" + PEM_BEGIN[1:split]
        first = f"{prefix}X-Api-Key: {_held_value(5000)}{head}"
        rest = "\u200b" * (CONTEXT + 500) + PEM_BEGIN[split:]
        text = f"{first}{rest}\n{body}\n{PEM_END}\nafter the block\n"
        assert _whole_masks(text, body[:40])
        assert body[:40] not in _fed("production", [first, rest + text[len(first + rest) :]]), split


@pytest.mark.parametrize("lead", _OWNED_LEADS, ids=["bearer", "partial_jwt", "token_parameter"])
def test_a_value_the_older_pass_owns_never_skips_a_key_block_s_drop(lead: str) -> None:
    # The production stream leaves a held value to its older pass when one of that
    # pass's STRONG anchors reads it. Inside a block past its bound the drop is the
    # block's, to the end of the text, and is not left to that pass.
    later = "\n".join(synth(64, B64, 900 + seed) for seed in range(20))
    line = lead + _held_value(17_000)
    text = f"{PEM_BEGIN}\n{line}\n{later}\n"
    cut = len(PEM_BEGIN) + 1 + len(line)
    assert _fed("production", [text[:cut], text[cut:]]) == f"{PEM_BEGIN}\n{TAG}"


@pytest.mark.parametrize("entry", _ENTRIES)
def test_a_key_block_named_on_a_held_value_s_line_drops_the_rest_of_the_text(entry: str) -> None:
    # The BEGIN line is dropped with the value's line, and the whole text masks the
    # body by that line: nothing after it is sent, wherever the marker is split.
    body = (PEM_BODY * 3)[:644]
    text = "X-Api-Key: " + "aB5nQ7" * 800 + f"{PEM_BEGIN}\n{body}\n{PEM_END}\nafter"
    whole = redact(text)[0]
    assert body[:40] not in whole
    start = text.index(PEM_BEGIN)
    for cut in range(start - 3, start + len(PEM_BEGIN) + 3):
        # A chunk that ends after the value did reads the line as the whole text does.
        out = _fed(entry, [text[:cut], text[cut:]])
        assert out in ("X-Api-Key: " + TAG, whole), f"split at {cut}"
    assert _fed(entry, _pieces(text, 64)) == "X-Api-Key: " + TAG


@pytest.mark.parametrize("entry", _ENTRIES)
@pytest.mark.parametrize("lines", [170, 180, 185, 190])
def test_a_held_value_inside_an_unterminated_key_block_leaves_the_block_dropped(
    entry: str, lines: int
) -> None:
    # The block passes its bound while a header value inside it is past its own: the
    # block runs to the end of the text, so the value's line end must not end the drop.
    body = "\n".join(synth(64, B64, seed) for seed in range(lines))
    later = "\n".join(synth(64, B64, 900 + seed) for seed in range(40))
    text = f"{PEM_BEGIN}\n{body}\nX-Api-Key: {_held_value(4800)}\n{later}\n"
    whole = redact(text)[0]
    assert whole == f"{PEM_BEGIN}\n{TAG}"
    for size in (64, 700, 1024, 4096):
        assert _fed(entry, _pieces(text, size)) == whole, size


def test_a_value_ending_below_the_hold_bound_still_matches_whole_text() -> None:
    text = f"X-Api-Key: {_held_value(4000)}; theme=dark\nafter"
    assert run_stream(_pieces(text, 1024)) == redact(text)


def test_a_bearer_value_past_the_bound_keeps_the_older_ceiling() -> None:
    # The production stream's own 4 KiB ceiling reads a Bearer value too: it still
    # replaces the header with the value and sends what follows the value.
    text = "Authorization: Bearer " + "B" * 6000
    assert _fed("production", [text, "!after"]) == TAG + "!after"


# ── Linear work on adversarial input ──

_HEADER = b64url_json({"alg": "HS256"})
_PAYLOAD = b64url_json({"sub": "x"})


def _adversarial() -> list[tuple[str, Callable[[int], str]]]:
    def fill(unit: str, lead: str = "") -> Callable[[int], str]:
        return lambda n: lead + (unit * (n // len(unit) + 1))[:n]

    return [
        ("ghp_near_miss", fill("ghp_" + "a" * 35 + " ")),
        ("ghp_glued", fill("ghp_")),
        ("eyj_dots", fill("eyJ.")),
        ("eyj_link_shape", fill("eyJ" + "A" * 96 + ".")),
        ("begin_headers", fill("-----" + "BEGIN ")),
        ("begin_typed", fill(PEM_BEGIN + " ")),
        ("key_ids_beside_secrets", fill(f"{aws_key_id()} {aws_secret()} ")),
        ("akia_eq", fill("AKIA=")),
        ("known_key_repeat", fill("aws_secret_access_key=")),
        ("known_key_json", fill('"SecretAccessKey": "')),
        ("arn_repeat", fill("arn:")),
        ("url_repeat", fill("https://")),
        ("url_nested_query", fill("a://h/?state=")),
        ("anthropic_near", fill("sk-ant-api0")),
        # Glued tokens: every ``pypi-`` glued to the last, and one long first token
        # whose every length could end where a second token starts.
        ("pypi_glued", fill("pypi-" + "x" * 8)),
        ("pair_long_first", fill(" pypi-" + "M" * 1024)),
        # A token glued after every link token, and after every secret beside a key ID.
        ("link_glued", fill(link_token() + "pypi-" + "x" * 8)),
        ("key_id_pair_glued", fill(f"{aws_key_id()} {aws_secret()}pypi-" + "x" * 8 + " ")),
        # A signed token on either side: a first token holding many ``eyJ``, a token
        # whose last segment could end where any of many second tokens starts, dotted
        # segments that each start a token, and a last segment of ``eyJ``.
        ("jose_glued_first", fill(" sk-proj-" + "eyJ" * 85)),
        ("jose_then_pypi", fill(" " + jwt() + "pypi-" * 400)),
        ("jose_headers", fill(_HEADER + "." + _PAYLOAD + ".")),
        ("jose_last_segment_eyj", fill(_HEADER + "." + _PAYLOAD + "." + "eyJ" * 666 + ".")),
        ("b64_run", fill("A")),
        ("session_run", fill("A", lead="SessionToken=")),
        ("mask_run_lower", fill("x")),
        ("mask_run_upper", fill("X")),
        ("star_run", fill("*")),
        ("plain", fill("lorem ipsum dolor ")),
        ("deep_quotes", fill('"\\"')),
        ("cookie_pairs", fill("cookie=AAAAAAAA; ")),
        ("cookie_header_pairs", fill("a=AAAAAAAA; cookie=B; ", lead="Cookie: ")),
        ("cookie_colon", fill("cookie: ")),
        # Every line dropped at the bound, each ending in text the next one is read with.
        (
            "dropped_lines_paired",
            fill("X-Api-Key: " + "aB5nQ7" * 900 + " Authorization: Basic" + " " * 1500 + "\nAb1\n"),
        ),
        (
            "kept_scheme_then_runs",
            fill(
                " " * 1024 + "\n" * 1024,
                lead="X-Api-Key: " + "aB5nQ7" * 900 + " Authorization: Basic" + " " * 1500 + "\n",
            ),
        ),
        (
            "dropped_line_long_runs",
            fill("id " + "\u200b" * 70 + " " * 70 + "\n" * 70, lead="X-Api-Key: " + "aB5nQ7" * 900),
        ),
    ]


def _streamed(text: str) -> None:
    s = StreamRedactor()
    for i in range(0, len(text), 4096):
        s.feed(text[i : i + 4096])
    s.flush()


@pytest.mark.parametrize("build", [pytest.param(b, id=n) for n, b in _adversarial()])
def test_adversarial_input_costs_linear_work_whole(build: Callable[[int], str]) -> None:
    assert_linear_work(build, redact)


@pytest.mark.parametrize("build", [pytest.param(b, id=n) for n, b in _adversarial()])
def test_adversarial_input_costs_linear_work_streamed(build: Callable[[int], str]) -> None:
    assert_linear_work(build, _streamed)


@pytest.mark.parametrize(
    "build",
    [pytest.param(b, id=n) for n, b in _adversarial() if n.startswith(("dropped_", "kept_"))],
)
def test_what_a_line_drop_keeps_costs_linear_work_in_the_production_stream(
    build: Callable[[int], str],
) -> None:
    assert_linear_work(build, lambda text: _fed("production", _pieces(text, 1024)))


@pytest.mark.parametrize("window", [' password="Zq8v', ' password="Zq8v Lm', ' password="Zq8v密'])
def test_an_open_unit_that_started_before_the_origin_still_holds(window: str) -> None:
    """The label sits in the look-behind (before ``origin``) and its value is
    still open, so the scan reports it open from ``origin`` instead of dropping it."""
    from kiro_crew.security.redaction_structured.engine import scan

    assert scan(window, final=False, origin=1).open_from == 1


def _glued_armour_headers() -> str:
    """A PGP block whose END line starts inside its BEGIN header runs to
    the next glued pair, past the look-behind; whole text then reads the EC header
    after it as unterminated and masks the tail."""
    pgp = PGP_BEGIN + PGP_END[5:]
    ec_begin = "-----BEGIN EC " "PRIVATE KEY-----"
    rows = "\\n".join(f"M{k:05d}Q" + synth(56, B64, 800 + k) for k in range(40))
    return (
        f"Cookie: theme={'a' * 9100}{pgp}\\n{rows}\\n{pgp}{ec_begin}"
        f"-----END {'X' * 58} "
        "PRIVATE KEY-----" + PEM_BEGIN_PLAIN + "\nTAIL M32702Z visible\n"
    )


@pytest.mark.parametrize("entry", ["structured", "production"])
@pytest.mark.parametrize(
    "first,size", [(0, 1), (0, 7), (0, 256), (0, 1024), (8200, 48), (8156, 1024), (8171, 4097)]
)
def test_a_block_past_the_look_behind_keeps_the_scan_where_whole_text_resumes_it(
    entry: str, first: int, size: int
) -> None:
    import kiro_crew.security as production

    text = _glued_armour_headers()
    whole = redact(text)[0]
    assert "M32702Z" not in whole
    s = StreamRedactor() if entry == "structured" else production.StreamRedactor()
    out = s.feed(text[:first]) if first else ""
    out += "".join(s.feed(text[i : i + size]) for i in range(first, len(text), size)) + s.flush()
    assert "M32702Z" not in out
    if entry == "structured":
        # The stream masks the cookie value at its hold bound and drops its line, which
        # names a key block: nothing after it is sent.
        assert out == "Cookie: theme=" + TAG


def test_a_completed_block_split_by_the_floor_keeps_its_retained_body_masked() -> None:
    import kiro_crew.security as production
    from kiro_crew.security.redaction_switch import always_scan

    ec_begin = "-----BEGIN EC " "PRIVATE KEY-----"
    text = (
        f"prefix {PEM_BEGIN}\nSYNTHETIC_ALPHA "
        + "q " * 2100
        + f"{ec_begin}\nSYNTHETIC_OMEGA\n{PEM_END}\n"
        + f"{PEM_BEGIN}\n{synth(64, B64, 41)}\n{PEM_END}\n"
    )
    with always_scan():
        whole = production.redact(text)
        stream = production.StreamRedactor()
        out = "".join(stream.feed(text[i : i + 64]) for i in range(0, len(text), 64))
        out += stream.flush()
    assert "SYNTHETIC_ALPHA" not in out
    assert "SYNTHETIC_OMEGA" not in out
    assert out == whole


#: A labelled fake password ahead of more than 4 KiB of text, so its base64 block is
#: past ``encoded.TEXT_HOLD_MAX`` before it ends (#57771).
_LONG_WRAPPED = "db_password=" + synth(40, B64, 71) + "\n" + "plain log text line\n" * 250


@pytest.mark.parametrize("entry", _ENTRIES)
@pytest.mark.parametrize("size", [1, 50, 997])
@pytest.mark.parametrize("sep", ["\n", "\r\n"])
def test_a_wrapped_block_past_the_hold_bound_sends_none_of_its_lines(
    entry: str, size: int, sep: str
) -> None:
    import base64

    from redaction_structured_cases import wrapped

    body = wrapped(base64.b64encode(_LONG_WRAPPED.encode()).decode(), 76, sep)
    out = _fed(entry, _pieces(f"$ base64 notes.txt{sep}{body}{sep}$ done", size))
    assert out.endswith(f"{sep}$ done")
    assert not any(line in out for line in body.split(sep) if len(line) >= 16)


@pytest.mark.parametrize("entry", _ENTRIES)
def test_the_line_under_a_withheld_wrapped_block_keeps_its_first_word(entry: str) -> None:
    import base64

    from redaction_structured_cases import wrapped

    body = wrapped(base64.b64encode(_LONG_WRAPPED.encode()).decode(), 76)
    out = _fed(entry, [f"$ cmd\n{body}\n", "Build finished successfully.\n"])
    assert out.endswith("]\nBuild finished successfully.\n")
    assert body[:76] not in out
    # 89 full lines and no padding: the word under them could be a last line.
    full = wrapped(base64.b64encode((_LONG_WRAPPED + "x" * 20).encode()).decode(), 76)
    assert len(full.rsplit("\n", 1)[1]) == 76
    for size in (1, 50, 997):
        out = _fed(entry, _pieces(f"$ cmd\n{full}\nnext_cmd args\n", size))
        assert out.endswith("]\nnext_cmd args\n"), size
        assert _fed(entry, _pieces(f"$ cmd\n{full}\ndone\n", size)).endswith("]\ndone\n"), size
        assert not any(line in out for line in full.split("\n")), size


@pytest.mark.parametrize("entry", _ENTRIES)
@pytest.mark.parametrize("size", [1, 50, 64, 65, 300, 997])
def test_a_wrapped_block_that_holds_no_credential_streams_as_written(entry: str, size: int) -> None:
    import base64

    from redaction_structured_cases import WRAPPED_BINARY, wrapped

    clean = "The staging database moved to the new host on Monday; see the runbook.\n" * 40
    for body in (WRAPPED_BINARY, wrapped(base64.b64encode(clean.encode()).decode(), 76)):
        text = f"-----BEGIN CERTIFICATE-----\n{body}\n-----END CERTIFICATE-----\n\n# next\n"
        assert _fed(entry, _pieces(text, size)) == text


def test_a_decided_block_is_kept_past_the_fixed_tail_hold() -> None:
    from kiro_crew.security.redaction_structured import encoded
    from kiro_crew.security.redaction_structured.stream import TAIL

    assert encoded._SETTLE > TAIL


@pytest.mark.parametrize("entry", _ENTRIES)
def test_a_long_clean_wrapped_block_fed_whole_is_not_held(entry: str) -> None:
    import base64

    from redaction_structured_cases import wrapped

    body = wrapped(base64.b64encode(b"Build finished.\n" * 288).decode(), 76)
    text = f"{body}\n$ "
    s = _new_stream(entry)
    out = s.feed(text)
    assert _held_back(s) <= 512
    for piece in _pieces(" next line of plain words\n" * 8, 7):
        out += s.feed(piece)
        assert _held_back(s) <= 512
    out += s.flush()
    # Past what a stream holds, its last line may be masked too; the text after it stays.
    assert out.startswith(body[:-200])
    assert out.endswith("\n$  next line of plain words\n" + " next line of plain words\n" * 7)
