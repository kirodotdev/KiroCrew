"""The text of the embed page and its sign-in and confirm windows: HTML, script and style.

Kept here as strings so the wheel needs no package-data entry. The three pages load
only these files (``script-src 'self'``), put every value they show in with
``textContent``, and take no inline script. ``crew_api_embed`` serves them.
"""

from __future__ import annotations

from typing import Final

#: ``GET /embed?approval=<apr_ id>``: the frame an app shows in its own page.
PAGE_HTML: Final = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kiro Crew approval</title>
<link rel="stylesheet" href="/embed/embed.css">
<script src="/embed/embed.js" defer></script>
</head>
<body>
<main class="card">
  <p class="brand">Kiro Crew</p>
  <section id="loading"><p class="muted">Loading the approval&hellip;</p></section>
  <section id="signin" hidden>
    <h1>A tool is waiting for your answer</h1>
    <p class="muted">Sign in to see what it wants to do. The app cannot answer for you.</p>
    <button id="signin-button" class="primary" type="button">Sign in with Kiro Crew</button>
    <p id="signin-note" class="note" hidden></p>
  </section>
  <section id="approval" hidden>
    <h1>Kiro Crew wants to run <span id="tool" class="tool"></span> for <span id="app"></span></h1>
    <p id="reason" class="reason"></p>
    <pre id="arguments" class="arguments"></pre>
    <p id="arguments-note" class="note" hidden></p>
    <div class="actions">
      <p id="confirm-note" class="note" hidden></p>
      <button id="deny" type="button">Deny</button>
      <button id="allow" class="primary" type="button">Allow&hellip;</button>
    </div>
  </section>
  <section id="done" hidden>
    <h1 id="done-title"></h1>
    <p id="done-text" class="muted"></p>
  </section>
  <section id="gone" hidden>
    <h1>This approval is not waiting</h1>
    <p class="muted">Kiro Crew has no approval by this address for you to answer.</p>
  </section>
  <section id="error" hidden>
    <h1>Kiro Crew did not answer</h1>
    <p class="muted">Reload this page to try again.</p>
  </section>
</main>
</body>
</html>
"""

#: ``GET /embed/sign-in?approval=<apr_ id>``: the small top-level window where the owner
#: lets the frame answer. Static: it names neither the app nor the tool, and its script
#: reads nothing before the owner presses Allow.
SIGN_IN_HTML: Final = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="crew-embed-target" content="__CREW_EMBED_TARGET__">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in with Kiro Crew</title>
<link rel="stylesheet" href="/embed/embed.css">
<script src="/embed/sign-in.js" defer></script>
</head>
<body>
<main class="card">
  <p class="brand">Kiro Crew</p>
  <section id="ask">
    <h1>Let this page show you its tool approvals</h1>
    <p>For 15 minutes, this page can show you the tool approvals of one of its
    conversations. Your Allow or Deny goes to Kiro Crew; the page cannot answer them itself.</p>
    <div class="actions">
      <button id="cancel" type="button">Cancel</button>
      <button id="give" class="primary" type="button">Allow for 15 minutes</button>
    </div>
  </section>
  <section id="signin" hidden>
    <h1>Sign in to Kiro Crew first</h1>
    <p class="muted">Open the Kiro Crew dashboard in this browser and sign in, then press Try again.</p>
    <div class="actions">
      <a href="/" target="_blank" rel="noopener">Open the Kiro Crew dashboard</a>
      <button id="retry" class="primary" type="button">Try again</button>
    </div>
  </section>
  <section id="error" hidden>
    <h1>Kiro Crew did not answer</h1>
    <p class="muted">Press Try again in a moment.</p>
    <div class="actions">
      <button id="retry-error" class="primary" type="button">Try again</button>
    </div>
  </section>
  <section id="sent" hidden>
    <h1>You can close this window</h1>
    <p class="muted">Go back to the app's page to answer the approval.</p>
  </section>
  <section id="lost" hidden>
    <h1>The app's page is closed</h1>
    <p class="muted">Open this window again from the app's page.</p>
  </section>
  <section id="failed" hidden>
    <h1>This approval is not waiting</h1>
    <p class="muted">Close this window and look at the app's page again.</p>
  </section>
</main>
</body>
</html>
"""

