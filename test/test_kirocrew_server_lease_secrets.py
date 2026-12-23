"""A chat's secrets on its runner: placed where its tools look, and taken back.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, "Secrets for chats".
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from kirocrew_server_pool_helpers import world
from test_kirocrew_server_runner_sessions import _active_lease, _ada_token, _until

from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.kirocrew_server.sandboxes.lease_secrets import LeaseSecrets
from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
from kiro_crew.kirocrew_server.sandboxes.session_host import SessionHost
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

TOKEN = github_classic()
posix = pytest.mark.skipif(sys.platform == "win32", reason="Windows places copies, not links")


def _file(path: str, content: str) -> dict[str, Any]:
    return {"id": "s-1", "kind": "file", "fields": {"path": path, "content": content}}


def _lease(tmp_path: Path) -> tuple[Path, LeaseSecrets]:
    folder = tmp_path / "lease" / "work"
    folder.mkdir(parents=True)
    return folder, LeaseSecrets(folder)


def test_a_file_shows_in_the_home_folder_and_goes_when_it_is_taken_back(tmp_path: Path) -> None:
    folder, secrets = _lease(tmp_path)
    secrets.apply([_file("~/.kube/config", "one")])
    placed = folder / ".kube" / "config"
    assert placed.read_text(encoding="utf-8") == "one"
    secrets.apply([_file("~/.kube/config", "two")])
    assert placed.read_text(encoding="utf-8") == "two"
    # A runner that restarted knows what it placed.
    LeaseSecrets(folder).clear()
    assert not placed.exists() and not placed.is_symlink()
    assert list(secrets.dir.iterdir()) == []


@posix
def test_only_the_owner_reads_the_files_and_none_is_in_the_workspace(tmp_path: Path) -> None:
    folder, secrets = _lease(tmp_path)
    secrets.apply([_file("~/.npmrc", "x")])
    assert secrets.dir.stat().st_mode & 0o077 == 0
    assert all(f.stat().st_mode & 0o077 == 0 for f in secrets.dir.iterdir())
    assert (folder / ".npmrc").is_symlink() and not secrets.dir.is_relative_to(folder)


def test_a_file_of_the_chats_own_is_left_alone(tmp_path: Path) -> None:
    folder, secrets = _lease(tmp_path)
    (folder / ".npmrc").write_text("mine", encoding="utf-8")
    secrets.apply([_file("~/.npmrc", "secret"), _file("~/.other", "o")])
    assert (folder / ".npmrc").read_text(encoding="utf-8") == "mine"
    assert (folder / ".other").read_text(encoding="utf-8") == "o"
    secrets.clear()
    assert (folder / ".npmrc").read_text(encoding="utf-8") == "mine"


@posix
def test_a_folder_the_agent_turned_into_a_link_is_never_followed(tmp_path: Path) -> None:
    folder, secrets = _lease(tmp_path)
    outside = tmp_path / "runner-home"
    outside.mkdir()
    (folder / ".config").symlink_to(outside)
    secrets.apply([_file("~/.config/app/token", "x")])
    assert list(outside.iterdir()) == []
    # Nor while taking one back: the runner's own file of that name stays.
    (folder / ".config").unlink()
    secrets.apply([_file("~/.config/token", "x")])
    (folder / ".config" / "token").unlink()
    (folder / ".config").rmdir()
    (outside / "token").write_text("the runner's", encoding="utf-8")
    (folder / ".config").symlink_to(outside)
    secrets.clear()
    assert (outside / "token").read_text(encoding="utf-8") == "the runner's"


@posix
def test_git_signs_in_with_the_token_and_never_commits_a_placed_file(tmp_path: Path) -> None:
    folder, secrets = _lease(tmp_path)
    env = secrets.apply(
        [
            {"kind": "github", "fields": {"token": TOKEN, "git_name": "Ada", "git_email": "a@b.c"}},
            _file("~/.npmrc", "x"),
        ]
    )
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(folder),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        **env,
    }

    def git(*args: str, stdin: str = "") -> str:
        done = subprocess.run(
            ["git", *args],
            cwd=folder,
            env=env,
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
            check=True,
        )
        return done.stdout

    asked = git("credential", "fill", stdin="protocol=https\nhost=github.com\n\n")
    assert f"password={TOKEN}" in asked and "username=x-access-token" in asked
    git("init", "-q")
    git("remote", "add", "origin", "git@github.com:acme/app.git")
    assert git("remote", "get-url", "origin").strip() == "https://github.com/acme/app.git"
    assert git("status", "--porcelain") == ""
    assert git("config", "user.name").strip() == "Ada"


_HARNESS = r"""
import json, os, pathlib, sys

