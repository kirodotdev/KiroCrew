"""A large artifact body is masked once for every caller, in a child, byte for byte as before."""

from __future__ import annotations

import asyncio
import base64
import logging
import random
import threading

import pytest

from kiro_crew import artifact_body_masking as body_masking
from kiro_crew import artifact_mask_child
from kiro_crew.dashboard.handlers.artifacts_parts import record_serialization
from kiro_crew.dashboard.handlers.artifacts_parts.record_serialization import _mask_content

_SIZE = body_masking.LARGE_BODY_CHARS + 200_000
_PIPE_CHUNK = 65_536


@pytest.fixture(autouse=True)
def _fresh_cache(tmp_path, _floor_monkeypatch):
    # A masking child inherits the working directory: keep it in this test's own.
    _floor_monkeypatch.chdir(tmp_path)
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


def test_five_callers_at_once_share_one_pass(monkeypatch) -> None:
    text = _with_secrets(_doc("mix"))
    runs: list[int] = []
    real = artifact_mask_child.mask_in_child

    def counting(*args, **kwargs):
        runs.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(artifact_mask_child, "mask_in_child", counting)
    results: list[str] = []
    threads = [
        threading.Thread(
            target=lambda: results.append(body_masking.masked_body(text, _mask_content))
        )
        for _ in range(5)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=artifact_mask_child.CHILD_TIMEOUT_SECS + 30)
        assert not t.is_alive(), "a caller never got its masked body"
    assert len(runs) == 1
    assert len(results) == 5 and len(set(results)) == 1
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
        # Bounded: the child's own timer ends every pass by CHILD_TIMEOUT_SECS.
        while not waiting.done():
            await asyncio.wait(
                [waiting], timeout=0.01
            )  # flake-ok: a poll tick; no verdict reads its length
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
    assert not body_masking._CACHE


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
    with pytest.raises(artifact_mask_child.ChildMaskFailed, match="timed out"):
        artifact_mask_child.mask_in_child(
            text, (), timeout=0.05
        )  # flake-ok: forces the timeout; a spawn start alone takes longer


def test_a_child_running_other_code_is_not_trusted(monkeypatch, caplog) -> None:
    monkeypatch.setitem(
        artifact_mask_child._GATEWAY_CODE, "kiro_crew.security.redaction", ("file", "older")
    )
    text = _with_secrets(_doc("html"))
    with pytest.raises(artifact_mask_child.ChildMaskFailed, match="changed"):
        artifact_mask_child.mask_in_child(text, ())
    with caplog.at_level(logging.WARNING, logger=body_masking.__name__):
        assert body_masking.masked_body(text, _mask_content) == _mask_content(text)
    assert "masking it in the gateway" in caplog.text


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


def _probe_module(monkeypatch, tmp_path, name: str):
    import os
    import sys
    import types

    loose = tmp_path / f"{name}.py"
    loose.write_text("A = 1\n")
    module = types.ModuleType(f"kiro_crew._probe_{name}")
    module.__file__ = str(loose)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(artifact_mask_child, "_GATEWAY_CODE", {})
    return module, loose, os.path.normcase(os.path.abspath(loose))


def test_a_module_is_named_by_its_content_or_its_archive_row(monkeypatch, tmp_path) -> None:
    import os
    import sys
    import types

    module, loose, key = _probe_module(monkeypatch, tmp_path, "loose")
    packed = types.ModuleType("kiro_crew._probe_packed")
    packed.__file__ = str(tmp_path / "gone" / "packed.py")
    packed.__loader__ = types.SimpleNamespace(archive=object(), row=(False, 0, 7, 0, 0, 1234))
    monkeypatch.setitem(sys.modules, packed.__name__, packed)
    monkeypatch.setitem(artifact_mask_child._START_FILES, key, artifact_mask_child._file_state(key))
    first = artifact_mask_child.code_view()
    assert first[packed.__name__] == ("packed", "7", "1234")
    assert not artifact_mask_child._runs_other_code(first)
    os.utime(loose, ns=(0, 9 * 10**18))
    assert artifact_mask_child.code_view()[module.__name__] == first[module.__name__]
    loose.write_text("A = 2\n")
    assert artifact_mask_child._runs_other_code(artifact_mask_child.code_view())


def test_a_module_whose_file_changed_since_start_is_not_trusted(monkeypatch, tmp_path) -> None:
    _module, _loose, key = _probe_module(monkeypatch, tmp_path, "started")
    monkeypatch.setitem(artifact_mask_child._START_FILES, key, (0, 0, 0))
    assert artifact_mask_child._runs_other_code(artifact_mask_child.code_view())


def test_a_module_the_gateway_loads_late_is_held_to_its_file_at_start(
    monkeypatch, tmp_path
) -> None:
    import os

    from kiro_crew.security import redaction

    start = artifact_mask_child._START_FILES
    assert os.path.normcase(os.path.abspath(redaction.__file__)) in start
    _module, _loose, key = _probe_module(monkeypatch, tmp_path, "late")
    assert key not in start
    assert artifact_mask_child._runs_other_code(artifact_mask_child.code_view())


def test_an_unreadable_module_is_never_the_same_code(monkeypatch) -> None:
    monkeypatch.setitem(
        artifact_mask_child._GATEWAY_CODE,
        "kiro_crew.security.redaction",
        artifact_mask_child._UNREADABLE,
    )
    view = {"kiro_crew.security.redaction": artifact_mask_child._UNREADABLE}
    assert artifact_mask_child._runs_other_code(view)