EMBED_JS: Final = r"""(() => {
  "use strict";
  const approval = new URLSearchParams(location.search).get("approval") || "";
  const views = ["loading", "signin", "approval", "done", "gone", "error"];
  const el = (id) => document.getElementById(id);
  // Kept in this page's memory only and sent in the header: never a cookie, which a
  // loopback host sends to every port of it.
  let credential = "";
  let signInWindow = null;
  let confirmWindow = null;

  function show(view) {
    for (const name of views) el(name).hidden = name !== view;
  }

  function sameGatewayOrigin(o) {
    if (o === location.origin) return true;
    try {
      const url = new URL(o);
      const hosts = ["localhost", "127.0.0.1", "[::1]", "kirocrew.localhost"];
      return url.origin === o && url.protocol === location.protocol
        && url.port === location.port && hosts.includes(url.hostname)
        && hosts.includes(location.hostname);
    } catch {
      return false;
    }
  }

  function headers(json) {
    const sent = {};
    if (credential) sent["X-Crew-Embed-Credential"] = credential;
    if (json) sent["Content-Type"] = "application/json";
    return sent;
  }

  // How an approval ended. "conflict": an answer met a 409, so it was answered
  // elsewhere or ended before this one.
  const endings = {
    allowed: ["Allowed", "Kiro Crew has your answer."],
    denied: ["Denied", "Kiro Crew has your answer."],
    expired: ["This approval ended", "No one answered it in time, or its turn stopped."],
    conflict: ["This approval is no longer waiting", "Someone answered it, or it ended."],
  };

  function finished(state) {
    if (!Object.hasOwn(endings, state)) {
      show("error");
      return;
    }
    [el("done-title").textContent, el("done-text").textContent] = endings[state];
    show("done");
  }

  // The tool's input, and how much of it the gateway kept.
  function showArguments(args) {
    const input = (args && args.input) || "";
    el("arguments").textContent = input;
    el("arguments").hidden = !input;
    const note = el("arguments-note");
    note.hidden = !(args && args.truncated);
    note.textContent = note.hidden ? ""
      : "Shows " + [...input].length + " of " + args.length + " characters.";
  }

  function render(found) {
    if (found.state !== "pending") {
      finished(found.state);
      return;
    }
    el("app").textContent = found.app || "this app";
    el("tool").textContent = found.tool || "a tool";
    el("reason").textContent = found.reason || "";
    el("reason").hidden = !found.reason;
    showArguments(found.arguments);
    el("allow").disabled = false;
    el("deny").disabled = false;
    show("approval");
  }

  async function load() {
    if (!credential) {
      show("signin");
      return;
    }
    let reply;
    try {
      reply = await fetch("/embed/approval?id=" + encodeURIComponent(approval), {
        headers: headers(false),
        credentials: "omit",
        cache: "no-store",
      });
    } catch {
      show("error");
      return;
    }
    if (reply.status === 401) show("signin");
    else if (reply.status === 404) show("gone");
    else if (!reply.ok) show("error");
    else render(await reply.json());
  }

  // Deny is sent from here. An Allow is confirmed in a window of its own, which the
  // app's page cannot cover or hide.
  async function deny() {
    el("allow").disabled = true;
    el("deny").disabled = true;
    let reply;
    try {
      reply = await fetch("/v1/crew/approvals/" + encodeURIComponent(approval) + "/decision", {
        method: "POST",
        headers: headers(true),
        credentials: "omit",
        body: JSON.stringify({ decision: "deny" }),
      });
    } catch {
      show("error");
      return;
    }
    if (reply.ok) finished((await reply.json()).state);
    else if (reply.status === 409) finished("conflict");
    else if (reply.status === 401) show("signin");
    else if (reply.status === 404) show("gone");
    else show("error");
  }

  function confirmAllow() {
    if (confirmWindow && !confirmWindow.closed) confirmWindow.close();
    confirmWindow = window.open(
      "/embed/confirm?approval=" + encodeURIComponent(approval),
      "_blank",
      "popup,width=480,height=560",
    );
    const note = el("confirm-note");
    note.hidden = false;
    note.textContent = confirmWindow === null
      ? "Your browser blocked the Kiro Crew window. Allow pop-ups for this page, then press Allow again."
      : "Confirm in the Kiro Crew window.";
  }

  async function exchange(code) {
    let reply;
    try {
      reply = await fetch("/embed/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "omit",
        body: JSON.stringify({ code }),
      });
    } catch {
      show("error");
      return;
    }
    if (!reply.ok) {
      show("signin");
      return;
    }
    credential = (await reply.json()).credential || "";
    show("loading");
    await load();
  }

  window.addEventListener("message", (event) => {
    // Only the windows this page opened, on this gateway's addresses.
    if (!event.data) return;
    const data = event.data;
    if (signInWindow !== null && event.source === signInWindow) {
      if (!sameGatewayOrigin(event.origin)
          || data.kind !== "crew-embed-code" || typeof data.code !== "string") return;
      signInWindow = null;
      exchange(data.code);
    } else if (confirmWindow !== null && event.source === confirmWindow
               && event.origin === location.origin) {
      if (data.kind === "crew-embed-ready") {
        confirmWindow.postMessage({ kind: "crew-embed-credential", credential }, location.origin);
      } else if (data.kind === "crew-embed-answered") {
        confirmWindow = null;
        if (data.state === "signin") show("signin");
        else if (data.state === "error") show("error");
        else finished(data.state);
      }
    }
  });

  document.addEventListener("DOMContentLoaded", () => {
    el("signin-button").addEventListener("click", () => {
      if (signInWindow && !signInWindow.closed) signInWindow.close();
      signInWindow = window.open(
        "/embed/sign-in?approval=" + encodeURIComponent(approval)
          + "&from=" + encodeURIComponent(location.origin),
        "_blank",
        "popup,width=460,height=520",
      );
      const note = el("signin-note");
      note.hidden = signInWindow !== null;
      note.textContent = "Your browser blocked the sign-in window. Allow pop-ups for this page, then press Sign in again.";
    });
    el("allow").addEventListener("click", confirmAllow);
    el("deny").addEventListener("click", deny);
    if (!/^apr_[0-9a-f]{32}$/.test(approval)) show("gone");
    else load();
  });
})();
"""

