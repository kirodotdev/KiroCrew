"""A WeCom group's own key: what the host derives and writes, and what the facade reads.

The server side (a group key reaches its group alone, whatever header is sent) is in
``channel_wecom/test_channel_wecom_groups.py``.
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.channel_host import connect as connect_mod
from kiro_crew.channel_host import host, settings
from kiro_crew.channel_host.group_keys import group_key, group_key_file

SERVER = "wecom-momo"


def _process(tmp_path: Path, groups: tuple[str, ...], crew_bot: str = "Momo") -> Any:
    raw = {
        "command": [sys.executable, "-m", "kirocrew_channel_wecom"],
        "env": {"CHANNEL_REAL": "1"},
        "account": "momo",
        "channel_type": "wecom",
        "bots": {"momo": {"session": "dashboard:member-momo", "allow_senders": ["alice"]}},
    }
    spec = settings.parse_server(SERVER, raw)
    assert spec is not None
    bot = replace(spec.bots[0], crew_bot=crew_bot, allow_conversations=groups)
    proc = host.ServerProcess(replace(spec, bots=(bot,)), tmp_path, lambda env: env)
    proc.port = 4321
    return proc


def test_each_listed_group_gets_its_own_key_bound_to_the_owning_bot(tmp_path: Path) -> None:
    proc = _process(tmp_path, ("wrA", "u:alice"))
    action = proc.action_keys["momo"]
    [(bot, group, key)] = proc._group_keys()
    assert (bot, group) == ("momo", "wrA")
    assert key == group_key(action, SERVER, "momo", "wrA", "Momo") != action
    # The same group under another Bot, or another group, is another key.
    assert key != group_key(action, SERVER, "momo", "wrA", "Nova")
    assert key != group_key(action, SERVER, "momo", "wrB", "Momo")
    proc._write_group_key_files()
    record = json.loads(group_key_file(tmp_path, SERVER, "momo", "wrA").read_text())
    assert record["key"] == key and record["url"] == proc.url and record["crew_bot"] == "Momo"
    # A group the entry stops listing keeps no key file.
    proc.spec = replace(proc.spec, bots=(replace(proc.spec.bots[0], allow_conversations=()),))
    proc._write_group_key_files()
    assert not group_key_file(tmp_path, SERVER, "momo", "wrA").exists()


def test_a_group_s_facade_reads_its_group_key_and_never_the_bot_s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.channel_host.boot import STATE_DIRNAME

    monkeypatch.setattr("kiro_crew.config.paths.config_dir", lambda: tmp_path)
    root = tmp_path / STATE_DIRNAME
    served: list[str] = []
    monkeypatch.setattr(connect_mod, "_serve", lambda url, key, *a, **k: served.append(key) or 0)
    bot_file = host.runtime_file(root, SERVER, "momo")
    bot_file.parent.mkdir(parents=True)
    body = {"url": "http://127.0.0.1:4321", "channel_type": "wecom", "session": "s"}
    bot_file.write_text(json.dumps({**body, "key": "the-bot-key"}))
    # No key file for the group: the facade does not start, and falls back to nothing.
    assert connect_mod.connect(SERVER, "momo", only="wrA", owner="Momo") == 2
    assert served == []
    group_file = group_key_file(root, SERVER, "momo", "wrA")
    group_file.parent.mkdir(parents=True)
    group_file.write_text(json.dumps({**body, "key": "group-a-key", "crew_bot": "Nova"}))
    # The entry now belongs to Nova: a session opened under Momo takes no key.
    assert connect_mod.connect(SERVER, "momo", only="wrA", owner="Momo") == 2
    assert connect_mod.connect(SERVER, "momo", only="wrA") == 2
    assert served == []
    group_file.write_text(json.dumps({**body, "key": "group-a-key", "crew_bot": "Momo"}))
    assert connect_mod.connect(SERVER, "momo", only="wrA", owner="Momo") == 0
    assert connect_mod.connect(SERVER, "momo") == 0
    assert served == ["group-a-key", "the-bot-key"]
