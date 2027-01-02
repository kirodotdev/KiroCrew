import { StrictMode, Suspense, startTransition, useState } from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { CHAT_VIEW_LABELS, ChatView, CrewProvider, type ChatViewLabels } from '../src/index.js';
import { gateway, json, message, refusal, response, sse } from './fake.js';

afterEach(cleanup);

/** The text a person reads: the element's text without the aria-hidden letter avatar. */
const shown = (element: Element | null | undefined) => {
  if (!element) return undefined;
  const copy = element.cloneNode(true) as Element;
  copy.querySelectorAll('[aria-hidden="true"]').forEach((node) => node.remove());
  return copy.textContent;
};

const opening = [
  { type: 'response.created', sequence_number: 0, response: response('resp_1', 'in_progress') },
  { type: 'response.in_progress', sequence_number: 1, response: response('resp_1', 'in_progress') },
] as never[];

const reply = (text: string) => sse([
  ...opening,
  { type: 'response.output_item.added', sequence_number: 2, item: message('msg_1', '', 'in_progress') as never },
  { type: 'response.output_text.delta', sequence_number: 3, item_id: 'msg_1', delta: text },
  { type: 'response.completed', sequence_number: 4, response: response('resp_1', 'completed', [message('msg_1', text)]) as never },
]);

