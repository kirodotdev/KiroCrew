import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { TrayCard, type TrayCardParts } from './TrayCard'
import type { DecisionCard } from '../../api/decisionCards'

const CARD = {
  card_id: 'a'.repeat(32), open_id: 'o', slot: 'member-ada', owner_kind: 'bot', owner_name: 'ada', kind: 'choose', title: 'Ship it?', subtitle: '',
  answers: [{ id: 'a', label: 'Ship', send: 'Ship it' }, { id: 'b', label: 'Hold', send: 'Hold it' }], has_body: false, has_later: false,
  chart: { type: 'checks', rows: [{ name: 'License scan', state: 'bad' }] },
} as unknown as DecisionCard

describe('TrayCard open face drawn ahead', () => {
  afterEach(() => { vi.useRealTimers() })

  it('is unseen, inert and unknown to the tray at rest, is the one the press shows, and starts anew after a close', () => {
    vi.useFakeTimers()
    let parts: TrayCardParts | undefined
    const client = new QueryClient()
    const card = (open: boolean) => (
      <QueryClientProvider client={client}>
        <TrayCard
          card={CARD} botName="Ada" smallW={132} stage={open ? 'open' : 'rest'} showLarge={open} raised={open} openW={335} room={500} roomAll={700} titleId="t" done={null} reduced={false}
          parts={p => { parts = p }} onOpen={() => {}} onAnswer={() => {}} onAsk={() => {}}
        />
      </QueryClientProvider>
    )
    const { rerender } = render(card(false))
    expect(screen.queryByText('License scan')).toBeNull()
    act(() => { vi.runAllTimers() })
    const ahead = screen.getByText('License scan')
    const face = ahead.closest<HTMLElement>('.origin-bottom-left')
    expect(face?.style.opacity).toBe('0')
    expect(face?.inert).toBe(true)
    expect(parts?.large).toBeNull()
    // Every control in it is inside the inert face, so neither Tab nor a screen reader reaches one.
    expect([...document.querySelectorAll('button')].every(b => b.closest('.origin-bottom-left') === face)).toBe(true)

    rerender(card(true))
    expect(screen.getByText('License scan')).toBe(ahead)
    expect(face?.inert).toBe(false)
    expect(parts?.large).toBe(face)
    fireEvent.click(screen.getByText('Hold'))
    expect(screen.getAllByRole('radio')[1]).toBeChecked()

    rerender(card(false))
    expect(screen.queryByText('License scan')).toBeNull()
    act(() => { vi.runAllTimers() })
    rerender(card(true))
    expect(screen.getAllByRole('radio')[1]).not.toBeChecked()
  })

  it('starts anew too when another card was opened before the row closed', () => {
    vi.useFakeTimers()
    const client = new QueryClient()
    // On a phone the cards beside the open one keep their faces: `shown` without `open`.
    const card = (open: boolean, shown: boolean) => (
      <QueryClientProvider client={client}>
        <TrayCard
          card={CARD} botName="Ada" smallW={132} stage={open ? 'open' : 'rest'} showLarge={shown} raised={open} openW={335} room={500} roomAll={700} titleId="t" done={null} reduced={false}
          parts={() => {}} onOpen={() => {}} onAnswer={() => {}} onAsk={() => {}}
        />
      </QueryClientProvider>
    )
    const { rerender } = render(card(true, true))
    fireEvent.click(screen.getByText('Hold'))
    rerender(card(false, true))
    expect(screen.getAllByRole('radio', { hidden: true })[1]).toBeChecked()
    rerender(card(false, false))
    expect(screen.queryByText('License scan')).toBeNull()
    act(() => { vi.runAllTimers() })
    rerender(card(true, true))
    expect(screen.getAllByRole('radio')[1]).not.toBeChecked()
  })

  it('is the face a pointer over the card mounted, not a second one drawn later', () => {
    vi.useFakeTimers()
    const client = new QueryClient()
    const card = (near: boolean) => (
      <QueryClientProvider client={client}>
        <TrayCard
          card={CARD} botName="Ada" smallW={164} stage="rest" showLarge={near} raised={false} openW={420} room={500} roomAll={700} titleId="t" done={null} reduced
          parts={() => {}} onOpen={() => {}} onAnswer={() => {}} onAsk={() => {}}
        />
      </QueryClientProvider>
    )
    const { rerender } = render(card(true))
    const face = screen.getByText('License scan')
    rerender(card(false))
    act(() => { vi.runAllTimers() })
    expect(screen.getByText('License scan')).toBe(face)
  })
})
