import { useCallback } from 'react';
import { CrewApiError, listApprovals, listEvents, unwrap, type Approval, type Crew } from '@aws/kiro-crew';

import { useCrew } from './CrewProvider.js';
import { allPages } from './pages.js';
import { backoff, bounded, idleAware, retryable, sleep, STREAM_IDLE_MS } from './retry.js';
import { useSource, type Loaded, type Source } from './useLoad.js';

function readPending(crew: Crew, conversation: string | undefined, signal: AbortSignal): Promise<Approval[]> {
  return allPages((after) => bounded(signal, async (signal) =>
    unwrap(await listApprovals({ client: crew.client, query: { state: 'pending', conversation, after }, signal })),
  ));
}

/**
 * Keeps the list current until `signal` aborts: it reads the conversation's newest event
 * number, reads the pending approvals, then follows the conversation's events from that
 * number and reads the list again on each `approval.requested` or `approval.decided`. A
 * stream that ends cleanly triggers a fresh list read before following again from the last
 * event read. After a failed read or a cursor the gateway can no longer continue from
 * (410), it starts over with a fresh cursor and list. A 429 keeps the cursor and list
 * without reporting an error. Waits between attempts grow, so a gateway that is down is
 * not called in a loop. An idle stream reconnects from its last event number at most once
 * per idle minute, without reading a fresh list.
 */
async function follow(
  crew: Crew,
  conversation: string,
  show: (approvals: Approval[]) => void,
  fail: (error: unknown) => void,
  signal: AbortSignal,
): Promise<void> {
  const wait = backoff();
  let since: number | undefined;
  for (;;) {
    try {
      if (since === undefined) {
        // The cursor first, then the list: an approval asked for or answered after the
        // list was read is an event after the cursor, so none is missed.
        since = await bounded(signal, async (signal) =>
          unwrap(await listEvents({ client: crew.client, query: { conversation }, signal })).latest_seq,
        );
        show(await readPending(crew, conversation, signal));
      }
      const attempt = new AbortController();
      const abort = () => attempt.abort(signal.reason);
      signal.addEventListener('abort', abort, { once: true });
      if (signal.aborted) abort();
      try {
        const stream = crew.streamEvents({ conversation, since, signal: attempt.signal });
        for await (const tick of idleAware(stream, STREAM_IDLE_MS, attempt.signal)) {
          if ('idle' in tick) {
            attempt.abort();
            break;
          }
          const event = tick.value;
          since = event.seq;
          if (event.type === 'approval.requested' || event.type === 'approval.decided') {
            show(await readPending(crew, conversation, signal));
          }
          wait.reset();
        }
        if (!attempt.signal.aborted) show(await readPending(crew, conversation, signal));
      } finally {
        attempt.abort();
        signal.removeEventListener('abort', abort);
      }
    } catch (error) {
      if (signal.aborted) return;
      // A stream refused for the grant's stream count (its old slot is not free yet) keeps
      // the cursor and list while the slot frees up. Any other 429, such as one on a list
      // read, may have missed an event, so it starts over below.
      if (!(error instanceof CrewApiError && error.status === 429 && error.code === 'concurrency_limit')) {
        // After a failure the list may have missed an event, so the next try starts over
        // with a fresh cursor and a fresh list.
        since = undefined;
        // 410 is no failure of the list: a broken stream answers it until it is whole again,
        // so it is tried again after the wait like any answer that can change.
        if (!(error instanceof CrewApiError && error.status === 410)) {
          fail(error);
          // A refusal (no conversations:read, a revoked grant, a conversation that is gone)
          // does not change by asking again.
          if (!retryable(error)) return;
        }
      }
    }
    await sleep(wait.next(), signal);
    if (signal.aborted) return;
  }
}

/**
 * The approvals waiting for the owner (`GET /v1/crew/approvals?state=pending`). Read only:
 * an app's credential cannot answer an approval; the owner answers it in Kiro Crew.
 *
 * With a conversation id the list stays current while the hook is mounted, from the
 * conversation's events (`GET /v1/crew/events`, which needs `conversations:read`). The
 * Responses stream carries no approval, so this is how an app sees that its turn waits for
 * the owner. Each mounted hook holds one event stream; a grant may hold 10 at once.
 * Without a conversation id the list is read once, and again on `refresh`.
 */
export function usePendingApprovals(conversationId?: string): Loaded<Approval[]> {
  const crew = useCrew();
  const source = useCallback<Source<Approval[]>>(
    (signal, show, fail) => {
      if (conversationId) void follow(crew, conversationId, show, fail, signal);
      else readPending(crew, undefined, signal).then(show, fail);
    },
    [crew, conversationId],
  );
  return useSource(source);
}
