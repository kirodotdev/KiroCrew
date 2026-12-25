// The hooks against a real gateway. Skipped unless CREW_UI_LIVE_URL is set:
//
//   CREW_UI_LIVE_URL=http://127.0.0.1:<port>  the gateway
//   CREW_UI_LIVE_TOKEN_FILE=<file>            an app access token of local authorization
//   CREW_UI_LIVE_BOT=<bot id>                 a Bot of that grant
//   CREW_UI_LIVE_PHASE=active|revoked         what the grant is now (default active)
//
// The grant needs bots:read, bots:chat, responses:write and conversations:read. The
// held turn needs the gateway's scripted engine (kiro_crew.testing.fake_acp_backend)
// with a hold directory, so a turn stays open until it is stopped.
import { readFileSync } from 'node:fs';
import type { ReactNode } from 'react';
import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createCrew, listApprovals, unwrap } from '@aws/kiro-crew';

import { connectionProblem, CrewProvider, useBots, useConversationItems, useGrant, usePendingApprovals, useResponseStream } from '../src/index.js';

const url = process.env.CREW_UI_LIVE_URL;
const phase = process.env.CREW_UI_LIVE_PHASE ?? 'active';
const bot = process.env.CREW_UI_LIVE_BOT ?? '';

function wrapper() {
  const token = readFileSync(process.env.CREW_UI_LIVE_TOKEN_FILE ?? '', 'utf8').trim();
  const crew = createCrew({ baseUrl: url, token });
  return ({ children }: { children?: ReactNode }) => <CrewProvider crew={crew}>{children}</CrewProvider>;
}

const TURN_MS = 60_000;

describe.skipIf(!url || phase !== 'active')('a real gateway, grant active', () => {
  it('lists the grant’s Bot and reads the grant as active', async () => {
    const w = wrapper();
    const bots = renderHook(() => useBots(), { wrapper: w });
    const grant = renderHook(() => useGrant(), { wrapper: w });
    await waitFor(() => expect(bots.result.current.loading || grant.result.current.loading).toBe(false));
    expect(bots.result.current.data?.map((b) => b.id)).toContain(bot);
    expect(grant.result.current.data?.status).toBe('active');
    expect(grant.result.current.problem).toBeUndefined();
  });

  it('streams a turn to its end and reads it back as conversation items', { timeout: TURN_MS }, async () => {
    const w = wrapper();
    const { result } = renderHook(() => useResponseStream(), { wrapper: w });
    await act(() => result.current.send({ model: bot, input: 'hello from the UI kit' }));
    const turn = result.current.turn;
    expect(turn.status).toBe('completed');
    const reply = turn.items.find((i) => i.kind === 'message');
    expect(reply && reply.kind === 'message' && reply.text.length).toBeGreaterThan(0);
    expect(turn.conversationId).toMatch(/^conv_/);

    const items = renderHook(() => useConversationItems(turn.conversationId!), { wrapper: w });
    await waitFor(() => expect(items.result.current.loading).toBe(false));
    expect(items.result.current.error).toBeUndefined();
    expect(items.result.current.data?.map((i) => (i.type === 'message' ? i.role : i.type))).toEqual(['user', 'assistant']);

    const approvals = renderHook(() => usePendingApprovals(turn.conversationId), { wrapper: w });
    await waitFor(() => expect(approvals.result.current.loading).toBe(false));
    expect(approvals.result.current.data).toEqual([]);
  });

  it('stops a turn that is still running', { timeout: TURN_MS }, async () => {
    const w = wrapper();
    const { result } = renderHook(() => useResponseStream(), { wrapper: w });
    let sent: Promise<void> | undefined;
    act(() => {
      sent = result.current.send({ model: bot, input: '[[SLOW_HOLD:ui-kit-live]]\nwait here' });
    });
    await waitFor(() => expect(result.current.turn.responseId).toMatch(/^resp_/), { timeout: TURN_MS });
    await act(() => result.current.cancel());
    await act(() => sent!);
    expect(result.current.turn.status).toBe('cancelled');
  });
});

describe.skipIf(!url || phase !== 'active')('a real gateway, a turn that asks for a tool approval', () => {
  it('lists the approval while the turn waits for the owner, then stops the turn', { timeout: TURN_MS }, async () => {
    const w = wrapper();
    const { result } = renderHook(
      () => {
        const stream = useResponseStream();
        const pending = usePendingApprovals(stream.turn.conversationId);
        return { stream, pending };
      },
      { wrapper: w },
    );
    let sent: Promise<void> | undefined;
    act(() => {
      // The scripted engine asks for a tool permission and waits for the answer.
      sent = result.current.stream.send({ model: bot, input: '[[GATED]] run the tool' });
    });
    await waitFor(() => expect(result.current.pending.data).toHaveLength(1), { timeout: TURN_MS });
    expect(result.current.stream.turn.status).toBe('running');
    const conversation = result.current.stream.turn.conversationId!;
    await act(() => result.current.stream.cancel());
    await act(() => sent!);
    // The cancel route ends the waiting approval first; the scripted engine may then end
    // the turn by itself before the stop lands. Either ending is the gateway's answer.
    expect(['cancelled', 'completed']).toContain(result.current.stream.turn.status);
    // The approval is ended by the cancel route (expired, turn_cancelled), not by a reader
    // that left (which reads denied).
    const crew = createCrew({ baseUrl: url, token: readFileSync(process.env.CREW_UI_LIVE_TOKEN_FILE ?? '', 'utf8').trim() });
    const ended = unwrap(await listApprovals({ client: crew.client, query: { conversation, state: 'expired' } }));
    expect(ended.data.map((a) => a.expired_reason)).toEqual(['turn_cancelled']);
    // The stop ends the approval too, and the list follows.
    await waitFor(() => expect(result.current.pending.data).toEqual([]), { timeout: TURN_MS });
  });
});

describe.skipIf(!url || phase !== 'revoked')('a real gateway, grant revoked', () => {
  it('says the grant is revoked', async () => {
    const w = wrapper();
    const grant = renderHook(() => useGrant(), { wrapper: w });
    const bots = renderHook(() => useBots(), { wrapper: w });
    await waitFor(() => expect(grant.result.current.loading || bots.result.current.loading).toBe(false));
    expect(grant.result.current.problem).toBe('revoked');
    expect(connectionProblem(bots.result.current.error)).toBe('revoked');
  });
});
