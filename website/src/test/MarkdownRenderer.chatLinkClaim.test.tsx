/** A chat link in a rendered message is offered to a routed app page's
 * `useClaimChatLinks` claim before the in-app navigator opens it. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import '../i18n/all'

import MarkdownRenderer from '../components/MarkdownRenderer'
import NotificationDetailPanel from '../components/notifications/NotificationDetailPanel'
import AssistantMessage from '../pages/chat/AssistantMessage'
import { renderWithProviders } from './helpers'
import type { Notification } from '../types'
import { ChatLinkClaimContext, useClaimChatLinks, type ChatLinkClaim } from '../app-sdk/chatLinkClaims'
import { ClosedSessionCtx } from '../components/markdown/contexts'
import { resetClosedSessionProbes } from '../components/markdown/linkTargets'
import { setInternalNavHandler } from '../utils/internalNav'

const KEY = 'chat-1-1784661000'
const ACTIVE_KEY = 'chat-2-1784661100'
const GONE_KEY = 'chat-9-1784661900'

function Claimer({ claim }: { claim: ChatLinkClaim }) {
  useClaimChatLinks(claim)
  return null
}

function renderMessage(content: string, claim?: ChatLinkClaim, props: Partial<React.ComponentProps<typeof MarkdownRenderer>> = {}) {
  render(
    <ChatLinkClaimContext.Provider value={true}>
      {claim ? <Claimer claim={claim} /> : null}
      <MarkdownRenderer content={content} claimChatLinks {...props} />
    </ChatLinkClaimContext.Provider>,
  )
}

/** Click the link named `name`; true when its default (the new-tab open) was cancelled. */
function clickLink(name: string, init: MouseEventInit = {}): boolean {
  return !fireEvent.click(screen.getByRole('link', { name }), { button: 0, ...init })
}

let navigate: ReturnType<typeof vi.fn>
let uninstall: () => void
beforeEach(() => {
  navigate = vi.fn()
  uninstall = setInternalNavHandler({ origins: [], open: navigate })
})
afterEach(() => uninstall())

