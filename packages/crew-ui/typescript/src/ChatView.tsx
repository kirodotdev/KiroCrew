import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from 'react';

import { useCrew } from './CrewProvider.js';
import { CrewApiError } from '@aws/kiro-crew';

import { initialOf } from './initial.js';
import { httpUrl } from './links.js';
import { useBots, useConversationItems } from './reads.js';
import { ENDED, itemView, type Turn, type TurnItem } from './turn.js';
import { useResponseStream } from './useResponseStream.js';

export interface ChatViewLabels {
  input: string;
  placeholder: string;
  send: string;
  stop: string;
  you: string;
  /** The name over saved replies and replies whose Bot name is not known. */
  bot: string;
  loadingHistory: string;
  historyFailed: string;
  /** The grant may continue the conversation but not read it (no `conversations:read`). */
  historyRefused: string;
  retry: string;
  tool: Record<'running' | 'done' | 'failed', string>;
  /** A tool call that waits for the owner to answer it in Kiro Crew. */
  approval: (tool: string) => string;
  openApproval: string;
  failed: (error: Turn['error']) => string;
  incomplete: string;
  cancelled: string;
  /** Shown in a new conversation before the first message, with the Bot's name. */
  empty?: (bot: string) => string;
}

export const CHAT_VIEW_LABELS: ChatViewLabels & Required<Pick<ChatViewLabels, 'empty'>> = {
  input: 'Message',
  placeholder: 'Write a message',
  send: 'Send',
  stop: 'Stop',
  you: 'You',
  bot: 'Bot',
  loadingHistory: 'Loading the conversation…',
  historyFailed: 'Could not load the conversation.',
  historyRefused: 'This app may not show the earlier messages of this conversation.',
  retry: 'Try again',
  tool: { running: 'running', done: 'done', failed: 'failed' },
  approval: (tool) => `Waiting for the owner to approve ${tool}`,
  openApproval: 'Open in Kiro Crew',
  failed: (error) => `The turn failed: ${error?.message || error?.code || 'no reason given'}`,
  // It also sits under older turns, so it says what happened rather than what to do.
  incomplete: 'The turn stopped before it was done.',
  cancelled: 'Stopped.',
  empty: (bot) => `Ask ${bot} anything.`,
};

export interface ChatViewProps {
  /** The Bot to talk to: its id from `useBots()` or `BotPicker`. */
  bot: string;
  /**
   * A conversation to show and continue, read when the view mounts: give ChatView a new
   * `key` to open another. Without one, the first turn starts a new conversation.
   */
  conversation?: string;
  /** Draws one message's text. Default: plain text with its whitespace kept. */
  renderText?: (text: string) => ReactNode;
  /** Called with the conversation id once the gateway names it, for example to mount `ApprovalNotice`. */
  onConversation?: (conversationId: string) => void;
  labels?: Partial<Omit<ChatViewLabels, 'tool'>> & { tool?: Partial<ChatViewLabels['tool']> };
}

// WebKit can send the candidate-confirming Enter after compositionend.
const POST_COMPOSITION_MS = 50;
// Hangul has no candidate-confirming Enter, so it needs no post-composition window.
const HANGUL = /[\uAC00-\uD7A3\u1100-\u11FF\u3130-\u318F]$/;

const plain = (text: string) => <span className="kcui-text">{text}</span>;

