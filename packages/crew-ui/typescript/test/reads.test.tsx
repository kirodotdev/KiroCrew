import { renderHook, waitFor, act } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { CrewApiError } from '@aws/kiro-crew';

import { connectionProblem, useBots, useConversationItems, useCrew, useGrant } from '../src/index.js';
import { gateway, json, refusal } from './fake.js';

const bot = (id: string) => ({ object: 'bot', id, name: id, status: 'idle' });
const list = (data: unknown[], hasMore: boolean, lastId?: string) => ({ object: 'list', data, has_more: hasMore, last_id: lastId });

describe('useBots', () => {
  it('reads every page of the grant’s Bots', async () => {
    const { wrapper, seen } = gateway({
      'GET /v1/crew/bots': (_r, url) =>
        url.searchParams.get('after') === 'b' ? json(200, list([bot('c')], false, 'c')) : json(200, list([bot('a'), bot('b')], true, 'b')),
    });
    const { result } = renderHook(() => useBots(), { wrapper });
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.data?.map((b) => b.id)).toEqual(['a', 'b', 'c']);
    expect(seen.map((s) => s.url.search)).toEqual(['', '?after=b']);
    expect(seen[0]?.method).toBe('GET');
  });

  it('stops at a cursor it has already read', async () => {
    let n = 0;
    const { wrapper, seen } = gateway({
      'GET /v1/crew/bots': () => json(200, list([bot(`b${n}`)], true, ++n % 2 ? 'x' : 'y')),
    });
    const { result } = renderHook(() => useBots(), { wrapper });
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(seen.map((s) => s.url.search)).toEqual(['', '?after=x', '?after=y']);
    expect(result.current.data).toHaveLength(3);
  });

  it('stops at a page that names no next id', async () => {
    const { wrapper, seen } = gateway({ 'GET /v1/crew/bots': () => json(200, list([bot('a')], true)) });
    const { result } = renderHook(() => useBots(), { wrapper });
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.data?.map((b) => b.id)).toEqual(['a']);
    expect(seen).toHaveLength(1);
  });
});

describe('useGrant', () => {
  const grant = (status: string) => ({ object: 'grant', id: 'grt_1', client_id: 'factory', created_at: 1, scopes: [], status });

  it('says a paused grant is paused', async () => {
    const { wrapper } = gateway({ 'GET /v1/crew/grant': () => json(200, grant('paused')) });
    const { result } = renderHook(() => useGrant(), { wrapper });
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.problem).toBe('paused');
  });

  it('says a revoked grant is revoked, and keeps the last grant it read', async () => {
    let revoked = false;
    const { wrapper } = gateway({
      'GET /v1/crew/grant': () => (revoked ? refusal(401, 'token_revoked') : json(200, grant('active'))),
    });
    const { result } = renderHook(() => useGrant(), { wrapper });
    await waitFor(() => expect(result.current.data?.status).toBe('active'));
    expect(result.current.problem).toBeUndefined();
    revoked = true;
    act(() => result.current.refresh());
    await waitFor(() => expect(result.current.problem).toBe('revoked'));
    expect(result.current.data?.status).toBe('active');
    expect(result.current.error).toBeInstanceOf(CrewApiError);
  });
});

describe('useConversationItems', () => {
  it('reads one conversation oldest first, and forgets it for another', async () => {
    const { wrapper, seen } = gateway({
      'GET /v1/conversations/conv_1/items': () => json(200, list([{ type: 'message', id: 'm1', role: 'user', status: 'completed', content: [] }], false)),
      'GET /v1/conversations/conv_2/items': () => new Promise(() => undefined),
    });
    const renders: [string, number | undefined][] = [];
    const { result, rerender } = renderHook(
      ({ id }) => {
        const items = useConversationItems(id);
        renders.push([id, items.data?.length]);
        return items;
      },
      { wrapper, initialProps: { id: 'conv_1' } },
    );
    await waitFor(() => expect(result.current.data).toHaveLength(1));
    expect(seen[0]?.url.searchParams.get('order')).toBe('asc');
    rerender({ id: 'conv_2' });
    // From the first render for conv_2 on, not after an effect: no frame shows conv_1's items.
    expect(renders.filter(([id]) => id === 'conv_2').map(([, n]) => n)).toEqual(
      renders.filter(([id]) => id === 'conv_2').map(() => undefined),
    );
    expect(result.current.data).toBeUndefined();
    expect(result.current.loading).toBe(true);
  });
});

describe('useCrew', () => {
  it('throws outside a CrewProvider', () => {
    // React logs the error it rethrows; the throw is what this checks.
    const quiet = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    expect(() => renderHook(() => useCrew())).toThrow(/CrewProvider/);
    quiet.mockRestore();
  });
});

describe('connectionProblem', () => {
  it('names the problems a person acts on and nothing else', () => {
    const err = (status: number, code: string) =>
      new CrewApiError(new Response(null, { status }), { error: { code } });
    expect(connectionProblem(err(401, 'third_party_disabled'))).toBe('revoked');
    expect(connectionProblem(err(403, 'connector_definition_changed'))).toBe('paused');
    expect(connectionProblem(err(401, 'invalid_token'))).toBe('signed_out');
    expect(connectionProblem(err(403, 'insufficient_scope'))).toBeUndefined();
    expect(connectionProblem(new TypeError('fetch failed'))).toBe('unreachable');
    expect(connectionProblem(err(502, 'unreachable'))).toBe('unreachable');
    expect(connectionProblem(err(502, 'api_error'))).toBeUndefined();
    expect(connectionProblem(new Error('other'))).toBeUndefined();
  });
});
