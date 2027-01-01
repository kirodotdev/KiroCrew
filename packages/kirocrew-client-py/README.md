# kirocrew-client

Python clients for a Kiro Crew gateway. Kiro Crew is a person's own AI
assistant service, with Bots, chats and memory. This package holds:

- the Crew API client (`Crew`, `AsyncCrew`), for apps that call a Kiro Crew
  over the Crew API, its HTTP API: list the Bots an app may talk to, run a turn
  with one, read its events;
- the App Kit client (`KiroCrewClient`), for apps installed in the Kiro Crew
  dashboard;
- the host-local helpers (`kirocrew_client.host_local`), standard-library copies
  of the Backend SDK helpers an app's own process can run without importing
  `kiro_crew`: process-tree kills, pid liveness, link-safe opens, fixed-folder
  tool lookup, a thread pool and git hook disabling. They call no gateway.

## Preview

The Crew API is a preview, and so is this client. Names, fields and behaviour
may change between releases without notice. An endpoint the
[reference](https://github.com/kirodotdev/KiroCrew/tree/main/docs/reference/crew-api)
marks **Planned** (webhook subscriptions, channels, boards) has no function here
yet.

## Install

Releases are pre-releases. Pin the version, so pip takes the pre-release of
this package only:

```bash
pip install kirocrew-client==1.0.0a2
```

Python 3.10 or newer.

## How an app gets a credential

An app never uses the owner's own sign-in. It asks the owner of the Kiro Crew
for a **grant**: a record, kept by the Kiro Crew, of what this one app may do.
A grant holds:

- **scopes**, the kinds of call the app may make: `responses:write` runs a
  turn, `bots:chat` lets the app give work to a Bot and read its answer,
  `bots:read` lists Bots;
- the **Bots** the app may talk to, by name;
- the memory setting of those Bots' turns: `read` by default.

An app on the same machine as the Kiro Crew gets its grant through **local
authorization**, an OAuth 2.0 authorization code flow with PKCE that the
gateway serves on loopback only:

1. The app asks with `GET /oauth/authorize`. The gateway records a grant
   request and answers with its id and a code such as `ABCD-EFGH`.
2. The app shows the code. The owner approves the request in a terminal, and
   types the same code to prove it is the same request:
   `kirocrew grants approve <request id> --scope responses:write --scope bots:chat --bot <Bot>`.
   For a Kiro Crew on a non-default port, the owner puts `--port <port>` before
   `approve`: `kirocrew grants --port <port> approve <request id> ...`.
   The owner may give less than the app asked for, never more.
3. The app asks again with the same parameters and the request id. Once the
   owner has answered, the gateway redirects to the app's `redirect_uri` with
   a code. The app reads it from the `Location` header; nothing has to listen
   on that address.
4. The app trades the code for tokens at `POST /oauth/token`. The **access
   token** is the Bearer credential for every Crew API call and lasts 5
   minutes. The **refresh token** gets a new pair; it lasts 24 hours unused
   and 7 days at most.

On a non-default gateway port, the owner uses the same `--port <port>` as for
`approve`, before `pause`, `resume` or `revoke`.
The owner can pause the grant with `kirocrew grants pause <grant id>`.
Calls then get `403 grant_paused`, except the app's own grant lookup. Keep the
tokens; `kirocrew grants resume <grant id>` lets the app use the grant again.
The owner can end the grant with `kirocrew grants revoke <grant id>`.
Calls with an unexpired access token then get `401 token_revoked`. Forget both
tokens and ask for a new grant. A tool call in a Bot's turn for an app always
waits for the owner's answer. With `conversations:read` in its grant, the app
can read approvals from its own turns through `api.list_approvals`. It cannot
answer them.

This client has no helper for these four steps yet; the code below makes them
with `httpx`, which the package already depends on. An app on another machine
uses an entry grant instead
([`POST /v1/crew/owner/grants`](https://github.com/kirodotdev/KiroCrew/blob/main/docs/reference/crew-api/owner-grants.md#post-v1crewownergrants)
and [`POST /v1/crew/token`](https://github.com/kirodotdev/KiroCrew/blob/main/docs/reference/crew-api/public-crew.md#post-v1crewtoken)).

## Quickstart

The blocks below are one script, `quickstart.py`, in order. Run it on the
machine where the Kiro Crew runs, with `CREW_BOT` set to the name of one of its
Bots. `default`, the default agent, is never in an app's grant; pick another,
such as `mate`. `httpx` reads the `HTTP_PROXY` and `HTTPS_PROXY` environment
variables. If you use an HTTP proxy, set `NO_PROXY=127.0.0.1,localhost` before
running the script:

```bash
CREW_BOT=mate python quickstart.py
```

### 1. Ask for a grant

```python
import base64
import hashlib
import os
import secrets
import time
from urllib.parse import parse_qs, urlsplit

import httpx

from kirocrew_client import Crew, CrewApiError, api, stream_response

base_url = os.environ.get("CREW_URL", "http://127.0.0.1:5476").rstrip("/")
bot = os.environ["CREW_BOT"]  # the Bot this app asks to talk to
client_id = "quickstart-example"
# Never opened: the app reads the code from the redirect's Location header.
redirect_uri = "http://127.0.0.1:8765/callback"
verifier = secrets.token_urlsafe(32)
state = secrets.token_urlsafe(16)
challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()

ask = [
    ("response_type", "code"),
    ("client_id", client_id),
    ("client_name", "Quickstart example"),
    ("redirect_uri", redirect_uri),
    ("scope", "responses:write bots:chat"),
    ("state", state),
    ("code_challenge", challenge),
    ("code_challenge_method", "S256"),
    ("bots", bot),  # one ("bots", name) pair per Bot
]
oauth = httpx.Client(base_url=base_url, headers={"Accept": "application/json"})
answer = oauth.get("/oauth/authorize", params=ask)
if answer.status_code != 202:
    raise SystemExit(f"authorize: {answer.status_code} {answer.json()['error']}")
request = answer.json()  # request_id, user_code, expires_at, interval
print(f"Ask the owner to approve {request['request_id']}; the code is {request['user_code']}")
```

### 2. Wait for the owner, then trade the code for tokens

```python
while True:  # the same parameters, plus the request id
    time.sleep(request["interval"] + 1)
    answer = oauth.get("/oauth/authorize", params=[*ask, ("request_id", request["request_id"])])
    if answer.status_code != 202:  # 202 while the owner has not answered
        break
# 302 once the owner answered; 400 when the request expired (10 minutes).
if answer.status_code != 302:
    raise SystemExit(f"authorize: {answer.status_code} {answer.json()['error']}")

back = parse_qs(urlsplit(answer.headers["location"]).query)
if back.get("state") != [state] or "code" not in back:
    raise SystemExit(f"not authorized: {back.get('error')}")  # access_denied


def token_call(**fields):
    res = oauth.post("/oauth/token", data={"client_id": client_id, **fields})
    if res.is_error:
        raise SystemExit(f"token: {res.status_code} {res.json()['error']}")
    return {**res.json(), "at": time.time()}


tokens = token_call(
    grant_type="authorization_code",
    code=back["code"][0],
    redirect_uri=redirect_uri,
    code_verifier=verifier,
)
print(f"grant {tokens['grant_id']}, scopes: {tokens['scope']}")
```

### 3. Keep the access token fresh

```python
def refresh():
    global tokens
    tokens = token_call(grant_type="refresh_token", refresh_token=tokens["refresh_token"])


def access_token():  # Crew calls this before each request
    if time.time() > tokens["at"] + tokens["expires_in"] - 30:
        refresh()
    return tokens["access_token"]


crew = Crew(base_url, token=access_token)
```

Each refresh returns a new refresh token and ends the old one. Keep only the
newest: a refresh token that was already used and comes back revokes the grant.

### 4. List the Bots and run one turn

```python
for b in api.list_bots(crew).data:  # only the grant's Bots
    print(f"{b.id}: {b.status}")

response = None
for event in stream_response(crew, {"model": bot, "input": "Say hello in five words."}):
    if event.type == "response.output_text.delta":
        print(event.delta, end="", flush=True)
    if event.type == "error":
        raise RuntimeError(event.message or event.code or "stream error")
    if event.type in ("response.completed", "response.failed", "response.incomplete"):
        response = event.response
status = response.status if response else "no terminal response"
print(f"\n{status}")
if status != "completed":
    message = response.error.message if response and response.error else "turn did not complete"
    raise RuntimeError(f"response: {status}; {message}")
```

`model` is the Bot's `id`. `stream_response` sends `POST /v1/responses` once
and never retries it, because a second request runs a second turn.
If the script stops before step 5, end its grant with `kirocrew grants revoke <grant id>`; step 2 prints the id.
On a non-default gateway port, use the same `--port <port>` as for `approve`, before `revoke`.

### 5. When the grant ends

The check uses a fresh token without refreshing after revocation.

```python
fixed = access_token()
revoked = oauth.post("/oauth/revoke", data={"token": tokens["refresh_token"]})
if revoked.is_error:
    raise SystemExit(f"revoke: {revoked.status_code}")
try:
    api.list_bots(Crew(base_url, token=fixed))
    raise SystemExit("the grant still works")
except CrewApiError as err:
    if err.status != 401 or err.code != "token_revoked":
        raise
    print(f"grant ended: {err.status} {err.code}")
    # Forget both tokens. To go on, ask for a new grant (step 1).
```

## Waiting questions

A client with the machine owner's credential can show the questions that chats
wait on, and answer them. Read the whole list, with `limit` 100 and no
`chat` filter, every 20 to 30 seconds:

```python
import time

from kirocrew_client import Crew, CrewApiError, api

crew = Crew(base_url, token=owner_token)


def waiting_questions():
    found, after = [], None
    while True:
        try:
            page = api.list_owner_questions(crew, after=after, limit=100)
        except CrewApiError as err:
            if after is None or err.code != "invalid_request":
                raise
            found, after = [], None  # the question in `after` ended: start again
            continue
        found += page.data
        if not page.has_more:
            return found
        after = page.data[-1].id


def answer(question, answers):  # your UI calls this when the person chooses
    api.answer_owner_question(crew, question.id, {"action": "accept", "answers": answers})


while True:
    for question in waiting_questions():
        show(question)  # your UI; it returns at once, so the reads go on
    time.sleep(25)
```

`answers` has one text per entry of `question.questions`, keyed by its `id`:
`{"q1": "Yes"}`. A `form` takes `content` instead, and a `link` takes neither.
`409 question_already_resolved` means the question has already ended. If the
question in `after` ends between two pages, the next page is
`400 invalid_request`, and the loop reads again from the start.

While the client keeps reading, a question card can open with no dashboard open;
when it stops, one can still open for up to 60 seconds, and an open one waits
until it is answered or expires. `question.requested` on the event stream says
when to read sooner, but following the stream does not count as reading.

Only a read that returns the whole list at once counts, which is why the loop
asks for 100, the most one answer holds. While more than 100 questions wait, no
read counts and soon no new question card opens without a dashboard: the
agent's tool is told at once that nobody can answer. The questions already
waiting stay, and the loop still reads them page by page.

## Errors

A generated function returns the parsed model and raises `CrewApiError` on a
refusal, with `status`, `code` (the Crew API error code), `request_id` and
`retry_after`. The codes are an open set: when you do not know a code, act on
the status.

| Status and code | What it means | What the app does |
|---|---|---|
| `401 token_revoked` | The grant was revoked, or the app gave it up | Forget the tokens; ask for a new grant |
| `401 invalid_token` | The access token expired | Refresh, then call again. If refresh fails with `invalid_grant`, forget the tokens and ask for a new grant |
| `403 grant_paused` | The owner paused the grant | Tell the user; `api.get_grant` still answers |
| `403 insufficient_scope` | The grant lacks the scope this call needs | Ask for a new grant with that scope |
| `403 trusted_front_refused` | The gateway's [trusted-front port](https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/configuration.md#trusted-front) did not accept the credential; it may have expired | Get a new credential and call once more. If the answer is the same, stop |
| `404 model_not_found` | `model` is not a Bot of this grant | Use an `id` from `api.list_bots` |

On the trusted-front port, a call that changes something needs an `Origin` header
with an address the port allows; with no `Origin`, the port checks `Referer`. To
send one:

```python
with httpx.Client(headers={"Origin": "https://crew.example.com"}, timeout=60) as http:
    crew = Crew(base_url, token=token, http_client=http)
    bots = api.list_bots(crew).data
```

`Crew` does not close an HTTP client you pass in, so the `with` block does. `token`
is sent only as `Authorization: Bearer`. If the port's verifier reads the credential
from another header, leave `token` out and set that header next to `Origin`.

For a long turn on that port, call `api.create_response` with `background: True` and
read the result with `api.get_response`. `stream_response` always streams, and the
gateway refuses `background: true` on a stream.

## More

- [Crew API reference](https://github.com/kirodotdev/KiroCrew/tree/main/docs/reference/crew-api):
  every endpoint, whether it is available now or planned, its scope, fields and
  errors.
- `AsyncCrew` with `aio` (one coroutine per operation) and `astream_response`
  is the asyncio form. `models` holds the request and response types.
- `stream_events` follows `GET /v1/crew/events`, for one conversation with
  `conversation=` or, for the machine owner, one dashboard chat with `chat=`;
  `resume_response` picks a turn's stream up again after a dropped connection.
- With the machine owner's credential, `api.create_chat_message` sends a message
  to an existing dashboard chat, `stream_chat` follows its turn and
  `api.cancel_chat_turn` stops that turn by its `response_id`. The gateway can
  stop a turn when `features.chat_cancel` is true in the answer of
  `api.get_capabilities`.
- The source and the issue tracker are in
  [kirodotdev/KiroCrew](https://github.com/kirodotdev/KiroCrew/tree/main/packages/kirocrew-client-py).
