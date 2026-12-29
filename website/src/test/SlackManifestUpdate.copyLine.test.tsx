// The Copy manifest button's "Copied" label: each copy owns its own 1.5 s, and a refused
// copy never shows "Copied" beside its error.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, fireEvent } from '@testing-library/react'

const { copyMock } = vi.hoisted(() => ({ copyMock: vi.fn(async (_t: string) => true) }))
vi.mock('../utils/clipboard', () => ({ copyToClipboard: copyMock }))

import { api } from '../api/client'
import { SlackManifestUpdate } from '../pages/settings/SlackManifestUpdate'
import { renderWithProviders } from './helpers'
import { config, status } from './slackCodePanelFixtures'

beforeEach(() => {
  copyMock.mockReset()
  copyMock.mockResolvedValue(true)
  vi.spyOn(api, 'getSlackManifestStatus').mockResolvedValue(status({ status: 'needs_update', missing_scopes: ['code_channels:manage'] }))
})
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

async function mount() {
  const view = renderWithProviders(<SlackManifestUpdate data={config({ code_channels: true })} manifestText={'display_information: {}\n'} />)
  await screen.findByTestId('slack-manifest-update')
  return view
}

describe('Copy manifest button', () => {
  it('a refused second copy ends the Copied label it stands beside', async () => {
    await mount()
    fireEvent.click(screen.getByRole('button', { name: 'Copy manifest' }))
    await screen.findByRole('button', { name: 'Copied' })
    copyMock.mockResolvedValue(false)
    fireEvent.click(screen.getByRole('button', { name: 'Copied' }))
    await screen.findByText('clipboard', { exact: false })
    expect(screen.queryByRole('button', { name: 'Copied' })).toBeNull()
  })

  it('a second copy keeps its own Copied label for the full time, not what the first copy had left', async () => {
    await mount()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    fireEvent.click(screen.getByRole('button', { name: 'Copy manifest' }))
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByRole('button', { name: 'Copied' })).toBeInTheDocument()
    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    fireEvent.click(screen.getByRole('button', { name: 'Copied' }))
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    // 600 ms after the second copy: it has had less than its 1500 ms.
    await act(async () => { await vi.advanceTimersByTimeAsync(600) })
    expect(screen.queryByRole('button', { name: 'Copied' })).not.toBeNull()
  })

  it('guard: one copy shows Copied, then the label returns', async () => {
    await mount()
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    fireEvent.click(screen.getByRole('button', { name: 'Copy manifest' }))
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByRole('button', { name: 'Copied' })).toBeInTheDocument()
    await act(async () => { await vi.advanceTimersByTimeAsync(1600) })
    expect(screen.getByRole('button', { name: 'Copy manifest' })).toBeInTheDocument()
  })
})
