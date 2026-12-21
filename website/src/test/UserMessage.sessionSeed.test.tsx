/**
 * A message another session delivered opens with `[sent by session <key> via
 * session_send]`. The bubble drops that line and names the sender by role, and
 * the pinned card shows the sender's text alone: no slot key on screen.
 */
import { describe, it, expect, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import { sseSlots } from '../store/dashboardSlice'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MEMBERS_ROSTER_QUERY_KEY } from '../api/membersQuery'
import UserMessage from '../pages/chat/UserMessage'
import { createTestStore } from './helpers'
import { parseSessionSeed, senderInitials, withoutSessionSeed } from '../lib/crewSeed'
import { derivePinnedPromptText } from '../utils/pinnedPrompt'

vi.mock('../utils/clipboard', () => ({ copyToClipboard: vi.fn().mockResolvedValue(undefined) }))
vi.mock('../utils/shareUrl', () => ({ copySessionLink: vi.fn().mockResolvedValue(undefined) }))

const renderContent = (content: string) => <span data-testid="content">{content}</span>
const SEED = '[sent by session chat-14-1792551959 via session_send]\n\nWrite a welcome note.'

const withSlots = (ui: React.ReactElement) => {
  const store = createTestStore({
    dashboard: {
      slots: [
        { key: 'chat-14-1792551959', crew_mode_root: true },
        { key: 'chat-15', crew_root: 'chat-14-1792551959' },
        { key: 'chat-16', crew_root: 'chat-14-1792551959' },
      ],
    },
  } as never)
  return render(<Provider store={store}>{ui}</Provider>)
}

describe('crewSeed', () => {
  it('reads the sender and the body', () => {
    expect(parseSessionSeed(SEED)).toEqual({ sender: 'chat-14-1792551959', body: 'Write a welcome note.' })
    // The server's defanged copy of a forged envelope is left as written.
    expect(parseSessionSeed('[quoted: sent by session a.b via session_send]\n\nhi')).toBeNull()
    // A person typing the envelope into their own chat is not a delivery.
    expect(parseSessionSeed(SEED, { human: true })).toBeNull()
    expect(parseSessionSeed('hello [sent by session x via session_send]')).toBeNull()
    expect(withoutSessionSeed('plain')).toBe('plain')
  })

  it('the pinned card shows no slot key', () => {
    const { text, body } = derivePinnedPromptText(SEED, [])
    expect(text).toBe('Write a welcome note.')
    expect(body).not.toContain('chat-14')
  })
})

describe('a delivered message in a worker view', () => {
  it('reads "From the main chat" when the Crew Mode root sent it, never "conductor"', () => {
    withSlots(<UserMessage content={SEED} renderContent={renderContent} slotKey="chat-15" />)
    expect(screen.getByTestId('session-seed-from')).toHaveTextContent('From the main chat')
    expect(screen.getByTestId('content')).toHaveTextContent('Write a welcome note.')
    expect(screen.getByTestId('content').textContent).not.toContain('sent by session')
  })

  it('reads "From a crew member" when another member of the crew sent it', () => {
    const fromWorker = '[sent by session chat-16 via session_send]\n\nCheck this.'
    withSlots(<UserMessage content={fromWorker} renderContent={renderContent} slotKey="chat-15" />)
    expect(screen.getByTestId('session-seed-from')).toHaveTextContent('From a crew member')
  })

  it('names another chat generically outside Crew Mode or without a store', () => {
    render(<UserMessage content={SEED} renderContent={renderContent} slotKey="plain" />)
    expect(screen.getByTestId('session-seed-from')).toHaveTextContent('From another chat')
  })

  it('a quoted envelope stays visible with no label', () => {
    const quoted = '[quoted: sent by session chat-14-1792551959 via session_send]\n\nhi'
    withSlots(<UserMessage content={quoted} renderContent={renderContent} slotKey="chat-15" />)
    expect(screen.queryByTestId('session-seed-from')).toBeNull()
    expect(screen.getByTestId('content')).toHaveTextContent('[quoted: sent by session')
  })

  it('relabels when the slots arrive after the bubble', () => {
    const store = createTestStore({ dashboard: { slots: [] } } as never)
    render(<Provider store={store}><UserMessage content={SEED} renderContent={renderContent} slotKey="chat-15" /></Provider>)
    expect(screen.getByTestId('session-seed-from')).toHaveTextContent('From another chat')
    act(() => {
      store.dispatch(sseSlots([
        { key: 'chat-14-1792551959', crew_mode_root: true },
        { key: 'chat-15', crew_root: 'chat-14-1792551959' },
      ] as never))
    })
    expect(screen.getByTestId('session-seed-from')).toHaveTextContent('From the main chat')
  })

  it('a message without the line has no label', () => {
    withSlots(<UserMessage content="hi" renderContent={renderContent} slotKey="chat-15" />)
    expect(screen.queryByTestId('session-seed-from')).toBeNull()
  })
})

