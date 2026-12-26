/**
 * The shell cancels a file drag on every page, not only on the chat page, so a
 * file dropped right after the drag crosses onto a drop zone (the knowledge
 * Sources zone, a canvas) reaches it and is never opened by the browser.
 * ChatPage is mocked by a page with no guard: the guard has to come from the
 * shell itself.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { createEvent, fireEvent, screen } from '@testing-library/react'

// A stand-in page with no guard of its own, loaded without Suspense.
vi.mock('../pages/ChatPage', () => ({
  default: () => (
    <div data-testid="chat-page">
      <p data-testid="page-text">A page</p>
      <input type="file" aria-label="pick a file" />
    </div>
  ),
}))
vi.mock('../pages/SystemPage', () => ({ default: () => null }))
vi.mock('../pages/ProjectsPage', () => ({ default: () => null }))
vi.mock('../pages/LogsPage', () => ({ default: () => null }))
vi.mock('../pages/KiroCrewAgentsPage', () => ({ default: () => null }))

import { renderWithProviders } from './helpers'
import App from '../App'

function transfer(types: string[]): DataTransfer {
  return { types, items: [], files: [], dropEffect: 'none' } as unknown as DataTransfer
}

function dispatch(type: 'dragEnter' | 'dragOver' | 'drop', target: Element, dataTransfer: DataTransfer): Event {
  const event = createEvent[type](target, { dataTransfer })
  fireEvent(target, event)
  return event
}

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem('mc-onboarded', '1')
  localStorage.setItem('mc-import-onboarded', '1')
})

describe('App - file drops outside the chat page', () => {
  it('cancels the dragenter, dragover and drop of a file drag on a page with no guard of its own', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const text = await screen.findByTestId('page-text')
    expect(dispatch('dragEnter', text, transfer(['Files'])).defaultPrevented).toBe(true)
    expect(dispatch('dragOver', text, transfer(['Files'])).defaultPrevented).toBe(true)
    expect(dispatch('drop', text, transfer(['Files'])).defaultPrevented).toBe(true)
  })

  it('leaves a text drag and a file drag over a file input to the browser', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const text = await screen.findByTestId('page-text')
    expect(dispatch('dragEnter', text, transfer(['text/plain'])).defaultPrevented).toBe(false)
    expect(dispatch('drop', text, transfer(['text/plain'])).defaultPrevented).toBe(false)
    const input = screen.getByLabelText('pick a file')
    expect(dispatch('dragEnter', input, transfer(['Files'])).defaultPrevented).toBe(false)
    expect(dispatch('drop', input, transfer(['Files'])).defaultPrevented).toBe(false)
  })
})
