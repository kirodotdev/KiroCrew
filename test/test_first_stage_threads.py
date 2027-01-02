"""What the first stage of a real process loads, and on which thread.

A child opens the stage in a home with saved chats of many kinds, asks everything it
answers, and says which ``kiro_crew`` modules a thread other than the loop's had to import,
and what was loaded by then. While the rest of the gateway is imported on the loop's thread,
a worker thread that imports part of the same cycle can be handed a module that is only half
there; and an answer that needs the rest of the gateway is not a first answer.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from chat_test_helpers import _make_state
from first_stage_helpers import BUILD
from open_slots_persistence_helpers import _seed_session
from test_first_request_imports import _THE_REST_OF_THE_APPLICATION
from test_mcp_slim_entry import _child_env

from kiro_crew.dashboard import short_list_store as store
from kiro_crew.dashboard.chat_utils import _history_key_for, slot_transcript_key
from kiro_crew.dashboard.short_list_store import Saved, SavedRow
from kiro_crew.dashboard.urls import SSM_PORT_FORWARD_DOC
from kiro_crew.history_index import loaded_rules_marker
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.xdist_group(name="first_stage_threads")

#: Chats whose first lines name what each part of the restore reads: an agent and no model, a
#: creator, held words, tags, a queue, a folder.
CHATS: dict[str, dict] = {
    "chat-1-a": {"agent": "kirocrew", "model": "auto", "title": "The one on screen"},
    "chat-2-b": {"agent": "kirocrew", "created_by": "chat-1-a", "tags": ["todo", "gone"]},
    "chat-3-c": {
        "agent": "kirocrew",
        "queued_prompts": [{"id": "e1", "content": "ask this next", "kind": ""}],
        "deferred_notes": [{"content": "a note", "source": "t"}],
        "pending_context": [
            {
                "content": "read this",
                "source": "t",
                "ephemeral": False,
                "injectedAt": 1.0,
                "admission": {},
            }
        ],
        "nest_parent": "chat-1-a",
        "mode": "research",
        "reasoning_effort": "high",
    },
    "chat-4-filed": {"folder_id": "f1", "pinned": True},
}

_MARK = "SAID "
_PROBE = """
import asyncio, json, pathlib, sys, threading, time, urllib.parse

the_loops_thread, elsewhere = threading.get_ident(), []


def note(event, args):
    if event == "import" and threading.get_ident() != the_loops_thread:
        if args[0].startswith("kiro_crew"):
            elsewhere.append([threading.current_thread().name, args[0]])


sys.addaudithook(note)

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.platform import boot_platform

cfg = KiroCrewConfig.load()
boot_platform(cfg)
from kiro_crew.dashboard import page_files, urls
from kiro_crew.dashboard.first_stage import FirstStage

page_files._DIST_DIR = pathlib.Path(sys.argv[1])
page_files._DIST_INDEX = page_files._DIST_DIR / "index.html"


async def ask(port, path, *lines, method="GET"):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    head = [f"{method} {path} HTTP/1.1", f"Host: localhost:{port}", *lines, "Connection: close"]
    writer.write(("\\r\\n".join(head) + "\\r\\n\\r\\n").encode())
    said = await reader.read()
    writer.close()
    head, _, body = said.decode("utf-8", "replace").partition("\\r\\n\\r\\n")
    cookies = [l.split(": ", 1)[1].split(";")[0] for l in head.split("\\r\\n") if l.startswith("Set-Cookie")]
    return int(head.split()[1]), cookies, body


async def main():
    stage = FirstStage(cfg, port=0, no_open=True, began=time.monotonic())
    await stage.begin()
    port, status = stage.served_port, {}

    async def keep(name, *args, **how):
        status[name], cookies, body = await ask(port, *args, **how)
        return cookies, body

    await keep("page", "/")
    await keep("asset", "/assets/app-1a2b3c4d.js")
    await keep("worker", "/sw.js")
    await keep("logo", "/logo.png")
    await keep("theme", "/api/theme/boot")
    await keep("health", "/api/health")
    await keep("ready", "/api/ready")
    secret = f"X-Local-Secret: {stage.secret}"
    _, minted = await keep("mint", "/api/token/local", secret)
    cookies, _ = await keep("sign-in", "/?token=" + json.loads(minted)["token"])
    signed_in = "Cookie: " + "; ".join(cookies)
    _, listed = await keep("list", "/api/chat/short-list", signed_in)
    await keep("choices", "/api/ui-prefs", signed_in)
    # What the terminal of a Session Manager shell is told, on the announcement's thread.
    urls.is_ssm_session, urls.is_ssh_session = lambda: True, lambda: False
    told = await asyncio.to_thread(urls.format_dashboard_urls, "http://localhost", port=port)
    first = sorted(sys.modules)

    from kiro_crew.dashboard import first_stage_chat

    await stage.open_chats()
    here = len(sys.modules)
    built = {}
    for name in ("chat-1-a", "chat-2-b", "chat-3-c", "chat-4-filed"):
        page = f"/api/chat/slots/{name}?limit=100&cursor=1&page_bytes=1&prompt_above=1"
        _, body = await keep(name, page, signed_in)
        built[name] = json.loads(body)["total"]
    found = await first_stage_chat.list_from_transcripts(stage.dashboard_state)
    late = sorted(list(sys.modules)[here:])
    with_chats = sorted(sys.modules)
    when = urllib.parse.quote(json.loads(body)["messages"][0]["ts"])
    await keep("around", f"/api/chat/slots/{name}?limit=1&around_ts={when}", signed_in)
    await keep("stop", "/api/shutdown", secret, method="POST")
    said = {
        "status": status,
        "rows": sorted(row["key"] for row in json.loads(listed)["rows"]),
        "again": sorted(row["key"] for row in json.loads(found.body)["rows"]),
        "built": built,
        "told": told,
        "elsewhere": elsewhere,
        "loaded": first,
        "loaded with the chats": with_chats,
        "late": [name for name in late if name.startswith("kiro_crew")],
    }
    await stage.close()
    return said


