"""A large artifact body is masked once for every caller, in a child, byte for byte as before."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import random
import subprocess
import sys
import threading
import types

import pytest

from kiro_crew import artifact_body_masking as body_masking
from kiro_crew import artifact_mask_child
from kiro_crew import loaded_code_fingerprint as fingerprint
from kiro_crew.dashboard.handlers.artifacts_parts import record_serialization
from kiro_crew.dashboard.handlers.artifacts_parts.record_serialization import _mask_content

_SIZE = body_masking.LARGE_BODY_CHARS + 200_000
_PIPE_CHUNK = 65_536
#: A real child here is stopped by its own timer well inside CI's per-test limit, and
#: every wait in these tests ends by this bound, the child's cleanup included.
_CHILD_DEADLINE_SECS = 45.0
_WAIT_SECS = 60.0
_POLL_TICK_SECS = 0.01  # flake-ok: a poll tick; no verdict reads its length
_TOO_SHORT_SECS = 0.05  # flake-ok: forces the timeout; a spawn start alone takes longer


#: A process outside pytest, the way a gateway runs: this test process's own modules
#: carry the suite's isolation patches, which are not the code a gateway has loaded.
_GATEWAY_SCRIPT = """
import json, random, sys
from kiro_crew import artifact_mask_child as m
runs, size = int(sys.argv[1]), int(sys.argv[2])
rnd = random.Random(runs)
words = ["aws_secret_access_key = " + "Q7x" * 14, "https://x.example/cb?token=" + "Zq8" * 20,
         "ghp_" + "a1" * 18, "password=hunter2", "AKIA" + "B" * 16, "open the chat"]
for _ in range(runs):
    m.mask(" ".join(rnd.choice(words) for _ in range(200)), ())
