# @aws/kiro-crew-ui

React hooks and components for an app that uses a Kiro Crew through the Crew
API: the Bots it may use, its own grant, a conversation's history, the approvals
waiting for the owner, and one streamed turn at a time with a Bot. Every call goes through the
client [`@aws/kiro-crew`](https://www.npmjs.com/package/@aws/kiro-crew).

It is for apps outside the Kiro Crew dashboard. An App installed in the
dashboard keeps using `@kirocrew/app-sdk` and `@kirocrew/ui` there.

## Preview

The Crew API is a preview, and so is this package. Names, fields and behaviour
may change between releases without notice.

## Use

In a web page, the client points at the app's own server, which holds the token
and forwards each call to the Kiro Crew (see "A browser app goes through its own
server" below). A Node program on the gateway's machine can pass the gateway's
address and the token instead.

```tsx
import { useState } from 'react';
import { createCrew } from '@aws/kiro-crew';
import { CrewProvider, useBots, usePendingApprovals, useResponseStream } from '@aws/kiro-crew-ui';

const crew = createCrew({ baseUrl: location.origin + '/crew' });

function App() {
  return (
    <CrewProvider crew={crew}>
      <Chat />
    </CrewProvider>
  );
}

function Chat() {
  const bots = useBots();
  const { turn, send, cancel } = useResponseStream();
  const bot = bots.data?.[0];
  // `send` settles once the turn has ended and so has a stop of it: only then can the next one start.
  const [asking, setAsking] = useState(false);
  const ask = (model: string) => {
    setAsking(true);
    send({ model, input: 'hello' }).catch(() => undefined).finally(() => setAsking(false));
  };
  return (
    <>
      <button disabled={!bot || asking} onClick={() => bot && ask(bot.id)}>Ask</button>
      <button onClick={cancel}>Stop</button>
      <p>{turn.status}</p>
      {turn.items.map((item) => (item.kind === 'message' ? <p key={item.id}>{item.text}</p> : null))}
      {turn.conversationId && <Approvals conversation={turn.conversationId} />}
    </>
  );
}

function Approvals({ conversation }: { conversation: string }) {
  const approvals = usePendingApprovals(conversation);
  return <ul>{approvals.data?.map((approval) => (
    <li key={approval.id}>Approval {approval.id} is waiting for the owner in Kiro Crew.</li>
  ))}</ul>;
}
```

| Hook | Reads |
|---|---|
| `useBots()` | `GET /v1/crew/bots`, every page |
| `useGrant()` | `GET /v1/crew/grant`, and `problem`: `revoked`, `paused`, `signed_out` or `unreachable` |
| `useConversationItems(id)` | `GET /v1/conversations/{id}/items`, oldest first |
| `usePendingApprovals(id?)` | `GET /v1/crew/approvals?state=pending`; with a conversation id, kept current from `GET /v1/crew/events`, and `GET /v1/crew/grant` while the grant is paused |
| `useResponseStream()` | `POST /v1/responses` streamed; `cancel` is `POST /v1/responses/{id}/cancel` |

A read hook returns `{ data, error, loading, refresh }`. `useResponseStream`
returns `{ turn, send, cancel, reset }`. `turn.items` holds the reply text and
each tool call by name and state that the stream reports. Today the gateway's
`/v1/responses` stream reports the reply text and the turn's end, not its tool
calls.

## Components

Five components are built on the hooks. Import the stylesheet once:

```tsx
import '@aws/kiro-crew-ui/styles.css';
import { useState } from 'react';
import { ApprovalNotice, BotPicker, ChatView, CrewProvider } from '@aws/kiro-crew-ui';

function App() {
  const [bot, setBot] = useState<string>();
  const [conversation, setConversation] = useState<string>();
  return (
    <CrewProvider crew={crew}>
      <BotPicker value={bot} onChange={(next) => { if (next !== bot) setConversation(undefined); setBot(next); }} />
      {bot && <ChatView key={bot} bot={bot} onConversation={setConversation} />}
      {conversation && <ApprovalNotice conversation={conversation} />}
    </CrewProvider>
  );
}
```

| Component | Shows |
|---|---|
| `ConnectButton` | A button that asks for access, the code the owner sees, and the owner's answer. It takes `onConnect` and `onPoll`, which call the app's own server; the server talks to `/oauth/*`, the component never does. Return `expires_in` (seconds left) from `onConnect`, so a browser clock that is off does not end the request early. |
| `ConnectionStatus` | Connected, paused (and by whom), revoked, signed out or unreachable, from `useGrant()`. An optional `onReconnect` button shows when the access was revoked or the app is signed out. |
| `BotPicker` | The grant's Bots with their status, as a listbox: arrow keys move, Enter chooses. |
| `ChatView` | A conversation's history, the running turn as it streams, each tool call the stream reports by name and state, and a box to write in. Enter sends, Shift+Enter starts a new line, Stop stops the turn. Text is plain by default; pass `renderText` to draw Markdown with your own renderer. |
| `ApprovalNotice` | The steps of a conversation that wait for the owner's approval, read only. It renders nothing while none waits. Pass `openUrl` for the owner’s approval page when an approval has no link. |

- Every visible string comes from a `labels` prop with English defaults
  (`CHAT_VIEW_LABELS` and so on), so an app can pass its own words.
- The styles use only `kcui-` classes and `--kcui-*` CSS variables. Set the
  variables on an ancestor to match the app's design, for example
  `--kcui-accent`. Set `--kcui-accent-hover` and `--kcui-accent-text` (links
  and accent text) with it when the accent changes; both follow `--kcui-accent`
  otherwise. The defaults match the Kiro Crew dashboard: Kiro purple, Space
  Grotesk and JetBrains Mono when the app loads them (system fonts otherwise),
  and `--kcui-radius-sm`, `--kcui-radius` and `--kcui-radius-lg` of 8, 12 and
  16 px. Light and dark follow
  `prefers-color-scheme`; `data-kcui-theme="dark"` or `"light"` on an ancestor
  picks one.
- `ChatView` labels a reply with the Bot's name from `useBots()`, and with
  `labels.bot` ("Bot") while no name is known or for saved replies whose Bot the gateway does not identify. It waits for a conversation's
  history to load before it sends.
- Give `ChatView` a new `key` to start over with another Bot or conversation.
  A new client in `CrewProvider` starts it over on its own.

## Things to know

- If no first event arrives within 30 seconds, the turn ends `failed` with `outcome_unknown`. It is not sent again. This opening timeout is a proposed default pending measurements. Stopping before the response id arrives also ends `failed` with `outcome_unknown`: the hook leaves the stream but cannot confirm how the turn ended.
- **Approvals are the owner's.** An app's credential cannot answer one; the
  owner answers it in Kiro Crew. The turn's own stream does not say that it
  waits. Mount the `Approvals` child only once `turn.conversationId` is known,
  as in the example above. It follows that conversation's events and lists its
  pending approvals. `usePendingApprovals()` without an id reads the grant-wide
  list, not the current turn's approvals. The conversation list needs
  `conversations:read`, and each mounted one holds one of the
  10 event streams a grant may have open. With no visible event for a minute,
  it reconnects from the last event number, at most once per idle minute,
  without reading a fresh list. A 429 keeps the cursor and list without setting
  an error, and retries after a growing wait. When a stream ends cleanly, it
  reads the pending list again before resuming from the last event number.
  While the owner has paused the grant it sets the error and reads
  `GET /v1/crew/grant`, at most 10 seconds apart, until the grant is resumed;
  then it reads the list again. Your server must forward that route too.
  When the grant does not read as paused, it tries once more and then stops.
  The SDK hides keepalive comments, so even a healthy but quiet stream
  reconnects this way.
- **Leaving stops the turn.** The gateway stops a turn whose stream nobody
  reads, so unmounting the component that runs `useResponseStream` stops its
  turn. A stream that closes early is read back until the turn has ended.
  A minute without a response event triggers one read of the turn, if its id
  is known. It runs beside the stream for at most 30 seconds, so a read that
  stalls never delays an event. Only a confirmed ending closes an idle response stream;
  a running turn or a failed read leaves it open. The minute is a proposed
  default pending measurements of real stream idle intervals.
- **A browser app goes through its own server.** The gateway answers no
  cross-origin call from a web page, and its local authorization takes requests
  from programs on its own machine only. In a browser, create the client with
  your server's address and no token, for example
  `createCrew({ baseUrl: location.origin + '/crew' })`; an absolute address is
  needed. Your server keeps the token, adds it to each call and forwards only
  the routes the page uses, without buffering the event stream.

## Run it behind your own server

The page talks only to the app's own server. `ConnectButton` calls the server's
`/connect/start` and `/connect/poll`; the server asks the Kiro Crew for access
(`/oauth/authorize`, then `/oauth/token`) and keeps the token in memory. Every
Crew API call from the page goes to the server under `/crew/v1/...`, and the
server forwards it to the Kiro Crew with the token. The page never holds the
token.

Local authorization answers programs on the gateway's own machine only, so the
server runs on the same machine as the Kiro Crew.

`example/` is a small app built this way: one page with all five components,
and `example/server.mjs`, a plain Node server for one person on one machine. It
listens on `127.0.0.1` only, refuses requests from other sites, and forwards
nothing outside `/crew/v1/`. Run it next to a running Kiro Crew, with the name
of a Bot of your Kiro Crew in place of `my-bot`:

```sh
npm install
CREW_URL=http://127.0.0.1:5476 CREW_BOT='my-bot' npm run example
```

The server prints an address that ends in `#key=` and a secret key. Open that
address: the page keeps the key in this browser tab only and sends it with each
call to the server. The server answers no call without the key, so other
programs on the machine and pages on other ports cannot use the server or its
token. Press **Connect a Kiro Crew**. In Kiro Crew, the owner sees a request
with the same code and approves it. `CREW_BOT` names the Bot the app asks for
(several, comma-separated): the owner can give only Bots the app asked for.
`PORT` (default 5180) and `CREW_CLIENT_ID` change the defaults. The server
refreshes the token before it expires. A restart of the server forgets the
token and the key, so open the new address and connect again.

## Release

Install it with `npm i @aws/kiro-crew-ui @aws/kiro-crew react`. It is released
to npm by `.github/workflows/publish-crew-ui-ts.yml` when a maintainer pushes a
`kiro-crew-ui-ts-v<version>` tag that matches `package.json`. To use changes
that are not released, build it from this folder with `npm run build`.