const SEND_ICON = (
  <svg viewBox="0 0 20 20" aria-hidden="true" focusable="false">
    <path d="M10 16V4M5 9l5-5 5 5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);
const STOP_ICON = (
  <svg viewBox="0 0 20 20" aria-hidden="true" focusable="false">
    <rect x="5" y="5" width="10" height="10" rx="2" fill="currentColor" />
  </svg>
);

type LogItem = TurnItem | { kind: 'line'; id: string; tone: 'problem' | 'warn' | 'muted'; text: string };

function Item({ item, text, renderText, showIncomplete = item.kind === 'message' && item.role === 'assistant' && item.incomplete }: {
  item: LogItem; text: ChatViewLabels; renderText: (t: string) => ReactNode; showIncomplete?: boolean;
}) {
  if (item.kind === 'line') {
    return <div className={`kcui-line kcui-${item.tone}`} role={item.tone === 'problem' ? 'alert' : undefined}>{item.text}</div>;
  }
  if (item.kind === 'message') {
    if (item.role !== 'user' && (item.role !== 'assistant' || item.input)) return null;
    const mine = item.role === 'user';
    return (
      <div className={`kcui-message kcui-message--${mine ? 'user' : 'bot'}`}>
        <span className="kcui-message__who">
          {!mine && <span className="kcui-avatar" aria-hidden="true">{initialOf(text.bot)}</span>}
          {mine ? text.you : text.bot}
        </span>
        <div className="kcui-message__body">{renderText(item.text)}</div>
        {showIncomplete && <div className="kcui-line kcui-warn">{text.incomplete}</div>}
      </div>
    );
  }
  if (item.kind === 'tool') {
    return (
      <div className={`kcui-tool kcui-tool--${item.state}`}>
        <span className="kcui-tool__name">{item.name}</span>
        <span className="kcui-tool__state">{text.tool[item.state]}</span>
      </div>
    );
  }
  const href = httpUrl(item.approvalUrl);
  return (
    <div className="kcui-tool kcui-tool--approval">
      <span>{text.approval(item.name)}</span>
      {href && <a className="kcui-link" href={href} target="_blank" rel="noreferrer">{text.openApproval}</a>}
    </div>
  );
}

function History({ conversation, text, renderText, onLoaded }: {
  conversation: string;
  text: ChatViewLabels;
  renderText: (t: string) => ReactNode;
  onLoaded: () => void;
}) {
  const items = useConversationItems(conversation);
  // A refusal does not change by asking again, and no history means no turn shows twice.
  const refused = !items.data && items.error instanceof CrewApiError && items.error.code === 'insufficient_scope';
  const loaded = items.data !== undefined || refused;
  useEffect(() => {
    if (loaded) onLoaded();
  }, [loaded, onLoaded]);
  if (refused) return <div className="kcui-line kcui-muted">{text.historyRefused}</div>;
  if (items.error && !items.data) {
    return (
      <div className="kcui-line kcui-problem" role="alert">
        {text.historyFailed} <button type="button" className="kcui-button" onClick={items.refresh}>{text.retry}</button>
      </div>
    );
  }
  if (!items.data) return <div className="kcui-line kcui-muted" role="status">{text.loadingHistory}</div>;
  const views = items.data.map(itemView);
  const incomplete = new Set<string>();
  let hasAssistant = false;
  // A user message starts a turn; only fall back to it when that turn has no reply.
  for (let i = views.length - 1; i >= 0; i--) {
    const view = views[i];
    if (view?.kind !== 'message' || (view.role === 'assistant' && view.input)) continue;
    if (view.role === 'assistant') {
      hasAssistant = true;
      if (view.incomplete) incomplete.add(view.id);
    } else if (view.role === 'user') {
      if (view.incomplete && !hasAssistant) incomplete.add(view.id);
      hasAssistant = false;
    }
  }
  return (
    <>
      {views.map((view) => view && <Item key={view.id} item={view} text={text} renderText={renderText} showIncomplete={incomplete.has(view.id)} />)}
    </>
  );
}

/**
 * A conversation with one Bot: its history, the running turn as it streams, each tool call
 * by name and state when the gateway reports one, and a box to write in. Today the
 * gateway's `/v1/responses` stream carries the reply text and the turn's end, not its tool
 * calls, so tool rows show only when a gateway sends them. Enter sends, Shift+Enter starts a new line, and
 * Stop stops the running turn. Send waits until the last turn has ended and its send has
 * settled. Once the gateway names the conversation, later turns continue it.
 *
 * A new reply carries the Bot's name from `useBots()`, or `labels.bot` while no name is known.
 * Saved replies use `labels.bot`, since the gateway does not say which Bot wrote them.
 * Send waits until the history of `conversation` has loaded, so no turn shows twice. A new
 * CrewProvider client starts a new conversation unless the app passes another conversation id with it.
 * Give ChatView a new `key` to start over with another Bot or conversation.
 */
export function ChatView(props: ChatViewProps) {
  const crew = useCrew();
  // What the last COMMITTED render showed. It changes only in a layout effect, so a render
  // React discards (a transition that suspends) cannot carry one client's conversation
  // id over to another client.
  const committed = useRef({ crew, conversation: props.conversation, opened: props.conversation });
  const last = committed.current;
  let opened = last.opened;
  if (last.crew !== crew) opened = props.conversation === last.conversation ? undefined : props.conversation;
  useIsoLayoutEffect(() => {
    committed.current = { crew, conversation: props.conversation, opened };
  });
  return <ChatSession key={clientKey(crew)} {...props} conversation={opened} />;
}

const useIsoLayoutEffect = typeof window === 'undefined' ? useEffect : useLayoutEffect;

// One number per client object, so a new client remounts the session with empty state.
const clientKeys = new WeakMap<object, number>();
let lastClientKey = 0;
function clientKey(crew: object): number {
  let key = clientKeys.get(crew);
  if (key === undefined) clientKeys.set(crew, (key = ++lastClientKey));
  return key;
}

function ChatSession({ bot, conversation, renderText = plain, onConversation, labels }: ChatViewProps) {
  const bots = useBots();
  const botName = bots.data?.find((b) => b.id === bot)?.name || labels?.bot || CHAT_VIEW_LABELS.bot;
  const text = {
    ...CHAT_VIEW_LABELS, ...labels, bot: botName, empty: labels?.empty ?? CHAT_VIEW_LABELS.empty,
    tool: { ...CHAT_VIEW_LABELS.tool, ...labels?.tool },
  };
  const [opened] = useState(conversation);
  const [historyLoaded, setHistoryLoaded] = useState(!opened);
  const markLoaded = useCallback(() => setHistoryLoaded(true), []);
  const { turn, send, cancel } = useResponseStream();
  const [draft, setDraft] = useState('');
  const [settling, setSettling] = useState(false);
  // Turns of this view before the current one, with what the user wrote for each.
  const [log, setLog] = useState<LogItem[]>([]);
  const [continued, setContinued] = useState(conversation);
  const sent = useRef(0);
  const inputId = useId();
  const composing = useRef(false);
  const compositionTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(compositionTimer.current), []);
  const announce = useRef(onConversation);
  announce.current = onConversation;

  useEffect(() => {
    if (!turn.conversationId) return;
    setContinued(turn.conversationId);
    announce.current?.(turn.conversationId);
  }, [turn.conversationId]);

  const running = turn.status !== 'idle' && !ENDED.has(turn.status);
  const blocked = running || settling || !historyLoaded;

  // A tool still running when its turn ended did not finish unless the turn completed.
  const current: LogItem[] = turn.items.map((item) =>
    item.kind === 'tool' && item.state === 'running' && ENDED.has(turn.status)
      ? { ...item, state: turn.status === 'completed' ? 'done' : 'failed' }
      : item.kind === 'message' && turn.status !== 'incomplete'
        ? { ...item, incomplete: undefined }
        : item,
  );
  turn.notices.forEach((notice, i) => current.push({
    kind: 'line', id: `kcui-notice-${sent.current}-${i}`, tone: notice.level === 'warning' ? 'warn' : 'muted', text: notice.message,
  }));
  const endingId = `kcui-ending-${sent.current}`;
  if (turn.status === 'failed') current.push({ kind: 'line', id: endingId, tone: 'problem', text: text.failed(turn.error) });
  else if (turn.status === 'incomplete' && !turn.items.some((item) => item.kind === 'message' && item.role === 'assistant' && item.incomplete)) {
    current.push({ kind: 'line', id: endingId, tone: 'warn', text: text.incomplete });
  }
  else if (turn.status === 'cancelled') current.push({ kind: 'line', id: endingId, tone: 'muted', text: text.cancelled });

  const submit = () => {
    // Blank drafts are not sent; any other draft is sent exactly as written.
    const input = draft;
    if (!input.trim() || blocked) return;
    const n = ++sent.current;
    setLog((l) => [...l, ...current, { kind: 'message', id: `kcui-sent-${n}`, role: 'user', text: input }]);
    setDraft('');
    setSettling(true);
    send({ model: bot, input, conversation: continued })
      .catch(() => undefined)
      .finally(() => setSettling(false));
  };
  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    submit();
  };
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      if (event.nativeEvent.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      if (!composing.current) submit();
    }
  };

  return (
    <div className="kcui-root kcui-chat">
      <div className="kcui-chat__log">
        {!opened && log.length === 0 && turn.status === 'idle' && (bots.data !== undefined || bots.error !== undefined) && (
          <div className="kcui-chat__empty">
            <span className="kcui-chat__avatar" aria-hidden="true">{initialOf(botName)}</span>
            <span className="kcui-chat__empty-name">{botName}</span>
            <span className="kcui-muted">{text.empty(botName)}</span>
          </div>
        )}
        {opened && <History conversation={opened} text={{ ...text, bot: labels?.bot || CHAT_VIEW_LABELS.bot }} renderText={renderText} onLoaded={markLoaded} />}
        {log.map((item) => <Item key={item.id} item={item} text={text} renderText={renderText} />)}
        <div className="kcui-chat__turn" aria-live="polite" aria-busy={running}>
          {current.map((item) => <Item key={item.id} item={item} text={text} renderText={renderText} />)}
        </div>
      </div>
      <form className="kcui-chat__composer" onSubmit={onSubmit}>
        <label className="kcui-visually-hidden" htmlFor={inputId}>{text.input}</label>
        <textarea
          id={inputId}
          className="kcui-input"
          rows={2}
          value={draft}
          placeholder={text.placeholder}
          onChange={(e) => setDraft(e.target.value)}
          onCompositionStart={() => {
            clearTimeout(compositionTimer.current);
            composing.current = true;
          }}
          onCompositionEnd={(event) => {
            clearTimeout(compositionTimer.current);
            composing.current = !HANGUL.test(event.data);
            if (composing.current) {
              compositionTimer.current = setTimeout(() => { composing.current = false; }, POST_COMPOSITION_MS);
            }
          }}
          onKeyDown={onKeyDown}
        />
        {running && (
          <button type="button" className="kcui-button kcui-button--icon kcui-chat__stop" title={text.stop} onClick={() => void cancel()}>
            {STOP_ICON}<span className="kcui-visually-hidden">{text.stop}</span>
          </button>
        )}
        <button type="submit" className="kcui-button kcui-button--primary kcui-button--icon kcui-chat__send" title={text.send} disabled={blocked || !draft.trim()}>
          {SEND_ICON}<span className="kcui-visually-hidden">{text.send}</span>
        </button>
      </form>
    </div>
  );
}
