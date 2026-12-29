"""A one-shot ssh run keeps a bounded part of what the far side prints.

One real child exercises OS pipe buffering and peak memory. StreamReader
stand-ins exercise the parsing and display boundaries without starting ssh.
"""

from __future__ import annotations

import asyncio
import os
import random
import string
import sys
import tracemalloc

import pytest

from kiro_crew.instances import diagnostics as diag
from kiro_crew.instances import token_mint as tm
from kiro_crew.testing.wait import default_timeout

_MB = 1024 * 1024
# Split so the literal key armour never sits whole in the source.
_PEM_BEGIN = "-----BEGIN " "PRIVATE KEY-----"
_PEM_END = "-----END " "PRIVATE KEY-----"

# Pours the asked-for bytes to stderr, then stdout, each ending in a given line.
_FAKE_SSH = """\
import os, sys

out_n, err_n, rc = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
out_end, err_end = sys.argv[4], sys.argv[5]
block = (b"x" * 1023 + b"\\n") * 64


def pour(fd, n, end):
    while n > 0:
        n -= os.write(fd, block[: min(n, len(block))])
    if end:
        data = end.encode() + b"\\n"
        while data:
            data = data[os.write(fd, data):]


pour(2, err_n, err_end)
pour(1, out_n, out_end)
sys.exit(rc)
"""


@pytest.fixture
def real_child(tmp_path, monkeypatch):
    """Point every one-shot ssh spawn at the stand-in, with the given output."""
    script = tmp_path / "fake_ssh.py"
    script.write_text(_FAKE_SSH, encoding="utf-8")

    def arm(out_n: int, err_n: int, rc: int, out_end: str = "", err_end: str = "") -> None:
        argv = [sys.executable, str(script), str(out_n), str(err_n), str(rc), out_end, err_end]

        def spawn_argv_env(_argv):
            return list(argv), dict(os.environ)

        monkeypatch.setattr(tm, "ssh_spawn_argv_env", spawn_argv_env)
        monkeypatch.setattr(diag, "ssh_spawn_argv_env", spawn_argv_env)

    return arm


@pytest.fixture
def fake_ssh(monkeypatch):
    def arm(out_n, err_n, rc, out_end="", err_end="", *, out_start="", err_start="", fill=None):
        block = fill if fill is not None else (b"x" * 1023 + b"\n") * 64

        def stream(n, start, end):
            reader = asyncio.StreamReader()
            reader.feed_data(start.encode())
            while n:
                size = min(n, len(block))
                reader.feed_data(block[:size])
                n -= size
            if end:
                reader.feed_data(end.encode() + b"\n")
            reader.feed_eof()
            return reader

        class Process:
            pid = 123
            returncode = rc

            async def wait(self):
                return self.returncode

            def kill(self):
                self.returncode = -9

        async def spawn(*args, **kwargs):
            proc = Process()
            proc.stdout = stream(out_n, out_start, out_end)
            proc.stderr = stream(err_n, err_start, err_end)
            return proc

        for module in (tm, diag):
            monkeypatch.setattr(module, "ssh_spawn_argv_env", lambda argv: (argv, {}))
            monkeypatch.setattr(module, "spawn_one_shot_ssh", spawn)

    return arm


def _pipe(text):
    pipe = tm._HeadAndTail()
    pipe.keep(text.encode())
    return pipe


@pytest.fixture
def redacted_sizes(monkeypatch):
    """The length of every text the mint's redactor is handed."""
    sizes: list[int] = []
    real = tm.redact

    def recording(text, *a, **k):
        sizes.append(len(text))
        return real(text, *a, **k)

    monkeypatch.setattr(tm, "redact", recording)
    return sizes


def _peak(coro_fn):
    """Run *coro_fn()*; return its result and the traced memory peak above the start."""
    owned = not tracemalloc.is_tracing()
    if owned:
        tracemalloc.start()
    try:
        base = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        result = asyncio.run(coro_fn())
        peak = tracemalloc.get_traced_memory()[1] - base
    finally:
        if owned:
            tracemalloc.stop()
    return result, peak


