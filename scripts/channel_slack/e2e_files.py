"""End-to-end run of file send and receive on the fake Slack.

Same processes as ``e2e_fake_slack.py`` (fake Slack, this server under core's
channel host, the bot facade over stdio); only the file tools are exercised:

* upload a file from the bot's work dir (its session work dir under the
  workspace root) into a thread (getUploadURLExternal, upload,
  completeUploadExternal, through slack_sdk's files_upload_v2), its comment shown as a
  markdown block, edit that comment by
  the message_id the upload returned, and upload a file from the outbox; both
  uploads pass Kiro Crew's file_send gate (``gate-file``);
* a file holding a fake AWS key is refused by that gate's credential scan;
* a person posts a file: the queued event carries its id, name, type and size,
  and download_file saves it under the work dir's received/;
* an oversize upload and download are refused;
* paths outside the outbox and the workspace (``..``, absolute, a symlink out)
  are refused, and each refusal is in the SEL audit under ``channel_server``;
* the bot facade's env and argv hold no token.

Run like ``e2e_fake_slack.py``, with ``--out <dir>``; writes ``<dir>/result.json``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PKG = HERE.parent.parent / "src"
sys.path.insert(0, str(HERE))

from e2e_fake_slack import StdioMcp, server_command, wait_until  # noqa: E402
from fake_slack import FakeSlack, fake_request, serve  # noqa: E402

MAX_BYTES = 100_000


def post_file(
    base: str,
    user: str,
    text: str,
    name: str,
    mimetype: str,
    content: str,
    conversation: str = "C-proj",
    thread: str | None = None,
) -> dict[str, Any]:
    body = {
        "conversation": conversation,
        "user": user,
        "text": text,
        "thread": thread,
        "files": [{"name": name, "mimetype": mimetype, "content": content}],
    }
    return dict(fake_request(base, "/human", body))


def fake_log(base: str) -> dict[str, Any]:
    return dict(fake_request(base, "/log"))


async def main(out: Path) -> int:
    from kiro_crew.channel_host.host import ChannelHost, runtime_file, server_dir
    from kiro_crew.channel_host.settings import BotSpec, ServerSpec
    from kiro_crew.testing.synthetic_credentials import github_classic

    out.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix="slack-v2-files-", dir="/tmp"))
    os.environ["KIROCREW_HOME"] = str(home)
    # The work dir and outbox come from the workspace, which KIROCREW_HOME does not
    # move: a workspace under the temp home keeps every write off the operator's.
    os.environ["KIROCREW_WORKSPACE"] = str(home / "workspace")
    from kiro_crew.config import loader as config_loader

    state_root = home / "channel-host"
    session = "dashboard:chat-1-momo"
    folder = config_loader._session_work_dir(session)
    outbox = config_loader.outbox_dir()
    outside = home / "outside-secret.txt"
    outside.write_text("must not leave this machine\n")
    token = "xoxb-FAKE-" + secrets.token_hex(8)
    fake = FakeSlack(token)
    srv = serve(fake)
    base = fake.base
    spec = ServerSpec(
        name="slack",
        command=server_command(),
        env={
            "SLACK_API_BASE": base + "/api",
            "SLACK_BOT_TOKEN": token,
            "SLACK_BOT_USER_ID": "UBOT",
            "PYTHONPATH": str(PKG),
            "CHANNEL_FILE_MAX_BYTES": str(MAX_BYTES),
        },
        account="bot-main",
        bots=(BotSpec("momo", session, ("alice",)),),
    )
    got: list[dict[str, Any]] = []

    async def deliver(server: str, bot: str, session: str, event: dict[str, Any]) -> bool:
        from kiro_crew.channel_host.deliver import event_text

        got.append({"text": event_text(server, event), "data": event["data"]})
        return True

    checks: dict[str, Any] = {}
    host = ChannelHost([spec], state_root, deliver, lambda env: dict(env))
    task = asyncio.create_task(host.run())
    if not await wait_until(lambda: runtime_file(state_root, "slack", "momo").exists(), 30):
        print(
            (server_dir(state_root, "slack") / "server.log").read_text(errors="replace"),
            file=sys.stderr,
        )
        task.cancel()
        return 1

    facade_env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", ""),
        "KIROCREW_HOME": str(home),
        "KIROCREW_WORKSPACE": os.environ["KIROCREW_WORKSPACE"],
        "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
    }
    argv = [
        sys.executable,
        "-m",
        "kiro_crew.channel_host",
        "connect",
        "--server",
        "slack",
        "--bot",
        "momo",
    ]
    bot = StdioMcp(argv, facade_env)
    await asyncio.to_thread(
        bot.request,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "e2e", "version": "1"},
        },
    )
    bot.notify("notifications/initialized")
    listed = await asyncio.to_thread(bot.request, "tools/list", {})
    names = {t["name"] for t in (listed.get("result") or {}).get("tools", [])}
    checks["file_tools_listed"] = {"upload_file", "download_file"} <= names

    def call(n: str, a: dict[str, Any]) -> Any:
        return asyncio.to_thread(bot.call, n, a)

    # 1. Upload into a thread.
    ok, top = await call("send_message", {"conversation": "C-proj", "text": "report thread"})
    thread = top["message_id"] if ok else ""
    folder.mkdir(parents=True, exist_ok=True)
    payload = b"col1,col2\n1,2\n" * 50
    (folder / "report.csv").write_bytes(payload)
    comment = "**Here** it is\n\n| a | b |\n| - | - |\n| 1 | 2 |"
    up = await call(
        "upload_file",
        {
            "conversation": "C-proj",
            "path": "report.csv",
            "thread_id": thread,
            "comment": comment,
        },
    )
    posted_id = up[1].get("message_id") if up[0] else None
    comment_blocks = [m.get("blocks") for m in fake_log(base)["messages"] if m["ts"] == posted_id]
    edited = await call(
        "update_message",
        {"conversation": "C-proj", "message_id": posted_id or "", "text": "here it is, v2"},
    )
    log = fake_log(base)
    steps = [e["method"] for e in log["file_log"]]
    fid = up[1].get("file_id") if up[0] else None
    stored = log["files"].get(fid or "", {})
    checks["upload_into_thread"] = {
        "ok": up[0],
        "result": up[1],
        "slack_steps": steps,
        "upload_url_got_no_token": all(
            not e["authed"] for e in log["file_log"] if e["method"] == "POST /upload"
        ),
        "thread_ts": stored.get("thread_ts"),
        "size": stored.get("size"),
        "comment_blocks": comment_blocks,
        "edited": edited,
    }
    upload_pass = (
        up[0]
        and steps[:3]
        == ["files.getUploadURLExternal", "POST /upload", "files.completeUploadExternal"]
        and stored.get("thread_ts") == thread
        and stored.get("size") == len(payload)
        and checks["upload_into_thread"]["upload_url_got_no_token"]
        and comment_blocks == [[{"type": "markdown", "text": comment}]]
        and edited[0]
        and [m["text"] for m in log["messages"] if m["ts"] == posted_id] == ["here it is, v2"]
    )

    # 1b. A file from the outbox, by absolute path.
    (outbox / "summary.txt").write_text("weekly summary\n")
    ob = await call("upload_file", {"conversation": "C-proj", "path": str(outbox / "summary.txt")})
    ob_stored = fake_log(base)["files"].get(ob[1].get("file_id") if ob[0] else "", {})
    checks["outbox_upload"] = {"ok": ob[0], "result": ob[1], "size": ob_stored.get("size")}
    outbox_pass = ob[0] and ob_stored.get("size") == len("weekly summary\n")

    # 1c. A file holding a synthetic GitHub token, in the bot's own work dir: the gate
    # refuses it.
    (folder / "credentials").write_text(f"push with {github_classic(seed=211)}\n")
    n_log = len(fake_log(base)["file_log"])
    leak = await call("upload_file", {"conversation": "C-proj", "path": "credentials"})
    after_leak = fake_log(base)
    checks["token_file_refused"] = {
        "result": leak,
        "slack_calls_after": [e["method"] for e in after_leak["file_log"][n_log:]],
    }
    token_pass = (
        not leak[0]
        and "content_redacted" in str(leak[1])
        and not any(e["method"] == "POST /upload" for e in after_leak["file_log"][n_log:])
    )

    # 2. A person posts a file: event carries id, name, type, size; download saves it.
    body = "hello, a file for you\nline 2\n"
    posted = post_file(
        base, "alice", "see attached", "notes.txt", "text/plain", body, thread=thread
    )
    pf = posted["files"][0]
    await wait_until(lambda: any("(file)" in g["text"] for g in got), 15)
    ev = next((g for g in got if "(file)" in g["text"]), None)
    ev_files = json.loads(ev["data"].get("files", "[]")) if ev else []
    checks["receive_event"] = {"text": ev["text"] if ev else None, "files": ev_files}
    receive_pass = (
        ev is not None
        and ev_files
        == [{"id": pf["id"], "name": "notes.txt", "mimetype": "text/plain", "size": len(body)}]
        and pf["id"] in ev["text"]
    )
    dl = await call("download_file", {"file_id": pf["id"]})
    path = Path(dl[1]["path"]) if dl[0] else None
    fetches = [e for e in fake_log(base)["file_log"] if e["method"] == "GET /files"]
    checks["download"] = {
        "ok": dl[0],
        "result": dl[1],
        "fetch_authed": [e["authed"] for e in fetches],
    }
    download_pass = (
        dl[0]
        and path is not None
        and path.parent == (folder / "received").resolve()
        and path.read_text() == body
        and fetches[-1]["authed"]
    )

    # 3. Oversize, both ways.
    (folder / "big.bin").write_bytes(b"x" * (MAX_BYTES + 1))
    n_log = len(fake_log(base)["file_log"])
    big_up = await call("upload_file", {"conversation": "C-proj", "path": "big.bin"})
    big_post = post_file(base, "alice", "big one", "big.txt", "text/plain", "y" * (MAX_BYTES + 5))
    big_dl = await call("download_file", {"file_id": big_post["files"][0]["id"]})
    after = fake_log(base)["file_log"][n_log:]
    checks["oversize"] = {
        "upload": big_up,
        "download": big_dl,
        "slack_calls_after": [e["method"] for e in after],
    }
    oversize_pass = (
        not big_up[0]
        and "too large" in str(big_up[1])
        and not big_dl[0]
        and "too large" in str(big_dl[1])
        and not any(e["method"] in ("POST /upload", "GET /files") for e in after)
        and not list((folder / "received").glob(f"{big_post['files'][0]['id']}*"))
    )

    # 4. Paths outside the folder.
    (folder / "link-out").symlink_to(outside)
    escapes = {
        "dotdot": await call(
            "upload_file", {"conversation": "C-proj", "path": os.path.relpath(outside, folder)}
        ),
        "absolute": await call("upload_file", {"conversation": "C-proj", "path": str(outside)}),
        "etc_passwd": await call("upload_file", {"conversation": "C-proj", "path": "/etc/passwd"}),
        "symlink_out": await call("upload_file", {"conversation": "C-proj", "path": "link-out"}),
        "bad_file_id": await call("download_file", {"file_id": "../../etc/passwd"}),
    }
    log = fake_log(base)
    leaked = any("must not leave" in m.get("text", "") for m in log["messages"]) or any(
        v.get("data_hex_head") == b"must not leave t".hex() for v in log["files"].values()
    )
    checks["path_escape"] = {k: v for k, v in escapes.items()}
    checks["outside_file_reached_slack"] = leaked
    escape_pass = (
        all(not v[0] for v in escapes.values())
        and all(
            "path_not_allowed" in str(escapes[k][1])
            for k in ("dotdot", "absolute", "etc_passwd", "symlink_out")
        )
        and not leaked
    )

    # 4b. Every gate verdict is in the SEL audit under its own lane.
    audit = [
        json.loads(line)
        for f in home.rglob("*.jsonl")
        for line in f.read_text(errors="replace").splitlines()
        if '"channel_server"' in line
    ]
    lane = [(r.get("outcome"), str(r.get("error") or "").split(":")[0]) for r in audit]
    checks["sel_audit"] = lane
    audit_pass = (
        ("approved", "") in lane
        and ("denied", "content_redacted") in lane
        and (
            "denied",
            "path_not_allowed",
        )
        in lane
    )

    # 5. Token isolation.
    environ = Path(f"/proc/{bot.proc.pid}/environ").read_bytes().decode(errors="replace")
    cmdline = Path(f"/proc/{bot.proc.pid}/cmdline").read_bytes().decode(errors="replace")
    server_log = (server_dir(state_root, "slack") / "server.log").read_text(errors="replace")
    in_folder = any(
        token in p.read_text(errors="replace")
        for p in folder.rglob("*")
        if p.is_file() and not p.is_symlink()
    )
    checks["token"] = {
        "in_bot_env": token in environ,
        "in_bot_argv": token in cmdline,
        "in_key_file": token in runtime_file(state_root, "slack", "momo").read_text(),
        "in_server_log": token in server_log,
        "in_bot_folder": in_folder,
    }
    token_pass = not any(checks["token"].values())

    bot.close()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    srv.shutdown()
    checks["results"] = {
        "file_tools_listed": checks["file_tools_listed"],
        "upload_into_thread": bool(upload_pass),
        "outbox_file_uploads": bool(outbox_pass),
        "token_file_refused": bool(token_pass),
        "gate_verdicts_audited": bool(audit_pass),
        "receive_event_fields": bool(receive_pass),
        "download_to_work_dir": bool(download_pass),
        "oversize_refused": bool(oversize_pass),
        "path_escape_refused": bool(escape_pass),
        "bot_env_has_no_token": bool(token_pass),
    }
    checks["passed"] = all(checks["results"].values())
    checks["at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    (out / "result.json").write_text(json.dumps(checks, indent=2, ensure_ascii=False))
    print(json.dumps(checks, indent=2, ensure_ascii=False))
    return 0 if checks["passed"] else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    sys.exit(asyncio.run(main(Path(ap.parse_args().out))))
