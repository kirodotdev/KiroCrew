"""A large artifact body is masked once for every caller, in a child, byte for byte as before."""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import random
import sys
import threading

import pytest

from kiro_crew import artifact_body_masking as body_masking
from kiro_crew import artifact_mask_child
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


@pytest.fixture(autouse=True)
def _fresh_cache(tmp_path, _floor_monkeypatch):
    # A masking child inherits the working directory: keep it in this test's own.
    _floor_monkeypatch.chdir(tmp_path)
    _floor_monkeypatch.setattr(
        artifact_mask_child,
        "CHILD_TIMEOUT_SECS",
        _CHILD_DEADLINE_SECS,  # flake-ok: a ceiling on a real child, far past its run time
    )
    _floor_monkeypatch.setattr(artifact_mask_child, "_STARTED", [])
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


def _changed_after(path, text: str, mark: float) -> None:
    """Write *text* to *path* until its change time is past *mark*.

    A file system stamps times at its own clock tick, so the write repeats until it
    lands on a later tick than the file the mark was read from.
    """
    for _ in range(1_000_000):
        path.write_text(text, encoding="utf-8")
        st = path.stat()
        if max(st.st_mtime, st.st_ctime) > mark:
            return
    raise AssertionError("the file system clock never moved")


def _loaded_from(monkeypatch, root, files) -> None:
    """Make *root* the package folder this process loaded, as the import would record it."""
    real = os.path.realpath(root)
    st = os.stat(real)
    recorded = (real, (st.st_dev, st.st_ino), frozenset(files))
    monkeypatch.setattr(artifact_mask_child, "_LOADED_PACKAGE", recorded)
    monkeypatch.setattr(artifact_mask_child, "_current_root", lambda: os.path.realpath(root))


@pytest.fixture
def _package(tmp_path, monkeypatch):
    """A package folder holding one module the "gateway" loaded at its start."""
    root = tmp_path / "pkg"
    root.mkdir()
    loaded = root / "rules.py"
    loaded.write_text("RULES = 1\n", encoding="utf-8")
    st = loaded.stat()
    started = max(st.st_mtime, st.st_ctime)
    monkeypatch.setattr(artifact_mask_child, "_STARTED", [started])
    _loaded_from(monkeypatch, root, {os.path.realpath(loaded)})
    monkeypatch.setattr(
        artifact_mask_child,
        "_START_MARGIN_SECS",
        0.0,  # flake-ok: no margin, so the test file's own stamp is the start
    )
    return root, loaded, started


def test_an_untouched_install_is_accepted(_package) -> None:
    _root, loaded, started = _package
    artifact_mask_child._STARTED[:] = [started + 1.0]
    assert artifact_mask_child._code_changed_since_start([str(loaded)]) is None


def test_the_files_this_process_loaded_pass_against_its_own_start() -> None:
    # The real start of this process and the real files it loaded, the masking code too.
    assert (
        artifact_mask_child._code_changed_since_start(artifact_mask_child._loaded_sources()) is None
    )


def test_a_file_edited_after_the_start_is_refused(_package) -> None:
    _root, loaded, started = _package
    _changed_after(loaded, "RULES = 2\n", started)
    assert "changed" in artifact_mask_child._code_changed_since_start([str(loaded)])


def test_a_swapped_checkout_of_the_same_version_is_refused(_package) -> None:
    root, loaded, started = _package
    other = root / "rules.py.new"
    _changed_after(other, "RULES = 2\n", started)
    os.replace(other, loaded)
    assert "changed" in artifact_mask_child._code_changed_since_start([str(loaded)])


@pytest.mark.skipif(sys.platform == "win32", reason="st_ctime is the creation time on Windows")
def test_an_mtime_set_back_is_still_refused(_package) -> None:
    _root, loaded, started = _package
    _changed_after(loaded, "RULES = 2\n", started)
    os.utime(loaded, (started - 3600.0, started - 3600.0))
    assert loaded.stat().st_mtime < started
    assert "changed" in artifact_mask_child._code_changed_since_start([str(loaded)])


def test_a_missing_file_is_refused(_package) -> None:
    root, loaded, started = _package
    artifact_mask_child._STARTED[:] = [started + 1.0]
    gone = str(root / "gone.py")
    assert "missing" in artifact_mask_child._code_changed_since_start([str(loaded), gone])


def test_a_file_outside_the_package_is_refused(_package, tmp_path) -> None:
    _root, loaded, started = _package
    outside = tmp_path / "rules.py"
    outside.write_text("RULES = 3\n", encoding="utf-8")
    artifact_mask_child._STARTED[:] = [started + 1.0]
    changed = artifact_mask_child._code_changed_since_start([str(loaded), str(outside)])
    assert "outside" in changed


