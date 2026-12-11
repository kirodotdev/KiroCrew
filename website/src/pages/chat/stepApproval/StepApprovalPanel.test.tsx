import { describe, expect, it, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'

import { browserLiveStore } from '../../../hooks/useBrowserLive'
import { StepApprovalSlot } from './StepApprovalPanel'
import { readStepApproval, type StepApproval } from './types'

const step = (over: Partial<StepApproval> = {}): StepApproval => ({
  id: 's1',
  op: 'upload',
  shown: 'upload into e4:\n/home/u/banner.png',
  hidden: false,
  trustHost: 'app.gather.town',
  position: 1,
  count: 1,
  upto: 1,
  ...over,
})

describe('StepApprovalSlot', () => {
  beforeEach(() => { vi.restoreAllMocks() })

  it('shows the whole call and three buttons, and no box to type in', () => {
    const { container } = render(<StepApprovalSlot sessionKey="chat-1" approval={step()} lapsed={null} inControl={false} />)
    expect(screen.getByTestId('step-approval-call').textContent).toBe('upload into e4:\n/home/u/banner.png')
    expect(screen.getByTestId('step-approval-allow')).toBeTruthy()
    expect(screen.getByTestId('step-approval-trust').textContent).toContain('app.gather.town')
    expect(screen.getByTestId('step-approval-deny')).toBeTruthy()
    expect(container.querySelector('input, textarea, [contenteditable]')).toBeNull()
  })

  it('offers no Trust where the step has none, and says why', () => {
    render(<StepApprovalSlot sessionKey="chat-1" approval={step({ op: 'cdp', trustHost: undefined, noTrust: 'cdp', shown: 'cdp Network.getAllCookies {}' })} lapsed={null} inControl={false} />)
    expect(screen.queryByTestId('step-approval-trust')).toBeNull()
    expect(screen.getByTestId('step-approval-no-trust')).toBeTruthy()
  })

  it('sends the press it was given, nothing else', async () => {
    const answer = vi.spyOn(browserLiveStore, 'answerStep').mockResolvedValue({ ok: true })
    render(<StepApprovalSlot sessionKey="chat-1" approval={step()} lapsed={null} inControl={false} />)
    fireEvent.click(screen.getByTestId('step-approval-trust'))
    await waitFor(() => expect(answer).toHaveBeenCalledWith('chat-1', 's1', 'trust'))
  })

  it('folds while the person holds the browser, and shows the lapse line after', () => {
    const { rerender } = render(<StepApprovalSlot sessionKey="chat-1" approval={step()} lapsed={null} inControl />)
    expect(screen.getByTestId('step-approval-folded')).toBeTruthy()
    expect(screen.queryByTestId('step-approval-allow')).toBeNull()
    rerender(<StepApprovalSlot sessionKey="chat-1" approval={null} lapsed="upload" inControl={false} />)
    expect(screen.getByTestId('step-approval-lapsed')).toBeTruthy()
  })

  it('shows which of several waiting steps this is', () => {
    render(<StepApprovalSlot sessionKey="chat-1" approval={step({ position: 1, count: 3 })} lapsed={null} inControl={false} />)
    expect(screen.getByTestId('step-approval-position').textContent).toContain('3')
  })
})

describe('readStepApproval', () => {
  it('keeps only what the view may act on', () => {
    expect(readStepApproval({ id: 's', op: 'cdp', shown: 'x', no_trust: 'cdp', position: 1, count: 2, upto: 7 })).toEqual(
      { id: 's', op: 'cdp', shown: 'x', hidden: false, noTrust: 'cdp', position: 1, count: 2, upto: 7 },
    )
    expect(readStepApproval({ id: 's', op: 'cdp', shown: 'x', upto: '7' })?.upto).toBe(0)
    expect(readStepApproval({ id: 's', op: 'navigate', shown: 'x' })).toBeNull()
    expect(readStepApproval({ id: 's', op: 'js', shown: 'x', trust_host: 'evil.example/<b>' })?.trustHost).toBeUndefined()
    // Every host the gateway's page_host can name keeps its Trust button.
    for (const host of ['my_app.test:8080', 'app.example', 'xn--bcher-kva.example', '[::1]:9000', '10.0.0.2']) {
      expect(readStepApproval({ id: 's', op: 'js', shown: 'x', trust_host: host })?.trustHost, host).toBe(host)
    }
    for (const host of ['a b.example', 'a%2f.example', 'a\\b.example', 'App.Example', 'é.example', '']) {
      expect(readStepApproval({ id: 's', op: 'js', shown: 'x', trust_host: host })?.trustHost, host).toBeUndefined()
    }
  })
})
