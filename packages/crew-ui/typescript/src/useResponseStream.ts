import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  cancelResponse,
  CrewApiError,
  getResponse,
  unwrap,
  type CreateResponseRequest,
  type Crew,
  type Response,
} from '@aws/kiro-crew';

import { useCrew } from './CrewProvider.js';
import { connectionProblem } from './connection.js';
import { backoff, bounded, idleAware, REQUEST_TIMEOUT_MS, retryable, sleep, STREAM_IDLE_MS } from './retry.js';
import { applyEvent, applyResponse, ENDED, IDLE_TURN, type Turn } from './turn.js';

export interface ResponseStream {
  turn: Turn;
  /**
   * Run one turn (`POST /v1/responses`, streamed) and follow it to its end. Resolves when
   * the turn has ended or can no longer be read; it does not reject for a refused turn,
   * which shows as `failed` with its error. Throws while another turn of this hook runs.
   */
  send: (request: Omit<CreateResponseRequest, 'stream'>) => Promise<void>;
  /**
   * Stop the running turn and follow it until the gateway says it ended: `cancelled`, or
   * the ending it reached by itself first. Pressing it again while the stop is under way
   * asks again. Before the gateway confirms the turn started, stop leaves the stream
   * and reports `failed` with `outcome_unknown`.
   */
  cancel: () => Promise<void>;
  /** Forget the last turn. Not while one runs. */
  reset: () => void;
}

function errorOf(error: unknown): Turn['error'] {
  if (error instanceof CrewApiError) return { code: error.code ?? String(error.status), message: error.message };
  return { code: connectionProblem(error), message: error instanceof Error ? error.message : String(error) };
}

const useIsoLayoutEffect = typeof window === 'undefined' ? useEffect : useLayoutEffect;

const RUNNING: ReadonlySet<Response['status']> = new Set(['queued', 'in_progress', 'requires_action']);

/**
 * Guards a send whose opening event never arrives, including a stalled token callback.
 * shortcut: 30 seconds is a proposal with no measured basis; revisit with real opening times.
 */
const OPENING_TIMEOUT_MS = REQUEST_TIMEOUT_MS;

/**
 * How long reads that all fail may go on before the hook gives up on learning how a turn
 * ended. It guards the hook staying busy for ever while a gateway is gone: the turn then
 * shows `failed` with code `outcome_unknown`, its items kept, and a new turn can start.
 * shortcut: two minutes is a proposal with no measured basis; revisit with real outage data.
 */
const GIVE_UP_AFTER_MS = 120_000;

/**
 * Reads a turn until the gateway says it ended. The gateway stops a turn whose stream
 * nobody reads, so after a dropped stream or a stop this normally reads `cancelled` (or
 * the ending the turn reached first) within a few reads. A read that got no answer, or a
 * gateway that cannot answer now (429, 5xx), is tried again after a wait that grows, so a
 * gateway that is down is not called in a loop. Any other refusal ends the reading, and so
 * do failed reads that go on for GIVE_UP_AFTER_MS.
 */
async function readUntilEnded(crew: Crew, responseId: string, signal: AbortSignal): Promise<Response | Turn['error']> {
  const wait = backoff();
  let failingSince: number | undefined;
  const remaining = () => failingSince === undefined ? GIVE_UP_AFTER_MS : GIVE_UP_AFTER_MS - (Date.now() - failingSince);
  for (;;) {
    if (remaining() > 0) await sleep(Math.min(wait.next(), remaining()), signal);
    if (signal.aborted) return undefined;
    if (remaining() <= 0) {
      return { code: 'outcome_unknown', message: 'the gateway did not answer how the turn ended' };
    }
    const started = Date.now();
    try {
      const response = await bounded(
        signal,
        async (signal) => unwrap(await getResponse({ client: crew.client, path: { response_id: responseId }, signal })),
        Math.min(REQUEST_TIMEOUT_MS, remaining()),
      );
      failingSince = undefined;
      if (!RUNNING.has(response.status)) return response;
    } catch (error) {
      if (signal.aborted) return undefined;
      if (!retryable(error)) return errorOf(error);
      failingSince ??= started;
    }
  }
}

