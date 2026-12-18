import { describe, expect, it } from 'vitest';
import type { ResponseStreamEvent } from '@aws/kiro-crew';

import { applyEvent, applyResponse, IDLE_TURN, itemView, type Turn } from '../src/index.js';
import { message, response } from './fake.js';

const run = (events: Partial<ResponseStreamEvent>[], from: Turn = IDLE_TURN) =>
  events.reduce((turn, e, i) => applyEvent(turn, { sequence_number: i, ...e } as ResponseStreamEvent), from);

const opening = [
  { type: 'response.created', response: response('resp_1', 'in_progress') },
  { type: 'response.in_progress', response: response('resp_1', 'in_progress') },
] as Partial<ResponseStreamEvent>[];

describe('applyEvent', () => {
  it('builds the reply from its deltas and ends on the final Response', () => {
    const streaming = run([
      ...opening,
      { type: 'response.output_item.added', output_index: 0, item: message('msg_1', '', 'in_progress') as never },
      { type: 'response.output_text.delta', item_id: 'msg_1', delta: 'Hel' },
      { type: 'response.output_text.delta', item_id: 'msg_1', delta: 'lo' },
    ]);
    expect(streaming.status).toBe('running');
    expect(streaming.responseId).toBe('resp_1');
    expect(streaming.conversationId).toBe('conv_1');
    expect(streaming.items).toEqual([{ kind: 'message', id: 'msg_1', role: 'assistant', text: 'Hello' }]);

    const ended = run([{ type: 'response.completed', response: response('resp_1', 'completed', [message('msg_1', 'Hello.')]) as never }], streaming);
    expect(ended.status).toBe('completed');
    expect(ended.items).toEqual([{ kind: 'message', id: 'msg_1', role: 'assistant', text: 'Hello.' }]);
    expect(ended.sequenceNumber).toBe(0);
  });

  it('reads a stopped turn from the Response inside response.incomplete', () => {
    const turn = run([...opening, { type: 'response.incomplete', response: response('resp_1', 'cancelled') as never }]);
    expect(turn.status).toBe('cancelled');
    expect(turn.items).toEqual([]);
  });

  it('keeps the streamed text when a failed turn is read back with no output', () => {
    const streamed = run([
      ...opening,
      { type: 'response.output_item.added', item: message('msg_1', '', 'in_progress') as never },
      { type: 'response.output_text.delta', item_id: 'msg_1', delta: 'partial' },
    ]);
    const failed = applyResponse(streamed, response('resp_1', 'failed', [], { error: { code: 'internal_error' } }) as never);
    expect(failed.status).toBe('failed');
    expect(failed.items).toEqual([{ kind: 'message', id: 'msg_1', role: 'assistant', text: 'partial' }]);
    // A cancelled turn read back with no output shows what the gateway kept: nothing.
    expect(applyResponse(streamed, response('resp_1', 'cancelled') as never).items).toEqual([]);
  });

  it('ends failed on an error event, with its code', () => {
    const turn = run([...opening, { type: 'error', code: 'internal_error', message: 'boom' }]);
    expect(turn.status).toBe('failed');
    expect(turn.error).toEqual({ code: 'internal_error', message: 'boom' });
  });

  it('waits for the owner on an approval item and runs again on the next output', () => {
    const waiting = run([
      ...opening,
      {
        type: 'response.output_item.added',
        item: { type: 'mcp_approval_request', id: 'apr_1', name: 'post_update', server_label: 'factory', approval_url: 'http://gw/a' } as never,
      },
    ]);
    expect(waiting.status).toBe('waiting_for_owner');
    expect(waiting.items).toEqual([
      { kind: 'approval', id: 'apr_1', name: 'post_update', server: 'factory', approvalUrl: 'http://gw/a' },
    ]);
    const again = run(
      [
        { type: 'response.output_item.added', item: message('msg_2', '', 'in_progress') as never },
        { type: 'response.output_text.delta', item_id: 'msg_2', delta: 'ok' },
      ],
      waiting,
    );
    expect(again.status).toBe('running');
  });

  it('marks an opened tool call running and a failed one failed', () => {
    const opened = run([
      ...opening,
      { type: 'response.output_item.added', item: { type: 'mcp_call', id: 'mcp_1', name: 'get_item', server_label: 'factory' } as never },
    ]);
    expect(opened.items).toEqual([{ kind: 'tool', id: 'mcp_1', name: 'get_item', server: 'factory', state: 'running' }]);
    const failed = run([{ type: 'response.mcp_call.failed', item_id: 'mcp_1' }], opened);
    expect(failed.items[0]).toMatchObject({ kind: 'tool', state: 'failed' });
  });

  it('keeps crew.notice events and skips event types it does not know', () => {
    const turn = run([
      ...opening,
      { type: 'crew.notice', level: 'warning', message: 'slow' },
      { type: 'crew.something_new' as never },
    ]);
    expect(turn.notices).toEqual([{ level: 'warning', message: 'slow' }]);
    expect(turn.status).toBe('running');
    expect(turn.sequenceNumber).toBe(3);
  });
});

describe('itemView', () => {
  it('marks assistant input text without marking output or mixed content', () => {
    const input = { ...message('m', 'example'), content: [{ type: 'input_text', text: 'example' }] };
    expect(itemView(input as never)).toEqual({ kind: 'message', id: 'm', role: 'assistant', text: 'example', input: true });
    expect(itemView(message('m', 'reply') as never)).not.toHaveProperty('input');
    expect(itemView({ ...input, content: [...input.content, { type: 'output_text', text: 'reply' }] } as never)).not.toHaveProperty('input');
    expect(itemView({ ...input, content: [] } as never)).not.toHaveProperty('input');
  });

  it('marks an incomplete message without marking a completed one', () => {
    expect(itemView(message('m', 'partial', 'incomplete') as never)).toEqual({
      kind: 'message', id: 'm', role: 'assistant', text: 'partial', incomplete: true,
    });
    expect(itemView(message('m', 'finished') as never)).not.toHaveProperty('incomplete');
  });

  it('shows history items and leaves reasoning out', () => {
    expect(itemView({ type: 'message', id: 'm', role: 'user', status: 'completed', content: [{ type: 'input_text', text: 'hi' }] } as never)).toEqual({
      kind: 'message',
      id: 'm',
      role: 'user',
      text: 'hi',
      input: true,
    });
    expect(itemView({ type: 'mcp_call', id: 'c', name: 'x', server_label: 's', error: 'no' } as never)).toMatchObject({ state: 'failed' });
    expect(itemView({ type: 'mcp_call', id: 'c', name: 'x', server_label: 's', error: null } as never)).toMatchObject({ state: 'done' });
    expect(itemView({ type: 'reasoning', id: 'r' } as never)).toBeUndefined();
  });
});
