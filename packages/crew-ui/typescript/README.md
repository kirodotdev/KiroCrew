# @aws/kiro-crew-ui

React hooks for an app that uses a Kiro Crew through the Crew API: the Bots it
may use, its own grant, a conversation's history, the approvals waiting for the
owner, and one streamed turn at a time with a Bot. Every call goes through the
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
  const busy = ['sending', 'running', 'waiting_for_owner', 'reconnecting'].includes(turn.status);
  return (
    <>
      <button disabled={!bot || busy} onClick={() => {
        if (bot) void send({ model: bot.id, input: 'hello' }).catch(() => undefined);
      }}>Ask</button>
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
| `usePendingApprovals(id?)` | `GET /v1/crew/approvals?state=pending`; with a conversation id, kept current from `GET /v1/crew/events` |
| `useResponseStream()` | `POST /v1/responses` streamed; `cancel` is `POST /v1/responses/{id}/cancel` |

A read hook returns `{ data, error, loading, refresh }`. `useResponseStream`
returns `{ turn, send, cancel, reset }`. `turn.items` holds the reply text and
each tool call by name and state.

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
  The SDK hides keepalive comments, so even a healthy but quiet stream
  reconnects this way.
- **Leaving stops the turn.** The gateway stops a turn whose stream nobody
  reads, so unmounting the component that runs `useResponseStream` stops its
  turn. A stream that closes early is read back until the turn has ended.
  A minute without a response event triggers one bounded read of the turn,
  if its id is known. Only a confirmed ending closes an idle response stream;
  a running turn or a failed read leaves it open. The minute is a proposed
  default pending measurements of real stream idle intervals.
- **A browser app goes through its own server.** The gateway answers no
  cross-origin call from a web page, and its local authorization takes requests
  from programs on its own machine only. In a browser, create the client with
  your server's address and no token, for example
  `createCrew({ baseUrl: location.origin + '/crew' })`; an absolute address is
  needed. Your server keeps the token, adds it to each call and forwards only
  the routes the page uses, without buffering the event stream.