describe('chat links in a message and useClaimChatLinks', () => {
  it('hands a plain click to the claim and keeps the page', () => {
    const claim = vi.fn(() => true)
    renderMessage(`[that run](/chat?sid=${KEY})`, claim)
    expect(clickLink('that run')).toBe(true)
    expect(claim).toHaveBeenCalledWith(KEY)
    expect(navigate).not.toHaveBeenCalled()
  })

  it('opens the link in place when the claim declines, asking it once', () => {
    const claim = vi.fn(() => false)
    renderMessage(`[that run](/chat?sid=${KEY})`, claim)
    expect(clickLink('that run')).toBe(true)
    expect(claim).toHaveBeenCalledTimes(1)
    expect(claim).toHaveBeenCalledWith(KEY)
    expect(navigate).toHaveBeenCalledWith(`/chat?sid=${KEY}`)
  })

  it.each([['metaKey'], ['ctrlKey'], ['shiftKey'], ['altKey']])('skips the claim on a %s click', (key) => {
    const claim = vi.fn(() => true)
    renderMessage(`[that run](/chat?sid=${KEY})`, claim)
    expect(clickLink('that run', { [key]: true })).toBe(false)
    expect(claim).not.toHaveBeenCalled()
    expect(navigate).not.toHaveBeenCalled()
  })

  it('skips the claim on a middle click', () => {
    const claim = vi.fn(() => true)
    renderMessage(`[that run](/chat?sid=${KEY})`, claim)
    fireEvent.click(screen.getByRole('link', { name: 'that run' }), { button: 1 })
    expect(claim).not.toHaveBeenCalled()
  })

  it('opens the link in place as before with no claim', () => {
    renderMessage(`[that run](/chat?sid=${KEY})`)
    expect(clickLink('that run')).toBe(true)
    expect(navigate).toHaveBeenCalledWith(`/chat?sid=${KEY}`)
  })

  it('never offers a link that is not a chat', () => {
    const claim = vi.fn(() => true)
    renderMessage('[sched](/schedule)', claim)
    expect(clickLink('sched')).toBe(true)
    expect(claim).not.toHaveBeenCalled()
    expect(navigate).toHaveBeenCalledWith('/schedule')
  })

  it('never offers a link from a renderer that is not chat message text', () => {
    const claim = vi.fn(() => true)
    renderMessage(`[that run](/chat?sid=${KEY})`, claim, { claimChatLinks: false })
    expect(clickLink('that run')).toBe(true)
    expect(claim).not.toHaveBeenCalled()
    expect(navigate).toHaveBeenCalledWith(`/chat?sid=${KEY}`)
  })

  const switcher = (onSessionOpen: (key: string) => void) => ({
    onSessionOpen,
    sessions: new Map([[KEY, 'Open one'], [ACTIVE_KEY, 'Here']]),
    activeSession: ACTIVE_KEY,
  })

  it('asks the claim before the session switcher opens an open chat', () => {
    const claim = vi.fn(() => true)
    const onSessionOpen = vi.fn()
    renderMessage(`[that run](/chat?sid=${KEY})`, claim, switcher(onSessionOpen))
    expect(clickLink('that run')).toBe(true)
    expect(claim).toHaveBeenCalledWith(KEY)
    expect(onSessionOpen).not.toHaveBeenCalled()
    expect(navigate).not.toHaveBeenCalled()
  })

  it('offers an open chat whose key is its own name, such as a cron chat', () => {
    const claim = vi.fn(() => true)
    const onSessionOpen = vi.fn()
    renderMessage('[the report](/chat?sid=_nightly-report)', claim, {
      onSessionOpen,
      sessions: new Map([['_nightly-report', 'Nightly report'], [ACTIVE_KEY, 'Here']]),
      activeSession: ACTIVE_KEY,
    })
    expect(clickLink('the report')).toBe(true)
    expect(claim).toHaveBeenCalledWith('_nightly-report')
    expect(onSessionOpen).not.toHaveBeenCalled()
  })

  it('lets the session switcher open the chat when the claim declines, asking it once', () => {
    const claim = vi.fn(() => false)
    const onSessionOpen = vi.fn()
    renderMessage(`[that run](/chat?sid=${KEY})`, claim, switcher(onSessionOpen))
    expect(clickLink('that run')).toBe(true)
    expect(claim).toHaveBeenCalledTimes(1)
    expect(onSessionOpen).toHaveBeenCalledWith(KEY)
  })

  it('never offers a link to a chat that is not open', () => {
    const claim = vi.fn(() => true)
    const onSessionOpen = vi.fn()
    renderMessage(`[old run](/chat?sid=${GONE_KEY})`, claim, switcher(onSessionOpen))
    fireEvent.click(screen.getByText('old run'), { button: 0 })
    expect(claim).not.toHaveBeenCalled()
    expect(onSessionOpen).not.toHaveBeenCalled()
    expect(navigate).not.toHaveBeenCalled()
  })

  it('leaves an open chat to the session switcher outside chat message text', () => {
    const claim = vi.fn(() => true)
    const onSessionOpen = vi.fn()
    renderMessage(`[that run](/chat?sid=${KEY})`, claim, { ...switcher(onSessionOpen), claimChatLinks: false })
    expect(clickLink('that run')).toBe(true)
    expect(claim).not.toHaveBeenCalled()
    expect(onSessionOpen).toHaveBeenCalledWith(KEY)
  })

  it('leaves a closed chat to its own click-time check, never to the claim', async () => {
    resetClosedSessionProbes()
    const claim = vi.fn(() => true)
    const open = vi.fn(async () => 'opened' as const)
    const lookup = vi.fn(async (key: string) => (key === GONE_KEY ? { key: `dashboard_${GONE_KEY}`, title: 'Earlier work' } : null))
    render(
      <ChatLinkClaimContext.Provider value={true}>
        <Claimer claim={claim} />
        <ClosedSessionCtx.Provider value={{ lookup, open }}>
          <MarkdownRenderer content={`See [old run](/chat?sid=${GONE_KEY}).`} claimChatLinks {...switcher(vi.fn())} />
        </ClosedSessionCtx.Provider>
      </ChatLinkClaimContext.Provider>,
    )
    const link = screen.getByText('old run').closest('a')!
    await vi.waitFor(() => expect(link.getAttribute('title')).toContain('Earlier work'))
    fireEvent.click(link, { button: 0 })
    await vi.waitFor(() => expect(open).toHaveBeenCalled())
    expect(claim).not.toHaveBeenCalled()
  })

  it('skips the claim on a modified click of an open chat', () => {
    const claim = vi.fn(() => true)
    renderMessage(`[that run](/chat?sid=${KEY})`, claim, switcher(vi.fn()))
    expect(clickLink('that run', { metaKey: true })).toBe(false)
    expect(claim).not.toHaveBeenCalled()
  })
})

describe('which surfaces offer a chat link', () => {
  it('an assistant reply offers it', () => {
    const claim = vi.fn(() => true)
    render(
      <ChatLinkClaimContext.Provider value={true}>
        <Claimer claim={claim} />
        <AssistantMessage content={`See [that run](/chat?sid=${KEY}).`} isStreaming={false} slotRunning={false} />
      </ChatLinkClaimContext.Provider>,
    )
    expect(clickLink('that run')).toBe(true)
    expect(claim).toHaveBeenCalledWith(KEY)
    expect(navigate).not.toHaveBeenCalled()
  })

  it('a notification body does not, so the sheet still closes on navigation', () => {
    const claim = vi.fn(() => true)
    const note: Notification = { kind: 'info', ts: '2026-12-24T10:00:00Z', title: 'Done', body: `See [that run](/chat?sid=${KEY}).`, acked: true }
    renderWithProviders(
      <ChatLinkClaimContext.Provider value={true}>
        <Claimer claim={claim} />
        <NotificationDetailPanel n={note} onClose={() => {}} />
      </ChatLinkClaimContext.Provider>,
    )
    expect(clickLink('that run')).toBe(true)
    expect(claim).not.toHaveBeenCalled()
    expect(navigate).toHaveBeenCalledWith(`/chat?sid=${KEY}`)
  })
})
