"""A stdio MCP server shaped like Playwright MCP: tabs, contexts, one saved profile.

In the folder ``argv[1]``: ``saved`` (the profile's login, written when the browser closes),
``log`` (``open`` each time it opens, and the pages) and, for a close that goes wrong, ``close``
(``refused``, ``unanswered``, or ``kept``: a success that closes nothing). Each time the browser
opens, in the first call that needs it, the server asks for the client's folders. A title is who
is signed in there; the page ``broken`` has a line break for a title. A ``/session/`` login is
not saved.
"""

import json
import sys
from pathlib import Path

ACTION = {"type": "string", "enum": ["list", "new", "close", "select"]}
TOOLS: dict = dict.fromkeys(["browser_navigate", "browser_close"], {})
TOOLS["browser_tabs"] = {"action": ACTION, "index": {}, "url": {}, "isolatedContext": {}}
HOME = Path(sys.argv[1])
SAVED = HOME / "saved"
tabs: list = []  # [url, context]
logins: dict = {}  # By context; empty while the browser is closed.
current = 0


def log(line):
    with open(HOME / "log", "a", encoding="utf-8") as out:
        out.write(line + "\n")


def send(msg_id, **rest):
    print(json.dumps({"jsonrpc": "2.0", "id": msg_id, **rest}), flush=True)


def call(action="", index=0, url="", isolatedContext=""):  # noqa: N803 - its wire name
    global current
    if action in ("select", "close"):
        tabs[index]  # A wrong one ends this server.
    if action == "new" or not tabs:  # As Playwright, which lists no empty browser.
        tabs.append(["about:blank", isolatedContext])
        current = len(tabs) - 1
    elif action == "select":
        current = index
    elif action == "close":  # Its context stays, with the login.
        del tabs[index]
    if url:
        log(url)
        tabs[current][0] = url
        context = tabs[current][1]
        if "/login/" in url or "/session/" in url:
            logins[context] = url.rsplit("/", 1)[1]
        if "/login/" in url and not context:
            SAVED.write_text(logins[""], encoding="utf-8")
    lines = ["### Open tabs"]
    for i, (page, ctx) in enumerate(tabs):
        mark = "(current) " if i == current else ""
        end = f" [isolatedContext: {ctx}]" if ctx else ""
        title = "\n" if page.endswith("/broken") else logins.get(ctx, "nobody")
        lines.append(f"- {i}: {mark}[{title}]({page}){end}")
    return "\n".join(lines)


def close():
    how = HOME / "close"
    wrong = how.read_text(encoding="utf-8") if how.exists() else ""
    if not wrong:
        tabs.clear()
        logins.clear()
    return wrong


if __name__ == "__main__":
    offered_folders, waiting = False, {}
    for line in sys.stdin:
        msg = json.loads(line)
        method, params = msg.get("method"), msg.get("params") or {}
        opened = msg.get("id") == "folders"  # Any answer will do.
        if opened:
            method, msg, params = "tools/call", waiting, waiting["params"]
        if method == "initialize":
            offered_folders = "roots" in params["capabilities"]
            reply = {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}}}
            send(msg["id"], result={**reply, "serverInfo": {"name": "browser", "version": "0"}})
        elif method == "tools/list":
            tools = {name: {"type": "object", "properties": p} for name, p in TOOLS.items()}
            listed = [{"name": name, "inputSchema": schema} for name, schema in tools.items()]
            send(msg["id"], result={"tools": listed})
        elif method == "tools/call" and params["name"] == "browser_close":
            wrong = close()
            if wrong == "unanswered":
                continue
            text = [{"type": "text", "text": wrong or "closed"}]
            send(msg["id"], result={"content": text, "isError": wrong == "refused"})
        elif method == "tools/call":
            if not logins and offered_folders and not opened:
                waiting = msg
                send("folders", method="roots/list")
                continue
            if not logins:
                log("open")
                logins[""] = SAVED.read_text(encoding="utf-8") if SAVED.exists() else "nobody"
            text = call(**params.get("arguments") or {})
            send(msg["id"], result={"content": [{"type": "text", "text": text}]})
