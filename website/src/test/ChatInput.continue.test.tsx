import React from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { i18nT } from '../i18n/t'

/**
 * Sixth state of the composer's primary button. The first five are send / stop /
 * queue / steer / disabled; this one claims the one state that was previously
 * dead weight — an empty composer on an idle slot that already holds a
 * conversation.
 *
 * Two invariants these tests defend: the control never carries two meanings at
 * once (empty = Continue, anything typed = Send), and its copy never asserts an
 * interruption the transcript did not show (`continueIsRecovery`).
 */
const defaultProps = {
  value: '',
  onChange: vi.fn(),
  onSend: vi.fn(),
}

beforeEach(() => {
  vi.restoreAllMocks()
  localStorage.clear()
})

describe('ChatInput continue affordance', () => {
  it('shows the normal send button when the turn is not resumable', () => {
    renderWithProviders(<ChatInput {...defaultProps} />)
    expect(screen.queryByTestId('composer-continue')).toBeNull()
    expect(screen.getByLabelText('Send')).toBeInTheDocument()
  })

  it('replaces send with Continue when the composer is empty and the turn is resumable', () => {
    renderWithProviders(<ChatInput {...defaultProps} continuable onContinue={vi.fn()} />)
    expect(screen.getByTestId('composer-continue')).toBeInTheDocument()
    // Exactly one meaning at a time — the send affordance is gone, not stacked.
    expect(screen.queryByLabelText('Send')).toBeNull()
  })

  it('reverts to send as soon as the user types', () => {
    renderWithProviders(<ChatInput {...defaultProps} value="a new message" continuable onContinue={vi.fn()} />)
    expect(screen.queryByTestId('composer-continue')).toBeNull()
    expect(screen.getByLabelText('Send')).toBeInTheDocument()
  })

  it('reverts to send when files are attached even with an empty text box', () => {
    renderWithProviders(
      <ChatInput {...defaultProps} pendingFiles={['/tmp/uploads/a.png']} continuable onContinue={vi.fn()} />,
    )
    expect(screen.queryByTestId('composer-continue')).toBeNull()
    expect(screen.getByLabelText('Send')).toBeInTheDocument()
  })

  it('invokes onContinue on press', () => {
    const onContinue = vi.fn()
    renderWithProviders(<ChatInput {...defaultProps} continuable onContinue={onContinue} />)
    fireEvent.click(screen.getByTestId('composer-continue'))
    expect(onContinue).toHaveBeenCalledTimes(1)
  })

  it('disables the button while a continue is in flight', () => {
    const onContinue = vi.fn()
    renderWithProviders(<ChatInput {...defaultProps} continuable onContinue={onContinue} continuing />)
    const btn = screen.getByTestId('composer-continue') as HTMLButtonElement
    expect(btn.disabled).toBe(true)
    fireEvent.click(btn)
    expect(onContinue).not.toHaveBeenCalled()
  })

  it('keeps the sigil hint in the placeholder when nothing proves an interruption', () => {
    // The default placeholder teaches `/command · @file · $skill` and is the only
    // surface that does, so it is not overridden unless there is something more
    // urgent to say. This case is now reachable only by a caller that passes
    // `continuable` without `continueIsRecovery`; ChatPage no longer does, since
    // it gates the composer's button on the interruption itself. The labeled
    // Resume button carries the affordance without spending the hint.
    renderWithProviders(<ChatInput {...defaultProps} continuable onContinue={vi.fn()} />)
    expect(screen.getByPlaceholderText(/\/command/)).toBeInTheDocument()
    expect(screen.queryByPlaceholderText(/interrupted/i)).toBeNull()
    // The button is labeled, so the accessible name comes from its own visible
    // text — asserting via the role's name proves both at once, and would fail
    // if an aria-label were reintroduced to override what a sighted user reads
    // (WCAG 2.5.3). The longer explanation moved to `title`.
    expect(screen.getByRole('button', { name: 'Resume' })).toBeInTheDocument()
    expect(screen.getByTestId('composer-continue')).toHaveAttribute('title', 'Ask the agent to continue')
  })

  it('names the interruption only when the transcript actually showed one', () => {
    // A visibly-broken turn is rare and needs the explanation more than the hint,
    // so this is the one case that overrides the placeholder.
    renderWithProviders(
      <ChatInput {...defaultProps} continuable continueIsRecovery onContinue={vi.fn()} />,
    )
    expect(screen.getByPlaceholderText(/interrupted/i)).toBeInTheDocument()
    // Same visible word in both cases — the recovery wording differentiates in
    // the tooltip, not in the label, so the control never renames itself under
    // the user between two states that both mean "hand it back to the agent".
    expect(screen.getByRole('button', { name: 'Resume' })).toBeInTheDocument()
    expect(screen.getByTestId('composer-continue')).toHaveAttribute('title', 'Resume the interrupted turn')
  })

  it('counts the restored queue cards Resume leaves unsent, and drops the count with the last card', () => {
    const { rerender } = renderWithProviders(
      <ChatInput {...defaultProps} continuable continueIsRecovery restoredQueueCount={2} onContinue={vi.fn()} />,
    )
    const input = screen.getByLabelText('Message input')
    expect(input.getAttribute('placeholder')).toContain("Your 2 queued messages won't send on their own: open the queue (2 queued ^), then send each with Send now (⚡).")
    rerender(<ChatInput {...defaultProps} continuable continueIsRecovery restoredQueueCount={1} onContinue={vi.fn()} />)
    expect(input).toHaveAttribute('placeholder', "Last turn was interrupted. Resume reruns only that turn. Your queued message won't send on its own: send it with Send now (⚡).")
    rerender(<ChatInput {...defaultProps} continuable continueIsRecovery restoredQueueCount={0} onContinue={vi.fn()} />)
    expect(input).toHaveAttribute('placeholder', i18nT('components.chatInput.turn_interrupted_press_resume'))
  })

  it('names the sign-in before Resume under a sign-in error, and keeps Resume and the restored-queue wording (#32065)', () => {
    const { rerender } = renderWithProviders(
      <ChatInput {...defaultProps} continuable continueIsRecovery resumeAfterSignIn onContinue={vi.fn()} />,
    )
    const input = screen.getByLabelText('Message input')
    expect(input).toHaveAttribute('placeholder', i18nT('components.chatInput.turn_interrupted_sign_in_first'))
    expect(screen.getByTestId('composer-continue')).toBeInTheDocument()
    rerender(<ChatInput {...defaultProps} continuable continueIsRecovery resumeAfterSignIn restoredQueueCount={1} onContinue={vi.fn()} />)
    expect(input).toHaveAttribute('placeholder', i18nT('components.chatInput.turn_interrupted_restored_card'))
  })

  it('says Retry when the message never got to the agent, and Resume beside the restored-queue wording', () => {
    const { rerender } = renderWithProviders(
      <ChatInput {...defaultProps} continuable continueIsRecovery resumeRetries onContinue={vi.fn()} />,
    )
    const input = screen.getByLabelText('Message input')
    expect(input).toHaveAttribute('placeholder', 'Your last message failed — press Retry, or just type')
    expect(screen.getByTestId('composer-continue')).toHaveTextContent(/^Retry$/)
    rerender(<ChatInput {...defaultProps} continuable continueIsRecovery resumeRetries restoredQueueCount={1} onContinue={vi.fn()} />)
    expect(screen.getByTestId('composer-continue')).toHaveTextContent(/^Resume$/)
  })

  it('keeps the ordinary placeholder when the turn is not resumable', () => {
    renderWithProviders(<ChatInput {...defaultProps} />)
    expect(screen.getByPlaceholderText(/\/command/)).toBeInTheDocument()
    expect(screen.queryByPlaceholderText(/interrupted/i)).toBeNull()
  })

  it('does not offer Continue without a handler, even when flagged resumable', () => {
    // Guards against a caller wiring the flag but not the action.
    renderWithProviders(<ChatInput {...defaultProps} continuable />)
    expect(screen.queryByTestId('composer-continue')).toBeNull()
    expect(screen.getByLabelText('Send')).toBeInTheDocument()
  })
})
