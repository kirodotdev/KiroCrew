/**
 * The composer must OFFER every file the upload boundary accepts.
 *
 * The server accepts any file type, so the general picker sets no `accept`
 * filter. With no filter a phone's picker shows photos, videos and files.
 */
import { describe, it, expect, vi } from 'vitest'
import { screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'

import { VIDEO_EXT } from '../utils/fileTokens'

vi.mock('../hooks/useScreenSnip', () => ({ isScreenSnipSupported: () => false }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => true }))
vi.mock('../utils/isTouchDevice', () => ({ isTouchDevice: () => true }))
vi.mock('../api/client', () => ({ api: new Proxy({}, { get: () => vi.fn() }) }))

import ChatInput from '../components/ChatInput'

const base = { value: '', onChange: vi.fn(), onSend: vi.fn(), onUploadFiles: vi.fn() }

const fileInput = () =>
  screen.getByLabelText('Attach files', { selector: 'input[type="file"]' })

describe('composer file picker', () => {
  it('sets no type filter, so no file the server accepts is hidden', () => {
    renderWithProviders(<ChatInput {...base} />)
    expect(fileInput().getAttribute('accept') || '').toBe('')
  })
})

describe('VIDEO_EXT', () => {
  it('matches every container the server streams as video', () => {
    for (const name of ['clip.mp4', 'clip.m4v', 'Screen Recording.mov', 'cap.webm']) {
      expect(VIDEO_EXT.test(name)).toBe(true)
    }
  })

  it('is case-insensitive — a camera roll yields .MOV and .MP4', () => {
    expect(VIDEO_EXT.test('IMG_0042.MOV')).toBe(true)
    expect(VIDEO_EXT.test('CLIP.MP4')).toBe(true)
  })

  it('does not match documents, images, or .mkv (a plain file upload)', () => {
    for (const name of ['notes.md', 'shot.png', 'deck.pptx', 'capture.mkv']) {
      expect(VIDEO_EXT.test(name)).toBe(false)
    }
  })

  it('anchors at the end so a video name inside a document name does not match', () => {
    // `mp4-notes.md` and `about-mov.txt` are documents; matching them would
    // exempt a real document from the 50 MB guard.
    expect(VIDEO_EXT.test('mp4-notes.md')).toBe(false)
    expect(VIDEO_EXT.test('about-mov.txt')).toBe(false)
  })
})
