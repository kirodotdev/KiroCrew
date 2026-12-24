"""A loop store that does not parse is refused at load instead of stopping the gateway.

``_load`` reads ``autonudge.json`` at every start. A store of the wrong shape is
refused there: nothing arms, writes are refused so the file keeps its rows, and one
error names the file. A store that does not parse at all is the same "no row can be
read" state, so it takes the same path instead of raising out of ``start()``, which
the gateway boot awaits.
"""

from __future__ import annotations

import json
import logging
import sys

import pytest

from kiro_crew.autonudge import AutoNudgeService, AutoNudgeStoreUnvetted

_LOGGER = "kiro_crew.autonudge"

_VALID = json.dumps(
    {
        "version": 1,
        "loops": [{"id": "keep", "slot_key": "chat-1-1", "message": "go", "idle_secs": 300}],
    }
).encode()

#: Store bytes ``json.load`` cannot read, each with words its parse error carries. For
#: deep nesting CPython up to 3.13 names the recursion depth and 3.14 the C stack.
_TOO_DEEP_WORDS = "Stack overflow" if sys.version_info >= (3, 14) else "recursion"
_UNPARSED = {
    "empty": (b"", "Expecting value"),
    "whitespace_only": (b" \n\t\n", "Expecting value"),
    "cut_short": (_VALID[:25], "Expecting value"),
    "invalid_utf8_byte": (_VALID.replace(b'"go"', b'"g\xffo"'), "can't decode byte 0xff"),
    "bom_before_a_valid_store": (b"\xef\xbb\xbf" + _VALID, "Unexpected UTF-8 BOM"),
    "deep_nesting": (b'{"loops": ' + b"[" * 100_000 + b"]" * 100_000 + b"}", _TOO_DEEP_WORDS),
    "digit_run_past_the_int_limit": (b'{"version": ' + b"1" * 5_000 + b"}", "Exceeds the limit"),
}


def _errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage() for r in caplog.records if r.name == _LOGGER and r.levelno >= logging.ERROR
    ]


async def _start(svc: AutoNudgeService) -> None:
    try:
        await svc.start()
    except Exception as exc:  # noqa: BLE001 - a raise here ends the gateway boot
        pytest.fail(f"start() raised {type(exc).__name__}: {exc}")


@pytest.fixture
def default_int_digit_limit():
    """The interpreter's default digit limit, whatever ``PYTHONINTMAXSTRDIGITS`` says."""
    previous = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(4_300)
    yield
    sys.set_int_max_str_digits(previous)


@pytest.mark.asyncio
@pytest.mark.usefixtures("default_int_digit_limit")
@pytest.mark.parametrize("kind", sorted(_UNPARSED))
async def test_a_store_that_does_not_parse_is_refused_and_kept(tmp_path, caplog, kind) -> None:
    raw, words = _UNPARSED[kind]
    store = tmp_path / "autonudge.json"
    store.write_bytes(raw)
    caplog.set_level(logging.ERROR, logger=_LOGGER)
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        await _start(svc)

        assert svc._store.load_refused is True, "a store that does not parse left writes on"
        assert svc._loops == {}, "a store that does not parse armed a loop"
        errors = _errors(caplog)
        assert len(errors) == 1, errors
        assert str(store) in errors[0] and words in errors[0], errors[0]
        with pytest.raises(AutoNudgeStoreUnvetted):
            await svc.add(slot_key="chat-2-2", message="new", idle_secs=300)
        assert store.read_bytes() == raw, "the damaged store was replaced, so its rows are lost"
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_list_root_keeps_its_own_refusal(tmp_path, caplog) -> None:
    store = tmp_path / "autonudge.json"
    store.write_text("[]", encoding="utf-8")
    caplog.set_level(logging.ERROR, logger=_LOGGER)
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        await svc.start()

        assert svc._store.load_refused is True
        errors = _errors(caplog)
        assert len(errors) == 1 and "holds list at its root" in errors[0], errors
        assert store.read_text(encoding="utf-8") == "[]"
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_store_that_parses_still_loads(tmp_path, caplog) -> None:
    (tmp_path / "autonudge.json").write_bytes(_VALID)
    caplog.set_level(logging.ERROR, logger=_LOGGER)
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        await svc.start()

        assert svc._store.load_refused is False
        assert list(svc._loops) == ["keep"]
        assert _errors(caplog) == []
    finally:
        svc.stop()
