import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { TrayCard, type TrayCardParts } from './TrayCard'
import type { DecisionCard } from '../../api/decisionCards'

const CARD = {
  card_id: 'a'.repeat(32), open_id: 'o', slot: 'member-ada', owner_kind: 'bot', owner_name: 'ada', kind: 'choose', title: 'Ship it?', subtitle: '',
  answers: [{ id: 'a', label: 'Ship', send: 'Ship it' }, { id: 'b', label: 'Hold', send: 'Hold it' }, { id: 'c', label: 'Drop', send: 'Drop it' }], has_body: false,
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
          card={CARD} bot={{ seed: 'ada', name: 'Ada' }} smallW={132} stage={open ? 'open' : 'rest'} showLarge={open} raised={open} openW={335} room={500} titleId="t" done={null} reduced={false}
          parts={p => { parts = p }} onOpen={() => {}} onAnswer={() => {}}        />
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

  it('stays the same face through opens and closes when its Bot drew in it, at its top again each time', () => {
    vi.useFakeTimers()
    const client = new QueryClient()
    const card = (open: boolean, look?: DecisionCard['look']) => (
      <QueryClientProvider client={client}>
        <TrayCard
          card={{ ...CARD, drawn: true, look }} bot={{ seed: 'ada', name: 'Ada' }} smallW={132} stage={open ? 'open' : 'rest'} showLarge={open} raised={open} openW={335} room={500} titleId="t" done={null} reduced={false}
          parts={() => {}} onOpen={() => {}} onAnswer={() => {}}        />
      </QueryClientProvider>
    )
    const { rerender } = render(card(false))
    act(() => { vi.runAllTimers() })
    const face = () => document.querySelector<HTMLElement>('[data-open-face]'), first = face()
    expect(first).not.toBeNull()
    for (const open of [true, false, true]) {
      rerender(card(open))
      expect(face()).toBe(first)
      const evidence = face()!.querySelector('[data-card-evidence]')!
      expect(evidence.scrollTop).toBe(0)
      if (open) evidence.scrollTop = 80
    }
    // Its own colours and corners are on the card itself, for all that is drawn of it.
    rerender(card(true, { surface: '#102030', ink: '#ffffff', muted: '#dddddd', accent: '#ffcc00', radius: 20 }))
    const el = screen.getByTestId('decision-card')
    expect([el.style.getPropertyValue('--card'), el.style.getPropertyValue('--card-radius')]).toEqual(['#102030', '20px'])
    // Its avatar stands half outside the card, so it is over the shade: never half dark.
    const layer = (id: string) => Number(/(?:^|\s)z-\[(\d+)\]/.exec(screen.getByTestId(id).className)?.[1])
    expect(layer('decision-card-rider')).toBeGreaterThan(layer('decision-card-shade'))
  })

  it('starts anew too when another card was opened before the row closed', () => {
    vi.useFakeTimers()
    const client = new QueryClient()
    // On a phone the cards beside the open one keep their faces: `shown` without `open`.
    const card = (open: boolean, shown: boolean) => (
      <QueryClientProvider client={client}>
        <TrayCard
          card={CARD} bot={{ seed: 'ada', name: 'Ada' }} smallW={132} stage={open ? 'open' : 'rest'} showLarge={shown} raised={open} openW={335} room={500} titleId="t" done={null} reduced={false}
          parts={() => {}} onOpen={() => {}} onAnswer={() => {}}        />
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
          card={CARD} bot={{ seed: 'ada', name: 'Ada' }} smallW={164} stage="rest" showLarge={near} raised={false} openW={420} room={500} titleId="t" done={null} reduced
          parts={() => {}} onOpen={() => {}} onAnswer={() => {}}        />
      </QueryClientProvider>
    )
    const { rerender } = render(card(true))
    const face = screen.getByText('License scan')
    rerender(card(false))
    act(() => { vi.runAllTimers() })
    expect(screen.getByText('License scan')).toBe(face)
  })
})