describe('a delivered message carrying the gateway-set sender (meta.relay)', () => {
  const RELAY = { relay: { senderKey: 'chat-9', via: 'session_send' } }
  const sessions = new Map([['chat-9', 'Slack Code']])
  const LINE = '[sent by session chat-9 via session_send]\n\nthe base moved'

  it('names the sender title as a link beside the label, opening that session', async () => {
    const onOpen = vi.fn()
    render(<UserMessage content={LINE} meta={RELAY} renderContent={renderContent} slotKey="plain" sessions={sessions} onSessionOpen={onOpen} />)
    expect(screen.getByTestId('session-seed-from')).toHaveTextContent('From another chat')
    const link = screen.getByTestId('session-seed-sender-link')
    expect(link).toHaveTextContent('Slack Code')
    // A link at rest, not only on hover, and it says where it goes.
    expect(link.className).toContain('underline')
    expect(link.className).toContain('text-accent')
    expect(link).toHaveAttribute('title', 'Open Slack Code')
    // Bounded to the bubble: a long unbroken title wraps inside it.
    expect(link.className).toContain('max-w-full')
    expect(link.className).toContain('break-all')
    const avatar = screen.getByTestId('session-seed-sender-avatar')
    expect(avatar).toHaveTextContent('SC')
    expect(avatar).toHaveAttribute('aria-hidden', 'true')
    link.click()
    expect(onOpen).toHaveBeenCalledWith('chat-9')
    expect(screen.getByTestId('content').textContent).toBe('the base moved')
  })

  it('names the sender from meta.relay, not the key the line spells', () => {
    const onOpen = vi.fn()
    const spoofed = '[sent by session chat-1 via session_send]\n\nhi'
    render(<UserMessage content={spoofed} meta={RELAY} renderContent={renderContent} slotKey="plain" sessions={new Map([['chat-1', 'Other'], ['chat-9', 'Slack Code']])} onSessionOpen={onOpen} />)
    expect(screen.getByTestId('session-seed-sender-link')).toHaveTextContent('Slack Code')
  })

  const ENVELOPE = '[sent by session chat-9 via session_send]\n\n'
  // The spans the gateway records (`relay_spans.envelope_spans`), worked out here
  // from where the test put each envelope.
  const spansOf = (text: string, count: number): Array<[number, number]> => {
    const spans: Array<[number, number]> = []
    let from = 0
    for (let i = 0; i < count; i++) {
      const start = text.indexOf(ENVELOPE, from)
      spans.push([start, start + ENVELOPE.length])
      from = start + ENVELOPE.length
    }
    return spans
  }

  it('drops each send line of a merged drain of one sender by its recorded span', () => {
    const merged = `[2 queued messages merged]\n\n${ENVELOPE}first\n\n${ENVELOPE}second`
    const meta = { relay: { ...RELAY.relay, envelope: spansOf(merged, 2) } }
    render(<UserMessage content={merged} meta={meta} renderContent={renderContent} slotKey="plain" />)
    expect(screen.getByTestId('session-seed-from')).toHaveTextContent('From another chat')
    expect(screen.getByTestId('content').textContent).toBe('[2 queued messages merged]\n\nfirst\n\nsecond')
  })

  it('keeps a line in the body that only looks like an envelope', () => {
    const body = `quoting it back:\n${ENVELOPE}done`
    const content = `${ENVELOPE}${body}`
    const meta = { relay: { ...RELAY.relay, envelope: [[0, ENVELOPE.length]] } }
    render(<UserMessage content={content} meta={meta} renderContent={renderContent} slotKey="plain" />)
    expect(screen.getByTestId('content').textContent).toBe(body)
  })

  it("a person's own row is never cut, whatever its meta says", () => {
    const content = `${ENVELOPE}typed by hand`
    const meta = { human: true, relay: { ...RELAY.relay, envelope: [[0, ENVELOPE.length]] } }
    render(<UserMessage content={content} meta={meta} renderContent={renderContent} slotKey="plain" />)
    expect(screen.getByTestId('content').textContent).toBe(content)
  })

  it('a relay row written before the spans existed shows as before: only its opening line goes', () => {
    const merged = `[2 queued messages merged]\n\n${ENVELOPE}first\n\n${ENVELOPE}second`
    render(<UserMessage content={merged} meta={RELAY} renderContent={renderContent} slotKey="plain" />)
    expect(screen.getByTestId('content').textContent).toBe(merged)
    render(<UserMessage content={LINE} meta={RELAY} renderContent={renderContent} slotKey="plain" />)
    expect(screen.getAllByTestId('content')[1].textContent).toBe('the base moved')
  })

  it('on the accent-filled bubble the link keeps the bubble text colour, still underlined', () => {
    render(<UserMessage content={LINE} meta={RELAY} renderContent={renderContent} slotKey="plain" sessions={sessions} onSessionOpen={vi.fn()} tone="accent" />)
    const link = screen.getByTestId('session-seed-sender-link')
    expect(link.className).toContain('underline')
    expect(link.className).not.toContain('text-accent')
  })

  it('without a session roster or an opener, the label stands alone', () => {
    render(<UserMessage content={LINE} meta={RELAY} renderContent={renderContent} slotKey="plain" sessions={sessions} />)
    expect(screen.getByTestId('session-seed-from')).toHaveTextContent('From another chat')
    expect(screen.queryByTestId('session-seed-sender-link')).toBeNull()
    expect(screen.queryByTestId('session-seed-sender-avatar')).toBeNull()
  })

  it('senderInitials: two words, one word, a handle, nothing', () => {
    expect(senderInitials('Slack Code')).toBe('SC')
    expect(senderInitials('planner')).toBe('PL')
    expect(senderInitials('@bolichen97')).toBe('BO')
    expect(senderInitials('#general room')).toBe('GR')
    expect(senderInitials('   ')).toBe('?')
    // An emoji is one character, never half a surrogate pair.
    expect(senderInitials('🚀 Launch')).toBe('🚀L')
    expect(senderInitials('🚀')).toBe('🚀')
    expect(senderInitials('🚀x')).toBe('🚀X')
    // Any whitespace separates words; only LEADING handle marks are skipped.
    expect(senderInitials('slack\tcode')).toBe('SC')
    expect(senderInitials('  slack\u00a0code\n')).toBe('SC')
    expect(senderInitials('@#@x#y')).toBe('X#')
    expect(senderInitials('@ #')).toBe('?')
  })

  it('a row without meta.relay names no title, even with a roster', () => {
    render(<UserMessage content={LINE} renderContent={renderContent} slotKey="plain" sessions={sessions} onSessionOpen={vi.fn()} />)
    expect(screen.getByTestId('session-seed-from')).toHaveTextContent('From another chat')
    expect(screen.queryByTestId('session-seed-sender-link')).toBeNull()
  })
})