#: ``GET /embed/confirm?approval=<apr_ id>``: the window that confirms an Allow. It
#: cannot be framed; it reads nothing until the embed page that opened it hands it the
#: credential.
CONFIRM_HTML: Final = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Allow this tool? - Kiro Crew</title>
<link rel="stylesheet" href="/embed/embed.css">
<script src="/embed/confirm.js" defer></script>
</head>
<body>
<main class="card">
  <p class="brand">Kiro Crew</p>
  <section id="loading"><p class="muted">Loading the approval&hellip;</p></section>
  <section id="ask" hidden>
    <h1>Allow <span id="tool" class="tool"></span> for <span id="app"></span>?</h1>
    <p id="reason" class="reason"></p>
    <pre id="arguments" class="arguments"></pre>
    <p id="arguments-note" class="note" hidden></p>
    <p id="too-long" class="note" hidden>This tool's input is too long to show here. Answer it on the Kiro Crew dashboard.</p>
    <div class="actions">
      <button id="cancel" type="button">Cancel</button>
      <button id="allow" class="primary" type="button" disabled>Allow</button>
    </div>
  </section>
  <section id="lost" hidden>
    <h1>Open this window from the app's page</h1>
    <p class="muted">Close it and press Allow on the app's page again.</p>
  </section>
