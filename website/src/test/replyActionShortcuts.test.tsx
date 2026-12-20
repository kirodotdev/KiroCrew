import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook } from '@testing-library/react'
import { useKeyboardShortcuts } from '../hooks/useKeyboardShortcuts'
import {
  DEFAULT_PANEL_TOGGLE_BINDINGS,
  PANEL_TOGGLE_IDS,
  PANEL_TOGGLE_SHORTCUTS_KEY,
  REPLY_ACTION_EVENT,
  requestReplyAction,
  type ReplyAction,
  type ReplyActionRequest,
} from '../lib/panelToggleShortcuts'
import { isLatestFinishedReply, useReplyActionShortcut } from '../pages/chat/replyActionShortcut'
import type { ChatMessage } from '../types'
import { renderedCopyChips } from '../components/markdown/InlineCode'
import { renderHookWithProviders, createTestStore } from './helpers'

/* The reply shortcuts (#56008): four Settings > Shortcuts rows that run the
   main chat's latest reply's Quote, Copy as Markdown, Copy as rich text and its
   inline copy chips. Both halves run: the page keydown handler asks, the reply
   answers. Ctrl is the primary modifier in this environment, as in the other
   panel-toggle tests. */

const IDS = ['quote-last-reply', 'copy-last-reply-markdown', 'copy-last-reply-rich', 'copy-last-reply-command'] as const

beforeEach(() => localStorage.clear())

describe('reply shortcut ids', () => {
  it('ship unbound and sort before terminal-clear', () => {
    for (const id of IDS) expect(DEFAULT_PANEL_TOGGLE_BINDINGS[id]).toBeNull()
    expect(PANEL_TOGGLE_IDS[PANEL_TOGGLE_IDS.length - 1]).toBe('terminal-clear')
  })
})

describe('keydown handler', () => {
  const seen: ReplyAction[] = []
  const take = (e: Event) => { seen.push((e as CustomEvent<ReplyActionRequest>).detail.action); e.preventDefault() }
  afterEach(() => { window.removeEventListener(REPLY_ACTION_EVENT, take); seen.length = 0 })

  const bind = () => localStorage.setItem(PANEL_TOGGLE_SHORTCUTS_KEY, JSON.stringify(
    Object.fromEntries(IDS.map((id, i) => [id, { key: String(i + 1), mod: true, shift: true }])),
  ))
  const setup = () => renderHookWithProviders(() => useKeyboardShortcuts({ onToggleShortcutsModal: vi.fn(), onNewChat: vi.fn() }), { store: createTestStore() })
  const press = (digit: string, target: EventTarget = document) =>
    !target.dispatchEvent(new KeyboardEvent('keydown', { key: digit, code: `Digit${digit}`, ctrlKey: true, shiftKey: true, cancelable: true, bubbles: true }))

  it('asks the latest reply for the bound action and claims the key it answers', () => {
    bind()
    window.addEventListener(REPLY_ACTION_EVENT, take)
    setup()
    for (const digit of ['1', '2', '3', '4']) expect(press(digit)).toBe(true)
    expect(seen).toEqual(['quote', 'copy-markdown', 'copy-rich', 'copy-command'])
  })

  it('asks but leaves the key alone when no reply claims it', () => {
    bind()
    const asked: ReplyAction[] = []
    const listen = (e: Event) => asked.push((e as CustomEvent<ReplyActionRequest>).detail.action)
    window.addEventListener(REPLY_ACTION_EVENT, listen)
    try {
      setup()
      expect(press('2')).toBe(false)
      expect(asked).toEqual(['copy-markdown'])
    } finally {
      window.removeEventListener(REPLY_ACTION_EVENT, listen)
    }
  })

  it('does nothing while unbound', () => {
    window.addEventListener(REPLY_ACTION_EVENT, take)
    setup()
    expect(press('2')).toBe(false)
    expect(seen).toEqual([])
  })

  it('yields to a terminal', () => {
    bind()
    window.addEventListener(REPLY_ACTION_EVENT, take)
    setup()
    const term = document.createElement('div')
    term.className = 'xterm'
    const input = document.createElement('textarea')
    term.appendChild(input)
    document.body.appendChild(term)
    try {
      expect(press('2', input)).toBe(false)
      expect(seen).toEqual([])
    } finally {
      term.remove()
    }
  })
})