print("SAID " + json.dumps(asyncio.run(main())))
"""


@pytest.fixture(scope="module")
def said(tmp_path_factory: pytest.TempPathFactory) -> dict:
    top = tmp_path_factory.mktemp("first_stage_threads")
    home, dist = top / "home", top / "dist"
    for name, text in BUILD.items():
        (dist / name).parent.mkdir(parents=True, exist_ok=True)
        (dist / name).write_text(text, encoding="utf-8")
    state = _make_state(home / "sessions")
    log = state.conversation_log
    for name, line in CHATS.items():
        _seed_session(state, name)
        log.append(_history_key_for(name), "tool", "ran it", extra_meta={"tool_input": "ls"})
        log.append(_history_key_for(name), "assistant", "see [it](https://site.example/?a=b)")
        log.update_metadata(_history_key_for(name), {**line, "project": str(home)})
    # The longer way through every text, and an agent whose model a chat takes.
    (home / "credential_redaction.json").write_text('{"enabled": true}', encoding="utf-8")
    spec = top / ".kiro" / "agents" / "kirocrew.json"
    spec.parent.mkdir(parents=True)
    spec.write_text(json.dumps({"name": "kirocrew", "model": "auto"}), encoding="utf-8")
    names = [name for name in CHATS if name != "chat-4-filed"]
    registry = {"keys": names, "focus": "chat-1-a", "visible": ["chat-1-a", "chat-2-b"]}
    (home / "open_slots.json").write_text(json.dumps(registry), encoding="utf-8")
    path = store.path_in(log._dir)
    store.make_room(path)
    rows = {
        name: SavedRow(log.file_identity(slot_transcript_key(name)), {"title": "A chat"})
        for name in names
    }
    directory = store.directory_identity(log._dir)
    store.write(path, loaded_rules_marker(), Saved(rows, directory))
    done = subprocess.run(
        [sys.executable, "-c", _PROBE, str(dist)],
        env=_child_env(top, **{k: v for k, v in os.environ.items() if k == "SYSTEMROOT"}),
        cwd=str(top),
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
        **UTF8_TEXT,
    )
    marked = [line for line in done.stdout.splitlines() if line.startswith(_MARK)]
    assert done.returncode == 0 and marked, done.stderr[-4000:]
    return json.loads(marked[-1][len(_MARK) :])


def test_the_probe_asked_everything_and_was_answered(said: dict) -> None:
    status = dict(said["status"])
    assert status.pop("ready") == 503
    assert set(status.values()) == {200}, status
    assert said["rows"] == said["again"] == [name for name in CHATS if name != "chat-4-filed"]
    assert set(said["built"]) == set(CHATS) and min(said["built"].values()) == 3
    assert any(SSM_PORT_FORWARD_DOC in line for line in said["told"])


def test_only_the_loops_thread_imports(said: dict) -> None:
    assert said["elsewhere"] == []


def test_the_first_answers_load_no_other_part_of_the_gateway(said: dict) -> None:
    loaded = set(said["loaded"])
    assert "kiro_crew.dashboard.first_stage" in loaded
    assert sorted(set(_THE_REST_OF_THE_APPLICATION) & loaded) == []
    assert "kiro_crew.dashboard.server" not in loaded


def test_a_saved_chat_loads_no_handler_and_no_session(said: dict) -> None:
    """Reading one takes two fifths of the gateway. These bring the rest of it."""
    loaded = set(said["loaded with the chats"])
    assert "kiro_crew.dashboard.state" in loaded
    others = {
        "kiro_crew.dashboard.handlers",
        "kiro_crew.dashboard.chat_handlers",
        "kiro_crew.dashboard.chat_runner",
        "kiro_crew.dashboard.server",
        "kiro_crew.dashboard.session_control",
        "kiro_crew.session",
        "kiro_crew.slack.gateway",
        "kiro_crew.slack.handler",
        # For a reader who asks for one row, which few starts have.
        "kiro_crew.dashboard.slot_detail_around",
        "kiro_crew.history_row_find",
    }
    assert sorted(others & loaded) == []
    # Loaded with the module, a step at a time, and not inside an answer.
    assert said["late"] == []
