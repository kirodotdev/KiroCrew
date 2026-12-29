import { useCallback } from 'react';
import { CrewApiError, getGrant, listApprovals, listEvents, unwrap, type Approval, type Crew } from '@aws/kiro-crew';

import { useCrew } from './CrewProvider.js';
import { allPages } from './pages.js';
import { backoff, bounded, idleAware, retryable, sleep, STREAM_IDLE_MS } from './retry.js';
import { useSource, type Loaded, type Source } from './useLoad.js';

function readPending(crew: Crew, conversation: string | undefined, signal: AbortSignal): Promise<Approval[]> {
  return allPages((after) => bounded(signal, async (signal) =>
    unwrap(await listApprovals({ client: crew.client, query: { state: 'pending', conversation, after }, signal })),
  ));
}

const isPaused = (error: unknown) => error instanceof CrewApiError && error.code === 'grant_paused';

/**
 * Waits until the owner has resumed the app's paused grant, or `signal` aborts. The gateway
 * asks an app not to repeat a call it refused with `grant_paused`; the grant itself is the
 * one thing a paused app may read, so this reads that. Rejects when the grant cannot be
 * read and asking again would not help, for example once it is revoked. Resolves to whether
 * it saw the pause: the gateway also refuses an installed App that is turned off with
 * `grant_paused`, and that App's grant can still read as active.
 */
async function untilResumed(crew: Crew, signal: AbortSignal): Promise<boolean> {
  const wait = backoff();
  let seen = false;
  for (;;) {
    await sleep(wait.next(), signal);
    if (signal.aborted) return seen;
    try {
      const grant = await bounded(signal, async (signal) => unwrap(await getGrant({ client: crew.client, signal })));
      if (grant.status !== 'paused') return seen;
      seen = true;
    } catch (error) {
      // An app's own server may pass the refusal on for this read too: still paused.
      if (isPaused(error)) seen = true;
      else if (!retryable(error)) throw error;
    }
  }
}

/**
 * Keeps the list current until `signal` aborts: it reads the conversation's newest event
 * number, reads the pending approvals, then follows the conversation's events from that
 * number and reads the list again on each `approval.requested` or `approval.decided`. A
 * stream that ends cleanly triggers a fresh list read before following again from the last
 * event read. After a failed read or a cursor the gateway can no longer continue from
 * (410), it starts over with a fresh cursor and list. A 429 keeps the cursor and list
 * without reporting an error. Waits between attempts grow, so a gateway that is down is
 * not called in a loop. While the grant is paused it reports the error, and it starts over
 * once the owner has resumed the grant. An idle stream reconnects from its last event
 * number at most once per idle minute, without reading a fresh list.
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
  // The last refusal said paused and the grant did not.
  let unexplained = false;
  for (;;) {
    try {
      if (since === undefined) {
        // The cursor first, then the list: an approval asked for or answered after the
        // list was read is an event after the cursor, so none is missed.
        since = await bounded(signal, async (signal) =>
          unwrap(await listEvents({ client: crew.client, query: { conversation }, signal })).latest_seq,
        );
        show(await readPending(crew, conversation, signal));
        unexplained = false;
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
          // A pause ends when the owner resumes the grant. Any other refusal (no
          // conversations:read, a revoked grant, a conversation that is gone) does not
          // change by asking again.
          if (isPaused(error)) {
            try {
              const paused = await untilResumed(crew, signal);
              // Refused twice with no pause to wait for: asking again would not end.
              if (!paused && unexplained) return;
              unexplained = !paused;
            } catch (refused) {
              return fail(refused);
            }
          } else if (!retryable(error)) return;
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
