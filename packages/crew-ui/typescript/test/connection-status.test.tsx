import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ConnectionStatus } from '../src/index.js';
import { gateway, json, refusal } from './fake.js';

afterEach(cleanup);

const grant = (status: string, extra: object = {}) => ({
  object: 'grant', id: 'grt_1', client_id: 'factory', kind: 'local', created_at: 1, scopes: [], status, ...extra,
});

const stateOf = () => screen.getByRole('status').getAttribute('data-state');

describe('ConnectionStatus', () => {
  it('says it is checking, then connected', async () => {
    const { wrapper } = gateway({ 'GET /v1/crew/grant': () => json(200, grant('active')) });
    render(<ConnectionStatus />, { wrapper });
    expect(screen.getByRole('status').textContent).toBe('Checking the connection to Kiro Crew…');
    await waitFor(() => expect(stateOf()).toBe('connected'));
    expect(screen.getByRole('status').textContent).toBe('Connected to Kiro Crew');
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('says who paused the grant, in words', async () => {
    const { wrapper } = gateway({
      'GET /v1/crew/grant': () => json(200, grant('paused', { pause: { by: 'user', at: 1 } })),
    });
    render(<ConnectionStatus onReconnect={() => undefined} />, { wrapper });
    await waitFor(() => expect(stateOf()).toBe('paused'));
    expect(screen.getByRole('status').textContent).toBe('The owner paused this app.');
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('says paused without a reason when the grant names none', async () => {
    const { wrapper } = gateway({ 'GET /v1/crew/grant': () => json(200, grant('paused')) });
    render(<ConnectionStatus />, { wrapper });
    await waitFor(() => expect(stateOf()).toBe('paused'));
    expect(screen.getByRole('status').textContent).toContain('paused until the owner resumes it');
  });

  it('offers to connect again when the access was revoked', async () => {
    const onReconnect = vi.fn();
    const { wrapper } = gateway({ 'GET /v1/crew/grant': () => refusal(401, 'token_revoked') });
    render(<ConnectionStatus onReconnect={onReconnect} />, { wrapper });
    await waitFor(() => expect(stateOf()).toBe('revoked'));
    fireEvent.click(screen.getByRole('button', { name: 'Connect again' }));
    expect(onReconnect).toHaveBeenCalledTimes(1);
  });

  it('says signed out, and unreachable when no answer came', async () => {
    const out = gateway({ 'GET /v1/crew/grant': () => refusal(401, 'invalid_token') });
    const first = render(<ConnectionStatus onReconnect={() => undefined} />, { wrapper: out.wrapper });
    await waitFor(() => expect(stateOf()).toBe('signed_out'));
    expect(screen.getByRole('button', { name: 'Connect again' })).toBeTruthy();
    first.unmount();

    const down = gateway({ 'GET /v1/crew/grant': () => { throw new TypeError('fetch failed'); } });
    render(<ConnectionStatus onReconnect={() => undefined} />, { wrapper: down.wrapper });
    await waitFor(() => expect(stateOf()).toBe('unreachable'));
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('takes its words from labels', async () => {
    const { wrapper } = gateway({
      'GET /v1/crew/grant': () => json(200, grant('paused', { pause: { by: 'monitor' } })),
    });
    render(<ConnectionStatus labels={{ pausedBy: { monitor: 'Limit reached' } }} />, { wrapper });
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe('Limit reached'));
  });
});

describe('ConnectionStatus, when the page comes back', () => {
  it('shows failed instead of a cached pause when a focus refresh returns 503', async () => {
    let failed = false;
    const { wrapper } = gateway({
      'GET /v1/crew/grant': () => failed ? refusal(503, 'unavailable') : json(200, grant('paused', { pause: { by: 'user' } })),
    });
    render(<ConnectionStatus />, { wrapper });
    await waitFor(() => expect(stateOf()).toBe('paused'));
    failed = true;
    fireEvent(window, new Event('focus'));
    await waitFor(() => expect(stateOf()).toBe('failed'));
    expect(screen.getByRole('status').textContent).toBe('Could not read the connection to Kiro Crew.');
  });

  it('reads the grant again and shows a revoke that happened meanwhile', async () => {
    let revoked = false;
    const { wrapper } = gateway({
      'GET /v1/crew/grant': () => (revoked ? refusal(401, 'token_revoked') : json(200, grant('active'))),
    });
    render(<ConnectionStatus />, { wrapper });
    await waitFor(() => expect(stateOf()).toBe('connected'));
    revoked = true;
    fireEvent(window, new Event('focus'));
    await waitFor(() => expect(stateOf()).toBe('revoked'));
  });
});
