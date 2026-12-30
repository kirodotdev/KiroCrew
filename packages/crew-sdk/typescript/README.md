# @aws/kiro-crew

The TypeScript client for the Crew API of a Kiro Crew. Kiro Crew is a person's
own AI assistant service, with Bots, chats and memory. The Crew API is the HTTP
API that an app calls to use it: list the Bots it may talk to, run a turn with
one, read its events.

## Preview

The Crew API is a preview, and so is this client. Names, fields and behaviour
may change between releases without notice. The client covers the operations
the gateway serves today. An endpoint the
[reference](https://github.com/kirodotdev/KiroCrew/tree/main/docs/reference/crew-api)
marks **Planned** (webhook subscriptions, channels, boards) has no function here
yet.

## Install

```bash
npm i @aws/kiro-crew
```

Node.js 20 or newer. The package is an ES module. Every release so far is a
preview (`1.0.0-preview.N`).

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
can read approvals from its own turns through `listApprovals`. It cannot answer
them.

This client has no helper for these four steps yet; the code below makes them
with `fetch`. An app on another machine uses an entry grant instead
([`POST /v1/crew/owner/grants`](https://github.com/kirodotdev/KiroCrew/blob/main/docs/reference/crew-api/owner-grants.md#post-v1crewownergrants)
and [`POST /v1/crew/token`](https://github.com/kirodotdev/KiroCrew/blob/main/docs/reference/crew-api/public-crew.md#post-v1crewtoken)).

## Quickstart

The blocks below are one script, `quickstart.mjs`, in order. Run it on the
machine where the Kiro Crew runs, with `CREW_BOT` set to the name of one of its
Bots. `default`, the default agent, is never in an app's grant; pick another,
such as `mate`:

```bash
CREW_BOT=mate node quickstart.mjs
```

### 1. Ask for a grant

```js
import { createHash, randomBytes } from 'node:crypto';
import { createCrew, CrewApiError, listBots, unwrap } from '@aws/kiro-crew';

const baseUrl = (process.env.CREW_URL ?? 'http://127.0.0.1:5476')
  .replace(/\/+$/, '');
const bot = process.env.CREW_BOT; // the Bot this app asks to talk to
const clientId = 'quickstart-example';
// Never opened: the app reads the code from the redirect's Location header.
const redirectUri = 'http://127.0.0.1:8765/callback';
const verifier = randomBytes(32).toString('base64url');
const state = randomBytes(16).toString('base64url');

const ask = new URLSearchParams({
  response_type: 'code',
  client_id: clientId,
  client_name: 'Quickstart example',
  redirect_uri: redirectUri,
  scope: 'responses:write bots:chat',
  state,
  code_challenge: createHash('sha256').update(verifier).digest('base64url'),
  code_challenge_method: 'S256',
});
ask.append('bots', bot); // one `bots` parameter per Bot

let answer = await fetch(`${baseUrl}/oauth/authorize?${ask}`, {
  headers: { Accept: 'application/json' },
});
if (answer.status !== 202) throw new Error(`authorize: ${answer.status} ${(await answer.json()).error}`);
const request = await answer.json(); // { request_id, user_code, expires_at, interval }
console.log(`Ask the owner to approve ${request.request_id}; the code is ${request.user_code}`);
```

### 2. Wait for the owner, then trade the code for tokens

```js
ask.set('request_id', request.request_id); // the same parameters, plus the request id
do {
  await new Promise((done) => setTimeout(done, (request.interval + 1) * 1000));
  answer = await fetch(`${baseUrl}/oauth/authorize?${ask}`, {
    headers: { Accept: 'application/json' },
    redirect: 'manual',
  });
} while (answer.status === 202); // 202 while the owner has not answered
// 302 once the owner answered; 400 when the request expired (10 minutes).
if (answer.status !== 302) throw new Error(`authorize: ${answer.status} ${(await answer.json()).error}`);

const back = new URL(answer.headers.get('location'));
if (back.searchParams.get('state') !== state || !back.searchParams.get('code')) {
  throw new Error(`not authorized: ${back.searchParams.get('error')}`); // access_denied
}

async function tokenCall(fields) {
  const res = await fetch(`${baseUrl}/oauth/token`, {
    method: 'POST',
    body: new URLSearchParams({ client_id: clientId, ...fields }),
  });
  if (!res.ok) throw new Error(`token: ${res.status} ${(await res.json()).error}`);
  return { ...(await res.json()), at: Date.now() };
}

let tokens = await tokenCall({
  grant_type: 'authorization_code',
  code: back.searchParams.get('code'),
  redirect_uri: redirectUri,
  code_verifier: verifier,
});
console.log(`grant ${tokens.grant_id}, scopes: ${tokens.scope}`);
```

### 3. Keep the access token fresh

```js
async function refresh() {
  tokens = await tokenCall({ grant_type: 'refresh_token', refresh_token: tokens.refresh_token });
}

// createCrew calls this before each request.
async function accessToken() {
  if (Date.now() > tokens.at + (tokens.expires_in - 30) * 1000) await refresh();
  return tokens.access_token;
}

const crew = createCrew({ baseUrl, token: accessToken });
```

Each refresh returns a new refresh token and ends the old one. Keep only the
newest: a refresh token that was already used and comes back revokes the grant.

### 4. List the Bots and run one turn

```js
const bots = unwrap(await listBots({ client: crew.client }));
for (const b of bots.data) console.log(`${b.id}: ${b.status}`); // only the grant's Bots

let response;
for await (const event of crew.streamResponse({ model: bot, input: 'Say hello in five words.' })) {
  if (event.type === 'response.output_text.delta') process.stdout.write(event.delta);
  if (event.type === 'error') throw new Error(event.message ?? event.code ?? 'stream error');
  if (['response.completed', 'response.failed', 'response.incomplete'].includes(event.type)) {
    response = event.response;
  }
}
console.log(`\n${response?.status ?? 'no terminal response'}`);
if (response?.status !== 'completed') {
  throw new Error(`response: ${response?.status ?? 'missing'}; ${response?.error?.message ?? 'turn did not complete'}`);
}
```

`model` is the Bot's `id`. `streamResponse` sends `POST /v1/responses` once
and never retries it, because a second request runs a second turn.
If the script stops before step 5, end its grant with `kirocrew grants revoke <grant id>`; step 2 prints the id.
On a non-default gateway port, use the same `--port <port>` as for `approve`, before `revoke`.

### 5. When the grant ends

The check uses a fresh token without refreshing after revocation.

```js
const fixed = await accessToken();
const revoked = await fetch(`${baseUrl}/oauth/revoke`, {
  method: 'POST',
  body: new URLSearchParams({ token: tokens.refresh_token }),
});
if (!revoked.ok) throw new Error(`revoke: ${revoked.status}`);
try {
  const revokedCrew = createCrew({ baseUrl, token: fixed });
  unwrap(await listBots({ client: revokedCrew.client }));
  throw new Error('the grant still works');
} catch (err) {
  if (!(err instanceof CrewApiError) || err.status !== 401 || err.code !== 'token_revoked') throw err;
  console.log(`grant ended: ${err.status} ${err.code}`);
  // Forget both tokens. To go on, ask for a new grant (step 1).
}
```

## Waiting questions

A client with the machine owner's credential can show the questions that chats
wait on, and answer them. Read the whole list, with `limit` 100 and no
`chat` filter, every 20 to 30 seconds:

```js
import { answerOwnerQuestion, createCrew, CrewApiError, listOwnerQuestions, unwrap } from '@aws/kiro-crew';

const { client } = createCrew({ baseUrl, token: ownerToken });

async function waitingQuestions() {
  let found = [];
  let after;
  for (;;) {
    let page;
    try {
      page = unwrap(await listOwnerQuestions({ client, query: { after, limit: 100 } }));
    } catch (err) {
      if (!after || !(err instanceof CrewApiError) || err.code !== 'invalid_request') throw err;
      // The question in `after` ended: start again.
      found = [];
      after = undefined;
      continue;
    }
    found.push(...page.data);
    if (!page.has_more) return found;
    after = page.data.at(-1).id;
  }
}

// Your UI calls this when the person chooses.
async function answer(question, answers) {
  unwrap(await answerOwnerQuestion({
    client, path: { question_id: question.id }, body: { action: 'accept', answers },
  }));
}

for (;;) {
  // `show` is your UI; it returns at once, so the reads go on.
  for (const question of await waitingQuestions()) show(question);
  await new Promise((done) => setTimeout(done, 25_000));
}
```

`answers` has one text per entry of `question.questions`, keyed by its `id`:
`{ q1: 'Yes' }`. A `form` takes `content` instead, and a `link` takes neither.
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

Each generated function returns `{ data, error, response }` and never throws
on a refusal. `unwrap` gives the data or throws a `CrewApiError` with
`status`, `code` (the Crew API error code), `requestId` and `retryAfter`. The
codes are an open set: when you do not know a code, act on the status.

| Status and code | What it means | What the app does |
|---|---|---|
| `401 token_revoked` | The grant was revoked, or the app gave it up | Forget the tokens; ask for a new grant |
| `401 invalid_token` | The access token expired | Refresh, then call again. If refresh fails with `invalid_grant`, forget the tokens and ask for a new grant |
| `403 grant_paused` | The owner paused the grant | Tell the user; `getGrant` still answers |
| `403 insufficient_scope` | The grant lacks the scope this call needs | Ask for a new grant with that scope |
| `403 trusted_front_refused` | The gateway's [trusted-front port](https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/configuration.md#trusted-front) did not accept the credential; it may have expired | Get a new credential and call once more. If the answer is the same, stop |
| `404 model_not_found` | `model` is not a Bot of this grant | Use an `id` from `listBots` |

On the trusted-front port, a call that changes something needs an `Origin` header
with an address the port allows; with no `Origin`, the port checks `Referer`. To
send one:

```ts
const crew = createCrew({
  baseUrl,
  token,
  fetch: (input, init) => {
    const request = new Request(input, init);
    request.headers.set('Origin', 'https://crew.example.com');
    return fetch(request);
  },
});
```

`token` is sent only as `Authorization: Bearer`. If the port's verifier reads the
credential from another header, leave `token` out and set that header next to
`Origin`.

For a long turn on that port, call `createResponse` with `background: true` and read
the result with `getResponse`. `streamResponse` always streams, and the gateway
refuses `background: true` on a stream.

## More

- [Crew API reference](https://github.com/kirodotdev/KiroCrew/tree/main/docs/reference/crew-api):
  every endpoint, whether it is available now or planned, its scope, fields and
  errors.
- `crew.openaiOptions()` gives the options for the stock `openai` client:
  `new OpenAI(await crew.openaiOptions())`.
- `crew.streamEvents()` follows `GET /v1/crew/events`, for one conversation with
  `{ conversation }` or, for the machine owner, one dashboard chat with `{ chat }`;
  `crew.resumeResponse()` picks a turn's stream up again after a dropped connection.
- With the machine owner's credential, `createChatMessage` sends a message to an
  existing dashboard chat, `crew.streamChat()` follows its turn and
  `cancelChatTurn` stops that turn by its `response_id`. The gateway can stop a
  turn when `features.chat_cancel` is `true` in the answer of `getCapabilities`.
- The source, the OpenAPI it is generated from and the issue tracker are in
  [kirodotdev/KiroCrew](https://github.com/kirodotdev/KiroCrew/tree/main/packages/crew-sdk).
