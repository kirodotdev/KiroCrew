"""The host's half of the key hand-over: each ``--api-key-receive`` keeps its own key.

What is pinned: two hand-overs that overlap each open their own payload, and a payload
used twice saves once (KH8); an empty submission leaves the pending key for the real one
(KH7); a receive key that cannot be deleted refuses the save instead of reporting it
done (KH9); and a receive key nobody used is dropped by a later receive.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from test_host_api_key_sign_in import (  # noqa: F401 - the fixture is used by name
    KEY,
    _cli,
    _no_key,
    _saved,
    home_fixture,
)

from kiro_crew import cli_kas_api_key
from kiro_crew.cloud import api_key_seal


def _receive() -> str:
    code, out, err = _cli(cli_kas_api_key._receive)
    assert code == 0, err
    public = api_key_seal.parse_receive_line(out)
    assert public
    return public


def _sealed(payload: str) -> tuple[int, str, str]:
    return _cli(cli_kas_api_key._sealed, payload + "\n")


def _receive_files(home: Path) -> list[str]:
    run = home / "run"
    return sorted(p.name for p in run.iterdir() if "receive" in p.name) if run.exists() else []


def test_overlapping_hand_overs_each_open_their_own_payload(_home: Path) -> None:
    first, second = _receive(), _receive()
    assert len(cli_kas_api_key.pending_receive_keys()) == 2
    code, out, err = _sealed(api_key_seal.seal(KEY, first))
    assert code == 0, err
    assert cli_kas_api_key.SAVED_SENTINEL in out
    assert len(cli_kas_api_key.pending_receive_keys()) == 1
    other = KEY[:-1] + ("A" if KEY[-1] != "A" else "B")
    code, _out, err = _sealed(api_key_seal.seal(other, second))
    assert code == 0, err
    assert f"KIRO_API_KEY={other}" in _saved(_home)[0]
    assert _receive_files(_home) == []


def test_a_payload_used_twice_saves_once(_home: Path) -> None:
    payload = api_key_seal.seal(KEY, _receive())
    assert _sealed(payload)[0] == 0
    (_home / ".env").unlink()
    code, out, err = _sealed(payload)
    assert code == 1 and "--api-key-receive" in err
    assert cli_kas_api_key.SAVED_SENTINEL not in out
    assert not (_home / ".env").exists()


def test_a_payload_for_another_key_leaves_the_pending_one(_home: Path) -> None:
    public = _receive()
    _, stranger = api_key_seal.new_receiver()
    code, _out, err = _sealed(api_key_seal.seal(KEY, stranger))
    assert code == 1 and "does not open" in err
    assert _sealed(api_key_seal.seal(KEY, public))[0] == 0


def test_an_empty_submission_keeps_the_pending_receive_key(_home: Path) -> None:
    public = _receive()
    code, _out, err = _cli(cli_kas_api_key._sealed, "\n")
    assert code == 2 and "no sealed key" in err
    code, out, err = _sealed(api_key_seal.seal(KEY, public))
    assert code == 0, err
    assert cli_kas_api_key.SAVED_SENTINEL in out


def test_a_receive_key_that_cannot_be_deleted_refuses_the_save(_home: Path, monkeypatch) -> None:
    payload = api_key_seal.seal(KEY, _receive())
    real = os.unlink

    def unlink(path, *args, **kwargs):
        if os.path.basename(os.fspath(path)).startswith("kas-api-key-receive"):
            raise PermissionError("read-only folder")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)
    code, out, err = _sealed(payload)
    assert code == 1 and "Nothing was saved" in err
    assert cli_kas_api_key.SAVED_SENTINEL not in out
    assert not (_home / ".env").exists()
    _no_key(out, err)


def test_a_receive_key_nobody_used_is_dropped_by_a_later_receive(_home: Path) -> None:
    _receive()
    [stale] = cli_kas_api_key.pending_receive_keys()
    old = time.time() - cli_kas_api_key._RECEIVE_KEY_KEEP_SECS - 60
    os.utime(stale, (old, old))
    _receive()
    pending = cli_kas_api_key.pending_receive_keys()
    assert len(pending) == 1 and stale not in pending
