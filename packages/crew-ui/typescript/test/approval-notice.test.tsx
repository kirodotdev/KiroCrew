import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { ApprovalNotice } from '../src/index.js';
import { gateway, json, refusal } from './fake.js';

afterEach(cleanup);

const approval = (id: string, extra: object = {}) => ({
  object: 'approval', id, conversation: 'conv_1', created_at: 1, state: 'pending', ...extra,
});
const list = (data: unknown[]) => ({ object: 'list', data, has_more: false });
const event = (seq: number, type: string) => ({
  seq, event_id: `evt_${seq}`, type, conversation: 'conv_1', response: 'resp_1', created_at: 1, data: { approval_id: 'apr_1' },
});
const isStream = (request: Request) => (request.headers.get('accept') ?? '').includes('text/event-stream');

function fed(refuseApprovals?: () => Response | undefined) {
  let pending: unknown[] = [];
  let push: ((e: object) => void) | undefined;
  const { wrapper } = gateway({
    'GET /v1/crew/events': (request) => {
      if (!isStream(request)) return json(200, { events: [], has_more: false, latest_seq: 1 });
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          push = (e) => controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(e)}\n\n`));
          request.signal.addEventListener('abort', () => controller.error(new DOMException('aborted', 'AbortError')));
        },
      });
      return new Response(body, { headers: { 'content-type': 'text/event-stream' } });
    },
    'GET /v1/crew/approvals': () => refuseApprovals?.() ?? json(200, list(pending)),
  });
  return {
    wrapper,
    ready: () => push !== undefined,
    set: (next: unknown[], seq: number, type: string) => { pending = next; push!(event(seq, type)); },
  };
}

describe('ApprovalNotice', () => {
  it('uses openUrl when the approval has no URL', async () => {
    const feed = fed();
    render(<ApprovalNotice conversation="conv_1" openUrl="https://crew.example/" />, { wrapper: feed.wrapper });
    await waitFor(() => expect(feed.ready()).toBe(true));
    feed.set([approval('apr_1')], 2, 'approval.requested');
    expect((await screen.findByRole('link', { name: 'Open in Kiro Crew' })).getAttribute('href')).toBe('https://crew.example/');
  });

  it('canonicalizes an openUrl without slashes after the scheme', async () => {
    const feed = fed();
    render(<ApprovalNotice conversation="conv_1" openUrl="https:crew.example/approvals" />, { wrapper: feed.wrapper });
    await waitFor(() => expect(feed.ready()).toBe(true));
    feed.set([approval('apr_1')], 2, 'approval.requested');
    expect((await screen.findByRole('link', { name: 'Open in Kiro Crew' })).getAttribute('href')).toBe('https://crew.example/approvals');
  });

  it('rejects a non-http openUrl', async () => {
    const feed = fed();
    render(<ApprovalNotice conversation="conv_1" openUrl="javascript:alert(1)" />, { wrapper: feed.wrapper });
    await waitFor(() => expect(feed.ready()).toBe(true));
    feed.set([approval('apr_1')], 2, 'approval.requested');
    await screen.findByText('Waiting for the owner to approve a step');
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('keeps the same empty live region for the first approval and clears it afterwards', async () => {
    const feed = fed();
    const { container } = render(<ApprovalNotice conversation="conv_1" />, { wrapper: feed.wrapper });
    await waitFor(() => expect(feed.ready()).toBe(true));
    const notice = screen.getByRole('status');
    expect(notice.className).toBe('');
    expect(container.textContent).toBe('');
    expect(screen.queryByRole('list')).toBeNull();

    feed.set([approval('apr_1', { tool: 'shell', approval_url: 'https://crew.example/approvals/apr_1' })], 2, 'approval.requested');
    await screen.findByText('Waiting for the owner to approve shell');
    expect(screen.getByRole('status')).toBe(notice);
    expect(notice.getAttribute('aria-live')).toBe('polite');
    expect(notice.textContent).toContain('Waiting for the owner to approve shell');
    expect(screen.getByRole('link', { name: 'Open in Kiro Crew' }).getAttribute('href')).toBe('https://crew.example/approvals/apr_1');
    expect(screen.queryByRole('button')).toBeNull();

    feed.set([], 3, 'approval.decided');
    await waitFor(() => expect(container.textContent).toBe(''));
    expect(screen.queryByRole('list')).toBeNull();
    expect(screen.getByRole('status')).toBe(notice);
  });

  it('shows no link for an address that is not http, and takes its words from labels', async () => {
    const feed = fed();
    render(<ApprovalNotice conversation="conv_1" labels={{ waiting: (tool) => `Wartet: ${tool ?? '?'}` }} />, { wrapper: feed.wrapper });
    await waitFor(() => expect(feed.ready()).toBe(true));
    feed.set([approval('apr_1', { approval_url: 'javascript:alert(1)' })], 2, 'approval.requested');
    await screen.findByText('Wartet: ?');
    expect(screen.getByRole('status').textContent).toBe('Wartet: ?');
    expect(screen.queryByRole('link')).toBeNull();
  });
});

describe('ApprovalNotice, when the approvals cannot be read', () => {
  it('retries a paused grant and follows approval events again', async () => {
    let paused = true;
    const feed = fed(() => paused ? refusal(403, 'grant_paused') : undefined);
    render(<ApprovalNotice conversation="conv_1" />, { wrapper: feed.wrapper });
    await screen.findByText('Cannot check for approvals right now.');

    paused = false;
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(feed.ready()).toBe(true));
    expect(screen.queryByText('Cannot check for approvals right now.')).toBeNull();
    feed.set([approval('apr_1', { tool: 'shell' })], 2, 'approval.requested');
    await screen.findByText('Waiting for the owner to approve shell');
  });

  it('says so instead of showing a list that may be stale', async () => {
    const { wrapper } = gateway({
      'GET /v1/crew/events': () => json(200, { events: [], has_more: false, latest_seq: 1 }),
      'GET /v1/crew/approvals': () => refusal(403, 'insufficient_scope'),
    });
    render(<ApprovalNotice conversation="conv_1" labels={{ unavailable: 'Nicht lesbar' }} />, { wrapper });
    await screen.findByText('Nicht lesbar');
    expect(screen.getByRole('status').textContent).toContain('Nicht lesbar');
  });
});