body = " ".join(rnd.choice(words) for _ in range(size // 20))
accepted = bool(size) and m.mask_in_child(body, ()) == m.mask(body, ())
print(json.dumps({"prints": m._loaded_fingerprints(), "accepted": accepted}))
"""


def _gateway_run(runs: int, size: int, seed: str) -> dict:
    env = {**os.environ, "PYTHONHASHSEED": seed}
    out = subprocess.run(
        [sys.executable, "-c", _GATEWAY_SCRIPT, str(runs), str(size)],
        capture_output=True,
        encoding="utf-8",
        env=env,
        timeout=_WAIT_SECS,  # flake-ok: a ceiling on a real child process, far past its run
        check=True,
    ).stdout
    return json.loads(out)


@pytest.fixture(scope="module")
def _gateway_prints() -> dict:
    return _gateway_run(1, 0, "1")["prints"]


@pytest.fixture(autouse=True)
def _fresh_cache(tmp_path, _floor_monkeypatch, _gateway_prints):
    # A masking child inherits the working directory: keep it in this test's own.
    _floor_monkeypatch.chdir(tmp_path)
    _floor_monkeypatch.setattr(
        artifact_mask_child,
        "CHILD_TIMEOUT_SECS",
        _CHILD_DEADLINE_SECS,  # flake-ok: a ceiling on a real child, far past its run time
    )
    _floor_monkeypatch.setattr(artifact_mask_child, "_FINGERPRINTS", dict(_gateway_prints))
    body_masking._clear_for_tests()
    yield
    body_masking._clear_for_tests()


def _secret(rnd: random.Random) -> str:
    """A made-up value in a shape the credential pass masks."""
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    return "aws_secret_access_key = " + "".join(rnd.choice(alphabet) for _ in range(40))


def _doc(kind: str, size: int = _SIZE) -> str:
    rnd = random.Random(kind)
    words = "open the chat press save panel bot memory step guide".split()
    parts = ["<!doctype html><html><body>"]
    i = 0
    while sum(map(len, parts)) < size:
        i += 1
        para = " ".join(rnd.choice(words) for _ in range(40))
        if kind == "html":
            parts.append(f"<section><h2>Step {i}</h2><p>{para}</p></section>\n")
        elif kind == "b64":
            raw = base64.b64encode(rnd.randbytes(30_000)).decode()
            parts.append(f"<img alt='s{i}' src='data:image/png;base64,{raw}'>\n")
        elif kind == "js":
            parts.append(
                ";".join(
                    f"var a{i}_{k}=function(e){{return e.{rnd.choice(words)}}}" for k in range(50)
                )
            )
        else:
            data = ",".join(
                f'{{"t":"Step {k} \\"{rnd.choice(words)}\\"","b":"a\\nb \\u4e2d"}}'
                for k in range(20)
            )
            parts.append(
                f"<p>{para} 设置 → 聊天</p><script type='application/json'>[{data}]</script>\n"
            )
    return "".join(parts)[:size]


def _with_secrets(text: str) -> str:
    """*text* with made-up credentials at the start, the end, across pipe chunk edges,
    across the large-body threshold, and in a URL."""
    rnd = random.Random(7)
    cuts = [k * _PIPE_CHUNK - 10 for k in (1, 2, 7, 15)] + [body_masking.LARGE_BODY_CHARS - 10]
    out, at = [_secret(rnd) + "\n"], 0
    for cut in cuts:
        out.append(text[at:cut])
        out.append(" " + _secret(rnd) + " ")
        at = cut
    out.append(text[at:])
    out.append(" https://x.example/cb?token=" + "Zq8" * 20 + "\n" + _secret(rnd))
    return "".join(out)


@pytest.mark.parametrize("kind", ["html", "b64", "js", "mix"])
def test_a_large_body_masks_byte_for_byte_as_in_the_gateway(kind) -> None:
    text = _with_secrets(_doc(kind))
    before = _mask_content(text)
    assert before != text
    assert body_masking.masked_body(text, _mask_content) == before


class _CountedInFlight(dict):
    """The in-flight table, counting the callers that looked in it."""

    def __init__(self) -> None:
        super().__init__()
        self.asked = 0
        self.changed = threading.Condition()

    def get(self, key, default=None):
        with self.changed:
            self.asked += 1
            self.changed.notify_all()
        return super().get(key, default)


def test_five_callers_at_once_share_one_pass(monkeypatch) -> None:
    text = _with_secrets(_doc("mix"))
    runs: list[int] = []
    release = threading.Event()
    in_flight = _CountedInFlight()
    monkeypatch.setattr(body_masking, "_IN_FLIGHT", in_flight)

    def held_pass(body, prefixes, **_kwargs):
        # A stand-in for the child that answers once every caller has asked.
        runs.append(1)
        assert release.wait(_WAIT_SECS), "the callers never all asked"
        return artifact_mask_child.mask(body, prefixes)

    monkeypatch.setattr(artifact_mask_child, "mask_in_child", held_pass)
    results: list[str] = []
    threads = [
        threading.Thread(
            target=lambda: results.append(body_masking.masked_body(text, _mask_content))
        )
        for _ in range(5)
    ]
    for t in threads:
        t.start()
    with in_flight.changed:
        assert in_flight.changed.wait_for(lambda: in_flight.asked >= 5, _WAIT_SECS)
    release.set()
    for t in threads:
        t.join(timeout=_WAIT_SECS)
        assert not t.is_alive(), "a caller never got its masked body"
    assert len(runs) == 1
    assert results == [_mask_content(text)] * 5
    # The next caller reads the kept masked text, with no second pass.
    assert body_masking.masked_body(text, _mask_content) == results[0]
    assert len(runs) == 1


def test_the_event_loop_keeps_running_while_five_callers_wait(monkeypatch) -> None:
    # The loop's lag is measured in the pull request, not asserted here (a bound
    # on a wall time is not a steady verdict on a loaded runner). What holds the
    # lag down is checked instead: no masking pass runs in this process, so no
    # gateway thread holds the GIL for the scan, and the loop keeps ticking.
    text = _with_secrets(_doc("mix", 3_000_000))
    expected = _mask_content(text)

    def not_here(*_args, **_kwargs):
        raise AssertionError("a large body was masked in the gateway process")

    monkeypatch.setattr(record_serialization, "redact_credentials", not_here)
    monkeypatch.setattr(record_serialization, "redact_exfiltration_urls", not_here)
    monkeypatch.setattr(artifact_mask_child, "mask", not_here)

    async def run() -> tuple[int, list[str]]:
        ticks = 0
        tasks = [
            asyncio.create_task(asyncio.to_thread(body_masking.masked_body, text, _mask_content))
            for _ in range(5)
        ]
        waiting = asyncio.gather(*tasks)
        # Bounded: the child's own timer ends the pass by _CHILD_DEADLINE_SECS.
        while not waiting.done():
            await asyncio.wait([waiting], timeout=_POLL_TICK_SECS)
            ticks += 1
        return ticks, waiting.result()

    ticks, results = asyncio.run(run())
    assert results == [expected] * 5
    assert ticks >= 1


def test_a_failed_child_masks_in_the_gateway_and_says_so(monkeypatch, caplog) -> None:
    text = _with_secrets(_doc("html"))

    def broken(*_a, **_k):
        raise artifact_mask_child.ChildMaskFailed("could not start")

    monkeypatch.setattr(artifact_mask_child, "mask_in_child", broken)
    with caplog.at_level(logging.WARNING, logger=body_masking.__name__):
        assert body_masking.masked_body(text, _mask_content) == _mask_content(text)
    assert "masking it in the gateway" in caplog.text


def test_a_failed_pass_raises_and_never_returns_the_raw_body(monkeypatch) -> None:
    text = _with_secrets(_doc("html"))

    def broken(*_a, **_k):
        raise artifact_mask_child.ChildMaskFailed("could not start")

    def failing(*_a, **_k):
        raise ValueError("boom")

    monkeypatch.setattr(artifact_mask_child, "mask_in_child", broken)
    monkeypatch.setattr(artifact_mask_child, "mask", failing)
    with pytest.raises(ValueError):
        body_masking.masked_body(text, _mask_content)
    # Nothing was kept, so the next call tries again.


def test_the_cache_keeps_masked_text_only_within_its_bound(monkeypatch) -> None:
    monkeypatch.setattr(body_masking, "CACHE_MAX_CHARS", 2 * _SIZE + 10_000)
    monkeypatch.setattr(
        artifact_mask_child, "mask_in_child", lambda text, p: artifact_mask_child.mask(text, p)
    )
    bodies = [_with_secrets(_doc(kind)) for kind in ("html", "js", "b64")]
    for body in bodies:
        body_masking.masked_body(body, _mask_content)
    kept = list(body_masking._CACHE.values())
    assert len(kept) == 2
    assert body_masking._CACHED_CHARS == sum(map(len, kept)) <= body_masking.CACHE_MAX_CHARS
    assert all(value not in bodies for value in kept)


def test_a_small_body_masks_in_the_callers_thread(monkeypatch) -> None:
    monkeypatch.setattr(
        artifact_mask_child, "mask_in_child", lambda *_a, **_k: pytest.fail("no child")
    )
    text = _with_secrets(_doc("html", 2_000))[:3_000]
    assert body_masking.masked_body(text, _mask_content) == _mask_content(text)


def test_a_child_that_cannot_start_falls_back_to_the_gateway(monkeypatch) -> None:
    import multiprocessing.context as mp_context

    def no_start(self):
        raise OSError("no processes left")

    monkeypatch.setattr(mp_context.SpawnProcess, "start", no_start)
    text = _with_secrets(_doc("html"))
    with pytest.raises(artifact_mask_child.ChildMaskFailed):
        artifact_mask_child.mask_in_child(text, ())
    assert body_masking.masked_body(text, _mask_content) == _mask_content(text)


def test_a_child_that_outlives_its_timeout_is_stopped() -> None:
    text = _with_secrets(_doc("mix"))
    with pytest.raises(artifact_mask_child.ChildMaskTimedOut, match="timed out"):
        artifact_mask_child.mask_in_child(
            text, (), timeout=_TOO_SHORT_SECS  # flake-ok: forces the timeout on purpose
        )


def test_a_timed_out_child_fails_the_read_without_a_second_scan(monkeypatch) -> None:
    text = _with_secrets(_doc("html"))

    def out_of_time(*_a, **_k):
        raise artifact_mask_child.ChildMaskTimedOut("timed out")

    def not_here(*_a, **_k):
        raise AssertionError("the scan started again in the gateway")

    monkeypatch.setattr(artifact_mask_child, "mask_in_child", out_of_time)
    monkeypatch.setattr(artifact_mask_child, "mask", not_here)
    with pytest.raises(artifact_mask_child.ChildMaskTimedOut):
        body_masking.masked_body(text, _mask_content)


def test_a_child_of_another_version_is_not_trusted(monkeypatch, caplog) -> None:
    # The child is spawned and loads the real version; the gateway reads another one.
    monkeypatch.setattr(artifact_mask_child, "_version", lambda: "0.0.0+other")
    text = _with_secrets(_doc("html"))
    with pytest.raises(artifact_mask_child.ChildMaskFailed, match="version"):
        artifact_mask_child.mask_in_child(text, ())
    with caplog.at_level(logging.WARNING, logger=body_masking.__name__):
        assert body_masking.masked_body(text, _mask_content) == _mask_content(text)
    assert "masking it in the gateway" in caplog.text


_RULES_SOURCE = """
import re

RULES = (re.compile(r"aws_secret_access_key = \\S+"), "ghp_")
TABLE = {"b64": "ABC+/", "hex": "0123456789abcdef"}
LENGTHS = range(6, 11)
_SEEN = {}


class Waiter:
    def __init__(self):
        self.name = "shutdown"
        self._event = None


WAITER = Waiter()


def mask(text):
    _SEEN[text] = len(text)
    return RULES[0].sub("[masked]", text)
"""


def _module(source: str, filename: str) -> types.ModuleType:
    """*source* loaded as a ``kiro_crew`` module, as if read from *filename*."""
    module = types.ModuleType("kiro_crew._fingerprint_probe")
    module.__file__ = filename
    exec(compile(source, filename, "exec"), module.__dict__)
    return module


def test_the_same_code_has_one_fingerprint_whatever_its_file_name() -> None:
    # A packed build loads a module from an archive under another name: same code.
    one = _module(_RULES_SOURCE, "/a/kiro_crew/rules.py")
    other = _module(_RULES_SOURCE, "C:\\app\\kiro_crew.zip\\kiro_crew\\rules.py")
    assert fingerprint.module_fingerprint(one) == fingerprint.module_fingerprint(other)


def test_runtime_state_is_left_out_of_the_fingerprint() -> None:
    module = _module(_RULES_SOURCE, "rules.py")
    before = fingerprint.module_fingerprint(module)
    for n in range(50):
        module.mask(f"text {n}")
    module.WAITER._event = object()  # another module sets it at run time
    assert fingerprint.module_fingerprint(module) == before


@pytest.mark.parametrize(
    "old, new",
    [
        ("\\S+", "\\w+"),  # a rule's pattern
        ('"0123456789abcdef"', '"0123456789abcde"'),  # a table entry
        ("range(6, 11)", "range(6, 30)"),  # a range rule
        ('"shutdown"', '"stop"'),  # a fixed field of an object
        ('"[masked]"', '"[hidden]"'),  # a function's constant
        ("RULES[0].sub", "RULES[0].subn"),  # a function's code
    ],
)
def test_a_changed_rule_or_function_changes_the_fingerprint(old, new) -> None:
    assert old in _RULES_SOURCE
    before = fingerprint.module_fingerprint(_module(_RULES_SOURCE, "rules.py"))
    after = fingerprint.module_fingerprint(_module(_RULES_SOURCE.replace(old, new), "rules.py"))
    assert before != after


def test_a_gateway_that_ran_a_while_accepts_a_fresh_child(_gateway_prints) -> None:
    # Another hash seed, 300 bodies masked first; the child it spawns is fresh, as is
    # a process an in-app update started with exec.
    ran = _gateway_run(300, body_masking.LARGE_BODY_CHARS + 1_000, "7")
    assert ran["accepted"]
    assert ran["prints"] == _gateway_prints


def test_a_gateway_that_never_masked_a_body_accepts_a_fresh_child() -> None:
    # Most rule modules load on first use: the gateway loads them before it compares.
    assert _gateway_run(0, body_masking.LARGE_BODY_CHARS + 1_000, "3")["accepted"]


def test_a_child_that_ran_code_the_gateway_never_loaded_is_refused(_gateway_prints) -> None:
    theirs = dict(_gateway_prints)
    theirs["kiro_crew.never_loaded_here"] = "0" * 64
    assert "has not loaded" in artifact_mask_child._code_differs(theirs)


def test_a_child_that_left_out_the_masking_code_is_refused() -> None:
    assert "did not fingerprint" in artifact_mask_child._code_differs({})


@pytest.mark.parametrize(
    "raw",
    [
        b"\x80not json",
        b"[1, 2]",
        b'{"status": "ok", "value": "x", "version": "1"}',
        b'{"status": "done", "value": "x", "version": "1", "fingerprints": {}}',
        b'{"status": "ok", "value": 3, "version": "1", "fingerprints": {}}',
        b'{"status": "ok", "value": "x", "version": "1", "fingerprints": {"a": 4}}',
        b'{"status": "ok", "value": "x", "version": "1", "fingerprints": []}',
    ],
)
def test_an_answer_that_is_not_well_formed_is_refused(raw) -> None:
    with pytest.raises(artifact_mask_child.ChildMaskFailed, match="not well formed"):
        artifact_mask_child._decode(raw)


def test_the_answer_carries_text_the_pipe_format_could_mangle() -> None:
    reply = {
        "status": "ok",
        "value": "设置 \ud800 \x00",
        "version": "1",
        "fingerprints": {"a": "b"},
    }
    assert artifact_mask_child._decode(artifact_mask_child._encode(reply)) == (
        "ok",
        "设置 \ud800 \x00",
        "1",
        {"a": "b"},
    )


def test_a_child_whose_code_changed_masks_in_the_gateway(monkeypatch, caplog) -> None:
    # The gateway's own fingerprint of one rule module now reads as other code.
    other = {**artifact_mask_child._FINGERPRINTS, "kiro_crew.security.redaction": "0" * 64}
    monkeypatch.setattr(artifact_mask_child, "_FINGERPRINTS", other)
    text = _with_secrets(_doc("html"))
    with pytest.raises(artifact_mask_child.ChildMaskFailed, match="other masking code"):
        artifact_mask_child.mask_in_child(text, ())
    with caplog.at_level(logging.WARNING, logger=body_masking.__name__):
        assert body_masking.masked_body(text, _mask_content) == _mask_content(text)
    assert "masking it in the gateway" in caplog.text


def test_an_untouched_install_masks_in_the_child(caplog) -> None:
    text = _with_secrets(_doc("html"))
    with caplog.at_level(logging.INFO, logger=artifact_mask_child.__name__):
        assert artifact_mask_child.mask_in_child(text, ()) == _mask_content(text)
    assert "in a child in" in caplog.text


def test_a_companion_prefix_set_reaches_the_child(monkeypatch) -> None:
    from kiro_crew.security import redaction

    prefix = "https://approve.example/ok"
    monkeypatch.setattr(redaction, "_token_param_exempt_prefixes", lambda: (prefix,))
    link = f" {prefix}?token=" + "Zq8" * 20 + " "
    text = _with_secrets(_doc("html")) + link
    before = _mask_content(text)
    assert body_masking.masked_body(text, _mask_content) == before
    # The snapshot is part of the key: another set masks again.
    monkeypatch.setattr(redaction, "_token_param_exempt_prefixes", lambda: ())
    assert body_masking.masked_body(text, _mask_content) == _mask_content(text)