describe('reply answer', () => {
  const made: HTMLElement[] = []
  afterEach(() => { for (const el of made.splice(0)) el.remove() })

  /** A reply's content with `chips` inline copy chips. */
  function reply(chips = 0) {
    const root = document.createElement('div')
    const content = document.createElement('div')
    const clicked: number[] = []
    for (let i = 0; i < chips; i++) {
      const chip = document.createElement('code')
      chip.setAttribute('data-chip-action', 'copy')
      renderedCopyChips.add(chip)
      chip.addEventListener('click', () => clicked.push(i))
      content.appendChild(chip)
    }
    root.appendChild(content)
    document.body.appendChild(root)
    made.push(root)
    return { content: { current: content }, clicked }
  }

  function answer(row: ReturnType<typeof reply>, offersQuote = true, isLatest = () => true) {
    const quote = offersQuote ? vi.fn() : undefined
    const copy = vi.fn<(format: 'markdown' | 'rich') => void>()
    renderHook(() => useReplyActionShortcut(true, row.content, 'text', { isLatest, quote, copy }))
    return { quote, copy }
  }

  it('runs Quote and both copies', () => {
    const { quote, copy } = answer(reply())
    expect(requestReplyAction('quote', false)).toBe(true)
    expect(requestReplyAction('copy-markdown', false)).toBe(true)
    expect(requestReplyAction('copy-rich', false)).toBe(true)
    expect(quote).toHaveBeenCalledTimes(1)
    expect(copy.mock.calls).toEqual([['markdown'], ['rich']])
  })

  it('presses the copy chips in turn and starts over after the last', () => {
    const row = reply(2)
    answer(row)
    for (let i = 0; i < 3; i++) expect(requestReplyAction('copy-command', false)).toBe(true)
    expect(row.clicked).toEqual([0, 1, 0])
  })

  it('skips a copy chip inside a closed section', () => {
    const row = reply(2)
    const details = document.createElement('details')
    const hidden = row.content.current.lastElementChild!
    details.appendChild(hidden)
    row.content.current.appendChild(details)
    answer(row)
    expect(requestReplyAction('copy-command', false)).toBe(true)
    expect(requestReplyAction('copy-command', false)).toBe(true)
    expect(row.clicked).toEqual([0, 0])
  })

  it('skips a chip inside an open section nested in a closed one, and keeps one in its summary', () => {
    const row = reply(3)
    const [, nested, inSummary] = [...row.content.current.children] as HTMLElement[]
    const outer = document.createElement('details')
    const summary = document.createElement('summary')
    summary.appendChild(inSummary)
    const inner = document.createElement('details')
    inner.open = true
    inner.appendChild(nested)
    outer.append(summary, inner)
    row.content.current.appendChild(outer)
    answer(row)
    for (let i = 0; i < 3; i++) expect(requestReplyAction('copy-command', false)).toBe(true)
    expect(row.clicked).toEqual([0, 2, 0])
  })

  it('skips an element the reply text marked as a copy chip', () => {
    const row = reply(1)
    const forged = document.createElement('span')
    forged.setAttribute('data-chip-action', 'copy')
    const forgedClicks: number[] = []
    forged.addEventListener('click', () => forgedClicks.push(1))
    row.content.current.appendChild(forged)
    answer(row)
    expect(requestReplyAction('copy-command', false)).toBe(true)
    expect(requestReplyAction('copy-command', false)).toBe(true)
    expect(row.clicked).toEqual([0, 0])
    expect(forgedClicks).toEqual([])
  })

  it('does not claim what the reply cannot do', () => {
    const { copy } = answer(reply(0), false)
    expect(requestReplyAction('quote', false)).toBe(false)
    expect(requestReplyAction('copy-command', false)).toBe(false)
    expect(copy).not.toHaveBeenCalled()
  })

  it('claims a held key but runs it once', () => {
    const { copy } = answer(reply())
    expect(requestReplyAction('copy-markdown', false)).toBe(true)
    expect(requestReplyAction('copy-markdown', true)).toBe(true)
    expect(copy).toHaveBeenCalledTimes(1)
  })

  it('answers only while its host says it is the latest reply', () => {
    const older = answer(reply(), true, () => false)
    const newer = answer(reply())
    expect(requestReplyAction('copy-markdown', false)).toBe(true)
    expect(older.copy).not.toHaveBeenCalled()
    expect(newer.copy).toHaveBeenCalledTimes(1)
  })

  it('does not answer while it is not answering', () => {
    const row = reply()
    const copy = vi.fn()
    renderHook(() => useReplyActionShortcut(false, row.content, 'text', { isLatest: () => true, copy }))
    expect(requestReplyAction('copy-markdown', false)).toBe(false)
    expect(copy).not.toHaveBeenCalled()
  })
})

describe('the latest finished reply', () => {
  const user = (ts: string): ChatMessage => ({ role: 'user', content: 'go', ts }) as ChatMessage
  const said = (ts: string): ChatMessage => ({ role: 'assistant', content: 'done', ts }) as ChatMessage
  const streaming = { role: 'streaming', content: 'typing' } as ChatMessage

  it('is the newest reply once its turn is over', () => {
    expect(isLatestFinishedReply([user('1'), said('2')], false, '2')).toBe(true)
    expect(isLatestFinishedReply([user('1'), said('2'), user('3'), said('4')], false, '2')).toBe(false)
  })

  it('is none while a newer reply streams, so the older one does not answer', () => {
    expect(isLatestFinishedReply([user('1'), said('2'), user('3'), streaming], true, '2')).toBe(false)
  })

  it('is none while the newest reply\'s turn goes on', () => {
    expect(isLatestFinishedReply([user('1'), said('2'), user('3'), said('4')], true, '4')).toBe(false)
    expect(isLatestFinishedReply([user('1'), said('2'), user('3'), said('4')], true, '2')).toBe(false)
  })

  it('is never a reply with no time', () => {
    expect(isLatestFinishedReply([user('1'), said('2')], false, undefined)).toBe(false)
  })
})
