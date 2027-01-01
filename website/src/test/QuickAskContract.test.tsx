import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import '../i18n/all'

import BrowserLiveCard from '../pages/chat/BrowserLiveCard'
import { browserLiveStore } from '../hooks/useBrowserLive'
import { readRecording } from '../hooks/useBrowserLive.replay'
import { askUi } from '../pages/chat/quickAsk/askUi'
import { QuickAskLapsedRow } from '../pages/chat/quickAsk/QuickAskLapsedRow'
import { readQuickAsk } from '../pages/chat/quickAsk/types'
import contract from './fixtures/quickAskContract.json'

/**
 * The card's half of the quick-ask wire contract. The gateway's half
 * (test/test_browser_quick_ask_contract.py) proves it publishes these asks
 * exactly and takes these answer bodies; this proves the card reads every
 * ask whole, posts exactly these bodies, and reads the replay person event.
 */

type Kind = keyof typeof contract.asks
const S = contract.session_key
const wire = (kind: Kind) => contract.asks[kind].wire
const body = (name: string) => contract.answers.find(a => a.name === name)!.body

type Writes = NonNullable<Parameters<typeof browserLiveStore.__setWritesForTests>[0]>
let writes: Writes & { answer: ReturnType<typeof vi.fn> }
let restore: ReturnType<typeof browserLiveStore.__setWritesForTests>

class FakeIO {
  observe() {}
  disconnect() {}
  unobserve() {}
  takeRecords() { return [] }
  root = null
  rootMargin = ''
  thresholds = []
}

