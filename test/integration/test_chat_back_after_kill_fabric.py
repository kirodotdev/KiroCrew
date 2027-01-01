"""A chat whose turn ran when the gateway was killed is in the session list again.

A real gateway process on a throwaway home, with the packaged fake ACP backend for its engine.
It is frozen first, so that the disk stays as it was at one moment, and then ended with
SIGKILL, the only signal a frozen process still takes. A second one starts on what it left
(``dashboard/open_tabs_fabric.py``).
"""

from __future__ import annotations

import json
import os
import signal
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import platform_compat
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.history_turn_state import state_file
from kiro_crew.testing.wait import wait_until

pytestmark = pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="freezes with SIGSTOP")


def _open_tabs(home: Path) -> dict[str, Any]:
    """The list of open tabs of the gateway on *home*: its ``keys``, and when it was written."""
    try:
        return json.loads((home / "open_slots.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"keys": [], "ts": 0.0}


def _running_chat(client: Any, home: Path, name: str, **how: str) -> str:
    """A new chat of the person's with a turn that no clock ends, once the disk says so."""
    from kiro_crew.testing.fake_acp_backend import slow_hold_trigger

    key = client.post("/api/chat/slots", how)["key"]
    message = f"{slow_hold_trigger(name)}\nthe first words of {name}"
    client.post("/api/chat?ws=1", {"slot": key, "message": message})
    file = state_file(home / "sessions", f"dashboard_{key}")
    wait_until(
        lambda: file.exists() and "turn" in json.loads(file.read_text(encoding="utf-8")),
        describe=lambda: f"no turn of {name} on the disk: {client.diagnostics()}",
    )
    return key


def _new_chat_on_a_frozen_gateway(gateway: Any, client: Any, home: Path, fabric: bool) -> str:
    """A chat that runs its first turn when the gateway stops, before the periodic flush has
    seen it. A machine so slow that the flush comes first gets another chat, a few times."""
    for name in ("new-1", "new-2", "new-3", "new-4", "new-5"):
        before = _open_tabs(home)["ts"]
        new = _running_chat(client, home, name)
        if fabric:
            wait_until(lambda: new in _open_tabs(home)["keys"], describe=client.diagnostics)
        os.kill(gateway.proc.pid, signal.SIGSTOP)
        tabs = _open_tabs(home)
        # Two flushes are never closer than this, so at most one of the two writes was one.
        at_once = tabs["ts"] - before < DashboardState._FLUSH_INTERVAL
        if at_once if fabric else new not in tabs["keys"]:
            return new
        os.kill(gateway.proc.pid, signal.SIGCONT)
    pytest.fail("each new chat waited for the flush to be listed" if fabric else "too slow")


@pytest.mark.parametrize("fabric", [False, True], ids=["fabric-off", "fabric-on"])
def test_a_new_chat_is_back_after_the_gateway_was_killed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fabric: bool
) -> None:
    from e2e.test_gateway_boot_matrix import _Client

    from kiro_crew.testing.fake_acp_backend import SLOW_HOLD_DIR_ENV
    from kiro_crew.testing.fake_kas_engine import seed_placeholder_sign_in
    from kiro_crew.testing.harness import spawn_feature_gateway

    monkeypatch.setenv(SLOW_HOLD_DIR_ENV, str(tmp_path))  # nobody releases a hold

    def before_spawn(env: dict[str, str], _cwd: Path) -> None:
        home = Path(env["KIROCREW_HOME"])
        config = json.loads((home / "config.json").read_text(encoding="utf-8"))
        previews = config.setdefault("dashboard", {}).setdefault("feature_previews", {})
        previews["runtime_fabric"] = fabric
        (home / "config.json").write_text(json.dumps(config), encoding="utf-8")
        seed_placeholder_sign_in(home)

    def signed_in(gateway: Any) -> Any:
        client = _Client(gateway.port, gateway.token)
        client.diagnostics = gateway.diagnostics
        return client

    with spawn_feature_gateway(before_spawn=before_spawn) as gateway:
        home, client = Path(gateway.home), signed_in(gateway)
        off_the_record = _running_chat(client, home, "private", memory_mode="incognito")
        listed = _running_chat(client, home, "listed")
        wait_until(lambda: listed in _open_tabs(home)["keys"], describe=client.diagnostics)
        new = _new_chat_on_a_frozen_gateway(gateway, client, home, fabric)
        assert off_the_record not in _open_tabs(home)["keys"]

        client = signed_in(gateway.restart())
        wait_until(lambda: client.get("/api/chat/slots/unrestored")["reported"])
        rows = {row["key"]: row for row in client.get("/api/chat/slots")}

    back = {off_the_record, listed, new}.intersection(rows)
    assert back == ({listed, new} if fabric else {listed})
    for key in back:
        # The person decides what becomes of the turn: its card is there, and nothing runs.
        assert rows[key]["interrupted"] is True and rows[key]["running"] is False
