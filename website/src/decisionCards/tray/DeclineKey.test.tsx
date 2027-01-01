/** The bin: it asks at the first press, sends at the second, and takes its question back by itself. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import type { DecisionCard } from '../../api/decisionCards'
import { ASK_AGAIN_MS, ASK_MS, ASK_TURN_MS } from './constants'
import { DeclineKey, useAsked, type DeclineKeyProps } from './DeclineKey'

const card = (n: number) => ({ card_id: String(n), title: `Card ${n}`, answers: [] }) as unknown as DecisionCard
const onDecline = vi.fn()

function Tray({ n, stands, reduced = true, place = 'phone' }: { n: number; stands: boolean; reduced?: boolean; place?: DeclineKeyProps['place'] }) {
  const asked = useAsked(String(n))
  return <DeclineKey card={card(n)} asked={asked} place={place} reduced={reduced} still={() => stands} onDecline={onDecline} />
}
const mount = (stands = true) => renderWithProviders(<Tray n={1} stands={stands} />)
const key = () => screen.getByTestId('decision-card-decline')
const isAsking = () => key().hasAttribute('data-asked')
const later = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })

describe('the bin', () => {
  beforeEach(() => { onDecline.mockReset(); vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('asks in words, on the key and to a screen reader, and sends only at a second press', () => {
    mount()
    expect(key()).toHaveAccessibleName("Won't answer: Card 1")
    fireEvent.click(key())
    expect(key()).toHaveAccessibleName('Leave unanswered: Card 1')
    expect(key()).toHaveAttribute('title', 'Leave unanswered')
    expect(key()).toHaveTextContent('Leave unanswered')
    expect(screen.getByRole('status')).toHaveTextContent('Press again to leave “Card 1” unanswered.')
    expect(onDecline).not.toHaveBeenCalled()
    later(ASK_AGAIN_MS)
    fireEvent.click(key())
    expect(onDecline).toHaveBeenCalledExactlyOnceWith(card(1), "Won't answer")
    expect(isAsking()).toBe(false)
  })

  it('takes a double tap for one press', () => {
    mount()
    fireEvent.click(key())
    later(ASK_AGAIN_MS - 1)
    fireEvent.click(key())
    expect(onDecline).not.toHaveBeenCalled()
    expect(isAsking()).toBe(true)
  })

  it.each<[string, (show: (n: number) => void) => void]>([
    ['a few seconds', () => later(ASK_MS)],
    ['a press elsewhere', () => { fireEvent.pointerDown(document.body) }],
    ['the focus going on', () => { fireEvent.blur(key()) }],
    ['another card', show => show(2)],
  ])('takes its question back after %s', (_, happens) => {
    const { rerender } = mount()
    fireEvent.click(key())
    expect(isAsking()).toBe(true)
    happens(n => rerender(<Tray n={n} stands />))
    expect(isAsking()).toBe(false)
    later(ASK_AGAIN_MS)
    fireEvent.click(key())
    expect(onDecline).not.toHaveBeenCalled()
  })

  it('is one key that turns, both ways, from one number of px to another, and at once under reduced motion', () => {
    const { rerender } = renderWithProviders(<Tray n={1} stands reduced={false} />)
    const el = key(), words = screen.getByText('Leave unanswered')
    const turn = ['width', 'background-color', 'color'].map(p => `${p} ${ASK_TURN_MS}ms cubic-bezier(0.32, 0, 0.24, 1)`).join(', ')
    expect(ASK_TURN_MS).toBeLessThan(ASK_AGAIN_MS)
    expect([el.style.transition, el.style.width, words.classList.contains('text-transparent')]).toEqual([turn, '', true])
    fireEvent.click(el)
    expect(el.style.width).toMatch(/^\d+(\.\d+)?px$/)
    expect(words).toHaveClass('text-danger-fg')
    later(ASK_MS)
    expect([key() === el, screen.getByText('Leave unanswered') === words]).toEqual([true, true])
    expect([el.style.transition, el.style.width, words.classList.contains('text-transparent')]).toEqual([turn, '', true])
    rerender(<Tray n={1} stands />)
    expect([el.style.transition, words.style.transition]).toEqual(['none', 'none'])
  })

  describe("in the tray's own column", () => {
    const under = () => screen.getByTestId('decision-decline-under')
    /** The key *room* px from the window's right edge. */
    const stand = (room: number, reduced = true) => {
      renderWithProviders(<Tray n={1} stands reduced={reduced} place="tray" />)
      vi.spyOn(key(), 'getBoundingClientRect').mockReturnValue(new DOMRect(window.innerWidth - room, 0, 26, 26))
    }
    /** What the key needs with words that measure 0 here: its two sides, the bin and the gap. */
    const LEAST = 2 * 12 + 14 + 6

    it('grows to the right with its words while the window has room for them', () => {
      stand(LEAST + 8)
      fireEvent.click(key())
      expect(key().style.width).toBe(`${LEAST}px`)
      expect(under()).toHaveClass('bg-transparent', 'text-transparent', 'pointer-events-none')
      later(ASK_MS)
      expect(key().style.width).toBe('')
    })

    it.each([
      ['a few seconds', () => later(ASK_MS)],
      ['a press elsewhere', () => { fireEvent.pointerDown(document.body) }],
    ])('says it under the card where the window ends too soon, until %s', (_, happens) => {
      stand(LEAST + 7)
      fireEvent.click(key())
      expect(key().style.width).toBe('')
      expect(under()).toHaveTextContent('Leave unanswered')
      expect(under()).toHaveClass('bg-danger', 'text-danger-fg')
      expect(key()).toHaveClass('z-[2]')
      expect(under().style.transition).toBe('none')
      happens()
      expect(under()).toHaveClass('bg-transparent', 'text-transparent', 'pointer-events-none')
    })

    it('takes a press on the words under the card for its second one', () => {
      stand(0, false)
      fireEvent.click(key())
      expect(under().style.transition).toContain(`${ASK_TURN_MS}ms`)
      later(ASK_AGAIN_MS)
      fireEvent.pointerDown(under())
      fireEvent.click(under())
      expect(onDecline).toHaveBeenCalledExactlyOnceWith(card(1), "Won't answer")
    })
  })

  it('does not count on a card that still moves', () => {
    mount(false)
    fireEvent.click(key())
    expect(isAsking()).toBe(false)
  })
})