/** An event stream that sends `events` and stays open until the request is aborted. */
function openStream(request: Request, events: object[]): Response {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const e of events) controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(e)}\n\n`));
      request.signal.addEventListener('abort', () => controller.error(new DOMException('aborted', 'AbortError')));
    },
  });
  return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
}

const box = () => screen.getByLabelText('Message') as HTMLTextAreaElement;
const write = (text: string) => fireEvent.change(box(), { target: { value: text } });
const enter = (shiftKey = false) => fireEvent.keyDown(box(), { key: 'Enter', shiftKey });
const sendButton = () => screen.getByRole('button', { name: 'Send' }) as HTMLButtonElement;
const posts = (seen: { method: string; url: URL; body: string }[]) =>
  seen.filter((s) => s.method === 'POST' && s.url.pathname === '/v1/responses').map((s) => JSON.parse(s.body));

describe('ChatView', () => {
  it('shows one incomplete warning for a streamed message before and after the next send', async () => {
    let sent = 0;
    const { wrapper } = gateway({
      'POST /v1/responses': () => ++sent === 1 ? sse([
        ...opening,
        { type: 'response.output_item.added', item: message('first', '', 'in_progress') as never },
        { type: 'response.output_text.delta', item_id: 'first', delta: 'partial reply' },
        { type: 'response.incomplete', response: response('resp_1', 'incomplete', [message('first', 'partial reply', 'incomplete')]) as never },
      ]) : reply('second reply'),
    });
    render(<ChatView bot="b" />, { wrapper });
    write('first');
    enter();
    await screen.findByText('partial reply');
    await waitFor(() => expect(screen.getAllByText('The turn stopped before it was done.')).toHaveLength(1));
    write('second');
    await waitFor(() => expect(sendButton().disabled).toBe(false));
    enter();
    await screen.findByText('second reply');
    expect(screen.getAllByText('The turn stopped before it was done.')).toHaveLength(1);
  });

  it.each([
    ['alone', []],
    ['before assistant input text', [
      { type: 'message', id: 'context', role: 'assistant', status: 'completed', content: [{ type: 'input_text', text: 'example context' }] },
    ]],
    ['before a later completed turn', [
      { type: 'message', id: 'm2', role: 'user', status: 'completed', content: [{ type: 'input_text', text: 'next question' }] },
      message('m3', 'next answer'),
    ]],
  ])('shows one warning on an incomplete user history message %s', async (_case, later) => {
    const { wrapper } = gateway({
      'GET /v1/conversations/conv_9/items': () => json(200, {
        object: 'list', has_more: false, data: [
          { type: 'message', id: 'm1', role: 'user', status: 'incomplete', content: [{ type: 'input_text', text: 'interrupted question' }] },
          ...later,
        ],
      }),
    });
    render(<ChatView bot="b" conversation="conv_9" />, { wrapper });
    const question = await screen.findByText('interrupted question');
    expect(screen.getAllByText('The turn stopped before it was done.')).toHaveLength(1);
    expect(question.closest('.kcui-message')?.textContent).toContain('The turn stopped before it was done.');
  });

  it('shows an incomplete history warning only on the assistant message', async () => {
    const { wrapper } = gateway({
      'GET /v1/conversations/conv_9/items': () => json(200, {
        object: 'list', has_more: false, data: [
          { type: 'message', id: 'm1', role: 'user', status: 'incomplete', content: [{ type: 'input_text', text: 'earlier question' }] },
          message('m2', 'partial answer', 'incomplete'),
        ],
      }),
    });
    render(<ChatView bot="b" conversation="conv_9" />, { wrapper });
    const answer = await screen.findByText('partial answer');
    expect(screen.getAllByText('The turn stopped before it was done.')).toHaveLength(1);
    expect(answer.closest('.kcui-message')?.textContent).toContain('The turn stopped before it was done.');
    expect(screen.getByText('earlier question').closest('.kcui-message')?.textContent).not.toContain('The turn stopped before it was done.');
  });

  it.each([
    ['incomplete', 'The turn stopped before it was done.'],
    ['cancelled', 'Stopped.'],
  ])('keeps the %s ending under the first reply after another send', async (status, ending) => {
    let sent = 0;
    const { wrapper } = gateway({
      'POST /v1/responses': () => ++sent === 1 ? sse([
        ...opening,
        { type: 'response.output_item.added', item: message('first', 'partial reply', 'in_progress') as never },
        { type: 'response.incomplete', response: response('resp_1', status, [message('first', 'partial reply', status === 'cancelled' ? 'incomplete' : 'completed')]) as never },
      ]) : reply('second reply'),
    });
    render(<ChatView bot="b" />, { wrapper });
    write('first');
    enter();
    await screen.findByText(ending);
    write('second');
    await waitFor(() => expect(sendButton().disabled).toBe(false));
    enter();
    await screen.findByText('second reply');
    const first = screen.getByText('partial reply').closest('.kcui-message')!;
    expect(first.nextElementSibling?.textContent).toBe(ending);
    expect(first.nextElementSibling?.className).toContain(status === 'incomplete' ? 'kcui-warn' : 'kcui-muted');
  });

  it.each([
    ['cancelled', 'response.incomplete', 'Stopped.'],
    ['failed', 'response.failed', 'The turn failed: stream failed'],
  ])('shows only the %s ending for an incomplete reply before and after the next send', async (status, event, ending) => {
    let sent = 0;
    const { wrapper } = gateway({
      'POST /v1/responses': () => ++sent === 1 ? sse([
        ...opening,
        { type: 'response.output_item.added', item: message('first', '', 'in_progress') as never },
        { type: 'response.output_text.delta', item_id: 'first', delta: 'partial reply' },
        { type: event, response: response('resp_1', status, [message('first', 'partial reply', 'incomplete')], {
          error: status === 'failed' ? { code: 'server_error', message: 'stream failed' } : null,
        }) as never } as never,
      ]) : reply('second reply'),
    });
    render(<ChatView bot="b" />, { wrapper });
    write('first');
    enter();
    await screen.findByText(ending);
    expect(screen.getByText('partial reply')).toBeTruthy();
    expect(screen.getAllByText(ending)).toHaveLength(1);
    expect(screen.queryByText('The turn stopped before it was done.')).toBeNull();
    write('second');
    await waitFor(() => expect(sendButton().disabled).toBe(false));
    enter();
    await screen.findByText('second reply');
    expect(screen.getAllByText(ending)).toHaveLength(1);
    expect(screen.queryByText('The turn stopped before it was done.')).toBeNull();
    const first = screen.getByText('partial reply').closest('.kcui-message')!;
    expect(first.nextElementSibling?.textContent).toBe(ending);
    expect(first.nextElementSibling?.className).toContain(status === 'failed' ? 'kcui-problem' : 'kcui-muted');
  });

  it('keeps a refused send failure after another send', async () => {
    let sent = 0;
    const { wrapper } = gateway({
      'POST /v1/responses': () => ++sent === 1 ? refusal(404, 'model_not_found') : reply('second reply'),
    });
    render(<ChatView bot="b" />, { wrapper });
    write('first');
    enter();
    const failure = (await screen.findByRole('alert')).textContent;
    write('second');
    await waitFor(() => expect(sendButton().disabled).toBe(false));
    enter();
    await screen.findByText('second reply');
    expect(screen.getByRole('alert').textContent).toBe(failure);
    expect(failure).toContain('model_not_found');
  });

  it('keeps notices and ends a running tool when archiving an ended turn', async () => {
    let sent = 0;
    const { wrapper } = gateway({
      'POST /v1/responses': () => ++sent === 1 ? sse([
        ...opening,
        { type: 'response.output_item.added', item: { type: 'mcp_call', id: 'call_1', name: 'read_file', server_label: 'fs' } as never },
        { type: 'crew.notice', level: 'warning', message: 'The reply may be incomplete.' },
        { type: 'crew.notice', level: 'info', message: 'The owner was notified.' },
        { type: 'error', code: 'internal_error', message: 'stream failed' },
      ]) : reply('second reply'),
    });
    const { container } = render(<ChatView bot="b" />, { wrapper });
    write('first');
    enter();
    await screen.findByRole('alert');
    write('second');
    await waitFor(() => expect(sendButton().disabled).toBe(false));
    enter();
    await screen.findByText('second reply');
    expect(screen.getByText('The reply may be incomplete.').className).toContain('kcui-warn');
    expect(screen.getByText('The owner was notified.').className).toContain('kcui-muted');
    expect(container.querySelector('.kcui-tool--running')).toBeNull();
    // The turn failed, so the tool it was running did not finish.
    expect(container.querySelector('.kcui-tool--failed')?.textContent).toBe('read_filefailed');
    expect(screen.getByRole('alert').textContent).toBe('The turn failed: stream failed');
  });

  it('labels an incomplete assistant message in history', async () => {
    const { wrapper } = gateway({
      'GET /v1/conversations/conv_9/items': () => json(200, {
        object: 'list', has_more: false, data: [message('m1', 'saved partial reply', 'incomplete')],
      }),
    });
    render(<ChatView bot="b" conversation="conv_9" />, { wrapper });
    const partial = await screen.findByText('saved partial reply');
    expect(partial.closest('.kcui-message')?.textContent).toContain('The turn stopped before it was done.');
  });

  it('sends on Enter, streams the reply into a live region, and continues the conversation', async () => {
    const onConversation = vi.fn();
    const { wrapper, seen } = gateway({ 'POST /v1/responses': () => reply('Hi there') });
    const { container } = render(<ChatView bot="bot_coder" onConversation={onConversation} />, { wrapper });
    expect(sendButton().disabled).toBe(true);

    write('hello');
    enter();
    expect(screen.getByText('hello')).toBeTruthy();
    expect(box().value).toBe('');
    await waitFor(() => expect(screen.getByText('Hi there')).toBeTruthy());
    const live = container.querySelector('[aria-live="polite"]')!;
    expect(live.textContent).toContain('Hi there');
    expect(onConversation).toHaveBeenCalledWith('conv_1');

    write('more');
    await waitFor(() => expect(sendButton().disabled).toBe(false));
    fireEvent.click(sendButton());
    await waitFor(() => expect(posts(seen)).toHaveLength(2));
    expect(posts(seen)).toEqual([
      { model: 'bot_coder', input: 'hello', stream: true },
      { model: 'bot_coder', input: 'more', conversation: 'conv_1', stream: true },
    ]);
    // The first turn stays on screen after the next one starts.
    await waitFor(() => expect(screen.getAllByText('Hi there')).toHaveLength(2));
    expect(screen.getByText('hello')).toBeTruthy();
  });

  it('does not reload history when the app passes back the new conversation id', async () => {
    const onConversation = vi.fn();
    const { wrapper, seen } = gateway({
      'POST /v1/responses': () => reply('Hi there'),
      'GET /v1/conversations/conv_1/items': () => json(200, {
        object: 'list', has_more: false, data: [
          { type: 'message', id: 'm1', role: 'user', status: 'completed', content: [{ type: 'input_text', text: 'hello' }] },
          message('m2', 'Hi there'),
        ],
      }),
    });
    const view = render(<ChatView bot="b" onConversation={onConversation} />, { wrapper });
    write('hello');
    enter();
    await screen.findByText('Hi there');
    await waitFor(() => expect(onConversation).toHaveBeenCalledWith('conv_1'));

    await act(async () => view.rerender(<ChatView bot="b" conversation="conv_1" onConversation={onConversation} />));
    expect(seen.filter((s) => s.url.pathname === '/v1/conversations/conv_1/items')).toHaveLength(0);
    expect(screen.getAllByText('hello')).toHaveLength(1);
    expect(screen.getAllByText('Hi there')).toHaveLength(1);

    write('more');
    await waitFor(() => expect(sendButton().disabled).toBe(false));
    enter();
    await waitFor(() => expect(posts(seen)).toHaveLength(2));
    expect(posts(seen)[1].conversation).toBe('conv_1');
    await waitFor(() => expect(screen.getAllByText('Hi there')).toHaveLength(2));
  });

  it('keeps a new line on Shift+Enter and sends nothing empty', async () => {
    const { wrapper, seen } = gateway({ 'POST /v1/responses': () => reply('x') });
    render(<ChatView bot="b" />, { wrapper });
    write('line');
    enter(true);
    enter(false);
    write('   ');
    enter();
    await act(async () => undefined);
    expect(posts(seen)).toHaveLength(1);
  });

  it('disables Send while a turn runs, and Stop stops it', async () => {
    const { wrapper, seen } = gateway({
      'POST /v1/responses': (request) => openStream(request, opening),
      'POST /v1/responses/resp_1/cancel': () => json(200, response('resp_1', 'cancelled')),
    });
    render(<ChatView bot="b" />, { wrapper });
    write('go');
    enter();
    const stop = await screen.findByRole('button', { name: 'Stop' });
    write('again');
    expect(sendButton().disabled).toBe(true);
    enter();
    expect(posts(seen)).toHaveLength(1);

    fireEvent.click(stop);
    await waitFor(() => expect(screen.getByText('Stopped.')).toBeTruthy());
    expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull();
    await waitFor(() => expect(sendButton().disabled).toBe(false));
    expect(seen.some((s) => s.url.pathname === '/v1/responses/resp_1/cancel')).toBe(true);
  });

  it('shows each tool call by name and state', async () => {
    const call = { type: 'mcp_call', id: 'call_1', name: 'read_file', server_label: 'fs', arguments: '{}' };
    let finish: (() => void) | undefined;
    const { wrapper } = gateway({
      'POST /v1/responses': (request) => {
        const body = new ReadableStream<Uint8Array>({
          start(controller) {
            const push = (e: object) => controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(e)}\n\n`));
            for (const e of opening) push(e);
            push({ type: 'response.output_item.added', sequence_number: 2, item: call });
            finish = () => {
              push({ type: 'response.mcp_call.completed', sequence_number: 3, item_id: 'call_1' });
              push({ type: 'response.completed', sequence_number: 4, response: response('resp_1', 'completed', [call]) });
              controller.close();
            };
            request.signal.addEventListener('abort', () => controller.error(new DOMException('aborted', 'AbortError')));
          },
        });
        return new Response(body, { headers: { 'content-type': 'text/event-stream' } });
      },
    });
    const { container } = render(<ChatView bot="b" />, { wrapper });
    write('read it');
    enter();
    await waitFor(() => expect(container.querySelector('.kcui-tool--running')?.textContent).toBe('read_filerunning'));
    act(() => finish!());
    await waitFor(() => expect(container.querySelector('.kcui-tool--done')?.textContent).toBe('read_filedone'));
  });

  it('shows a refused turn as an error line', async () => {
    const { wrapper } = gateway({ 'POST /v1/responses': () => refusal(404, 'model_not_found') });
    render(<ChatView bot="nobody" />, { wrapper });
    write('hello');
    enter();
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/^The turn failed: .*model_not_found/));
  });

  it('shows the history of a known conversation, and a failed read with a retry', async () => {
    let fail = true;
    const items = {
      object: 'list',
      has_more: false,
      data: [
        { type: 'message', id: 'm1', role: 'user', status: 'completed', content: [{ type: 'input_text', text: 'earlier question' }] },
        message('m2', 'earlier answer'),
      ],
    };
    const { wrapper } = gateway({
      'GET /v1/conversations/conv_9/items': () => (fail ? refusal(503, 'unavailable') : json(200, items)),
    });
    render(<ChatView bot="b" conversation="conv_9" />, { wrapper });
    expect(screen.getByRole('status').textContent).toBe('Loading the conversation…');
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('Could not load the conversation.'));
    fail = false;
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(screen.getByText('earlier answer')).toBeTruthy());
    expect(screen.getByText('earlier question')).toBeTruthy();
  });

  it('passes a known conversation on the first send', async () => {
    const { wrapper, seen } = gateway({
      'GET /v1/conversations/conv_9/items': () => json(200, { object: 'list', has_more: false, data: [] }),
      'POST /v1/responses': () => reply('ok'),
    });
    render(<ChatView bot="b" conversation="conv_9" />, { wrapper });
    write('next');
    await waitFor(() => expect(sendButton().disabled).toBe(false));
    enter();
    await waitFor(() => expect(posts(seen)).toHaveLength(1));
    expect(posts(seen)[0].conversation).toBe('conv_9');
  });

  it('draws text with renderText and takes its words from labels', async () => {
    const { wrapper } = gateway({ 'POST /v1/responses': () => reply('**bold**') });
    render(
      <ChatView bot="b" renderText={(t) => <em>{t.replaceAll('*', '')}</em>} labels={{ input: 'Nachricht', send: 'Senden' }} />,
      { wrapper },
    );
    fireEvent.change(screen.getByLabelText('Nachricht'), { target: { value: 'hi' } });
    fireEvent.click(screen.getByRole('button', { name: 'Senden' }));
    await waitFor(() => expect(screen.getByText('bold').tagName).toBe('EM'));
  });
});