/**
 * One turn at a time with a Bot, streamed. Unmounting stops the turn: the gateway stops a
 * turn whose stream nobody reads. A new client from CrewProvider (another Kiro Crew or
 * account) stops the turn of the old one and shows no state of it.
 *
 * The Responses stream carries no tool approval today, so a turn that waits for the owner
 * still reads `running`; once the conversation id is known, mount a child that calls
 * `usePendingApprovals(turn.conversationId)` to show that conversation's approvals.
 */
export function useResponseStream(): ResponseStream {
  const crew = useCrew();
  const [shown, setShown] = useState<{ crew: Crew; turn: Turn }>({ crew, turn: IDLE_TURN });
  const turnRef = useRef<Turn>(IDLE_TURN);
  // The run of the current turn: its stream, or the stop that follows it.
  const controller = useRef<AbortController | null>(null);
  // Each send, stop and reset belongs to one turn. A late answer for an earlier turn
  // (a slow stop, say) changes nothing once a newer turn has begun.
  const generation = useRef(0);
  // The stop that took over the running turn, so `send` resolves only once it is done.
  const stop = useRef<Promise<void> | null>(null);
  // The client the hook serves now. A `send`, `cancel` or `reset` an app kept from an
  // earlier client acts on nothing: it must not touch this client's turn, nor send this
  // client's response id to the earlier client's gateway. Null once the hook unmounts,
  // so a callback kept after that starts nothing no hook could stop.
  const active = useRef<Crew | null>(crew);

  const setTurn = useCallback((gen: number, change: (t: Turn) => Turn) => {
    if (generation.current !== gen) return;
    turnRef.current = change(turnRef.current);
    setShown({ crew, turn: turnRef.current });
  }, [crew]);

  // Restore the client before children's passive effects can send during effect replay.
  useIsoLayoutEffect(() => {
    active.current = crew;
    return () => { active.current = null; };
  }, [crew]);

  // On a new client and on unmount: stop the old turn, and let no late answer of it in.
  // The new client starts idle, so switching back to an earlier client shows nothing of
  // the turn it had.
  useEffect(() => {
    setShown({ crew, turn: turnRef.current });
    return () => {
      controller.current?.abort();
      controller.current = null;
      stop.current = null;
      generation.current += 1;
      turnRef.current = IDLE_TURN;
    };
  }, [crew]);

  const send = useCallback<ResponseStream['send']>(
    async (request) => {
      if (active.current !== crew) throw new Error('this send belongs to an earlier client of CrewProvider');
      if (controller.current) throw new Error('a turn of this hook is still running');
      const mine = new AbortController();
      controller.current = mine;
      const gen = ++generation.current;
      const set = (change: (t: Turn) => Turn) => setTurn(gen, change);
      set(() => ({ ...IDLE_TURN, status: 'sending', conversationId: request.conversation }));
      try {
        try {
          const idempotencyKey = globalThis.crypto?.randomUUID?.();
          const stream = crew.streamResponse(request, { signal: mine.signal, idempotencyKey });
          const openingDeadline = Date.now() + OPENING_TIMEOUT_MS;
          const idleMs = () => turnRef.current.responseId ? STREAM_IDLE_MS : Math.max(0, openingDeadline - Date.now());
          for await (const tick of idleAware(stream, idleMs, mine.signal)) {
            // Only silence ends the wait: an event that comes late still opens the turn.
            if ('idle' in tick && !turnRef.current.responseId && Date.now() >= openingDeadline) {
              set((t) => ({
                ...t,
                status: 'failed',
                error: { code: 'outcome_unknown', message: 'the gateway did not confirm the turn started' },
              }));
              mine.abort();
              return;
            }
            if ('value' in tick) {
              set((t) => applyEvent(t, tick.value));
              // The gateway keeps a turn before it sends its last event, so nothing is left
              // to read: a stream kept open after it would only keep the hook busy.
              if (ENDED.has(turnRef.current.status)) return;
              continue;
            }
            const responseId = turnRef.current.responseId;
            if (!responseId) continue;
            // Silence does not stop a live turn. Only a confirmed ending releases its stream.
            try {
              const response = await bounded(mine.signal, async (signal) =>
                unwrap(await getResponse({ client: crew.client, path: { response_id: responseId }, signal })),
              );
              if (mine.signal.aborted) return;
              if (!RUNNING.has(response.status)) {
                set((t) => applyResponse(t, response));
                mine.abort();
                return;
              }
            } catch {
              // An unavailable read says nothing about whether the turn is still running.
            }
          }
        } catch (error) {
          if (mine.signal.aborted) return;
          // Refused before the turn had an id: there is nothing to read back.
          if (!turnRef.current.responseId) {
            set((t) => ({ ...t, status: 'failed', error: errorOf(error) }));
            return;
          }
        }
        if (ENDED.has(turnRef.current.status) || mine.signal.aborted || stop.current) return;
        const responseId = turnRef.current.responseId;
        if (!responseId) {
          set((t) => ({ ...t, status: 'failed', error: { code: 'stream_closed' } }));
          return;
        }
        set((t) => ({ ...t, status: 'reconnecting' }));
        const read = await readUntilEnded(crew, responseId, mine.signal);
        if (mine.signal.aborted) return;
        if (read && 'object' in read) set((t) => applyResponse(t, read));
        else set((t) => ({ ...t, status: 'failed', error: read }));
      } finally {
        if (controller.current === mine) controller.current = null;
        // A stop that took the turn over (and any stop pressed again during it): the turn
        // ends when the last of them does.
        while (stop.current) await stop.current;
      }
    },
    [crew, setTurn],
  );

  const cancel = useCallback(() => {
    if (active.current !== crew) return Promise.resolve();
    const running = controller.current;
    if (!running) return Promise.resolve();
    const gen = generation.current;
    const set = (change: (t: Turn) => Turn) => setTurn(gen, change);
    // The stop owns the turn until the gateway says how it ended. Keep the stream open
    // so the cancel route, rather than a disconnected reader, ends pending approvals.
    // Unmounting or stopping this stop also releases the stream it owns.
    const stopping = new AbortController();
    controller.current = stopping;
    const leave = () => running.abort();
    stopping.signal.addEventListener('abort', leave, { once: true });

    const stopTurn = async (): Promise<void> => {
      const responseId = turnRef.current.responseId;
      if (!responseId) {
        // No event came back yet: the request was left before the turn had an id.
        leave();
        set((t) => ({
          ...t,
          status: 'failed',
          error: { code: 'outcome_unknown', message: 'stop came before the gateway confirmed the turn started' },
        }));
        return;
      }
      try {
        const answer = await bounded(stopping.signal, async (signal) =>
          unwrap(await cancelResponse({ client: crew.client, path: { response_id: responseId }, signal })),
        );
        if (stopping.signal.aborted) return;
        if (!RUNNING.has(answer.status)) {
          set((t) => applyResponse(t, answer));
          return;
        }
      } catch {
        if (stopping.signal.aborted) return;
        // A failed stop falls back to leaving the stream. Read back how the turn ended
        // instead of showing the stop call's error.
        leave();
      }
      if (ENDED.has(turnRef.current.status)) return;
      set((t) => ({ ...t, status: 'reconnecting' }));
      const read = await readUntilEnded(crew, responseId, stopping.signal);
      if (stopping.signal.aborted || ENDED.has(turnRef.current.status)) return;
      if (read && 'object' in read) set((t) => applyResponse(t, read));
      else set((t) => ({ ...t, status: 'failed', error: read }));
    };

    const done: Promise<void> = stopTurn().finally(() => {
      leave();
      stopping.signal.removeEventListener('abort', leave);
      if (controller.current === stopping) controller.current = null;
      if (stop.current === done) stop.current = null;
    });
    stop.current = done;
    return done;
  }, [crew, setTurn]);

  const reset = useCallback(() => {
    if (active.current !== crew || controller.current) return;
    const gen = ++generation.current;
    setTurn(gen, () => IDLE_TURN);
  }, [crew, setTurn]);

  return { turn: shown.crew === crew ? shown.turn : IDLE_TURN, send, cancel, reset };
}
