"""A quarantine sidecar that cannot be read is moved aside instead of stopping the gateway.

``_load`` reads ``autonudge.quarantine.json`` at every start. A sidecar it cannot read
refuses writes and, once a re-read under the sidecar lock confirms it is still
unreadable, is renamed to ``.corrupt-<ts>``, so a restart recovers and its bytes stay.
A sidecar holding a byte that is not UTF-8, or nested too deep to parse or to copy,
takes the same path instead of raising out of ``start()``, which the gateway boot awaits.

A sidecar too deep to copy is found by the copy running into the recursion limit, so the
tests that read one hold the cyclic collector off (``cyclic_gc_quiesced``): a collection
landing a few frames from the limit runs another test's leftover finalizer with no stack
left, and pytest cannot even report that.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from stray_line_helpers import cyclic_gc_quiesced  # noqa: F401 - fixture

from kiro_crew.autonudge import AutoNudgeService, AutoNudgeStoreUnvetted

_LOGGER = "kiro_crew.autonudge"

_STORE = json.dumps(
    {
        "version": 1,
        "loops": [{"id": "keep", "slot_key": "chat-1-1", "message": "go", "idle_secs": 300}],
    }
).encode()

#: Sidecar bytes the loader cannot read, each moved aside at start.
_UNREADABLE = {
    "invalid_utf8_byte": b'{"k": "\xff"}',
    "deep_nesting": b'{"quarantined": ' + b"[" * 100_000 + b"]" * 100_000 + b"}",
    # Parses (the parser follows about 10,000 levels), but ``deepcopy`` stops near 500.
    "nested_past_a_copy": b'{"quarantined": [{"id": "x", "deep": '
    + b"[" * 5_000
    + b"]" * 5_000
    + b"}]}",
    "cut_short": b'{"quarantined": [',
    "empty": b"",
}


def _moved_aside(base_dir: Path) -> list[Path]:
    return sorted(base_dir.glob("autonudge.quarantine.json.corrupt-*"))


async def _start(svc: AutoNudgeService) -> None:
    try:
        await svc.start()
    except Exception as exc:  # noqa: BLE001 - a raise here ends the gateway boot
        pytest.fail(f"start() raised {type(exc).__name__}: {exc}")


def _refused_write(svc: AutoNudgeService) -> None:
    try:
        svc._write_state(svc._serialize_state())
    except AutoNudgeStoreUnvetted:
        return
    except Exception as exc:  # noqa: BLE001 - a raise here ends the caller's write
        pytest.fail(f"the write raised {type(exc).__name__}: {exc}")
    pytest.fail("the write went through while the sidecar could not be read")


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage() for r in caplog.records if r.name == _LOGGER and r.levelno >= logging.WARNING
    ]


@pytest.mark.asyncio
@pytest.mark.usefixtures("cyclic_gc_quiesced")
@pytest.mark.parametrize("kind", sorted(_UNREADABLE))
async def test_an_unreadable_sidecar_is_moved_aside_at_start(tmp_path, caplog, kind) -> None:
    raw = _UNREADABLE[kind]
    store = tmp_path / "autonudge.json"
    store.write_bytes(_STORE)
    sidecar = tmp_path / "autonudge.quarantine.json"
    sidecar.write_bytes(raw)
    caplog.set_level(logging.WARNING, logger=_LOGGER)
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        await _start(svc)

        assert svc._store.load_refused is True, "an unreadable sidecar left writes on"
        assert svc._loops == {}, "a loop armed while no cycle could be recorded"
        moved = _moved_aside(tmp_path)
        assert not sidecar.exists(), "the sidecar stayed at its name, so every start reads it"
        assert len(moved) == 1, moved
        assert moved[0].read_bytes() == raw, "the sidecar's bytes were not kept"
        assert any(
            str(sidecar) in line and str(moved[0]) in line for line in _warnings(caplog)
        ), _warnings(caplog)
        with pytest.raises(AutoNudgeStoreUnvetted):
            await svc.add(slot_key="chat-2-2", message="new", idle_secs=300)
        assert store.read_bytes() == _STORE, "the store was written while writes were refused"
    finally:
        svc.stop()


@pytest.mark.asyncio
@pytest.mark.usefixtures("cyclic_gc_quiesced")
@pytest.mark.parametrize("kind", ["invalid_utf8_byte", "deep_nesting", "nested_past_a_copy"])
async def test_a_sidecar_that_turns_unreadable_refuses_the_next_write(tmp_path, kind) -> None:
    store = tmp_path / "autonudge.json"
    store.write_bytes(_STORE)
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        await svc.start()
        assert svc._store.load_refused is False
        raw = _UNREADABLE[kind]
        (tmp_path / "autonudge.quarantine.json").write_bytes(raw)

        _refused_write(svc)

        assert svc._store.load_refused is True
        moved = _moved_aside(tmp_path)
        assert len(moved) == 1 and moved[0].read_bytes() == raw, moved
        assert store.read_bytes() == _STORE, "the refused write still replaced the store"
    finally:
        svc.stop()