@pytest.mark.xdist_group(name="token_mint_caps")
def test_mint_keeps_memory_flat_and_still_finds_the_token(real_child):
    real_child(100 * _MB, 5 * _MB, 0, out_end="http://localhost:7777/?token=eyJTAILTOKEN")

    token, peak = _peak(lambda: tm.mint_remote_token("cd-1", timeout_secs=default_timeout()))

    assert token == "eyJTAILTOKEN"
    assert peak < 16 * _MB, peak


def test_mint_failure_shows_a_bounded_stderr_tail(fake_ssh, redacted_sizes):
    fake_ssh(1 * _MB, 300 * 1024, 1, err_end="the real reason")

    async def mint():
        with pytest.raises(tm.TokenMintError) as err:
            await tm.mint_remote_token("cd-1", timeout_secs=default_timeout())
        return str(err.value)

    message, peak = _peak(mint)

    assert "the real reason" in message
    assert len(message) < 4 * tm._OUTPUT_SCAN_CHARS
    assert max(redacted_sizes) <= 2 * tm._KEPT_PIPE_BYTES
    assert peak < 16 * _MB, peak


def test_mint_failure_omits_stderr_after_the_gap(fake_ssh, redacted_sizes):
    fake_ssh(1 * _MB, 2 * _MB, 1, err_end="after the gap")

    async def mint():
        with pytest.raises(tm.TokenMintError) as err:
            await tm.mint_remote_token("cd-1", timeout_secs=default_timeout())
        return str(err.value)

    message, peak = _peak(mint)

    assert "<rest of stderr omitted>" in message
    assert "after the gap" not in message
    assert len(message) < 4 * tm._OUTPUT_SCAN_CHARS
    assert max(redacted_sizes) <= 2 * tm._KEPT_PIPE_BYTES
    assert peak < 16 * _MB, peak


