import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import '../../../i18n/all'

import BrowserLiveCard from '../BrowserLiveCard'
import { browserLiveStore } from '../../../hooks/useBrowserLive'
import { captureBrowserStepsAtSend, releaseBrowserStepsAfterSend } from '../../../lib/resolveAskAfterSend'

/**
 * A browser step with the live view turned off, and the press-time bound a chat
 * send ends steps up to. The gateway marks the event `view_off` and sends only the
 * waiting step: the card is that step's panel alone, with no picture.
 */

const S = 'slot:abc'
const approval = (over: Record<string, unknown> = {}) => ({ id: 's1', op: 'js', shown: 'js document.title', hidden: false, trust_host: 'app.example', position: 1, count: 1, upto: 4, ...over })
const ev = (over: Record<string, unknown> = {}) => ({ session_key: S, turn_id: 't1', state: 'live', url: '', title: '', steps: [], step: null, view_off: true, approval: approval(), ...over })
const card = () => <BrowserLiveCard sessionKey={S} anchorKey="call:1" anchorTs={null} running />

let answerStep: ReturnType<typeof vi.fn>
let restore: ReturnType<typeof browserLiveStore.__setWritesForTests>

beforeEach(() => {
  browserLiveStore.__resetForTests()
  answerStep = vi.fn(async () => ({ ok: true }))
  restore = browserLiveStore.__setWritesForTests({ answerStep })
})

afterEach(() => {
  cleanup()
  browserLiveStore.__setWritesForTests(restore)
  browserLiveStore.__resetForTests()
})

describe('the live view turned off', () => {
  it('shows the waiting step alone, with its buttons and no picture', async () => {
    render(card())
    act(() => browserLiveStore.applyEvent(ev()))
    expect(screen.getByTestId('browser-step-alone')).toBeTruthy()
    expect(screen.queryByTestId('browser-live-card')).toBeNull()
    expect(screen.getByTestId('step-approval-trust').textContent).toContain('app.example')
    fireEvent.click(screen.getByTestId('step-approval-allow'))
    await waitFor(() => expect(answerStep).toHaveBeenCalledWith({ session_key: S, ask_id: 's1', action: 'allow' }))
  })

  it('goes away once the step settles', () => {
    render(card())
    act(() => browserLiveStore.applyEvent(ev()))
    act(() => browserLiveStore.applyEvent(ev({ approval: null })))
    expect(screen.queryByTestId('browser-step-alone')).toBeNull()
    expect(screen.queryByTestId('browser-live-card')).toBeNull()
  })
})

describe('the live view turned back on under the same turn', () => {
  it('watches the live card again, so its picture is shown', () => {
    const watched: Element[] = []
    vi.stubGlobal('IntersectionObserver', class {
      constructor(private cb: IntersectionObserverCallback) {}
      observe(el: Element) { watched.push(el); this.cb([{ isIntersecting: true, target: el } as IntersectionObserverEntry], this as unknown as IntersectionObserver) }
      disconnect() {}
      unobserve() {}
      takeRecords() { return [] }
    })
    const visible = vi.spyOn(browserLiveStore, 'setVisible')
    try {
      render(card())
      act(() => browserLiveStore.applyEvent(ev()))
      expect(watched).toHaveLength(0)
      act(() => browserLiveStore.applyEvent(ev({ view_off: false })))
      expect(screen.getByTestId('browser-live-card')).toBeTruthy()
      expect(watched).toEqual([screen.getByTestId('browser-live-card')])
      expect(visible).toHaveBeenLastCalledWith(S, expect.any(String), true, 't1')
    } finally {
      vi.unstubAllGlobals()
    }
  })
})

describe('a chat send ends only the steps that waited at the press', () => {
  it('sends the press-time bound, not the one when the receipt came back', () => {
    act(() => browserLiveStore.applyEvent(ev()))
    const atPress = captureBrowserStepsAtSend(S, 'composer')
    // The message's own turn opens a step before the receipt comes back.
    act(() => browserLiveStore.applyEvent(ev({ approval: approval({ id: 's2', upto: 9, position: 1, count: 2 }) })))
    releaseBrowserStepsAfterSend({ ok: true }, S, atPress)
    expect(answerStep).toHaveBeenCalledWith({ session_key: S, action: 'chat_reply', reason: 'composer', upto: 4 })
  })

  it('sends nothing when no step waited at the press', () => {
    const atPress = captureBrowserStepsAtSend(S, 'composer')
    act(() => browserLiveStore.applyEvent(ev()))
    releaseBrowserStepsAfterSend({ ok: true }, S, atPress)
    expect(answerStep).not.toHaveBeenCalled()
  })
})