describe('ChatView, around the conversation', () => {
  const bots = (data: object[]) => () => json(200, { object: 'list', has_more: false, data });

  it('greets with the Bot name in a new conversation until the first send', async () => {
    const { wrapper } = gateway({
      'GET /v1/crew/bots': bots([{ object: 'bot', id: 'b', name: 'Coder', status: 'idle' }]),
      'POST /v1/responses': () => reply('Hi there'),
    });
    const { container } = render(<ChatView bot="b" />, { wrapper });
    await waitFor(() => expect(container.querySelector('.kcui-chat__empty')?.textContent).toBe('CCoderAsk Coder anything.'));
    write('hello');
    enter();
    await screen.findByText('Hi there');
    expect(container.querySelector('.kcui-chat__empty')).toBeNull();
  });

  it('greets with the default words when labels.empty is undefined', async () => {
    const { wrapper } = gateway({ 'GET /v1/crew/bots': bots([{ object: 'bot', id: 'b', name: 'Coder', status: 'idle' }]) });
    const { container } = render(<ChatView bot="b" labels={{ empty: undefined }} />, { wrapper });
    await waitFor(() => expect(container.querySelector('.kcui-chat__empty')?.textContent).toBe('CCoderAsk Coder anything.'));
  });

  it('accepts a full labels object written before the greeting label existed', async () => {
    const { empty: _unused, ...before } = CHAT_VIEW_LABELS;
    // Type check: a ChatViewLabels without `empty` still compiles.
    const labels: ChatViewLabels = before;
    const { wrapper } = gateway({ 'GET /v1/crew/bots': bots([{ object: 'bot', id: 'b', name: 'Coder', status: 'idle' }]) });
    const { container } = render(<ChatView bot="b" labels={labels} />, { wrapper });
    await waitFor(() => expect(container.querySelector('.kcui-chat__empty')?.textContent).toBe('CCoderAsk Coder anything.'));
  });

  it('shows no greeting over a conversation it opened', async () => {
    const { wrapper } = gateway({ 'GET /v1/conversations/conv_9/items': () => json(200, { object: 'list', has_more: false, data: [] }) });
    const { container } = render(<ChatView bot="b" conversation="conv_9" />, { wrapper });
    await waitFor(() => expect(screen.queryByText('Loading the conversation…')).toBeNull());
    expect(container.querySelector('.kcui-chat__empty')).toBeNull();
  });

  it('hides assistant input text in history and labels only output text as Bot', async () => {
    const { wrapper } = gateway({
      'GET /v1/conversations/conv_9/items': () => json(200, {
        object: 'list', has_more: false, data: [
          { ...message('input', 'example context'), content: [{ type: 'input_text', text: 'example context' }] },
          message('output', 'actual reply'),
        ],
      }),
    });
    const { container } = render(<ChatView bot="b" conversation="conv_9" />, { wrapper });
    const answer = await screen.findByText('actual reply');
    expect(screen.queryByText('example context')).toBeNull();
    expect(container.querySelectorAll('.kcui-message')).toHaveLength(1);
    expect(shown(answer.closest('.kcui-message'))).toBe('Botactual reply');
  });

  it('hides developer and system history messages instead of naming them as the Bot', async () => {
    const { wrapper } = gateway({
      'GET /v1/crew/bots': bots([{ object: 'bot', id: 'b', name: 'Coder', status: 'idle' }]),
      'GET /v1/conversations/conv_9/items': () => json(200, {
        object: 'list', has_more: false, data: [
          { ...message('m1', 'developer instructions'), role: 'developer' },
          { ...message('m2', 'system instructions'), role: 'system' },
          message('m3', 'assistant answer'),
        ],
      }),
    });
    const { container } = render(<ChatView bot="b" conversation="conv_9" />, { wrapper });
    const answer = await screen.findByText('assistant answer');
    await waitFor(() => expect(shown(answer.closest('.kcui-message')?.querySelector('.kcui-message__who'))).toBe('Bot'));
    expect(screen.queryByText('developer instructions')).toBeNull();
    expect(screen.queryByText('system instructions')).toBeNull();
    expect(container.querySelectorAll('.kcui-message')).toHaveLength(1);
    expect(shown(screen.getByText('assistant answer').closest('.kcui-message'))).toBe('Botassistant answer');
  });

  it.each(['conv_a', 'conv_b'])('opens only a conversation supplied with the new client: %s', async (conversation) => {
    const first = gateway({
      'GET /v1/conversations/conv_a/items': () => json(200, { object: 'list', has_more: false, data: [message('a', 'first history')] }),
    });
    const second = gateway({
      'GET /v1/conversations/conv_b/items': () => json(200, { object: 'list', has_more: false, data: [message('b', 'second history')] }),
      'POST /v1/responses': () => reply('new reply'),
    });
    const view = render(<StrictMode><CrewProvider crew={first.crew}><ChatView bot="b" conversation="conv_a" /></CrewProvider></StrictMode>);
    await screen.findByText('first history');
    await act(async () => view.rerender(<StrictMode><CrewProvider crew={second.crew}><ChatView bot="b" conversation={conversation} /></CrewProvider></StrictMode>));
    write('next');
    await waitFor(() => expect(sendButton().disabled).toBe(false));
    expect(screen.queryByText('first history')).toBeNull();
    expect(second.seen.some((s) => s.url.pathname === '/v1/conversations/conv_a/items')).toBe(false);
    expect(second.seen.some((s) => s.url.pathname === '/v1/conversations/conv_b/items')).toBe(conversation === 'conv_b');
    if (conversation === 'conv_b') expect(screen.getByText('second history')).toBeTruthy();
    enter();
    await screen.findByText('new reply');
    expect(posts(second.seen)[0].conversation).toBe(conversation === 'conv_b' ? 'conv_b' : undefined);
  });

  it('keeps a client switch that was never committed from carrying a conversation to the next client', async () => {
    const first = gateway({
      'GET /v1/conversations/conv_a/items': () => json(200, { object: 'list', has_more: false, data: [message('a', 'first history')] }),
    });
    const second = gateway({});
    const third = gateway({
      'GET /v1/conversations/conv_a/items': () => json(200, { object: 'list', has_more: false, data: [message('x', 'leaked history')] }),
    });
    const never = new Promise<never>(() => undefined);
    function Hold({ on }: { on: boolean }) {
      if (on) throw never;
      return null;
    }
    type View = { crew: typeof first.crew; conversation: string; hold: boolean };
    let show: (next: View) => void = () => undefined;
    function Harness() {
      const [view, setView] = useState<View>({ crew: first.crew, conversation: 'conv_a', hold: false });
      show = setView;
      return (
        <CrewProvider crew={view.crew}>
          <Suspense fallback={null}>
            <ChatView bot="b" conversation={view.conversation} />
            <Hold on={view.hold} />
          </Suspense>
        </CrewProvider>
      );
    }
    render(<Harness />);
    await screen.findByText('first history');
    // A transition renders client B with another conversation, then suspends: React keeps
    // client A on screen and never commits that render.
    act(() => startTransition(() => show({ crew: second.crew, conversation: 'conv_b', hold: true })));
    expect(screen.getByText('first history')).toBeTruthy();
    // Client C arrives with the conversation that was last committed, under client A.
    await act(async () => show({ crew: third.crew, conversation: 'conv_a', hold: false }));
    write('next');
    await waitFor(() => expect(sendButton().disabled).toBe(false));
    expect(third.seen.some((s) => s.url.pathname === '/v1/conversations/conv_a/items')).toBe(false);
    expect(screen.queryByText('leaked history')).toBeNull();
  });

  it('labels saved replies as Bot and new replies with the selected Bot name', async () => {
    let sent = 0;
    const { wrapper } = gateway({
      'GET /v1/crew/bots': bots([{ object: 'bot', id: 'bot_coder', name: 'Coder', status: 'idle' }]),
      'GET /v1/conversations/conv_9/items': () => json(200, {
        object: 'list', has_more: false, data: [message('saved', 'saved reply')],
      }),
      'POST /v1/responses': () => reply(++sent === 1 ? 'new reply' : 'next reply'),
    });
    render(<ChatView bot="bot_coder" conversation="conv_9" />, { wrapper });
    const saved = await screen.findByText('saved reply');
    const label = (element: HTMLElement) => shown(element.closest('.kcui-message')?.querySelector('.kcui-message__who'));
    expect(label(saved)).toBe('Bot');
    write('hello');
    await waitFor(() => expect(sendButton().disabled).toBe(false));
    enter();
    const fresh = await screen.findByText('new reply');
    await waitFor(() => expect(label(fresh)).toBe('Coder'));
    expect(label(saved)).toBe('Bot');
    write('more');
    await waitFor(() => expect(sendButton().disabled).toBe(false));
    enter();
    await screen.findByText('next reply');
    expect(label(screen.getByText('new reply'))).toBe('Coder');
    expect(label(saved)).toBe('Bot');
  });

  it("labels a reply with the Bot's own name, and with 'Bot' while no name is known", async () => {
    const { wrapper } = gateway({
      'GET /v1/crew/bots': bots([{ object: 'bot', id: 'bot_coder', name: 'Coder', status: 'idle' }]),
      'POST /v1/responses': () => reply('Hi there'),
    });
    const { container } = render(<ChatView bot="bot_coder" />, { wrapper });
    write('hello');
    enter();
    await waitFor(() => expect(screen.getByText('Hi there')).toBeTruthy());
    const who = () => shown(container.querySelector('.kcui-message--bot .kcui-message__who'));
    await waitFor(() => expect(who()).toBe('Coder'));
    const avatar = container.querySelector('.kcui-message--bot .kcui-message__who > .kcui-avatar');
    expect(avatar?.textContent).toBe('C');
    expect(avatar?.getAttribute('aria-hidden')).toBe('true');
    expect(container.querySelector('.kcui-message--user .kcui-avatar')).toBeNull();
    expect(container.querySelector('[data-initial]')).toBeNull();
    cleanup();

    const unknown = gateway({ 'GET /v1/crew/bots': bots([]), 'POST /v1/responses': () => reply('Hi there') });
    const second = render(<ChatView bot="bot_gone" />, { wrapper: unknown.wrapper });
    write('hello');
    enter();
    await waitFor(() => expect(screen.getByText('Hi there')).toBeTruthy());
    expect(shown(second.container.querySelector('.kcui-message--bot .kcui-message__who'))).toBe('Bot');
  });

  it('waits for the history before it sends, so no turn shows twice', async () => {
    let fail = true;
    const items = { object: 'list', has_more: false, data: [message('m1', 'earlier answer')] };
    const { wrapper, seen } = gateway({
      'GET /v1/conversations/conv_9/items': () => (fail ? refusal(503, 'unavailable') : json(200, items)),
      'POST /v1/responses': () => reply('ok'),
    });
    render(<ChatView bot="b" conversation="conv_9" />, { wrapper });
    write('next');
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('Could not load the conversation.'));
    enter();
    expect(sendButton().disabled).toBe(true);
    expect(posts(seen)).toHaveLength(0);
    fail = false;
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(sendButton().disabled).toBe(false));
    enter();
    await waitFor(() => expect(posts(seen)).toHaveLength(1));
  });

  it('lets a grant that may not read the conversation still continue it', async () => {
    const { wrapper, seen } = gateway({
      'GET /v1/conversations/conv_9/items': () => refusal(403, 'insufficient_scope'),
      'POST /v1/responses': () => reply('ok'),
    });
    render(<ChatView bot="b" conversation="conv_9" />, { wrapper });
    write('next');
    await waitFor(() => expect(screen.getByText('This app may not show the earlier messages of this conversation.')).toBeTruthy());
    await waitFor(() => expect(sendButton().disabled).toBe(false));
    enter();
    await waitFor(() => expect(posts(seen)).toHaveLength(1));
    expect(posts(seen)[0].conversation).toBe('conv_9');
  });

  it('keeps Send held and the retry offered while the grant is paused', async () => {
    const { wrapper } = gateway({ 'GET /v1/conversations/conv_9/items': () => refusal(403, 'grant_paused') });
    render(<ChatView bot="b" conversation="conv_9" />, { wrapper });
    write('next');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy());
    expect(sendButton().disabled).toBe(true);
  });

  it('sends a draft exactly as written, its leading spaces kept', async () => {
    const { wrapper, seen } = gateway({ 'POST /v1/responses': () => reply('ok') });
    render(<ChatView bot="b" />, { wrapper });
    write('    x = 1\n    y = 2\n');
    enter();
    await waitFor(() => expect(posts(seen)).toHaveLength(1));
    expect(posts(seen)[0].input).toBe('    x = 1\n    y = 2\n');
    write('   ');
    expect(sendButton().disabled).toBe(true);
  });

  it('starts over when the CrewProvider gets another client', async () => {
    const first = gateway({ 'POST /v1/responses': () => reply('first reply') });
    const second = gateway({});
    const view = render(<CrewProvider crew={first.crew}><ChatView bot="b" /></CrewProvider>);
    write('secret question');
    enter();
    await waitFor(() => expect(screen.getByText('first reply')).toBeTruthy());
    write('half written');

    view.rerender(<CrewProvider crew={second.crew}><ChatView bot="b" /></CrewProvider>);
    expect(screen.queryByText('secret question')).toBeNull();
    expect(screen.queryByText('first reply')).toBeNull();
    expect(box().value).toBe('');
  });
});

