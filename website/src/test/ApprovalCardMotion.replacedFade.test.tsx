/**
 * The approval card's fade when the next request takes the card just as the last fade is
 * due: the end of the replaced fade must not show the new request.
 *
 * Framer Motion keeps the `requestAnimationFrame` it finds when it loads, so the test clock
 * is in place before the imports: frames, the fade's time and the fallback timer all run on
 * it. That is why this test has a file of its own.
 */
import { afterEach, expect, it, vi } from 'vitest'

vi.hoisted(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'requestAnimationFrame', 'cancelAnimationFrame', 'performance'] })
})

import { act, render, screen } from '@testing-library/react'
import { APPROVAL_FADE_LIMIT_MS, APPROVAL_SETTLE, ApprovalCardMotion } from '../components/chat-input/ToolApprovalCard'

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

const FADE_MS = APPROVAL_SETTLE.duration * 1000
const card = () => {
  const el = screen.getByTestId('approval-card-motion')
  return { opacity: Number(el.style.opacity), inert: el.inert }
}
const request = (key: string) => <ApprovalCardMotion reduced={false} requestKey={key}><button>{key}</button></ApprovalCardMotion>

it('a request that takes the card just as the last fade-in is due waits for its own', async () => {
  const view = render(request('first'))
  act(() => { vi.advanceTimersByTime(FADE_MS / 2) })
  // Frames run on the test clock: the fade is under way.
  expect(card().opacity).toBeGreaterThan(0)
  expect(card().opacity).toBeLessThan(1)
  expect(card().inert).toBe(true)

  // The end is due, but the request changes before a frame reports it.
  const now = performance.now.bind(performance)
  vi.spyOn(performance, 'now').mockImplementation(() => now() + FADE_MS)
  await act(async () => { view.rerender(request('second')) })
  expect(screen.getByRole('button', { name: 'second', hidden: true })).toBeInTheDocument()
  expect(card()).toEqual({ opacity: 0, inert: true })

  // Its own fade shows it, well before the fallback timer would.
  expect(FADE_MS * 2).toBeLessThan(APPROVAL_FADE_LIMIT_MS)
  act(() => { vi.advanceTimersByTime(FADE_MS * 2) })
  expect(card()).toEqual({ opacity: 1, inert: false })
})
