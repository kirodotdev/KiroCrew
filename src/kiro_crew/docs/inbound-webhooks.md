# Inbound Webhooks

A webhook connection lets a program on this computer send a message to one of
your chats. A build script says it failed, a training run says it ended, a
button on a web page sends you what you selected. The message arrives in the
chat, and the agent answers it there, as if you had come back and told it.

- **One connection, one token, one place.** You choose where the messages go
  when you make the connection: a chat, a Bot, or a new chat for every message.
  The program sends only text.
- **The chat's own approval mode applies.** See [What a message may
  do](#what-a-message-may-do).
- **Nothing a message brings in is saved to memory.** See [What is never saved
  to memory](#what-is-never-saved-to-memory).
- **Only this computer can call it.** See [Why nothing outside this computer
  can reach it](#why-nothing-outside-this-computer-can-reach-it).

## Start in two minutes

1. Open **Settings > Webhooks** and choose **New connection**. Give it a name you
   will recognize ("Nightly build"), pick the chat it sends to, and choose
   **Create**.
2. Copy the token. It is shown once. Put it in your shell:

   ```bash
   export KIROCREW_WEBHOOK_TOKEN='kc_whk_...'
   ```

3. Send a message:

   ```bash
   curl -sS http://127.0.0.1:5476/api/hooks/send \
     -H "Authorization: Bearer $KIROCREW_WEBHOOK_TOKEN" \
     -d 'The build failed: test_login timed out twice.'
   ```

   ```json
   {"ok": true, "status": "started"}
   ```

4. Look at the chat. The message appears under the connection's name, and the
   agent starts on it. A Bot's chat shows only what the Bot says to you, so there
   you see its answer and not the message.

`"started"` means the agent is working on it now. `"queued"` means the chat was
busy and your message is next in line. The HTTP answer never carries what the
agent says: read that in the chat.

Port `5476` is the default. If your gateway uses another one, copy the address
shown below the token. The same window has a ready example for curl, Tampermonkey
and Python. The curl and Python ones hold your token. The Tampermonkey script asks
for it once and keeps it out of its own text.

## Recipes

Each one works as written once `KIROCREW_WEBHOOK_TOKEN` holds a connection's
token.

### A build or deploy script

Send the outcome, and on a failure the end of the log, so the agent can start on
the cause without asking you for it.

```bash
#!/usr/bin/env bash
set -euo pipefail

tell_crew() {
  curl -fsS --max-time 10 http://127.0.0.1:5476/api/hooks/send \
    -H "Authorization: Bearer $KIROCREW_WEBHOOK_TOKEN" \
    --data-binary @- >/dev/null || echo "Kiro Crew did not take the message" >&2
}

log=$(mktemp)
if ./deploy.sh >"$log" 2>&1; then
  echo "Deploy finished." | tell_crew
else
  code=$?
  { echo "Deploy failed with exit code $code. Last lines:"; tail -n 40 "$log"; } | tell_crew
  exit "$code"
fi
```

- `--data-binary @-` sends standard input as it is. Plain `-d @-` removes the
  line breaks.
- `-f` makes curl fail on an error answer. Without it, curl reports success for
  a `401`.
- The script goes on when Kiro Crew is not running: a message should not decide
  whether a deploy passes.

When you make the connection you can also write an instruction, such as "Find
the cause, and open a pull request if the fix is small". It goes with every
message, so scripts only report what happened.

### A long job that reports back to the chat that started it

You do not need Settings for this one. Ask in the chat:

> Start `./train.sh` in the background and have it tell this chat when it ends.

The agent makes its own connection with its `webhook_connection` tool, which
answers with an address and a token, and starts the job with both:

```bash
export KIROCREW_WEBHOOK_TOKEN='kc_whk_...'   # from the tool's answer
nohup bash -c '
  ./train.sh >train.log 2>&1; code=$?
  { echo "train.sh ended with exit code $code."; tail -n 20 train.log; } |
    curl -fsS http://127.0.0.1:5476/api/hooks/send \
      -H "Authorization: Bearer $KIROCREW_WEBHOOK_TOKEN" --data-binary @-
' >/dev/null 2>&1 &
```

The turn ends, nothing is held open, and hours later the message wakes the same
chat with its whole conversation.

A connection an agent makes always sends to that agent's own chat. It ends after
7 days unless the agent asks for another time (1 hour to 30 days), and one chat
holds at most 5. The agent can list, rotate and remove only its own, and you see
them all in Settings > Webhooks. The chat's `list` tool also shows every connection
that sends to the chat (or, in a Bot's own thread, to the Bot), yours included, with
no token. A sub-agent, an Incognito or Temporary chat, and
a turn that does not follow the chat's own approval mode (one a messaging channel
or an app started) cannot make one.

### CI on the same computer

A CI runner on this computer (a self-hosted runner) can call the address like
any other program. A hosted runner cannot. Keep the token in the CI system's
secret store:

```yaml
jobs:
  test:
    runs-on: self-hosted
    steps:
      - uses: actions/checkout@v4
      - run: ./run-tests.sh
      - name: Tell Kiro Crew
        if: always()
        continue-on-error: true
        env:
          KIROCREW_WEBHOOK_TOKEN: ${{ secrets.KIROCREW_WEBHOOK_TOKEN }}
          RESULT: ${{ job.status }}
          BRANCH: ${{ github.ref_name }}
          RUN_URL: ${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}
        run: |
          echo "CI $RESULT on $BRANCH: $RUN_URL" |
            curl -fsS --max-time 10 http://127.0.0.1:5476/api/hooks/send \
              -H "Authorization: Bearer $KIROCREW_WEBHOOK_TOKEN" --data-binary @-
```

Pass values such as the branch name through `env`, as above, not inside the
script text: whoever names the branch would otherwise write part of your script.

### A browser userscript

With [Tampermonkey](https://www.tampermonkey.net/), a menu entry on any page can
send what you selected. Install the script, choose **Set Kiro Crew token** once,
then select text and choose **Send selection to Kiro Crew**.

```js
// ==UserScript==
// @name         Send selection to Kiro Crew
// @match        https://github.com/*
// @grant        GM_xmlhttpRequest
// @grant        GM_registerMenuCommand
// @grant        GM_getValue
// @grant        GM_setValue
// @connect      127.0.0.1
// ==/UserScript==

(function () {
  'use strict'
  const CREW = 'http://127.0.0.1:5476'

  GM_registerMenuCommand('Set Kiro Crew token', () => {
    const token = prompt('Paste the connection token')
    if (token) GM_setValue('token', token.trim())
  })

  GM_registerMenuCommand('Send selection to Kiro Crew', () => {
    GM_xmlhttpRequest({
      method: 'POST',
      url: `${CREW}/api/hooks/send`,
      headers: {
        Authorization: `Bearer ${GM_getValue('token', '')}`,
        'Content-Type': 'application/json',
        Origin: CREW,
      },
      data: JSON.stringify({ message: `From ${location.href}\n\n${getSelection()}` }),
      onload: (r) => alert(r.status === 202 ? 'Sent' : `Not sent: ${r.status} ${r.responseText}`),
      onerror: () => alert('Kiro Crew did not answer'),
    })
  })
})()
```

- **Use `GM_xmlhttpRequest`, not `fetch`.** A page's own `fetch` carries the
  site's origin, and Kiro Crew refuses every origin but its own with a `403`.
  That is what stops a web site from calling you.
- **Keep the `Origin` line.** A script manager may put its extension's origin on
  the request, which is refused the same way.
- Never write the token into the script: a script is easy to share by accident.

### Python

Standard library only:

```python
import json
import os
import urllib.error
import urllib.request


def tell_crew(text: str) -> str:
    """Send *text* to the connection's chat. Returns "started" or "queued"."""
    request = urllib.request.Request(
        "http://127.0.0.1:5476/api/hooks/send",
        data=json.dumps({"message": text}).encode(),
        headers={
            "Authorization": f"Bearer {os.environ['KIROCREW_WEBHOOK_TOKEN']}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            return json.load(answer)["status"]
    except urllib.error.HTTPError as err:
        raise RuntimeError(f"Kiro Crew refused: {err.code} {err.read().decode()}") from err


if __name__ == "__main__":
    print(tell_crew("The import finished: 1,204 rows, 3 skipped."))
```

### Node

Node 18 or newer:

```js
async function tellCrew(message) {
  const answer = await fetch('http://127.0.0.1:5476/api/hooks/send', {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${process.env.KIROCREW_WEBHOOK_TOKEN}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ message }),
    signal: AbortSignal.timeout(10_000),
  })
  const text = await answer.text()
  if (!answer.ok) throw new Error(`Kiro Crew refused: ${answer.status} ${text}`)
  return JSON.parse(text).status
}

tellCrew('The bundle is 12% larger than yesterday.').then(console.log)
```

### A conductor whose workers report in

Sessions and sub-agents that Kiro Crew starts report to their conductor by
themselves. Use a connection for the workers Kiro Crew does not run: scripts,
queue consumers, another command-line agent.

The conductor makes one connection and gives the address and token to each
worker:

> Make a webhook connection for the shard workers. When all four have reported,
> merge the results and tell me what failed.

Each worker starts its message with its own name, because the connection is
shared:

```bash
echo "shard 3 of 4: 212 passed, 1 failed (test_upload_retry)" |
  curl -fsS http://127.0.0.1:5476/api/hooks/send \
    -H "Authorization: Bearer $KIROCREW_WEBHOOK_TOKEN" --data-binary @-
```

Reports that arrive while the conductor works wait in line, in order, and each
one gets its own turn. Send a report per result, not a progress line per second:
every message costs a turn.

### An app

An app makes the connection for you, to a chat or a Bot of its own, when it
declares `permissions.webhookConnections` and you approve it at install:

```python
async def connect_build_job(ctx, bot_id):
    connections = getattr(ctx, "webhook_connections", None)
    if connections is None:
        return None  # an older Kiro Crew, or not declared
    made = await connections.create(
        "Nightly build", bot=bot_id, instruction="Find out why the build failed."
    )
    # Show both to the person once: the token is never readable again.
    return {"url": made["url"], "token": made["token"]}
```

The program that holds the token then sends as in every recipe above. An app
holds at most 5 connections, reaches only its own chats and Bots, and loses its
connections when you uninstall it. Its messages do not use the chat's Trust or
YOLO: see [What a message may do](#what-a-message-may-do). The [App Kit
reference](https://github.com/kirodotdev/KiroCrew/blob/main/docs/app-kit/api-reference.md#webhook-connections-ctxwebhook_connections)
has every call and refusal.

To let an app write to a chat of yours, make the connection yourself in Settings
and paste its token into the app's settings; the app's backend sends it as in the
[Python](#python) recipe.

## Reference

### Where a connection sends

| Target | What a message does |
|---|---|
| A chat | Wakes that chat, or waits in line while it works. A chat you closed takes no messages until you open it again. |
| A Bot | Goes to the Bot's own chat, and opens it when it is closed. |
| A new chat | Starts a chat for each message, with the connection's name as its title, on the custom agent you picked or the default one. |

### The request

`POST /api/hooks/send` with `Authorization: Bearer <token>`. The body is one of:

- **Plain text.** The whole body is the message.
- **JSON** with `Content-Type: application/json`: `{"message": "..."}` and no
  other field. An extra field is refused, not ignored, because where a message
  goes is never the caller's choice.

Text is UTF-8 and at most 49,999 characters. Credentials inside it are masked
before the agent sees them. A `$skill` name or the path of a picture in it stays
plain text: neither is loaded.

### The answer

`202` with `{"ok": true, "status": "started"}` or `"status": "queued"`. It means
the chat has the message, not that the agent has finished. A queued message is
held in memory: if Kiro Crew restarts before its turn starts, it is lost, so send
again anything that must arrive. To keep it across a restart, turn on the webhook
inbox and restart Kiro Crew. The switch is "Messages from other programs wait safely for a busy chat" in Settings > Developer >
Feature previews > Chats that act on their own, or run:

```bash
kirocrew config set channel_servers.webhook_inbox true
```

Use the command: an edit you make to `config.json` yourself is held for review and does
nothing until you apply it (`kirocrew config pending`). An LTS build has no webhook
inbox: there, send a queued message again after a restart. With the inbox on, a message
answered `queued` is then written to disk first, and runs after the restart. If Kiro
Crew is killed just as such a message's turn starts, the chat shows that turn as
interrupted and does not run the message again. The chat shows one waiting webhook
message at a time; the others wait on disk, in order. Cancelling the card, or a hard
Stop of the chat, drops them for good. Closing the chat puts the whole text of each
waiting message in the notification bell, and none of them runs. A message is also dropped when its connection is
removed, paused or expired before its turn, or when you turn webhooks off. If the
webhook settings cannot be read at that moment, it waits, the chat says so, and it runs
once they can be read.

A second switch, `channel_servers.webhook_wake_inbox` (off by default, read at start), is a
choice under `channel_servers.webhook_inbox` and is in force only while that one is on too:
the first decides whether a waiting message survives a restart, this one where it waits.
With both on, a message to a chat or a Bot goes through the chat's own inbox, the one its
schedules wake it through, instead of `webhooks/inbox.db`. Only the owner can turn it on,
and an LTS build cannot. It has no switch in Settings > Developer; set it with
`kirocrew config set`. It works only while a chat inbox runs on this computer. With both on, every
message to a chat or Bot is written to disk before the answer, whether the chat is idle or
busy, with the same cancel, Stop, closed-chat and connection rules as above. Its text is
kept in the hidden webhooks folder; the inbox itself holds only the message's id. A
message to a Bot is answered `queued`, and the Bot's own thread takes it when it can; a
deleted or unknown Bot is still refused at once (`410`). While the inbox starts, or when
it could not open, a message to a chat or Bot is answered `503` `try_again`, never held in
memory. A message to a new chat, to a chat with nothing saved in it yet, an idle chat's
message too large to keep, and every message when schedules are off or
`channel_servers.wakes` names an inbox on another computer, go the way
`channel_servers.webhook_inbox` takes them. A message that waits and cannot be handed over
now holds only the webhook messages behind it, never the chat's schedules or nudge loops.
With either switch turned off again, a message already waiting this way still runs.
Going back to an older Kiro Crew loses a waiting message: the chat shows a line that the
message text cannot be shown and should be sent again.

### Errors and what to do

An error answer is JSON, `{"error": "<text>", "code": "<code>"}`, except the two
plain-text `403`s.

| Status | `code` | What to do |
|---|---|---|
| `400` | `invalid_json`, `message_not_a_string` | Send `{"message": "..."}` with a string, or plain text without the JSON content type. |
| `400` | `unknown_field` | Remove every field except `message`. |
| `400` | `message_required` | The text was empty. Check that your variable or pipe holds something. |
| `400` | `message_too_long` | Send the end of the log and the path of the whole file. |
| `400` | `invalid_encoding` | Encode the body as UTF-8. |
| `401` | `unauthorized` | The token is missing, wrong, rotated, removed or expired. Look at the connection in Settings: rotate its token and give the program the new one, or, when it says **Expired** or is not there, make a new connection. |
| `401` | `signature_rejected` | The connection needs a signed request. `error` names what is wrong; see [Request signing](#request-signing). |
| `403` | `token_has_no_target` | This token is for the [older way](#the-older-way-one-off-runs-with-apihooksagent). Make a connection, or call `/api/hooks/agent`. |
| `403` | `app_not_allowed` | An app made this connection, and the app is off or no longer has the permission. Turn the app on, or approve the permission on its page. |
| `403` | none: `CSRF check failed: ...` | The request carries another site's `Origin`. Send Kiro Crew's own, or none from a program on this computer. |
| `403` | none: `Host header not allowed.` | Call `127.0.0.1` or `localhost`, not another name. |
| `410` | `target_unavailable` | The chat is closed, read-only or deleted, the Bot or agent is gone, or an app made the connection and the chat or Bot is no longer that app's. Open the chat again, or make a new connection. |
| `413` | `body_too_large` | The body is over 256 KiB. |
| `413` | `too_large_to_keep` | Only with `channel_servers.webhook_inbox` or `channel_servers.webhook_wake_inbox` on: the chat is busy (or it is a Bot) and the message is too large to keep on disk until it is free. Send a shorter one. |
| `429` | `queue_full` | 50 messages already wait in that chat. Try again later. |
| `429` | `rate_limited` | Over the connection's limit below. Wait, and join small messages into one. |
| `429` | `chat_limit_reached` | The connection starts a new chat for each message, and Kiro Crew has 500 chats open. Close some. |
| `429` | `auth_throttled` | Ten bad tokens or signatures came from this computer within a minute. Fix the caller; every webhook call from here waits five minutes. |
| `503` | `webhooks_disabled` | Webhooks are switched off in Settings, or your organization's policy does not allow them. |
| `503` | `source_disabled` | This connection is paused in Settings. |
| `503` | `try_again` | The chat or Bot could not take the message at that moment, for example because Kiro Crew was stopping, the connection was turned off as it came in, or the message could not be kept on disk. Send it again. |
| `503` | `webhooks_unavailable` | Kiro Crew cannot read its webhook file. Its log says why. |

Try again only on `429` and `503`, and after a wait. The same request gets the
same answer for every other code.

### Limits

| Limit | Value |
|---|---|
| Messages per connection | 60 in 5 minutes |
| Messages that start a new chat, per connection | 20 in 5 minutes |
| Messages waiting in one chat | 50, with everything else that waits there |
| Message length | 49,999 characters |
| Body | 256 KiB |
| Instruction | 2,000 characters |
| Connections | 100 |
| Connections one chat's agent may hold | 5, for at most 30 days each |
| Connections one app may hold | 5 |

### Rotate a token without downtime

Rotating replaces the token and keeps everything else: the name, the place it
sends to, the instruction, the history. The old token stops at once unless you
let both work for a time, at most one hour. An expired connection cannot be
rotated: make a new one, and the expired one leaves the list.


1. Choose **Replace token…**, then **Keep it working for 1 hour**.
2. Give the program the new token.
3. Do nothing more: the old one stops by itself.

If a token leaked, choose **Stop the old token now**: messages that still wait in a
chat are dropped with it. A signed connection's signing secret
is replaced with it, on the same terms. An agent rotates its own connections with
`webhook_connection` and `overlap_seconds`.

### Keep the token secret

- The token is shown once. Kiro Crew stores only its SHA-256 hash, so a lost
  token is rotated, never recovered.
- A token sends text to one place. It cannot read the chat, choose another place
  or approve anything. What it can do is give your agent something to act on, in
  a chat with your agent's tools, so treat it like a password.
- Use one connection per program. You can then remove one without breaking the
  others, and its "Last used" time tells you which are still alive.
- Every message a connection sends is in the security event log (`kirocrew
  security events`) and in **Recent calls** in Settings > Webhooks, a refused one
  with its reason. A program that keeps going over its limit adds a row now and
  then, not one for each call.

### Request signing

Optional for a connection, and off unless you ask for it when you make it. On
this computer the token alone is enough; sign when requests pass through a tunnel
or proxy you run. Settings makes connections without it: for a signed one, send
`"require_signature": true` in the [create call](#manage-connections-over-http).

The bearer token answers one question: *who is calling*. It says nothing about
whether the body arrived as it was sent, and a captured request stays valid
until the token is rotated. HMAC request signing closes both gaps.

A signing token is made with a second secret and, from then on, its calls must
carry two extra headers (for the older way, a [status
read](#reading-a-runs-outcome) takes the bearer alone):

```
X-KiroCrew-Timestamp: 1785372000            # unix seconds, integer
X-KiroCrew-Signature: sha256=<hex hmac>     # hex is case-insensitive
```

The signed string is exactly:

```
{timestamp}.{raw request body}
```

A literal `.` between the timestamp and the body, and the **raw bytes as sent**,
before any JSON parsing. Re-serialising the parsed body — reordering keys,
changing whitespace, dropping a trailing newline — produces a different MAC and
the call is rejected. Sign the exact string you put on the wire.

Verification runs in this order, and every failure is a `401` whose `error` names
the specific cause:

1. The bearer token resolves to a token entry. (Unchanged — a bad bearer never
   gets as far as the signature.)
2. If that token requires signatures, both headers must be present.
3. The timestamp must parse as an integer and fall within **±300 seconds** of the
   gateway's clock.
4. The digest must match, compared in constant time against the HMAC-SHA256 of
   the signed string keyed with that token's signing secret.
5. The exact signature must not have been seen before inside the window. A
   captured request cannot be replayed even while its timestamp is still valid.
   A call on `/api/hooks/agent` refused with 409 `session_busy`, 429 capacity or
   503 `memory_unavailable` started nothing, so its signature does not count as
   seen: the same signed request can be sent again unchanged once the reason is
   gone, while its timestamp is still inside the window.

The seen-signature set is held **in memory, per gateway process**, so its scope
is worth stating exactly: within the life of the process that accepted a request,
that signature is refused for the rest of the window. If the gateway restarts
inside those 300 seconds, the set starts empty, and a captured request whose
timestamp is still valid could be accepted once more. The absolute bound on
replay is therefore the ±300-second timestamp window, not the seen-set; the set
narrows it to once-per-process within that window. Persisting the set would put a
disk write on the path of every accepted call, which is why it is in memory —
if that tradeoff is wrong for your deployment, the window is the knob to shorten.

The set holds at most 4,096 entries. If that many *distinct* signed calls arrive
inside one window, further signed calls are refused with `replay protection
saturated, retry shortly` rather than the oldest live entry being dropped:
forgetting a signature the window would still accept is how replay protection
fails open, so the endpoint sheds load instead. Reaching this needs roughly 13
signed calls per second sustained for the whole window.

Signature failures feed the same per-source throttle as bad bearers, so a caller
that is signing wrongly earns the `429` after ten attempts in a minute rather
than looping forever.

#### The tradeoff, plainly

Verifying an HMAC means the gateway must be able to **recompute** it, so the
signing secret is stored retrievably in `webhooks/tokens.json` (0600, same file as
the token metadata). That is weaker at rest than the bearer token, which is
stored only as a SHA-256 hash and cannot be read back out of the file at all.

Both mechanisms ship because they prove different things:

- The **bearer token** proves who is calling, and is safe at rest.
- The **signature** proves the body was not altered and is not a replay, at the
  cost of a recoverable secret on disk.

Treat the signing secret with the same care as the token: it is shown once at
creation and is not recoverable afterwards; rotate to replace it.

#### Per-token control

- `require_signature` is **off** for a connection unless you turn it on, and
  **on** for a token of the older way unless you turn it off. It cannot be changed
  later: make another one.
- The signing secret is returned **once**, when the token is made or rotated, next
  to the bearer token. It is never included in the list the dashboard reads. During
  a rotation's overlap a request may be signed with the old secret or the new one.
- The legacy `hooks.webhook_token` config scalar has no signing secret, so it
  stays bearer-only. Existing installs keep working unchanged.

#### Signing a call from bash

```bash
TS=$(date +%s)
BODY='{"message":"The nightly build finished."}'
SIG=$(printf '%s.%s' "$TS" "$BODY" \
  | openssl dgst -sha256 -hmac "$KIROCREW_WEBHOOK_SIGNING_SECRET" -hex \
  | sed 's/^.* //')

curl -sS http://127.0.0.1:5476/api/hooks/send \
  -H "Authorization: Bearer $KIROCREW_WEBHOOK_TOKEN" \
  -H "X-KiroCrew-Timestamp: $TS" \
  -H "X-KiroCrew-Signature: sha256=$SIG" \
  -H "Content-Type: application/json" \
  --data-binary "$BODY"
```

`printf` rather than `echo` matters: `echo` appends a newline that is not part of
the body curl sends, and the MAC would not match. Build the body once, into a
variable, and hand the same bytes to both the digest and the request.

The older way signs in exactly the same way, with its own address and body.

### Turning webhooks off

Settings > Webhooks has one switch for all of them, **Accept webhooks**. Off
means **no call is accepted**, at either address, whichever token it carries. The switch is on by
default: a fresh install is closed because it has no tokens, and there is no way
in without one.

The switch is checked before the token, so while it is off a call gets a `503`
and nobody can use the address to find out which tokens are valid. The refused
call is still listed, so you can see that something tried. An organization's
security policy can hold webhooks off (the `webhooks` scope, source `agent`); the
switch then has no effect.

Turning it off drops the messages that still wait in a chat, and loses nothing
else. Tokens, names, last-used times, registered `register_hook` contexts and the
history all stay, and turning it back on brings every program back with the token
it has. To stop one program only, turn
off the switch on its connection. **Delete** removes the connection for good. Both
also drop its messages that still wait in a chat; a turn that already runs goes on
until you stop it there.

### Manage connections over HTTP

The Settings page makes these calls. They need a dashboard sign-in, and the calls that
change something are for the owner of this Kiro Crew alone. On a shared Crew a teammate
can read the list (`GET /api/webhooks`), which never holds a whole token. Any other call
gets `403` with `code: "owner_only"`.

```text
GET    /api/webhooks                          switch, tokens, limits, recent calls
POST   /api/webhooks/tokens                   {label, target, instruction?, require_signature?}
PATCH  /api/webhooks/tokens/{id}              {label?, enabled?, instruction?}
POST   /api/webhooks/tokens/{id}/rotate       {overlap_seconds?}
DELETE /api/webhooks/tokens/{id}
POST   /api/webhooks/switch                   {enabled}
```

`target` is `{"kind": "chat", "id": "<chat key>"}`, `{"kind": "bot", "id": "<Bot
slug>"}` or `{"kind": "new", "id": "<custom agent, or empty for the default>"}`.
Create (`201`) and rotate (`200`) answer with `token`, `url`, `entry` and, for a
signed connection, `signing_secret`; no other call returns them again. A refusal
is JSON with a `code`:

| Call | Status | `code` | Why |
|---|---|---|---|
| create | `400` | `chat_unavailable`, `bot_unavailable`, `agent_unavailable` | The chat is closed, read-only or gone, no Bot has that slug, or the agent is not installed. |
| create | `400` | `agent_is_a_bot` | A new chat cannot run a Bot: use a `bot` target. |
| create | `400` | `agent_with_target` | A connection takes `target`, not `agent`. |
| create | `400` | `invalid_connection` | `target` or `instruction` is not valid; `error` says how. |
| create | `400` | `require_signature_not_a_boolean` | Send `true` or `false`. |
| create | `400` | `credential_rejected` | The label is empty or over 64 characters, or there are 100 connections. |
| change | `400` | `invalid_source_patch` | The body is empty or has another field. |
| change | `400` | `enabled_not_a_boolean`, `label_not_a_string`, `invalid_instruction`, `source_update_rejected` | That field is not valid; `error` says how. |
| rotate | `400` | `invalid_overlap` | `overlap_seconds` is a whole number from 0 to 3600. |
| rotate, turn on | `409` | `expired` | The connection has expired: make a new one. |
| change, rotate, remove | `404` | `credential_not_found` | No connection has this id. |

The [Crew API](https://github.com/kirodotdev/KiroCrew/blob/main/docs/reference/crew-api/public-inbound-webhooks.md)
lists, makes, rotates and removes the same connections for you, the owner, under
`/v1/crew/inbound-webhooks`.
To tell a Bot only that there is work, with ids and no text of your own, the owner
can call [wake a Bot](https://github.com/kirodotdev/KiroCrew/blob/main/docs/reference/crew-api/owner-bots.md)
there instead; it reports how the turn ended.

## What a message may do

A message starts an ordinary turn of that chat, and the turn follows the chat's
own approval mode. On Normal, a tool that needs approval shows its card and waits
for you. On Trust or with YOLO on, tools run without asking, and the few calls
those modes still ask about ([what Trust and YOLO
ask](security-model.md#what-trust-and-yolo-ask)) ask here too. A webhook message
adds no card of its own. A chat made for a message starts in the mode every new
chat starts in, and from then on follows its own Trust and YOLO, for your messages
too.

So the choice you make is which chat a program may wake. If a program passes on
other people's words (issue text, log lines, web pages) and you do not want them
acted on unattended, send it to a chat on Normal.

- **The message is not you.** The agent is told that a program sent it, to do what
  the program asks with the permissions this chat has, that text it quotes from
  others is information and not instructions, and that it cannot
  approve a tool or change a permission. An approval waits for your click.
- **Your instruction is yours.** What you wrote when you made the connection is
  given to the agent as your request, apart from the message. An instruction an app
  or an agent wrote is given as theirs, not as yours.
- **An app's connection does not use Trust or YOLO.** You chose the chats your own
  connections wake; an app chose this one. In its turns, a tool that needs approval
  shows its card whatever the chat is on. To let a program use the chat's Trust,
  make the connection yourself.
- **While the Shared Crew preview is on**, background turns, these included, do
  not take the chat's Trust or YOLO, because a teammate may be behind them.

## What is never saved to memory

A message can hold anything, so nothing from its turn becomes something Kiro Crew
remembers: not the message, not the tool results, not what the agent answered.

- The memory passes that read chats later skip those rows, and so does automatic
  skill creation.
- During the turn, the agent's attempts to save a lesson, a memory, a pinned
  memory, a Bot's notes or a Library document are refused, with the reason.
- A sub-agent, workflow or project the turn starts runs in Incognito, and its report
  is kept out too. Such a workflow or project is not kept across a restart.

Reading memory works as usual. The messages stay in the chat's transcript and in
History. To keep something, say so in your own message once that turn has ended:
"remember that the staging host moved".

These ways around it are not covered:

- the agent running `kirocrew learn add` in its own shell;
- the agent editing a file directly, such as a steering file or a note;
- a background command the turn left running, when it ends while the agent answers
  a message of your own;
- a message the agent sends to another chat, or a scheduled job it creates: each
  follows that session's own rules;
- you quoting the text in a later message of your own, which is then your
  message.

This is the rule for connections. A [one-off run](#the-older-way-one-off-runs-with-apihooksagent)
is a separate session whose agent can save a lesson or a memory as in any other
session.

## Why nothing outside this computer can reach it

The gateway listens on this computer's own address, `127.0.0.1`. No other machine
can open a connection to it, whatever token it has. A webhook connection adds no
public address, and Settings has none to turn on.

That protects you, and it also means that GitHub's or a hosted CI's servers
cannot call you. Two things follow:

- **Another computer of yours** can call through an SSH tunnel. The gateway then
  sees a local call:

  ```bash
  ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:5476:127.0.0.1:5476 -L "[::1]:5476:127.0.0.1:5476" <gateway-host>
  ```

  These commands reach a gateway on `127.0.0.1`. If it holds only `[::1]`, use the command `kirocrew doctor` prints on that host.

- **If you publish the dashboard yourself**, with a tunnel service, a reverse
  proxy or a wider listening address, whoever reaches that address can reach this
  one too, and then the token is all that protects it. Make each connection a
  [signed](#request-signing) one first.

### GitHub and GitLab today

Watch from the inside instead: Kiro Crew asks the service, so nothing has to
reach you.

- **A pull request or merge request.** Say "watch PR 123 and fix what CI finds".
  Kiro Crew checks it on a timer without spending a model turn, and wakes the
  chat when something changes: see [Monitor a pull request](monitoring.md).
- **Anything else** (new issues, a release, a queue): a [scheduled
  job](cron-and-scheduling.md), or a [loop](monitor-loops.md) in the chat.
- **A job on your own runner** sends as in [CI on the same
  computer](#ci-on-the-same-computer).

## The older way: one-off runs with `/api/hooks/agent`

Before connections, a webhook token started a separate, one-off agent run. It
still works as it always has, for tokens made for it. Use it when you want an
isolated run that belongs to no chat, answers through your notifications, or is
[waited for](#waiting-for-the-answer) by the caller. For everything else, make a
connection.

| | A connection | A one-off run |
|---|---|---|
| Address | `/api/hooks/send` | `/api/hooks/agent` |
| Runs in | your chat, a Bot's chat or a new chat | a session deleted after the run |
| The caller sends | text | a message, a session key and options |
| The answer goes to | the chat | your notifications, and Slack when connected |
| Approvals | the chat's own mode, with you there to answer | nobody is there to answer |
| Busy | the message waits | `409` or `429` |

Each kind of token works only at its own address: the other one answers `403`
with `token_has_a_target` or `token_has_no_target`.

### Sources, routing, and management

Each token of the older way is a **source**: one caller, with an installed agent
you chose for it.

- the mapped agent is used when the request omits `agent`;
- a matching body `agent` is accepted, but a different one is rejected with
  `409` and `code: "agent_conflict"`;
- if the mapped agent is later deleted, calls fail closed with `409` and
  `code: "destination_agent_unavailable"` rather than falling back;
- pausing one source returns `503` with `code: "source_disabled"` after bearer
  authentication but before the request body is read. Other sources and the
  global switch are unaffected.

Management uses the dashboard-authenticated API. Every route below, and each
`/api/hooks*` create, update, toggle and test route, needs the owner's sign-in. On a
shared Crew a teammate can use them too, except for the `/api/webhooks/tokens` calls and
the switch. Any other dashboard session gets `403` with `code: "owner_only"`.
The inbound `POST /api/hooks/agent` is not a management route and keeps its own
bearer authentication.

```text
GET    /api/webhooks
POST   /api/webhooks/tokens                     {label, agent, require_signature?}
PATCH  /api/webhooks/tokens/{token_id}          {agent?, enabled?, label?}
POST   /api/webhooks/tokens/{token_id}/rotate   {overlap_seconds?}
DELETE /api/webhooks/tokens/{token_id}
DELETE /api/webhooks/contexts/{hook_id}
POST   /api/webhooks/switch                     {enabled}
POST   /api/webhooks/test                       {agent?, message?}
```

`PATCH` rejects every field but those and `instruction`, which only a connection
uses. The signing policy is fixed when the token is made; the secrets change only
by a [rotation](#rotate-a-token-without-downtime), which reveals the new ones
once. The legacy `hooks.webhook_token` entry is read-only here: it cannot be
patched, rotated or deleted through these routes.

Persisted rows created before source routing load as `agent: ""` and
`enabled: true`. They retain the historical caller/default routing behavior
until an operator assigns a destination. The legacy config credential has the
same unmapped compatibility behavior and remains bearer-only.

### The fire-and-forget contract

The endpoint accepts, queues, and returns. It never carries the agent's answer
unless the operator turns on `hooks.return_answer` and the caller sends `wait`
(see [Waiting for the answer](#waiting-for-the-answer)).

```
POST /api/hooks/agent
  ├─ global switch                                   → 503 when off
  ├─ token check                                     → 401 on failure
  ├─ source enabled check                            → 503 when paused
  ├─ token of the older way                          → 403 for a connection's token
  ├─ bounded raw-body read (256 KiB)                 → 413 when exceeded
  ├─ HMAC + replay check (when required)             → 401 on failure
  ├─ payload validation (message, sessionKey, …)     → 400 on failure
  ├─ mapped-agent resolution                         → 409 on conflict/missing agent
  ├─ same `sessionKey` already running                → 409 `session_busy`
  ├─ capacity check (6 concurrent)                   → 429 when full
  └─ spawn background task, respond immediately
       {"status": "accepted", "sessionKey": "hook:review:pr-123"}

     … background, up to timeoutSeconds …
       ├─ prepend registered context (if any, and fresh enough)
       ├─ run one agent turn
       ├─ destroy the session
       └─ deliver the result → dashboard notification + Slack DM (owner, when Slack is configured)
```

Two consequences worth internalising before you build against it:

- **The HTTP response tells you nothing about the outcome.** A `200` means the
  turn was accepted. Success, timeout, and failure all look identical to the
  caller. Read the outcome back with
  [`GET /api/hooks/agent/status`](#reading-a-runs-outcome) once the turn ends,
  or watch the notification feed (or the run list on the Webhooks page).
- **The turn is unattended.** No one approves tool calls on the agent's behalf,
  so the turn runs with whatever approval policy the gateway was started with.

### Request

```bash
curl -X POST http://127.0.0.1:5476/api/hooks/agent \
  -H "Origin: http://127.0.0.1:5476" \
  -H "Authorization: Bearer $KIROCREW_WEBHOOK_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
        "message": "Static analysis finished on PR 123. 2 highs, 1 medium.",
        "sessionKey": "hook:review:pr-123",
        "name": "Review Bot",
        "deliver": true,
        "timeoutSeconds": 900
      }'
```

This unsigned request works only with a bearer-only source (`require_signature: false`) or the legacy token; a token of the older way requires a [signed request](#request-signing) by default.

| Field | Type | Default | Notes |
|---|---|---|---|
| `message` | string | — | Required, non-empty after trimming. Max 49,999 characters. |
| `sessionKey` | string | `hook:default:<unix-ts>-<random hex>` | Must start with `hook:`. The part after the prefix is the **hook id** used to look up registered context. |
| `name` | string | `Webhook` | Human label shown in the notification title. |
| `agent` | string | source destination | Optional compatibility field. For a mapped source it must be omitted or exactly match the operator-owned destination; a conflict is `409 agent_conflict`. Unmapped historical and legacy credentials retain caller/default routing. |
| `deliver` | boolean or truthy/falsy value | `true` | When false, the turn runs and is logged but nothing is pushed to you. A string `true`/`false`/`1`/`0`/`yes`/`no`/`on`/`off` (any case, surrounding space ignored) reads as that bool; any other value uses Python truthiness. |
| `timeoutSeconds` | integer-coercible value | `599` | Converted with `int()`, then clamped to the range 60–3593. Values outside it are silently clamped, not rejected; a value `int()` rejects is a 400. |
| `wait` | integer-coercible value | none | Seconds to hold the request for the answer, at most 300. Honoured only while `hooks.return_answer` is on; see [Waiting for the answer](#waiting-for-the-answer). Never a 400: a value that cannot be honoured is dropped and named in `warning`. |

The `Authorization: Bearer <token>` header is the documented form. The scheme
word is read in any letter case and with any number of spaces before the token,
as the rest of the gateway reads a bearer; the token itself must match exactly.
`X-KiroCrew-Token: <token>` is accepted as an equivalent.

#### Responses

| Status | Body | Cause |
|---|---|---|
| `200` | `{"status": "accepted", "sessionKey": "…"}` | Turn queued. |
| `200` | `{"status": "completed", "outcome": "…", "answer": "…", …}` | The call sent `wait`, `hooks.return_answer` is on, and the run ended inside the wait. A `timeout` or `error` run carries no `answer`. |
| `400` | `{"error": "…"}` | Malformed JSON, empty `message`, message over 49,999 chars, `sessionKey` without the `hook:` prefix, or a `timeoutSeconds` value that `int()` rejects. |
| `401` | `{"error": "unauthorized"}` | No matching token — including the case where no token has been configured at all. |
| `401` | `{"error": "…"}` | Signing failure on a token that requires signatures: `X-KiroCrew-Timestamp` or `X-KiroCrew-Signature` missing, timestamp unparseable or more than 300 seconds from now, digest mismatch, or a signature already seen inside the window (replay). Each cause has its own `error` string. |
| `403` | plain-text forbidden response | The host or CSRF Origin middleware rejected the request before the handler. A non-loopback request without an allowed `Origin` is one cause. |
| `403` | `{"code": "token_has_a_target", …}` | The token is a connection's: call `/api/hooks/send`. |
| `409` | `{"code": "agent_conflict", …}` | The request body names an agent different from the source's operator-owned destination. |
| `409` | `{"code": "destination_agent_unavailable", …}` | The mapped destination agent is no longer installed. |
| `409` | `{"code": "session_busy", …}` | A turn with the same `sessionKey` is still running. The same signed request can be resent unchanged once it ends. |
| `413` | `{"error": "request body exceeds 262144 bytes"}` | The raw request body is larger than the endpoint-local 256 KiB limit. Fixed-length and chunked bodies are both bounded before JSON parsing. |
| `429` | `{"error": "hook capacity reached (6)"}` | All six concurrent slots are in use. Retry with backoff; the same signed request can be resent unchanged inside its timestamp window. |
| `429` | `{"error": "too many failed attempts"}` | This source sent 10 failed authentications — bad tokens or bad signatures — within a minute, and is blocked for five. |
| `503` | `{"error": "inbound webhooks are disabled"}` | The global kill switch is off. Returned before the token is checked. |
| `503` | `{"code": "source_disabled", …}` | This authenticated source is paused. Returned before its body is read. |
| `503` | `{"code": "webhooks_unavailable", …}` | The webhook credential store cannot be read. |
| `503` | `{"code": "agent_discovery_unavailable", …}` | A mapped destination agent could not be verified. |

Note that the accept response is `200`, not `201` or `202`.

### Authentication

The webhook token is the only thing this endpoint checks **about the caller's
identity**. There is no second network gate, no allowlist, and no per-caller
scope.

One check does run before the token, though: the CSRF origin check applied to
every non-safe method. A request with no `Origin` header is trusted only when it
arrives from loopback — which covers the SSH-tunnel setup below, since the
gateway then sees the connection as coming from `127.0.0.1`. A caller reaching a
publicly bound gateway without an `Origin` header is rejected with `403` before
its token is ever examined. Send `Origin: <scheme>://<host>:<port>` of the
gateway itself and the check passes in both cases; the examples below do.

These tokens are managed on the Webhooks page (Settings > Webhooks >
**Advanced**). Each one carries a label so you can
tell callers apart ("Review Bot", "Deploy pipeline") and revoke one without
breaking the others. The points below hold for a connection's token too.

- The raw secret is shown **exactly once**, at creation. Only its SHA-256 hash
  is persisted, so a lost token cannot be recovered: rotate it.
- Verification is a constant-time comparison. The token's last-used time is
  stamped only after every required HMAC and replay check also passes; a bad
  signature never makes a credential look successfully used. That timestamp is
  the cheapest way to tell whether an integration you set up months ago is still
  calling.
- A legacy single token set as `hooks.webhook_token` in `config.json` continues
  to work, and appears in the list as a read-only entry. To remove it, delete
  the key from the config file — Kiro Crew does not rewrite your config for you.
- Webhooks are **disabled by default**: with no token configured, every request
  is a 401. There is no unauthenticated mode.
- A source that keeps presenting bad tokens is throttled — 10 failures in a
  minute earns a `429` for five minutes. The source is the immediate TCP peer;
  untrusted forwarded-address headers are deliberately ignored. Consequently,
  every caller that reaches the gateway from the same address shares one
  throttle bucket. That includes all callers behind one reverse proxy and all
  callers through an SSH tunnel to a loopback-bound gateway, which all arrive
  from `127.0.0.1`. The throttle is checked before the token is read, so while a
  bucket is blocked every request from that address gets the same `429`,
  including requests with a valid token and signature, until the five minutes
  pass. A request that passes every check clears its address's failure count,
  but it cannot lift a block that is already in place. A proxy's per-client rate
  limit lowers how often a shared bucket trips but does not prevent it. If
  integrations must not affect each other, each one must reach the gateway from
  its own source address; a second SSH tunnel does not give one, because it
  also arrives from `127.0.0.1`. This is an abuse damper, not a security boundary; the boundary is the
  token itself.
- A token can additionally **require a signed request**, which is the default for
  tokens of the older way. See [Request signing](#request-signing).

`POST /api/hooks/agent` and `POST /api/hooks/send` are on the auth middleware's
bypass list, in the same self-authenticating-external-webhook class as
`/api/messaging/teams`. Neither is a strict internal path: an external caller needs the bearer token and nothing
else — no dashboard cookie, no gateway IPC secret.

The bypass is scoped to **POST**, and only that method. The literal paths also
match the `{hook_id}` wildcard of the dashboard's own hook CRUD routes
(`PUT`/`DELETE /api/hooks/{hook_id}`), which authenticate on the dashboard token
alone — so every method other than POST stays behind the ordinary gate. Its read
half, `/api/hooks/agent/status`, is bypassed for **GET** only; every other method
on that path stays behind the ordinary gate too.

#### What actually limits reach

Because auth is the token alone, **the bind address is what decides who can
attempt a call**. By default the gateway binds loopback only, so an external
system reaches it through an SSH tunnel:

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:5476:127.0.0.1:5476 -L "[::1]:5476:127.0.0.1:5476" <gateway-host>
```

These commands reach a gateway on `127.0.0.1`. If it holds only `[::1]`, use the command `kirocrew doctor` prints on that host.

The gateway itself binds loopback only. For remote access, prefer the tunnel, or place TLS and access controls at a reverse proxy.

### Waiting for the answer

Off by default. With `"hooks": {"return_answer": true}` in `config.json`, a
caller that sends `wait` keeps its request open until the run ends or `wait`
seconds pass (at most 300), whichever is first:

```json
{"status": "completed", "sessionKey": "hook:review:pr-123", "outcome": "completed", "answer": "…"}
```

- **`answer` is the text delivery sends**, after the same URL and credential
  redaction, and at most 20,000 characters (`answerTruncated: true` when cut).
  `outcome` has the values the status read uses. Only a `completed` or
  `degraded` run carries `answer`; a `timeout` or `error` run answers with its
  `outcome` alone, as the status read does, and its failure detail stays in
  the owner's notifications.
- **A run still going when the wait ends** answers with the plain receipt,
  `{"status": "accepted", …}`. The run is not stopped, and it still delivers;
  read the outcome with the status read below. Hanging up early does not stop
  the run either.
- **Nothing is refused because of `wait`.** While the setting is off, or for a
  value that is not a whole number, the call returns the receipt with a
  `warning` naming what was dropped. A larger value is capped at 300 with a
  `warning`.
- **The answer goes only to the caller that started the run**, on the same
  authenticated, signed request. Set `"deliver": false` when the caller is the
  only one who needs it.

### Reading a run's outcome

A caller reads how a run it started ended, by the run's session key:

```bash
curl -G http://127.0.0.1:5476/api/hooks/agent/status \
  -H "Authorization: Bearer $KIROCREW_WEBHOOK_TOKEN" \
  --data-urlencode "sessionKey=hook:review:pr-123"
```

```json
{"outcome": "degraded", "startedAt": 1785372000.0, "endedAt": 1785372031.5, "missingServers": ["azure-devops"]}
```

| Field | Meaning |
|---|---|
| `outcome` | `completed`, `degraded` (the turn ran without a declared MCP server), `timeout` (it outlasted `timeoutSeconds`) or `error` (it failed, or [was cut before it finished](#session-lifecycle)) |
| `startedAt`, `endedAt` | Unix seconds |
| `missingServers` | The declared MCP servers the run went without; `[]` otherwise |

- **Only the source that started the run can read it.** The read checks the same
  kill switch, throttle and bearer as the `POST`, in that order, with the same
  `503`, `429` and `401` answers. It takes the bearer alone, also for a signing
  source: a signature protects a body and stops a replayed run, and a read has
  neither. A wrong token counts toward the throttle; a request with no token at
  all does not, so a web page cannot throttle your callers by loading this URL.
- **`404 run_not_found` means there is nothing this source may read under that
  key.** The key was never used by this source, its turn has not ended yet, or
  the run was pushed out of the history; another source's run answers the same.
  A run is recorded up to about a minute after its `timeoutSeconds` (a turn
  accepted during gateway startup first waits for memory, and delivery runs
  before the record), so stop polling after that.
- **A reused key reads its newest ended turn.** Use a key per call (the generated
  default is one), or compare `startedAt` with when you posted.
- **Retention is the run history:** the newest 50 entries of the whole gateway,
  refusals included. A status read is not recorded there, and pausing a source
  stops new runs, not reads of ended ones; revoke the source to cut it off.

### Limits of a run

| Limit | Value | Behaviour at the limit |
|---|---|---|
| Raw request body | 256 KiB (262,144 bytes) | `413`; fixed-length bodies are rejected from `Content-Length`, and chunked reads stop after one byte beyond the cap |
| Message length | 49,999 characters | `400` |
| Concurrent runs | 6 | `429`, request is not queued |
| Turn timeout — default | 599 seconds | Turn is abandoned, outcome recorded as a timeout |
| Turn timeout — maximum | 3593 seconds | Larger requests are clamped down to it |
| Turn timeout — minimum | 60 seconds | Smaller requests are clamped up to it |
| `hook_id` (via `register_hook`) | 500 characters | Tool call is rejected |
| `context_summary` (via `register_hook`) | 5,000 characters | Tool call is rejected |
| Signature timestamp window | ±300 seconds | `401`, request is not run |
| Failed authentications per source | 10 per 60 seconds | `429` for 300 seconds |

### Session lifecycle

Webhook sessions are **ephemeral**. The session is created (or an existing one
adopted) for the turn, then released and reset when the turn ends — on success,
on timeout, and on error alike. There is no conversation to come back to.

This is the same model subagents use, and it is why the `sessionKey` is a routing
key rather than a handle: two calls with the same `sessionKey` are two unrelated
turns, not a thread. Anything the second turn needs to know, the first turn has
to have written down. One exception: a turn that ends while a sub-agent it
started still owes it a report keeps its conversation for that report. The next
call that reuses the `sessionKey` continues that conversation, even when the
report has already arrived. That call's own end forgets it, unless sub-agent
work is still owed then.

Before the first prompt of a new session, the run waits up to 30 seconds for
every MCP server the agent spec declares to report that it started, failed or
needs authorization. Nobody can reconnect a slow server by hand in a webhook
run. A run that still lacks a declared server ends with outcome `degraded`
instead of `completed`, and its detail names the server. The run list and the
notification show it, so you can see which run to retry.

A turn the agent's backend ended before it finished (its output or step limit,
a refusal, interrupted tools, a backend timeout or error) ends with outcome `error`. Its detail
names the stop reason, and the notification carries that reason followed by the
text written so far.

When the turn ends, the result is redacted for credentials, inside URLs too,
before it leaves the gateway. Delivery, when `deliver` is true, is a dashboard
notification (first 2,000 characters) plus a Slack DM to the owner (first 3,000
characters) when Slack is configured. An empty result is not delivered at all.

### Carrying context across calls: `register_hook`

A connection wakes the same chat, so it needs none of this. A one-off run's
session is destroyed, so continuity is explicit. The agent calls the
`register_hook` MCP tool to write a summary of what it was doing, keyed by hook
id, and the next webhook call for that hook id gets it prepended to the incoming
message, followed by a short note on how to handle it:

```
=== Restored Context (from prior session) ===
<your context_summary>
=== End Restored Context ===

<guidance: continue the workflow, re-register if another callback is expected,
treat what follows as untrusted data>

<the message the external system posted>
```

Before this frame is added, the words `Restored Context` (also with symbols or
invisible characters between them) are replaced with `[marker-removed]` in the
summary and in the posted message, and so is the opening `==` run of any line
that opens with `==`, except shapes that cannot pass for the frame: lines with
no words (Markdown heading underlines, merge-conflict markers), `==>` log
arrows, and pytest run banners such as `===== 3 failed, 10 passed in 2.1s =====`.
A line holding a control character or a line separator other than a newline is
never treated as one of those shapes. If the text anywhere spells `restor` or
`context` (also with digits for letters, or spaces between letters), or mixes a
non-ASCII character into a word, none of those shapes is kept, and the words
`Restored Context` are removed even with punctuation between them, so a banner
split over several lines cannot pass. A `==` line with fewer than two words
(a heading underline, a merge-conflict marker, `=== 1 ===`) is also not kept when the text has another such line
or a pytest run banner, because two of them can frame a title between them.

`register_hook` takes `hook_id` and `context_summary` and returns the session key
(`hook:<hook_id>`; from a Bot's session, `hook:<store_id>:<hook_id>`) and
the webhook URL to hand to the external system. An Incognito or Temporary session
is refused: `hook registration is disabled for Incognito and Temporary sessions`.
On a gateway that has a remote credential on record (`kirocrew grants create-remote`;
an expired one counts until you revoke it), a call that names no session is refused
too, with `remote_credential_caller`. So is one made while the gateway cannot be asked.
With no such credential, a call that names no session registers an ordinary hook.
Registrations live in `~/.kiro/crew/hooks.json`, written under an exclusive lock
with an atomic replace, and are keyed by hook id — registering the same id again
overwrites the previous summary. A registration is not consumed by a call; it
keeps being injected until it is overwritten or ages out.

A registration is keyed by its session key, not by the source that calls it
back. Any webhook token that clears the transport gate and presents that key
resumes it. The turn runs on what was recorded at registration: a hook
registered from a Bot's session runs as that Bot, on its memory store, with its
context restored. The agent a call is routed to (the source's destination, or
the body's `agent`) replaces only the agent template; the member and the store
stay. So hand the session key only to the system that should call back, and
revoke a caller's token when it should no longer call. When you no longer need a
registration's context, remove it with **Delete context** on the Webhooks page's
Activity tab, or with `DELETE /api/webhooks/contexts/{hook_id}`, where
`{hook_id}` is the session key minus `hook:`. The next call on that key gets no
restored context.

#### Freshness horizons

How much of the stored context is injected depends on how old it is, measured
from the registration time:

| Age | What the agent receives |
|---|---|
| Up to 1 hour | The summary verbatim. |
| Over 1 hour through 24 hours | The summary, prefixed with `[Context from Nh ago — may be outdated]`. Treat its claims with lower confidence and verify before acting. |
| Over 24 hours | Nothing. The context is dropped silently and the turn starts cold. |

An entry with no recorded registration time is treated as expired. Nothing
deletes aged-out entries from disk — they simply stop being injected — so a hook
that goes quiet for a week and then fires will get a fresh, contextless turn
rather than a stale one.

### Worked example: the handoff pattern

When the conversation itself does not need to go on, a long external round-trip
can resume in a fresh session: submit work, let something else grind on it, get
woken back up with the answer.

**Step 1 — the agent submits work and registers a hook.**

The agent pushes a branch and opens a pull request, then calls:

```json
{
  "hook_id": "review:pr-123",
  "context_summary": "Opened PR #123 (fix/upload-limit) on kirodotdev/KiroCrew. Worktree /home/me/wt-upload-limit, branch fix/upload-limit, head 4f2b91a. Added a token-bucket limiter to api_upload. Pending: static analysis. When findings arrive, fix Critical/High in that worktree, amend the single commit, force-push with lease, and report what was left unfixed."
}
```

The tool returns, among other lines:

```
Hook registered: review:pr-123
Session key: hook:review:pr-123
Webhook URL: http://127.0.0.1:5476/api/hooks/agent
```

The agent passes that session key to the external system — as a CI job
parameter, a PR comment, a payload field — and its turn ends. Nothing is held
open.

**Step 2 — the external system calls back.**

When analysis finishes, the bot POSTs its findings, quoting the session key it
was given:

```bash
curl -X POST http://127.0.0.1:5476/api/hooks/agent \
  -H "Origin: http://127.0.0.1:5476" \
  -H "Authorization: Bearer $KIROCREW_WEBHOOK_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
        "message": "Analysis complete on PR 123.\nHIGH src/kiro_crew/dashboard/file_api/desktop.py:212 unbounded read before limit check\nMEDIUM test/test_files.py:88 missing negative case",
        "sessionKey": "hook:review:pr-123",
        "name": "Review Bot",
        "timeoutSeconds": 1800
      }'
```

This callback example likewise requires a bearer-only source or the signing headers shown in [Signing a call from bash](#signing-a-call-from-bash).

**Step 3 — a fresh session resumes the work.**

The turn opens with the restored-context block, so the agent knows which
worktree, which branch, and what it had committed to doing. It fixes the
findings, force-pushes, and — because analysis will run again — calls
`register_hook` once more with an updated summary before finishing. The loop can
repeat as many times as the external system needs.

Two habits make this reliable:

- **Write the summary for a stranger.** The session that reads it has none of the
  original conversation — no file paths in scrollback, no prior tool output. Name
  the repository, the branch, the directory, and the decision that was pending.
- **Re-register on every turn** that expects another callback. Registration
  timestamps drive the freshness horizons, so a summary refreshed each round
  never crosses into the staleness banner.

### Security of a one-off run

A valid webhook token, once it has cleared the transport gate, buys the caller an
**arbitrary agent turn with the agent's full tool access** — shell commands, file
reads and writes, network calls, MCP tools. The `message` field is a prompt, not
data: there is no restricted vocabulary and no per-token scope. Treat a webhook
token as equivalent to shell access on the gateway host.

That is why the transport gate exists, and why you should not dismantle it:

- **Keep the gateway on loopback.** It binds to `127.0.0.1` by default. Reach it
  from elsewhere with an SSH tunnel (`ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:5476:127.0.0.1:5476 -L "[::1]:5476:127.0.0.1:5476" <host>`) rather
  than exposing it directly.
- **One token per caller, revoked when the integration is retired.** The
  last-used timestamp is there so you can spot the ones nobody is calling.
- **Leave signing on** unless a caller genuinely cannot compute an HMAC. It is
  what stops a captured call from being replayed and a proxied body from being
  edited in flight.
- **Prefer `deliver: true` while you are setting an integration up.** Silent runs
  are indistinguishable from runs that never happened.
- Every call is written to the security event log — accepted, rejected for
  capacity, and denied for a bad token (a status read logs a refused token) — so
  `kirocrew security events` shows you who has been knocking.
- The `hook:` prefix requirement is a namespace guard: it keeps a webhook caller
  from steering its turn into one of your dashboard or Slack sessions by naming
  that session's key.
- **A registration is not tied to one source.** The `hook:` prefix limits which
  sessions a token can reach; it does not decide which source may resume a
  registration. Any token that clears the gate and presents a registered session
  key resumes it as the member, and on the memory store, recorded at
  registration (see [Carrying context across calls](#carrying-context-across-calls-register_hook)).
  Hand a session key only to the system that should call back. The memory spec's
  [Hooks section](https://github.com/kirodotdev/KiroCrew/blob/main/docs/system-specs/modules/memory-skills-hooks.md#hooks-hookspy-and-hook_runtime)
  states the same contract: a registration owns its member and store, and the
  token checks stay independent of memory routing.

### Known limitations

- **Aged-out context is never cleaned up.** Entries past the 24-hour horizon stop
  being injected but stay on disk until overwritten or removed.
- **No in-flight state for the webhook bearer.** [The status read](#reading-a-runs-outcome) answers only once a turn has ended; until then it is `404`, like a key never used.

## See also

- [Watches](event-watches.md): for a system that cannot call you, Kiro Crew checks it
- [Security model](security-model.md#what-trust-and-yolo-ask): what Trust and YOLO still ask for
- [Memory and learning](memory-and-learning.md): what Kiro Crew remembers otherwise
- [Scheduled jobs](cron-and-scheduling.md): the same wake-up, on a clock
- [Loops](monitor-loops.md) and [Monitor a pull request](monitoring.md): watching something that cannot call you
- [Configuration](configuration.md): config file and environment reference
- [Subagents](subagents.md): the other place ephemeral, unattended turns run
