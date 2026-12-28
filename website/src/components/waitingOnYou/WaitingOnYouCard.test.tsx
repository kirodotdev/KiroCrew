/** One pinned ask on its own: which controls each viewer gets, what each control
 *  hands back, and what a long detail or a closed ask shows in their place. */
import { fireEvent, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { renderWithProviders } from '../../test/helpers'
import type { WaitingOnYouAsk } from '../../types'
import WaitingOnYouCard from './WaitingOnYouCard'

function ask(over: Partial<WaitingOnYouAsk> = {}): WaitingOnYouAsk {
  return {
    key: 'scope-override',
    ask_id: 'wy-0000000000000001',
    title: 'Post the Security Scope override on #38289',
    detail: '',
    options: [{ label: 'I posted it', description: 'I re-check the lane' }, { label: 'Hold the override', description: '' }],
    ts: 1795550000,
    ...over,
  }
}

const actionAsk = () => ask({ key: 'run-migration', ask_id: 'wy-00000000000000a1', title: 'Run the migration', options: [] })

function mount(props: Partial<Parameters<typeof WaitingOnYouCard>[0]> = {}) {
  const handlers = { onNoteChange: vi.fn(), onAnswer: vi.fn(), onDismiss: vi.fn() }
  renderWithProviders(<WaitingOnYouCard ask={ask()} agent="kirocrew" state={undefined} note="" {...handlers} {...props} />)
  return handlers
}

describe('WaitingOnYouCard', () => {
  it('gives a read-only viewer the decision ask with no option, Send or Dismiss to press', () => {
    mount({ readOnly: true })
    expect(screen.getByTestId('waiting-on-you-title')).toHaveTextContent('Post the Security Scope override on #38289')
    expect(screen.queryByTestId('waiting-on-you-options')).toBeNull()
    expect(screen.queryByTestId('waiting-on-you-option')).toBeNull()
    expect(screen.queryByTestId('waiting-on-you-send')).toBeNull()
    expect(screen.queryByTestId('waiting-on-you-dismiss')).toBeNull()
  })

  it('gives a read-only viewer the action ask with no note or Done', () => {
    mount({ ask: actionAsk(), readOnly: true })
    expect(screen.getByTestId('waiting-on-you-title')).toHaveTextContent('Run the migration')
    expect(screen.queryByTestId('waiting-on-you-note')).toBeNull()
    expect(screen.queryByTestId('waiting-on-you-done')).toBeNull()
    expect(screen.queryByTestId('waiting-on-you-dismiss')).toBeNull()
  })

  it('sends the selected option only after one is chosen, and dismisses on Dismiss', () => {
    const { onAnswer, onDismiss } = mount()
    const send = screen.getByTestId('waiting-on-you-send')
    expect(send).toBeDisabled()
    fireEvent.click(screen.getAllByTestId('waiting-on-you-option')[1])
    fireEvent.click(send)
    expect(onAnswer).toHaveBeenCalledWith({ label: 'Hold the override' })
    fireEvent.click(screen.getByTestId('waiting-on-you-dismiss'))
    expect(onDismiss).toHaveBeenCalledTimes(1)
  })

  it('hands back the typed note and answers with the trimmed note', () => {
    const { onNoteChange, onAnswer } = mount({ ask: actionAsk(), note: '  ran it  ' })
    fireEvent.change(screen.getByTestId('waiting-on-you-note'), { target: { value: 'ran it twice' } })
    expect(onNoteChange).toHaveBeenCalledWith('ran it twice')
    fireEvent.click(screen.getByTestId('waiting-on-you-done'))
    expect(onAnswer).toHaveBeenCalledWith({ text: 'ran it' })
  })

  it('clamps a multi-line detail behind a toggle that expands and collapses it', () => {
    mount({ ask: ask({ detail: 'first line\nsecond line\nthird line' }) })
    expect(screen.getByTestId('waiting-on-you-detail')).toHaveClass('line-clamp-2')
    const toggle = screen.getByRole('button', { expanded: false })
    fireEvent.click(toggle)
    expect(screen.getByTestId('waiting-on-you-detail')).not.toHaveClass('line-clamp-2')
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    fireEvent.click(toggle)
    expect(screen.getByTestId('waiting-on-you-detail')).toHaveClass('line-clamp-2')
  })

  it('shows a closed ask as its notice, its unsent note and its actions, with no controls', () => {
    mount({
      ask: actionAsk(),
      closed: { testId: 'waiting-on-you-closed', message: 'This ask was closed.', note: 'half typed', actions: <button type="button">Discard</button> },
    })
    const closed = screen.getByTestId('waiting-on-you-closed')
    expect(closed).toHaveAttribute('role', 'status')
    expect(closed).toHaveTextContent('This ask was closed.')
    expect(screen.getByTestId('waiting-on-you-closed-note')).toHaveTextContent('half typed')
    expect(within(closed).getByRole('button', { name: 'Discard' })).toBeInTheDocument()
    expect(screen.queryByTestId('waiting-on-you-note')).toBeNull()
    expect(screen.queryByTestId('waiting-on-you-dismiss')).toBeNull()
  })

  it('disables every control while an answer is queued', () => {
    mount({ answerQueued: true })
    expect(screen.getByTestId('waiting-on-you-answer-queued')).toBeInTheDocument()
    for (const option of screen.getAllByTestId('waiting-on-you-option')) expect(option).toBeDisabled()
    expect(screen.getByTestId('waiting-on-you-dismiss')).toBeDisabled()
  })
})