def test_an_unknown_start_is_refused(_package) -> None:
    _root, loaded, _started = _package
    artifact_mask_child._STARTED[:] = [None]
    assert "unknown" in artifact_mask_child._code_changed_since_start([str(loaded)])


def test_a_package_folder_swapped_by_mv_is_refused(_package, tmp_path) -> None:
    root, loaded, started = _package
    other = tmp_path / "other"
    other.mkdir()
    (other / "rules.py").write_text("RULES = 2\n", encoding="utf-8")
    stamps = [os.stat(f) for f in (loaded, other / "rules.py")]
    artifact_mask_child._STARTED[:] = [max(max(s.st_mtime, s.st_ctime) for s in stamps) + 1.0]
    assert artifact_mask_child._code_changed_since_start([str(loaded)]) is None
    os.rename(root, tmp_path / "old")
    os.rename(other, root)
    assert "not the one" in artifact_mask_child._code_changed_since_start([str(loaded)])


def test_a_symlinked_root_pointed_elsewhere_is_refused(tmp_path, monkeypatch) -> None:
    trees = []
    for name in ("a", "b"):
        tree = tmp_path / name
        tree.mkdir()
        (tree / "rules.py").write_text("RULES = 1\n", encoding="utf-8")
        trees.append(tree)
    link = tmp_path / "current"
    try:
        os.symlink(trees[0], link, target_is_directory=True)
    except OSError:
        pytest.skip("this host cannot make a symlink")
    rules = os.path.realpath(link / "rules.py")
    _loaded_from(monkeypatch, link, {rules})
    stamps = [os.stat(t / "rules.py") for t in trees]
    # Past the margin: both trees were written before this start.
    started = max(max(s.st_mtime, s.st_ctime) for s in stamps) + 2.0
    monkeypatch.setattr(artifact_mask_child, "_STARTED", [started])
    assert artifact_mask_child._code_changed_since_start([rules]) is None
    os.remove(link)
    os.symlink(trees[1], link, target_is_directory=True)
    changed = artifact_mask_child._code_changed_since_start([str(link / "rules.py")])
    assert "not the one" in changed


def test_a_package_the_import_could_not_record_is_refused(_package, monkeypatch) -> None:
    _root, loaded, started = _package
    artifact_mask_child._STARTED[:] = [started + 1.0]
    monkeypatch.setattr(artifact_mask_child, "_LOADED_PACKAGE", None)
    assert "not the one" in artifact_mask_child._code_changed_since_start([str(loaded)])


def test_the_import_records_the_real_package(monkeypatch) -> None:
    root, identity, files = artifact_mask_child._record_package()
    assert root == os.path.realpath(os.path.dirname(artifact_mask_child.__file__))
    assert os.path.realpath(artifact_mask_child.__file__) in files
    st = os.stat(root)
    assert identity == (st.st_dev, st.st_ino)


def test_an_empty_source_list_is_refused(_package) -> None:
    assert "did not name" in artifact_mask_child._code_changed_since_start([])


def test_a_source_list_without_the_masking_modules_is_refused(_package) -> None:
    root, _loaded, started = _package
    other = root / "other.py"
    other.write_text("OTHER = 1\n", encoding="utf-8")
    artifact_mask_child._STARTED[:] = [started + 1.0]
    assert "did not name" in artifact_mask_child._code_changed_since_start([str(other)])


@pytest.mark.parametrize(
    "raw",
    [
        b"\x80not json",
        b"[1, 2]",
        b'{"status": "ok", "value": "x", "version": "1"}',
        b'{"status": "done", "value": "x", "version": "1", "sources": []}',
        b'{"status": "ok", "value": 3, "version": "1", "sources": []}',
        b'{"status": "ok", "value": "x", "version": "1", "sources": [4]}',
    ],
)
def test_an_answer_that_is_not_well_formed_is_refused(raw) -> None:
    with pytest.raises(artifact_mask_child.ChildMaskFailed, match="not well formed"):
        artifact_mask_child._decode(raw)


def test_the_answer_carries_text_the_pipe_format_could_mangle() -> None:
    reply = {"status": "ok", "value": "设置 \ud800 \x00", "version": "1", "sources": ["a"]}
    assert artifact_mask_child._decode(artifact_mask_child._encode(reply)) == (
        "ok",
        "设置 \ud800 \x00",
        "1",
        ["a"],
    )


def test_a_child_whose_code_changed_masks_in_the_gateway(monkeypatch, caplog) -> None:
    # Every file now reads as changed after the start: the real child is refused.
    monkeypatch.setattr(artifact_mask_child, "_STARTED", [float("-inf")])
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