</main>
</body>
</html>
"""

CONFIRM_JS: Final = r"""(() => {
  "use strict";
  const approval = new URLSearchParams(location.search).get("approval") || "";
  const el = (id) => document.getElementById(id);
  let credential = "";

  function show(view) {
    for (const name of ["loading", "ask", "lost"]) el(name).hidden = name !== view;
  }

  function tell(state) {
    // The embed page may be gone by now: the window still closes.
    const opener = window.opener;
    if (opener && !opener.closed) {
      opener.postMessage({ kind: "crew-embed-answered", state }, location.origin);
    }
    window.close();
  }

  async function load() {
    let reply;
    try {
      reply = await fetch("/embed/approval?id=" + encodeURIComponent(approval), {
        headers: { "X-Crew-Embed-Credential": credential },
        credentials: "omit",
        cache: "no-store",
      });
    } catch {
      tell("error");
      return;
    }
    if (reply.status === 401) return tell("signin");
    if (!reply.ok) return tell("error");
    const found = await reply.json();
    if (found.state !== "pending") return tell(found.state);
    el("app").textContent = found.app || "this app";
    el("tool").textContent = found.tool || "a tool";
    el("reason").textContent = found.reason || "";
    el("reason").hidden = !found.reason;
    const args = found.arguments || {};
    const input = args.input || "";
    el("arguments").textContent = input;
    el("arguments").hidden = !input;
    el("arguments-note").hidden = !args.truncated;
    el("arguments-note").textContent = args.truncated
      ? "Shows " + [...input].length + " of " + args.length + " characters." : "";
    // Allow would approve input this window cannot show: it stays off.
    tooLong = Boolean(args.truncated);
    el("too-long").hidden = !tooLong;
    show("ask");
    arm();
  }

  // Allow works only after this window has been focused and visible for a second, so
  // a click aimed at a window laid over it and then closed cannot land on it.
  let armTimer = 0;
  let answering = false;
  let tooLong = false;
  function arm() {
    el("allow").disabled = true;
    clearTimeout(armTimer);
    if (answering || tooLong || el("ask").hidden || document.visibilityState !== "visible" || !document.hasFocus()) return;
    armTimer = setTimeout(() => { el("allow").disabled = false; }, 1000);
  }
  window.addEventListener("focus", arm);
  window.addEventListener("blur", arm);
  document.addEventListener("visibilitychange", arm);

  async function allow() {
    answering = true;
    el("allow").disabled = true;
    let reply;
    try {
      reply = await fetch("/v1/crew/approvals/" + encodeURIComponent(approval) + "/decision", {
        method: "POST",
        headers: { "X-Crew-Embed-Credential": credential, "Content-Type": "application/json" },
        credentials: "omit",
        body: JSON.stringify({ decision: "allow" }),
      });
    } catch {
      tell("error");
      return;
    }
    if (reply.ok) tell((await reply.json()).state);
    else if (reply.status === 409) tell("conflict");
    else tell(reply.status === 401 ? "signin" : "error");
  }

  window.addEventListener("message", (event) => {
    // Only the embed page that opened this window, on Kiro Crew's own address.
    if (event.origin !== location.origin || event.source !== window.opener) return;
    const data = event.data;
    if (!data || data.kind !== "crew-embed-credential" || typeof data.credential !== "string") return;
    if (credential) return;
    credential = data.credential;
    load();
  });

  document.addEventListener("DOMContentLoaded", () => {
    el("allow").addEventListener("click", allow);
    el("cancel").addEventListener("click", () => window.close());
    if (!window.opener || !/^apr_[0-9a-f]{32}$/.test(approval)) {
      show("lost");
      return;
    }
    window.opener.postMessage({ kind: "crew-embed-ready" }, location.origin);
    // A window some other page opened gets no credential.
    setTimeout(() => { if (!credential) show("lost"); }, 3000);
  });
})();
"""

SIGN_IN_JS: Final = r"""(() => {
  "use strict";
  const approval = new URLSearchParams(location.search).get("approval") || "";
  const el = (id) => document.getElementById(id);
  const views = ["ask", "signin", "error", "sent", "lost", "failed"];
  const target = document.querySelector('meta[name="crew-embed-target"]')?.content
    || location.origin;

  function show(view) {
    for (const name of views) el(name).hidden = name !== view;
  }

  async function give() {
    el("give").disabled = true;
    if (!window.opener) {
      show("lost");
      return;
    }
    let reply;
    try {
      reply = await fetch("/embed/sign-in", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ approval }),
      });
    } catch {
      show("error");
      return;
    } finally {
      el("give").disabled = false;
    }
    if (reply.status === 401 || reply.status === 403) return show("signin");
    if (reply.status === 404) return show("failed");
    if (!reply.ok) return show("error");
    const { code } = await reply.json();
    // The embed page may have gone while the code was asked for.
    if (!window.opener || window.opener.closed) return show("lost");
    // Only the frame on this gateway's origin or a same-port loopback alias
    // receives the code: never the app's page.
    window.opener.postMessage({ kind: "crew-embed-code", code }, target);
    show("sent");
    window.close();
  }

  document.addEventListener("DOMContentLoaded", () => {
    el("give").addEventListener("click", give);
    el("cancel").addEventListener("click", () => window.close());
    el("retry").addEventListener("click", give);
    el("retry-error").addEventListener("click", give);
    if (!/^apr_[0-9a-f]{32}$/.test(approval)) show("failed");
    else show("ask");
  });
})();
"""

EMBED_CSS: Final = """:root {
  color-scheme: light dark;
  --bg: #ffffff;
  --fg: #1d1b20;
  --muted: #5f5b66;
  --line: #d9d5de;
  --panel: #f6f4f8;
  --accent: #7138cc;
  --accent-fg: #ffffff;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #17151a;
    --fg: #eeeaf2;
    --muted: #a9a3b1;
    --line: #3a3540;
    --panel: #221f26;
    --accent: #a77bf3;
    --accent-fg: #17151a;
  }
}
* { box-sizing: border-box; }
html, body { margin: 0; background: var(--bg); color: var(--fg); }
body {
  font: 15px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif;
  padding: 16px;
}
.card { max-width: 520px; margin: 0 auto; }
.brand {
  margin: 0 0 12px;
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.02em;
  color: var(--accent);
}
h1 { margin: 0 0 8px; font-size: 18px; line-height: 1.35; overflow-wrap: anywhere; }
p { margin: 0 0 12px; }
.muted, .note { color: var(--muted); }
a { color: var(--accent); }
.note { font-size: 13px; margin-top: 12px; }
.tool {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 0.95em;
  overflow-wrap: anywhere;
}
.reason { overflow-wrap: anywhere; }
.arguments {
  margin: 0 0 16px;
  padding: 10px 12px;
  max-height: 140px;
  overflow: auto;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 8px;
  font: 13px/1.45 ui-monospace, SFMono-Regular, Menlo, monospace;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.actions { display: flex; gap: 8px; justify-content: flex-end; align-items: center; flex-wrap: wrap; }
.actions .note { margin: 0 auto 0 0; flex: 1 1 160px; }
button {
  font: inherit;
  padding: 8px 16px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: transparent;
  color: var(--fg);
  cursor: pointer;
}
button.primary { background: var(--accent); border-color: var(--accent); color: var(--accent-fg); }
button:disabled { opacity: 0.5; cursor: default; }
button:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
"""
