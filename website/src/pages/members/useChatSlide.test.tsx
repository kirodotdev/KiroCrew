// Pinning the Bot list: the chat takes its final place at once and slides there
// by transform, on the card's own clock, with the transcript's width work held.
import { act, render, screen } from '@testing-library/react'
import { useRef } from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { __resetPanelSlideForTests, slideHeld } from '../../utils/panelSlide'
import { CHAT_SLIDE, useChatSlide } from './useChatSlide'

let markFrom: () => void
function Page({ pinned, reduced, channel }: { pinned: boolean; reduced?: boolean; channel?: boolean }) {
  const card = useRef<HTMLElement>(null)
  markFrom = useChatSlide(card, pinned)
  return (
    <div>
      <aside ref={card} style={{ transitionProperty: reduced ? 'none' : 'height', transitionDuration: '0.3s', transitionTimingFunction: 'ease-in-out' }} />
      <div {...(channel ? { inert: '' } : {})}><div data-testid="thread" {...CHAT_SLIDE} /></div>
      {channel && <div data-testid="channel" {...CHAT_SLIDE} />}
    </div>
  )
}

const animate = vi.fn()
let left = 0
beforeEach(() => {
  left = 0
  animate.mockReset().mockImplementation(() => ({ cancel: vi.fn(), onfinish: null }))
  Object.defineProperty(Element.prototype, 'animate', { configurable: true, value: animate })
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(() => new DOMRect(left, 0, 100, 100))
})
afterEach(() => {
  vi.restoreAllMocks()
  delete (Element.prototype as Partial<Element>).animate
  __resetPanelSlideForTests()
})

it('slides the thread from where it was, on the card’s clock, and holds the width work until it lands', () => {
  const { rerender } = render(<Page pinned={false} />)
  act(() => markFrom())
  left = 136
  rerender(<Page pinned />)
  expect(animate).toHaveBeenCalledTimes(1)
  expect(animate.mock.contexts[0]).toBe(screen.getByTestId('thread'))
  expect(animate).toHaveBeenCalledWith([{ transform: 'translateX(-136px)' }, { transform: 'none' }], { duration: 300, easing: 'ease-in-out' })
  expect(slideHeld()).toBe(true)
  act(() => animate.mock.results[0].value.onfinish())
  expect(slideHeld()).toBe(false)
})

it('a second press mid-slide drops the first slide, and leaving the page releases the hold', () => {
  const { rerender, unmount } = render(<Page pinned={false} />)
  act(() => markFrom())
  left = 136
  rerender(<Page pinned />)
  act(() => markFrom())
  left = 0
  rerender(<Page pinned={false} />)
  expect(animate.mock.results[0].value.cancel).toHaveBeenCalled()
  expect(animate).toHaveBeenLastCalledWith([{ transform: 'translateX(136px)' }, { transform: 'none' }], expect.anything())
  unmount()
  expect(slideHeld()).toBe(false)
})

it('slides the channel and skips the covered thread', () => {
  const { rerender } = render(<Page pinned={false} channel />)
  act(() => markFrom())
  left = 136
  rerender(<Page pinned channel />)
  expect(animate.mock.contexts).toEqual([screen.getByTestId('channel')])
})

it('reduced motion cuts', () => {
  const { rerender } = render(<Page pinned={false} reduced />)
  act(() => markFrom())
  left = 136
  rerender(<Page pinned reduced />)
  expect(animate).not.toHaveBeenCalled()
  expect(slideHeld()).toBe(false)
})
