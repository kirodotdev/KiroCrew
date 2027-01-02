"""Review findings on the WeCom channel server accepted and deferred to a tracked issue.

Each test states the behaviour the fix brings and fails today (``xfail(strict=True)``),
so the day it passes the mark has to go with the issue its reason names.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import anyio
import pytest

from kiro_crew import bot_channels
from kiro_crew.channel_host.host import runtime_file, server_dir
from kiro_crew.channel_host.settings import entry_fingerprint
from kirocrew_channel_kit.push_queue import PushQueue

#: Far more messages than any bound the fix would keep while no save succeeds.
_FLOOD = 5000


@pytest.mark.xfail(strict=True, reason="deferred to #59934: the unsaved queue has no bound")
def test_the_unsaved_queue_is_bounded() -> None:
    queue = PushQueue()

    async def main() -> list[dict[str, Any]]:
        for n in range(_FLOOD):
            queue.add({"text": str(n)})
        # Every save failed, so the inbox asks from the same offset again.
        return await queue.fetch(1)

    assert len(anyio.run(main)) < _FLOOD


@pytest.mark.xfail(strict=True, reason="deferred to #59934: an earlier start's status still counts")
def test_a_status_from_an_earlier_start_is_not_connected(tmp_path: Path) -> None:
    # The new start could not replace the file, so it still holds the last run's
    # "signed in" ("" state). The server listens again, and WeCom has not answered.
    raw = {
        "command": [sys.executable, "-P", "-m", "kirocrew_channel_wecom"],
        "env": {
            "CHANNEL_REAL": "1",
            "WECOM_BOT_ID": "secret://x",
            "WECOM_BOT_SECRET": "secret://y",
        },
        "account": "momo",
        "channel_type": "wecom",
        "managed_by": bot_channels.MANAGED_BY,
        "bots": {"momo": {"bot": "Momo", "allow_senders": ["alice"]}},
    }
    folder = server_dir(tmp_path, "wecom-momo")
    folder.mkdir(parents=True)
    (folder / "status.json").write_text(json.dumps({"state": "", "at": 1.0}), encoding="utf-8")
    key = runtime_file(tmp_path, "wecom-momo", "momo")
    key.parent.mkdir(parents=True)
    key.write_text("{}", encoding="utf-8")
    applied = {"wecom-momo": entry_fingerprint(raw)}
    [row] = bot_channels.connections_for(
        {"wecom-momo": raw}, "Momo", "momo", tmp_path, applied, listening=lambda name: True
    )
    assert row["connecting"] is True