@pytest.fixture
def split_key_stderr():
    rng = random.Random(47)
    secret = "".join(rng.choices(string.ascii_letters + string.digits + "+/", k=40))
    line = "diagnostic line\n"
    room = tm._KEPT_PIPE_BYTES - len(secret) - 1
    head = (line * (room // len(line) + 1))[:room] + " " + secret
    return secret, head + "\nAKIA" + "7" * 16 + "\n" + line * (tm._KEPT_PIPE_BYTES // len(line) + 1)


@pytest.mark.parametrize("keep_end", [True, False], ids=["tail", "head"])
def test_dropped_stderr_withholds_secret_before_its_id(split_key_stderr, keep_end):
    secret, text = split_key_stderr
    pipe = _pipe(text)
    assert pipe.dropped and pipe.whole_head().endswith(secret.encode())
    shown = asyncio.run(tm._redacted_stderr(pipe, keep_end=keep_end, limit=tm._KEPT_PIPE_BYTES))
    assert secret not in shown
    assert shown.endswith("<rest of stderr omitted>")


def test_mint_error_withholds_secret_before_its_id(fake_ssh, split_key_stderr):
    secret, text = split_key_stderr
    fake_ssh(0, 0, 1, err_start=text)
    with pytest.raises(tm.TokenMintError) as error:
        asyncio.run(tm.mint_remote_token("cd-1"))
    assert secret not in str(error.value)
    assert "<rest of stderr omitted>" in str(error.value)


def test_a_key_block_whose_begin_fell_in_the_dropped_middle_is_not_shown():
    body_line = b"MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7Vx3qR8sLmT2a\n"
    pipe = tm._HeadAndTail()
    pipe.keep(b"diagnostic line\n" * (300 * 1024 // 16))
    pipe.keep(_PEM_BEGIN.encode() + b"\n" + body_line * (300 * 1024 // len(body_line)))
    pipe.keep(_PEM_END.encode() + b"\nssh: the real reason\n")

    shown = asyncio.run(tm._redacted_stderr(pipe, keep_end=True))

    assert body_line[:24].decode() not in shown


def test_remote_run_failure_is_bounded_and_keeps_the_stderr_head(fake_ssh, redacted_sizes):
    fake_ssh(2 * _MB, 2 * _MB, 3, out_end="stdout reason", err_start="first reason\n")

    (rc, detail), peak = _peak(
        lambda: tm.run_remote_kirocrew(
            "cd-1", "update", timeout_secs=default_timeout(), stdout_tail=True
        )
    )

    assert rc == 3
    assert detail.startswith("first reason")
    assert "<rest of stderr omitted>" in detail
    assert "stdout reason" in detail
    assert max(redacted_sizes) <= 2 * tm._KEPT_PIPE_BYTES
    assert peak < 16 * _MB, peak


def test_remote_run_shows_the_start_of_a_long_stderr():
    long_err = "error: the first line\n" + "noise\n" * 2000

    shown = asyncio.run(tm._redacted_stderr(_pipe(long_err), keep_end=False))[:300]

    assert shown.startswith("error: the first line")


def test_diagnostic_probes_keep_a_bounded_part(fake_ssh):
    cap = 2 * tm._KEPT_PIPE_BYTES + len(tm._MIDDLE_DROPPED) + 1

    fake_ssh(0, 2 * _MB, 255, err_end="Permission denied (publickey)")
    (ok, stderr), peak = _peak(lambda: diag._run_ok(["ssh"], default_timeout()))
    assert not ok
    assert len(stderr) <= cap
    assert stderr.rstrip().endswith("Permission denied (publickey)")
    assert peak < 16 * _MB, peak

    fake_ssh(2 * _MB, 0, 0, out_end="200")
    out, peak = _peak(lambda: diag._run_stdout(["ssh"], default_timeout()))
    assert out is not None and len(out) <= cap
    assert out.rstrip().endswith("200")
    assert peak < 16 * _MB, peak


@pytest.mark.parametrize("keep_end", [True, False], ids=["tail", "head"])
def test_a_cut_between_a_label_and_its_secret_shows_no_secret(keep_end):
    secret = "q8ZrT2mWv4LkPn7XsY1bHd3FgJc6"
    room = tm._OUTPUT_SCAN_CHARS
    if keep_end:
        # The window's first character is the space after "Bearer".
        rest = " " + secret + "\n" + "ssh: the real reason\n"
        text = "y\n" * 3000 + "Authorization: Bearer" + rest + "z" * (room - len(rest) - 1) + "\n"
        assert text[-room:].startswith(" " + secret)
    else:
        # The window ends inside the secret, after its label.
        lead = "ssh: the real reason\n" + "y" * (room - 50) + "\nAuthorization: Bearer "
        text = lead + secret + "\n" + "z\n" * 3000
        assert len(lead) < room < len(lead) + len(secret)

    shown = asyncio.run(tm._redacted_stderr(_pipe(text), keep_end=keep_end))

    assert secret[:6] not in shown
    assert "the real reason" in shown


def test_a_cut_between_a_label_and_its_value_on_the_next_line_shows_no_secret():
    secret = "ReviewCanary8q2tA6nB9x4p"
    text = "y\n" * 3000 + "Authorization: Bearer\n" + secret + "\n"
    text += "x" * (tm._OUTPUT_SCAN_CHARS - len(secret) - 2) + "\n"
    assert text[-tm._OUTPUT_SCAN_CHARS :].startswith(secret)

    shown = asyncio.run(tm._redacted_stderr(_pipe(text), keep_end=True))

    assert secret not in shown


@pytest.mark.parametrize("shift", [-1, 0, 1, 15], ids=["before", "at", "after", "in-type"])
def test_a_tail_cut_at_or_inside_a_key_block_with_no_end_shows_none_of_it(shift):
    body_line = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7Vx3qR8sLmT2a"
    block = _PEM_BEGIN + "\n" + (body_line + "\n") * 30
    # The cut lands *shift* characters past the first "-" of the BEGIN line.
    pad = tm._OUTPUT_SCAN_CHARS - len(block) + shift
    text = "y\n" * 3000 + block + "z" * pad
    assert text.index("-----BEGIN") - (len(text) - tm._OUTPUT_SCAN_CHARS) == -shift

    shown = asyncio.run(tm._redacted_stderr(_pipe(text), keep_end=True))

    assert body_line[:24] not in shown


@pytest.mark.parametrize("with_end", [True, False], ids=["ended", "open"])
def test_a_cut_before_a_begin_on_the_same_line_hides_the_body(with_end):
    body_line = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7Vx3qR8sLmT2a"
    block = "notice: " + _PEM_BEGIN + "\n" + (body_line + "\n") * 30
    block += _PEM_END + "\nssh: the real reason\n" if with_end else ""
    # The cut lands on the space after "notice:", before the BEGIN marker.
    pad = tm._OUTPUT_SCAN_CHARS - len(block) + len("notice:")
    text = "y\n" * 3000 + block + "z" * pad
    assert text[-tm._OUTPUT_SCAN_CHARS :].startswith(" -----BEGIN")

    shown = asyncio.run(tm._redacted_stderr(_pipe(text), keep_end=True))

    assert body_line[:24] not in shown
    assert ("the real reason" in shown) is with_end


@pytest.mark.parametrize("keep_end", [True, False], ids=["tail", "head"])
def test_a_key_block_cut_from_its_armour_line_is_dropped(keep_end):
    body_line = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7Vx3qR8sLmT2a"
    block = _PEM_BEGIN + "\n" + (body_line + "\n") * 20 + _PEM_END + "\n"
    room = tm._OUTPUT_SCAN_CHARS
    if keep_end:
        # The window starts inside the block's BEGIN line.
        reason = "ssh: the real reason\n"
        filler = room - (len(block) - 5) - len(reason)
        text = "y\n" * 3000 + block + reason + "z" * (filler - 1) + "\n"
        assert block[5:] in text[-room:] and block not in text[-room:]
    else:
        # The window ends inside the block's body, before its END line.
        lead = "ssh: the real reason\n" + "y\n" * ((room - 600) // 2)
        text = lead + block + "z\n" * 3000
        assert block[:500] in text[:room] and block not in text[:room]

    shown = asyncio.run(tm._redacted_stderr(_pipe(text), keep_end=keep_end))

    assert body_line[:24] not in shown
    assert "the real reason" in shown


def test_a_line_split_by_a_cut_is_dropped_whole():
    pipe = tm._HeadAndTail()
    pipe.keep(b"a" * (tm._KEPT_PIPE_BYTES - 11) + b"\n?token=SPLIT")
    pipe.keep(b"b" * (3 * tm._KEPT_PIPE_BYTES))
    assert pipe.token() == ""
    pipe.keep(b"\n?token=WHOLE\n")

    kept = pipe.joined()

    assert len(kept) <= 2 * tm._KEPT_PIPE_BYTES + len(tm._MIDDLE_DROPPED) + 1
    assert b"SPLIT" not in kept
    assert tm.parse_token_from_stdout(kept.decode()) == "WHOLE"
    assert pipe.token() == "WHOLE"


def test_a_cut_between_lines_keeps_both_whole_lines():
    head_line = b"?token=HEADWHOLE\n"
    tail_line = b"?token=TAILWHOLE\n"
    pipe = tm._HeadAndTail()
    pipe.keep(b"a" * (tm._KEPT_PIPE_BYTES - len(head_line)) + head_line)
    pipe.keep(b"x\n" * tm._KEPT_PIPE_BYTES)
    pipe.keep(tail_line + b"\n" * (tm._KEPT_PIPE_BYTES - len(tail_line)))

    kept = pipe.joined()

    assert head_line in kept and tail_line in kept


def test_the_marker_sits_on_its_own_line_after_a_whole_head_line():
    line = b"?token=HEAD"
    pipe = tm._HeadAndTail()
    pipe.keep(b"a" * (tm._KEPT_PIPE_BYTES - len(line) - 1) + b"\n" + line)
    pipe.keep(b"\n" + b"x\n" * tm._KEPT_PIPE_BYTES)
    kept = pipe.joined().decode()

    assert tm.parse_token_from_stdout(kept) == "HEAD"
    assert pipe.token() == "HEAD"
    assert tm._MIDDLE_DROPPED + "\n" in kept.splitlines(keepends=True)


def test_a_dropped_stderr_omits_ssh_advisories_but_keeps_the_note():
    advisory = b"** WARNING: connection is not using a post-quantum key exchange algorithm."
    pipe = tm._HeadAndTail()
    pipe.keep(b"y" * (tm._KEPT_PIPE_BYTES - len(advisory) - 1) + b"\n" + advisory)
    pipe.keep(b"\n" + b"x\n" * tm._KEPT_PIPE_BYTES)
    shown = asyncio.run(tm._redacted_stderr(pipe, keep_end=True))

    assert "** WARNING" not in shown
    assert shown.endswith("<rest of stderr omitted>")


def test_a_cut_keeps_a_label_on_the_same_line_as_the_cut_word():
    secret = "ReviewCanary8q2tA6nB9x4p"
    pipe = tm._HeadAndTail()
    pipe.keep(
        b"x" * (3 * tm._KEPT_PIPE_BYTES) + b" Authorization: Bearer\n" + secret.encode() + b"\n"
    )

    assert secret not in tm._redacted_output_tail(pipe.stdout_tail())


def test_carriage_return_progress_keeps_the_final_token_line():
    pipe = tm._HeadAndTail()
    pipe.keep(b"progress 100%\r" * (3 * tm._KEPT_PIPE_BYTES // 14))
    pipe.keep(b"http://localhost:7777/?token=eyJAFTERPROGRESS\n")

    assert pipe.token() == "eyJAFTERPROGRESS"


def test_a_tail_with_no_line_end_is_dropped():
    pipe = tm._HeadAndTail()
    pipe.keep(b"c" * (3 * tm._KEPT_PIPE_BYTES) + b"?token=PARTIAL")

    assert b"PARTIAL" not in pipe.joined()


def test_mint_parses_a_url_after_unbroken_progress(fake_ssh):
    fake_ssh(_MB, 0, 0, out_end="http://localhost/?token=COMPLETE", fill=b"." * 65536)
    assert asyncio.run(tm.mint_remote_token("cd-1")) == "COMPLETE"


@pytest.mark.parametrize("rc", [0, 1], ids=["no-token", "failed"])
def test_stdout_display_never_reaches_back_across_the_gap(fake_ssh, rc):
    body = "synthetic-body-line\n"
    prefix = _PEM_BEGIN + "\n" + body * (tm._KEPT_PIPE_BYTES // len(body) + 1) + _PEM_END + "\n"
    fake_ssh(_MB, 0, rc, out_start=prefix, fill=b"." * 65536)
    with pytest.raises(tm.TokenMintError) as error:
        asyncio.run(tm.mint_remote_token("cd-1"))
    assert tm._CLIPPED_MARKER in str(error.value)
    assert body.strip() not in str(error.value)


def test_a_literal_gap_marker_in_short_stderr_is_ordinary_text(fake_ssh):
    text = tm._MIDDLE_DROPPED + "\nAuthorization: Bearer SyntheticCanaryXYZ123"
    fake_ssh(0, 0, 1, err_end=text)
    rc, detail = asyncio.run(tm.run_remote_kirocrew("cd-1", "update"))
    assert rc == 1
    assert detail == tm.redact(text)
    assert "SyntheticCanary" not in detail