beforeEach(() => {
  browserLiveStore.__resetForTests()
  askUi.__resetForTests()
  localStorage.clear()
  writes = {
    ack: vi.fn(async () => ({ ok: true })),
    visibility: vi.fn(async () => ({ ok: true })),
    claim: vi.fn(async () => ({ ok: true })),
    input: vi.fn(async () => ({ ok: true, sent: 1 })),
    answer: vi.fn(async () => ({ ok: true, outcome: 'filled' })),
  }
  restore = browserLiveStore.__setWritesForTests(writes)
  vi.stubGlobal('IntersectionObserver', FakeIO)
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  vi.stubGlobal('matchMedia', (q: string) => ({
    matches: false, media: q, onchange: null,
    addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {}, dispatchEvent: () => false,
  }))
})
afterEach(() => {
  cleanup()
  browserLiveStore.__setWritesForTests(restore)
  browserLiveStore.__resetForTests()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function show(ask: unknown) {
  const o = (ask as { origin: string }).origin
  act(() => browserLiveStore.applyEvent({ session_key: S, turn_id: 't1', state: 'live', url: `${o}/page`, title: 'Page', browser: 'kiro_chromium', headless: true, ask }))
  return render(<BrowserLiveCard sessionKey={S} anchorKey="call:1" anchorTs={null} running goTo={() => {}} />)
}
const type = (id: string, v: string) => { fireEvent.input(screen.getByTestId(id), { target: { value: v } }) }
const posted = (kind: Kind, name: string) =>
  waitFor(() => expect(writes.answer).toHaveBeenLastCalledWith({ session_key: S, ask_id: wire(kind).id, ...body(name) }))

describe('quick ask contract: the gateway ask, read whole', () => {
  it.each(Object.keys(contract.asks) as Kind[])('%s keeps every field the gateway sends', kind => {
    expect(readQuickAsk(wire(kind))).toEqual(wire(kind))
  })
})

describe('quick ask contract: the answer bodies the gateway takes', () => {
  // The ask carries a vault part, so Save to Secrets store starts ticked: untick it
  // to post the plain fill bodies (the save path is pinned in QuickAskVault.test.tsx).
  const noSave = () => { fireEvent.click(screen.getByTestId('quick-ask-save-to-vault')) }

  it('credentials with both boxes', async () => {
    show(wire('credentials'))
    noSave()
    type('quick-ask-username', 'octocat')
    type('quick-ask-password', 'hunter2-secret')
    fireEvent.click(screen.getByTestId('quick-ask-primary'))
    await posted('credentials', 'credentials_both')
  })

  it('credentials with the optional username left empty', async () => {
    show(wire('credentials'))
    noSave()
    type('quick-ask-password', 'hunter2-secret')
    fireEvent.click(screen.getByTestId('quick-ask-primary'))
    await posted('credentials', 'credentials_password_only')
  })

  it('text fill and decline', async () => {
    show(wire('text'))
    type('quick-ask-text', 'me@example.com')
    fireEvent.click(screen.getByTestId('quick-ask-primary'))
    await posted('text', 'text_fill')
    cleanup()
    browserLiveStore.__resetForTests()
    askUi.__resetForTests()
    show(wire('text'))
    fireEvent.click(screen.getByTestId('quick-ask-decline'))
    await posted('text', 'text_decline')
  })

  it('otp fill', async () => {
    show(wire('otp'))
    type('quick-ask-otp', '123456')
    fireEvent.click(screen.getByTestId('quick-ask-primary'))
    await posted('otp', 'otp_fill')
  })

  it('human_check take_over, then done from the taken_over bar', async () => {
    show({ ...wire('human_check'), phase: 'waiting' })
    fireEvent.click(screen.getByTestId('quick-ask-primary'))
    await posted('human_check', 'human_check_take_over')
    act(() => browserLiveStore.applyEvent({ session_key: S, turn_id: 't1', state: 'live', url: `${wire('human_check').origin}/page`, title: 'Page', browser: 'kiro_chromium', headless: true, ask: wire('human_check') }))
    fireEvent.click(screen.getByTestId('quick-ask-done'))
    await posted('human_check', 'human_check_done')
  })

  it('confirm and its cancel', async () => {
    show(wire('confirm'))
    fireEvent.click(screen.getByTestId('quick-ask-primary'))
    await posted('confirm', 'confirm_confirm')
    cleanup()
    browserLiveStore.__resetForTests()
    askUi.__resetForTests()
    show(wire('confirm'))
    fireEvent.click(screen.getByTestId('quick-ask-decline'))
    await posted('confirm', 'confirm_cancel')
  })
})

describe('quick ask contract: the replay person event', () => {
  it('is read as a person step with its four words', () => {
    const { event, kind, action, outcome } = contract.person_event
    const rec = readRecording({ turn_id: 't1', events: [event] }, S)!
    expect(rec.events[0].op).toBe('person')
    expect(rec.events[0].person).toEqual({ kind, action, outcome, origin: event.url })
  })
})

describe('an ask that ran out', () => {
  const ended = (over: Record<string, unknown> = {}) => browserLiveStore.applyEvent({
    session_key: S, turn_id: 't1', state: 'done', url: 'https://example.com/', title: '', browser: 'kiro_chromium',
    headless: true, steps: [], ask: null, ...over,
  } as never)

  it('stays on the finished card, and one press asks for it again', async () => {
    render(<QuickAskLapsedRow lapsed={{ id: 'a1', kind: 'credentials' }} sessionKey={S} />)
    fireEvent.click(screen.getByTestId('quick-ask-again'))
    await waitFor(() => expect(writes.answer).toHaveBeenCalledWith({ session_key: S, ask_id: 'a1', action: 'reopen' }))
    expect(screen.queryByTestId('quick-ask-again-error')).toBeNull()
  })

  it.each([['credentials', 'Sign-in'], ['otp', 'Code'], ['upload', 'Approval']])('names what ran out: %s', (kind, what) => {
    render(<QuickAskLapsedRow lapsed={{ id: 'a1', kind }} sessionKey={S} />)
    expect(screen.getByTestId('quick-ask-lapsed')).toHaveTextContent(`${what}: no answer in time.`)
  })

  it('says that a usage limit holds the turn', async () => {
    writes.answer.mockResolvedValueOnce({ ok: false, error: 'usage_limit' } as never)
    render(<QuickAskLapsedRow lapsed={{ id: 'a1', kind: 'otp' }} sessionKey={S} />)
    fireEvent.click(screen.getByTestId('quick-ask-again'))
    expect(await screen.findByTestId('quick-ask-again-error')).toHaveTextContent('Your usage limit is reached')
  })

  it('says when the press did not arrive, and can be pressed again', async () => {
    writes.answer.mockRejectedValueOnce(new Error('offline'))
    render(<QuickAskLapsedRow lapsed={{ id: 'a1', kind: 'otp' }} sessionKey={S} />)
    fireEvent.click(screen.getByTestId('quick-ask-again'))
    expect(await screen.findByTestId('quick-ask-again-error')).toBeInTheDocument()
    expect(screen.getByTestId('quick-ask-again')).toBeEnabled()
  })

  it('goes with an event that no longer names it, and is absent where a gateway never sent it', () => {
    act(() => { browserLiveStore.applyEvent({
      session_key: S, turn_id: 't1', state: 'live', url: '', title: '', browser: 'kiro_chromium', headless: true, steps: [],
    } as never) })
    render(<BrowserLiveCard sessionKey={S} anchorKey="call:c1" anchorTs={null} running />)
    expect(screen.queryByTestId('quick-ask-lapsed')).toBeNull()
    act(() => ended({ ask_lapsed: { id: 'a1', kind: 'credentials' } }))
    expect(screen.getByTestId('quick-ask-lapsed')).toBeInTheDocument()
    act(() => ended())
    expect(screen.queryByTestId('quick-ask-lapsed')).toBeNull()
  })
})
