"""``file_send`` on a shared server reads the copy its call names, whatever thread runs it.

The serve loop hands each call's ``_meta`` to its tool thread. With the runtime fabric on
a call of ``kirocrew-core`` runs on the step pool instead (``offload_calls``), so what the
call carries has to go there with it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from mcp_shared_helpers import _framing_undetected, _initialize, _LoopHarness  # noqa: F401

from kiro_crew import mcp_core_tool_list, mcp_sent_file
from kiro_crew.install_liveness import POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE
from kiro_crew.mcp_caller import CallerContext, build_caller_meta, build_tenant_meta
from kiro_crew.mcp_gateway import spill

NONCES = {"dashboard:chat-1": "7" * 32, "dashboard:chat-2": "8" * 32}


@pytest.fixture(name="home")
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / "mcp_spill").mkdir(parents=True, mode=0o700)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(spill, "config_dir", lambda: home)
    monkeypatch.setenv(POOLED_BACKEND_ENV, POOLED_BACKEND_VALUE)
    return home


def _call(req_id: int, chat: str, path: Path) -> dict[str, Any]:
    """A ``file_send`` of *path* as gatewayd forwards it, its sealed copy already made."""
    token = f"{req_id:032x}"
    args = {"path": str(path)}
    mcp_sent_file._copy(mcp_sent_file.key_for(NONCES[chat]), token, "file_send", args)
    meta = {
        **build_caller_meta(CallerContext(session_key=chat, from_gateway=True)),
        **build_tenant_meta(NONCES[chat]),
        mcp_sent_file.SENT_FILE_META_KEY: token,
    }
    params = {"name": "file_send", "arguments": args, "_meta": meta}
    return {"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": params}


def _reads(name: str, args: dict[str, Any]) -> str:
    data = mcp_sent_file.read_chat_file(args["path"])
    return "nothing" if data is None else data.decode()


@pytest.mark.parametrize("fabric", ["runtime_fabric_off", "runtime_fabric_on"])
def test_each_chats_call_reads_its_own_copy(home, tmp_path, monkeypatch, request, fabric):
    request.getfixturevalue(fabric)
    first, second = tmp_path / "first.txt", tmp_path / "second.txt"
    first.write_text("the first")
    second.write_text("the second")
    harness = _LoopHarness(
        monkeypatch,
        _reads,
        loop_kwargs={"offload_calls": mcp_core_tool_list.SERVER.offload_calls},
        server_name="kirocrew-core",
    )
    try:
        harness.send(_initialize(0))
        harness.send(_call(1, "dashboard:chat-1", first))
        harness.send(_call(2, "dashboard:chat-2", second))
        harness.wait_for(lambda: {r[0] for r in harness.responses} >= {0, 1, 2})
        answers = {r[0]: json.dumps(r[1]) for r in harness.responses}
        assert "the first" in answers[1] and "the second" in answers[2]
        assert list((home / "mcp_spill").iterdir()) == []
    finally:
        harness.close()