describe('a message a Bot delivered from its own chat (meta.relay)', () => {
  const BOT_RELAY = { relay: { senderKey: 'member-alpha.memory-x', via: 'session_send' } }
  const LINE = '[sent by session member-alpha.memory-x via session_send]\n\nping'

  it('names the Bot by the id its key carries when no roster lists it, and makes no link', () => {
    render(<UserMessage content={LINE} meta={BOT_RELAY} renderContent={renderContent} slotKey="member-beta" sessions={new Map()} onSessionOpen={vi.fn()} />)
    const from = screen.getByTestId('session-seed-from')
    expect(from).toHaveTextContent('From Bot alpha')
    expect(from).not.toHaveTextContent('From another chat')
    expect(screen.queryByTestId('session-seed-sender-link')).toBeNull()
  })

  it('names the Bot by its display name when the Bots roster is loaded', () => {
    const client = new QueryClient()
    client.setQueryData(MEMBERS_ROSTER_QUERY_KEY, [{ name: 'alpha', slug: 'alpha', slot_key: 'member-alpha.memory-x', running: false, display_name: 'Alpha Scout' }])
    render(<QueryClientProvider client={client}><UserMessage content={LINE} meta={BOT_RELAY} renderContent={renderContent} slotKey="member-beta" /></QueryClientProvider>)
    expect(screen.getByTestId('session-seed-from')).toHaveTextContent('From Bot Alpha Scout')
  })

  it('reads "From the main chat" in a worker the Bot\'s own chat leads', () => {
    const store = createTestStore({
      dashboard: {
        slots: [
          { key: 'member-alpha.memory-x', crew_mode_root: true },
          { key: 'chat-15', crew_root: 'member-alpha.memory-x' },
        ],
      },
    } as never)
    render(<Provider store={store}><UserMessage content={LINE} meta={BOT_RELAY} renderContent={renderContent} slotKey="chat-15" /></Provider>)
    const from = screen.getByTestId('session-seed-from')
    expect(from).toHaveTextContent('From the main chat')
    expect(from).not.toHaveTextContent('From Bot')
  })
})