describe('ChatView, IME Enter', () => {
  afterEach(() => vi.useRealTimers());

  it('holds Japanese candidate Enter until 50 ms after compositionend', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    const { wrapper, seen } = gateway({ 'POST /v1/responses': () => reply('ok') });
    render(<ChatView bot="b" />, { wrapper });
    write('日本');
    fireEvent.compositionStart(box());
    fireEvent.compositionEnd(box(), { data: '日本' });
    expect(enter()).toBe(false); // No accidental newline after the candidate commit.
    expect(box().value).toBe('日本');
    expect(posts(seen)).toHaveLength(0);
    act(() => vi.advanceTimersByTime(49));
    enter();
    expect(box().value).toBe('日本');
    act(() => vi.advanceTimersByTime(1));
    enter();
    expect(box().value).toBe('');
    vi.useRealTimers();
    await waitFor(() => expect(posts(seen)).toHaveLength(1));
  });

  it('sends immediately after a Hangul commit', async () => {
    const { wrapper, seen } = gateway({ 'POST /v1/responses': () => reply('ok') });
    render(<ChatView bot="b" />, { wrapper });
    write('한글');
    fireEvent.compositionStart(box());
    fireEvent.compositionEnd(box(), { data: '한글' });
    enter();
    expect(box().value).toBe('');
    await waitFor(() => expect(posts(seen)).toHaveLength(1));
  });

  it.each([{ isComposing: true }, { keyCode: 229 }])('keeps native IME Enter for the browser: %j', async (native) => {
    const { wrapper, seen } = gateway({ 'POST /v1/responses': () => reply('ok') });
    render(<ChatView bot="b" />, { wrapper });
    write('candidate');
    expect(fireEvent.keyDown(box(), { key: 'Enter', ...native })).toBe(true);
    expect(box().value).toBe('candidate');
    expect(posts(seen)).toHaveLength(0);
    enter();
    await waitFor(() => expect(posts(seen)).toHaveLength(1));
  });

  it('keeps a new composition latched past the previous commit timer', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    const { wrapper, seen } = gateway({ 'POST /v1/responses': () => reply('ok') });
    render(<ChatView bot="b" />, { wrapper });
    write('日本');
    fireEvent.compositionStart(box());
    enter();
    expect(box().value).toBe('日本');
    fireEvent.compositionEnd(box(), { data: '日本' });
    act(() => vi.advanceTimersByTime(25));
    fireEvent.compositionStart(box());
    act(() => vi.advanceTimersByTime(25));
    enter();
    expect(box().value).toBe('日本');
    expect(posts(seen)).toHaveLength(0);
    fireEvent.compositionEnd(box(), { data: '日本' });
    act(() => vi.advanceTimersByTime(50));
    enter();
    expect(box().value).toBe('');
    vi.useRealTimers();
    await waitFor(() => expect(posts(seen)).toHaveLength(1));
  });

  it('clears the post-composition timer on unmount', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    const { wrapper } = gateway({ 'GET /v1/crew/bots': () => json(200, { object: 'list', data: [], has_more: false }) });
    const { unmount } = render(<ChatView bot="b" />, { wrapper });
    await act(async () => undefined);
    const before = vi.getTimerCount();
    fireEvent.compositionStart(box());
    fireEvent.compositionEnd(box(), { data: '日本' });
    expect(vi.getTimerCount()).toBe(before + 1);
    unmount();
    expect(vi.getTimerCount()).toBe(0);
  });
});
