/** The artifact frame offers a widget button's text to the chat on the page, and says whether one took it. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ComponentProps } from 'react'
import { act, render, screen, fireEvent } from '@testing-library/react'
import type { Artifact } from '../types'

vi.mock('../hooks/useTheme', () => ({
  useTheme: () => ({ theme: 'dark', colorTheme: 'default', themeVersion: 0 }),
}))
vi.mock('../hooks/useCommentBridge', () => ({
  useCommentBridge: () => ({ scrollToAnchor: vi.fn() }),
}))
vi.mock('../lib/widgetSrcdoc', () => ({
  AGENT_PAGE_SANDBOX: 'allow-scripts',
  THEME_VAR_NAMES: [] as string[],
  readThemeVars: () => ({}) as Record<string, string>,
  buildSrcdoc: (opts: { html: string }) => opts.html,
}))
vi.mock('../api/client', () => ({
  api: { sandboxDocUrl: () => Promise.resolve({ url: '/sandbox-doc/abc/1.mac' }) },
  ApiError: class extends Error {},
}))

import { ArtifactBodyIframe } from '../components/ArtifactBody'
import { LocalOverlayRoot } from '../components/overlayRoot'
import { BANNER_AUTO_HIDE_MS } from '../hooks/notificationBanner'

const artifact = { slug: 's', name: 'Test widget', kind: 'widget', content: '<button>Ask the agent</button>' } as unknown as Artifact
const ASK = { type: 'mc-widget-action', action: 'ask', payload: { question: 'What is 2+2?' } }
const ASK_TEXT = '[UI] ask: {"question":"What is 2+2?"}'
const PANEL = { height: '100%', minHeight: 0 }

let sent: string[] = []
let chatOpen = true // whether a chat on the page takes what it is offered
const onSend = (e: Event) => { sent.push((e as CustomEvent).detail.text); if (chatOpen) e.preventDefault() }

beforeEach(() => {
  sent = []; chatOpen = true
  window.addEventListener('mc-widget-send', onSend)
})
afterEach(() => {
  vi.useRealTimers()
  window.removeEventListener('mc-widget-send', onSend)
  Reflect.deleteProperty(navigator, 'userActivation')
})

type Host = Partial<ComponentProps<typeof ArtifactBodyIframe>> & { from?: Window; crewHidden?: boolean; live?: boolean; focused?: boolean }
const page = ({ crewHidden = false, ...host }: Host) => (
  <LocalOverlayRoot hidden={crewHidden}><ArtifactBodyIframe artifact={artifact} slug="s" {...host} /></LocalOverlayRoot>
)

/** What a press of the widget's button posts. `live` and `focused` are what the page sees of a press in the frame. */
async function press(data: unknown, { from, live = true, focused = true, ...host }: Host = {}) {
  render(page(host))
  const frame = await screen.findByTitle<HTMLIFrameElement>(/^Artifact/)
  Object.defineProperty(navigator, 'userActivation', { value: { isActive: live }, configurable: true })
  if (focused) frame.focus()
  vi.useFakeTimers()
  fireEvent(window, new MessageEvent('message', { data, source: from ?? frame.contentWindow }))
  return { frame }
}

describe('ArtifactBodyIframe passes a widget button on to the chat', () => {
  it.each([['the artifact page', undefined], ['the side panel', PANEL]])('fills the composer from %s and says so for a while', async (_where, heightStyle) => {
    // By its words: after a while without a height report the frame says "no longer showing" as a status too.
    const added = () => screen.queryByText('Added to the message box')
    const { frame } = await press(ASK, { heightStyle })
    expect(sent).toEqual([ASK_TEXT])
    expect(added()).toBeInTheDocument()
    expect(document.querySelector('iframe')).toBe(frame) // the same document, its form as typed
    act(() => { vi.advanceTimersByTime(BANNER_AUTO_HIDE_MS - 1) })
    fireEvent(window, new MessageEvent('message', { data: ASK, source: frame.contentWindow })) // a second press starts the time over
    act(() => { vi.advanceTimersByTime(BANNER_AUTO_HIDE_MS - 1) })
    expect(added()).toBeInTheDocument()
    act(() => { vi.advanceTimersByTime(1) })
    expect(added()).toBeNull()
  })

  it.each<[string, unknown, Host]>([
    ['another window', ASK, { from: window }],
    ['a hidden tab', ASK, { shown: false }],
    ['a page behind another Crew', ASK, { crewHidden: true }],
    ['a script that acts with no press', ASK, { live: false }],
    ['a script that acts on a press outside the frame', ASK, { focused: false }],
    ['a malformed action', { type: 'mc-widget-action', action: { evil: true } }, {}],
  ])('ignores %s', async (_what, data, host) => {
    await press(data, host)
    expect(sent).toEqual([])
    expect(screen.queryByRole('status')).toBeNull()
  })

  it.each<[string, Host]>([
    ["This button can't fill the message box here. Write to the agent in a chat instead.", { heightStyle: PANEL }],
    ['Open Agent chat at the top of this page, then press the button again.', { chatClosed: true }],
  ])('says so when no chat takes the text, until dismissed: %s', async (text, host) => {
    chatOpen = false
    await press(ASK, host)
    expect(screen.getByRole('status')).toHaveTextContent(text)
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByRole('status')).toBeNull()
  })

  it('shows the notice in the slot the host gives it', async () => {
    const noticeSlot = document.createElement('div')
    await press(ASK, { noticeSlot })
    expect(noticeSlot).toHaveTextContent('Added to the message box')
    expect(screen.queryByRole('status')).toBeNull() // not above the frame too
  })

  const circular: Record<string, unknown> = {}
  circular.self = circular
  let shared: object = {}
  for (let i = 0; i < 40; i++) shared = { a: shared, b: shared } // 41 objects, 2^40 once written out
  it.each([
    ['JSON cannot hold', circular],
    ['of shared objects that JSON would write out without end', shared],
    ['with one huge string', { blob: 'z'.repeat(200_000) }],
  ])('shows an error for a payload %s, and sends nothing', async (_what, payload) => {
    await press({ type: 'mc-widget-action', action: 'ask', payload })
    expect(sent).toEqual([])
    act(() => { vi.advanceTimersByTime(BANNER_AUTO_HIDE_MS) })
    expect(screen.getByRole('alert')).toHaveTextContent('Write to the agent in a chat instead.')
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('leaves out an emoji that the cap on an action name would cut in two', async () => {
    await press({ type: 'mc-widget-action', action: `${'a'.repeat(63)}\u{1F600}` })
    expect(sent).toEqual([`[UI] ${'a'.repeat(63)}`])
  })
})
