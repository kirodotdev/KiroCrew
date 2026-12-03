/**
 * A refused Undo leaves one standalone line beside the list ("That name is
 * already used."). Saving a tone sound ends it (`add` in CustomSoundsSection);
 * saving a sound file must end it too, since `onSaved` is the file card's
 * counterpart of that same step.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render as rtlRender, fireEvent, screen, act, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { NotificationsPanel } from '../pages/settings/NotificationsPanel'
import { __resetForTests } from '../hooks/useNotificationSound'

vi.mock('../hooks/useNotificationSound', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../hooks/useNotificationSound')>()
  return { ...actual, playPreset: vi.fn(), playSoundFile: vi.fn() }
})
vi.mock('../hooks/customSoundFiles', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../hooks/customSoundFiles')>()
  return {
    ...actual,
    putSoundFile: vi.fn(async () => true),
    getSoundFile: vi.fn(async () => new Blob(['x'])),
    deleteSoundFile: vi.fn(async () => undefined),
    pruneSoundFiles: vi.fn(async () => null),
    readAudioFile: vi.fn(async (f: Blob) => ({ bytes: f.size, seconds: 1.2 })),
  }
})

const STORAGE_KEY = 'mc-notification-sound'
const TONE = [{ freq: 523, start: 0, dur: 0.2, gain: 1 }]
const fileCard = () => within(screen.getByRole('region', { name: 'Use an audio file' }))
const toneCard = () => within(screen.getByRole('region', { name: 'Build from tones' }))

function render() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return rtlRender(
    <MemoryRouter initialEntries={['/settings?tab=notifications&sub=custom']}>
      <QueryClientProvider client={qc}><NotificationsPanel /></QueryClientProvider>
    </MemoryRouter>,
  )
}

/** Delete "mine", let another tab reuse the name, press Undo: it is refused
 *  and leaves its line beside the list. */
const refusedUndo = () => {
  localStorage.setItem(STORAGE_KEY, JSON.stringify({ customTones: { mine: TONE } }))
  render()
  fireEvent.click(screen.getByRole('button', { name: 'Delete mine' }))
  localStorage.setItem(STORAGE_KEY, JSON.stringify({ customTones: { MINE: TONE } }))
  fireEvent.click(screen.getByRole('button', { name: 'Undo' }))
  expect(screen.getByText('That name is already used.')).toBeTruthy()
}

beforeEach(() => {
  localStorage.clear()
  __resetForTests()
  vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: vi.fn(() => 'blob:x'), revokeObjectURL: vi.fn() }))
})
afterEach(() => { vi.unstubAllGlobals() })

describe('Custom sounds: a refused Undo line ends when the next sound is saved', () => {
  it('guard: saving a tone sound ends it', () => {
    refusedUndo()
    fireEvent.change(toneCard().getByLabelText('Name'), { target: { value: 'fresh' } })
    fireEvent.click(toneCard().getByRole('button', { name: 'Save sound' }))
    expect(screen.queryByText('That name is already used.')).toBeNull()
  })

  it('saving a sound file ends it too', async () => {
    refusedUndo()
    const file = new File([new Uint8Array(2000)], 'doorbell.mp3', { type: 'audio/mpeg' })
    await act(async () => {
      fireEvent.change(fileCard().getByLabelText('File'), { target: { files: [file] } })
    })
    await act(async () => { fireEvent.click(fileCard().getByRole('button', { name: 'Save sound' })) })
    expect(screen.getByText('Saved doorbell.')).toBeTruthy()
    expect(screen.queryByText('That name is already used.')).toBeNull()
  })
})
