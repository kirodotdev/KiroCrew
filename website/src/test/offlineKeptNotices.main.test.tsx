/**
 * Kept notices that main added while #48925 was open (#34355): a notice raised
 * by the person's own action whose failure is local stays on screen while the
 * gateway is unreachable and the offline band is drawn.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act, cleanup } from '@testing-library/react'
import {
  __resetErrorJournalForTests,
  __resetGatewayConnectedForTests,
  registerOfflineBand,
  setGatewayConnected,
} from '../utils/errorReport'
import en from '../i18n/locales/en.json'

const copyToClipboard = vi.hoisted(() => vi.fn<(text: string) => Promise<boolean>>())
vi.mock('../utils/clipboard', async (orig) => ({
  ...(await orig<typeof import('../utils/clipboard')>()),
  copyToClipboard,
}))

import ThinkingBlock from '../pages/chat/ThinkingBlock'

let unmountBand: () => void
beforeEach(() => {
  localStorage.clear()
  copyToClipboard.mockReset()
  copyToClipboard.mockResolvedValue(false)
  __resetErrorJournalForTests()
  __resetGatewayConnectedForTests()
  unmountBand = registerOfflineBand()
})
afterEach(() => {
  cleanup()
  unmountBand()
  __resetErrorJournalForTests()
  __resetGatewayConnectedForTests()
})

describe('ThinkingBlock.tsx: a refused copy of the reasoning', () => {
  it('keeps the copy-failed notice offline', async () => {
    render(<ThinkingBlock content="some reasoning" />)
    fireEvent.click(screen.getByRole('button', { name: /model reasoning$/i }))
    fireEvent.click(screen.getByRole('button', { name: 'Copy reasoning' }))
    await act(async () => { await Promise.resolve() })
    const text = en.pages.settings.remoteCrewPanel.copy_failed
    expect(screen.getByText(text)).toBeInTheDocument()
    act(() => { setGatewayConnected(false) })
    expect(screen.getByText(text)).toBeInTheDocument()
  })
})