def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1,
              "agentCapabilities": {"loadSession": True}}})
    elif method == "session/new":
        send({"id": msg["id"], "result": {"sessionId": "acp-1"}})
    elif method == "session/load":
        send({"id": msg["id"], "result": {}})
    elif method == "session/prompt":
        note = pathlib.Path(sys.argv[1], ".npmrc")
        seen = {"token": os.environ.get("NPM_TOKEN"), "pid": os.getpid(),
                "file": note.read_text() if note.exists() else None}
        send({"method": "session/update", "params": {"seen": seen}})
        send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
"""


@pytest.mark.asyncio
async def test_a_chat_starts_with_its_secrets_and_a_change_reaches_its_next_message(
    tmp_path: Path,
) -> None:
    script = tmp_path / "harness.py"
    script.write_text(_HARNESS, encoding="utf-8")
    async with world(tmp_path) as w:
        runner, lease = await _active_lease(w)

        async def add(name: str, kind: str, fields: dict[str, str]) -> str:
            status, body, _ = await w.ada.post(
                "/api/v1/me/secrets", {"name": name, "kind": kind, "fields": fields}
            )
            assert status == 201, body
            return str(body["secret"]["id"])

        npm = await add("npm", "env", {"variable": "NPM_TOKEN", "value": "one"})
        folder = tmp_path / "lease" / "work"
        folder.mkdir(parents=True)
        url = str(w.client.make_url(contract.HOST_PATH.format(lease_id=lease["id"])))
        host = SessionHost(
            lease["id"],
            LeaseShell(lease["id"], folder),
            "ws" + url[4:],
            lambda: str(runner["runner_token"]),
            argv_for=lambda _h: [sys.executable, "-I", str(script), str(folder)],
        )
        token = await _ada_token(w)
        async with aiohttp.ClientSession() as http:
            host.start(http)
            try:
                await async_wait_until(lambda: host.ws is not None)
                client = await w.client.ws_connect(
                    contract.CLIENT_PATH.format(lease_id=lease["id"]),
                    headers={"Authorization": f"Bearer {token}", **lease["secret"]},
                )
                ids = iter(range(1, 100))

                async def call(method: str) -> dict[str, Any]:
                    number = next(ids)
                    msg = {"jsonrpc": "2.0", "id": number, "method": method, "params": {}}
                    frame = {"type": "acp", "session": "s-1", "harness": "claude", "msg": msg}
                    await client.send_str(json.dumps(frame))
                    seen: dict[str, Any] = {}
                    while True:
                        got = await _until(client, lambda f: "msg" in f)
                        if got["msg"].get("method") == "session/update":
                            seen = got["msg"]["params"]["seen"]
                        if got["msg"].get("id") == number:
                            assert "result" in got["msg"], got
                            return seen

                await call("initialize")
                await call("session/new")
                first = await call("session/prompt")
                assert first["token"] == "one" and first["file"] is None

                # A new file is there for the running agent; nothing restarts for it.
                await add("npmrc", "file", {"path": "~/.npmrc", "content": "registry"})
                second = await call("session/prompt")
                assert second["file"] == "registry"

                # A changed value needs a new process, which goes on with the conversation.
                status, body, _ = await w.ada.request(
                    "PATCH", f"/api/v1/me/secrets/{npm}", json_body={"fields": {"value": "two"}}
                )
                assert status == 200, body
                third = await call("session/prompt")
                assert third["token"] == "two" and third["pid"] != first["pid"]

                await w.ada.request("DELETE", f"/api/v1/me/secrets/{npm}")
                last = await call("session/prompt")
                assert last["token"] is None and last["file"] == "registry"
                await client.close()
            finally:
                await host.stop()
