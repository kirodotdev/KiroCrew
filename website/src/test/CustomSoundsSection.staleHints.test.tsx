import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render as rtlRender, fireEvent, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { NotificationsPanel } from '../pages/settings/NotificationsPanel'
import { __resetForTests } from '../hooks/useNotificationSound'

vi.mock('../hooks/useNotificationSound', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../hooks/useNotificationSound')>()
  return { ...actual, playPreset: vi.fn() }
})

const STORAGE_KEY = 'mc-notification-sound'
const TONE = [{ freq: 523, start: 0, dur: 0.2, gain: 1 }]

/** The tone form's own card: both forms share "Name" and "Save sound". */
const toneCard = () => within(screen.getByRole('region', { name: 'Build from tones' }))
const saveButton = () => toneCard().getByRole('button', { name: 'Save sound' }) as HTMLButtonElement

function render() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return rtlRender(
    <MemoryRouter initialEntries={['/settings?tab=notifications&sub=custom']}>
      <QueryClientProvider client={qc}><NotificationsPanel /></QueryClientProvider>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  localStorage.clear()
  __resetForTests()
})

describe('Custom sounds: a refusal hint does not outlive the delete that removes its cause', () => {
  it('a taken-name hint goes, and Save sound comes back, once the sound holding the name is deleted', () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ customTones: { mine: TONE } }))
    render()
    fireEvent.change(toneCard().getByLabelText('Name'), { target: { value: 'mine' } })
    fireEvent.click(saveButton())
    expect(screen.getByText(/already used/)).toBeTruthy()
    expect(saveButton().disabled).toBe(true)

    // The user frees the name by deleting the old sound.
    fireEvent.click(screen.getByRole('button', { name: 'Delete mine' }))
    expect(screen.queryByText(/already used/)).toBeNull()
    expect(saveButton().disabled).toBe(false)
  })

  it('the sound-limit hint goes, and Save sound comes back, once a sound is deleted to make room', () => {
    const full = Object.fromEntries(Array.from({ length: 20 }, (_, i) => [`s${i}`, TONE]))
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ customTones: full }))
    render()
    fireEvent.change(toneCard().getByLabelText('Name'), { target: { value: 'extra' } })
    fireEvent.click(saveButton())
    expect(screen.getByText(/up to 20/)).toBeTruthy()
    expect(saveButton().disabled).toBe(true)

    fireEvent.click(screen.getByRole('button', { name: 'Delete s0' }))
    expect(screen.queryByText(/up to 20/)).toBeNull()
    expect(saveButton().disabled).toBe(false)
  })

  it('guard: an edit still clears the hints, and a delete with no hint on screen changes nothing else', () => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ customTones: { mine: TONE, other: TONE } }))
    render()
    fireEvent.change(toneCard().getByLabelText('Name'), { target: { value: 'mine' } })
    fireEvent.click(saveButton())
    expect(saveButton().disabled).toBe(true)
    fireEvent.change(toneCard().getByLabelText('Name'), { target: { value: 'fresh' } })
    expect(saveButton().disabled).toBe(false)
    fireEvent.click(screen.getByRole('button', { name: 'Delete other' }))
    expect((toneCard().getByLabelText('Name') as HTMLInputElement).value).toBe('fresh')
    expect(saveButton().disabled).toBe(false)
  })
})
