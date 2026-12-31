import type { ConversationItem, OutputItem, Response, ResponseStreamEvent } from '@aws/kiro-crew';

/**
 * One thing a turn shows. Reasoning items are left out.
 *
 * - `message`: text from the Bot (or, in a conversation's history, from the user).
 * - `tool`: one tool call, shown by name and state; its arguments and output are not shown.
 * - `approval`: a tool call that waits for the owner. The app cannot answer it; the owner
 *   answers it in Kiro Crew, at `approvalUrl` when the gateway gives one.
 */
export type TurnItem =
  | { kind: 'message'; id: string; role: 'user' | 'assistant' | 'developer' | 'system'; text: string; incomplete?: true; input?: true }
  | { kind: 'tool'; id: string; name: string; server: string | undefined; state: 'running' | 'done' | 'failed' }
  | { kind: 'approval'; id: string; name: string; server: string; approvalUrl: string | undefined };

/**
 * Where a turn stands.
 *
 * - `sending`: the request is out and no event has come back yet.
 * - `running`: events are coming in.
 * - `waiting_for_owner`: the stream says the turn waits for the owner to answer an
 *   approval (an `mcp_approval_request` item, or a `requires_action` Response). The
 *   gateway's stream carries neither today; `usePendingApprovals` lists the approvals.
 * - `reconnecting`: the stream closed before the turn ended; the hook reads the turn until it does.
 * - `completed`, `failed`, `incomplete`, `cancelled`: the turn ended.
 */
export type TurnStatus =
  | 'idle'
  | 'sending'
  | 'running'
  | 'waiting_for_owner'
  | 'reconnecting'
  | 'completed'
  | 'failed'
  | 'incomplete'
  | 'cancelled';

export interface Turn {
  status: TurnStatus;
  responseId: string | undefined;
  conversationId: string | undefined;
  items: TurnItem[];
  /** The error the turn or its request ended with. */
  error: { code?: string; message?: string } | undefined;
  /** `crew.notice` events, in order. */
  notices: { level: 'info' | 'warning'; message: string }[];
  /** The last event read, for resuming. */
  sequenceNumber: number | undefined;
}

export const IDLE_TURN: Turn = {
  status: 'idle',
  responseId: undefined,
  conversationId: undefined,
  items: [],
  error: undefined,
  notices: [],
  sequenceNumber: undefined,
};

export const ENDED: ReadonlySet<TurnStatus> = new Set(['completed', 'failed', 'incomplete', 'cancelled']);

/** The view of one output or conversation item, or undefined for an item the kit does not show. */
export function itemView(item: OutputItem | ConversationItem): TurnItem | undefined {
  switch (item.type) {
    case 'message': {
      const text = item.content.map((part) => ('text' in part ? part.text : '')).join('');
      return {
        kind: 'message', id: item.id, role: item.role, text,
        ...(item.status === 'incomplete' ? { incomplete: true as const } : {}),
        ...(item.content.length > 0 && item.content.every((part) => part.type === 'input_text') ? { input: true as const } : {}),
      };
    }
    case 'function_call':
      return {
        kind: 'tool',
        id: item.id,
        name: item.name,
        server: undefined,
        state: item.status === 'completed' ? 'done' : 'running',
      };
    case 'mcp_call':
      return {
        kind: 'tool',
        id: item.id,
        name: item.name,
        server: item.server_label,
        // The item carries no state: a listed call has ended. The stream marks a call it
        // has just opened running (applyEvent).
        state: item.error ? 'failed' : 'done',
      };
    case 'mcp_approval_request':
      return { kind: 'approval', id: item.id, name: item.name, server: item.server_label, approvalUrl: item.approval_url };
    default:
      return undefined;
  }
}

function views(items: ReadonlyArray<OutputItem | ConversationItem>): TurnItem[] {
  return items.map(itemView).filter((v): v is TurnItem => v !== undefined);
}

function upsert(items: TurnItem[], next: TurnItem): TurnItem[] {
  const at = items.findIndex((i) => i.id === next.id);
  if (at < 0) return [...items, next];
  const copy = items.slice();
  copy[at] = next;
  return copy;
}

function patch(items: TurnItem[], id: string | undefined, change: (item: TurnItem) => TurnItem): TurnItem[] {
  return items.map((item) => (item.id === id ? change(item) : item));
}

const STATUS_OF: Partial<Record<Response['status'], TurnStatus>> = {
  queued: 'running',
  in_progress: 'running',
  requires_action: 'waiting_for_owner',
  completed: 'completed',
  failed: 'failed',
  incomplete: 'incomplete',
  cancelled: 'cancelled',
};

/**
 * The turn a whole `Response` describes. Its output replaces what the stream built, so
 * a turn read back after a dropped stream shows what the turn really produced.
 */
export function applyResponse(turn: Turn, response: Response): Turn {
  const status = STATUS_OF[response.status] ?? turn.status;
  return {
    ...turn,
    status,
    responseId: response.id,
    conversationId: response.conversation?.id ?? turn.conversationId,
    // A failed turn whose record kept no output keeps the text its stream already showed.
    items:
      response.output.length > 0 || (ENDED.has(status) && status !== 'failed') ? views(response.output) : turn.items,
    error: response.error ?? (status === 'incomplete' && response.incomplete_details?.reason
      ? { code: response.incomplete_details.reason }
      : turn.error),
  };
}

/** The turn after one stream event. Events the kit does not know are skipped. */
export function applyEvent(turn: Turn, event: ResponseStreamEvent): Turn {
  const next: Turn = { ...turn, sequenceNumber: event.sequence_number ?? turn.sequenceNumber };
  switch (event.type) {
    case 'response.created':
    case 'response.queued':
    case 'response.in_progress':
    case 'response.completed':
    case 'response.failed':
    case 'response.incomplete':
      return event.response ? applyResponse(next, event.response) : next;
    case 'response.output_item.added':
    case 'response.output_item.done': {
      let view = event.item && itemView(event.item);
      if (!view) return next;
      if (view.kind === 'tool' && event.type === 'response.output_item.added' && event.item?.type === 'mcp_call') {
        view = { ...view, state: 'running' };
      }
      // A new item after an approval means the owner answered it and the turn goes on.
      const status = view.kind === 'approval' ? 'waiting_for_owner' : next.status === 'waiting_for_owner' ? 'running' : next.status;
      return { ...next, status, items: upsert(next.items, view) };
    }
    case 'response.output_text.delta':
      return {
        ...next,
        status: next.status === 'waiting_for_owner' ? 'running' : next.status,
        items: patch(next.items, event.item_id, (item) =>
          item.kind === 'message' ? { ...item, text: item.text + (event.delta ?? '') } : item,
        ),
      };
    case 'response.output_text.done':
      return {
        ...next,
        items: patch(next.items, event.item_id, (item) =>
          item.kind === 'message' && event.text !== undefined ? { ...item, text: event.text } : item,
        ),
      };
    case 'response.mcp_call.completed':
    case 'response.mcp_call.failed': {
      const state = event.type === 'response.mcp_call.failed' ? 'failed' : 'done';
      return {
        ...next,
        items: patch(next.items, event.item_id, (item) => (item.kind === 'tool' ? { ...item, state } : item)),
      };
    }
    case 'error':
      return { ...next, status: 'failed', error: { code: event.code, message: event.message } };
    case 'crew.notice':
      return event.message
        ? { ...next, notices: [...next.notices, { level: event.level ?? 'info', message: event.message }] }
        : next;
    default:
      return next;
  }
}
