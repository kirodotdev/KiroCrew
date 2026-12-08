/**
 * The composer's session environment chip loads its chunk only when it has
 * something to draw.
 *
 * The main composer mounts the chip for every chat with a session. With no
 * Session Environments profile (the default) or a teammate's `owner_only`
 * refusal the chip draws nothing, so opening a chat must not fetch and run its
 * chunk, and a turn on that chat must not send the reads the hidden chip made.
 * A profile to offer, or a failed read to report, still loads and draws it.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'

import { SessionEnvironmentChip } from '../components/chat-input/lazyChips'
import { slotEnvironmentQueryKey } from '../components/sessionEnvironmentHooks'
import { api } from '../api/client'
import { ApiError } from '../api/apiError'
import { renderWithProviders } from './helpers'
import '../i18n'

const chunk = vi.hoisted(() => ({ evaluations: 0 }))

// The chip's module stands for its chunk: the real chip, counted each time the
// module is evaluated.
vi.mock('../components/SessionEnvironmentChip', async (importOriginal) => {
  chunk.evaluations += 1
  return importOriginal()
})

// Each wait for the chip spans the environment read, the chip's lazy chunk and,
// for the failed read, two retries 250 ms apart: past findBy's 1 s default.
const CHUNK_SETTLE_TIMEOUT_MS = 5000

const DEV = { id: 'dev', name: 'Coder MicroVM', provider: 'coder', workdir: '/workspace/crew-session' }

afterEach(() => { vi.restoreAllMocks() })

describe('SessionEnvironmentChip in the composer', () => {
  // Kept first: the chunk count is per test file, and the cases below load it.
  it('does not load the chip on a chat with nothing to offer, nor read again when a turn ends', async () => {
    const read = vi.spyOn(api, 'chatSlotEnvironment').mockResolvedValue({ profile: null, profiles: [] })
    const local = renderWithProviders(<SessionEnvironmentChip slot="chat-1" />)
    await waitFor(() => expect(local.queryClient.getQueryState(slotEnvironmentQueryKey('chat-1'))?.status).toBe('success'))
    await act(async () => { local.rerender(<SessionEnvironmentChip slot="chat-1" disabled />) })
    await act(async () => { local.rerender(<SessionEnvironmentChip slot="chat-1" />) })
    await waitFor(() => expect(local.queryClient.isFetching({ queryKey: slotEnvironmentQueryKey('chat-1') })).toBe(0))
    expect(screen.queryByTestId('composer-environment-chip')).toBeNull()
    local.unmount()

    vi.spyOn(api, 'chatSlotEnvironment').mockRejectedValue(new ApiError(403, 'owner_only', '{"code":"owner_only"}'))
    const guest = renderWithProviders(<SessionEnvironmentChip slot="chat-2" />)
    await waitFor(() => expect(guest.queryClient.getQueryState(slotEnvironmentQueryKey('chat-2'))?.status).toBe('error'))
    expect(screen.queryByTestId('composer-environment-chip')).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()

    expect.soft(chunk.evaluations, `opening these chats evaluated SessionEnvironmentChip ${chunk.evaluations} time(s); it draws nothing there`).toBe(0)
    const reads = read.mock.calls.filter(([slot]) => slot === 'chat-1').length
    expect.soft(reads, `the chat with no profile was read ${reads} time(s) across one turn; the hidden chip should add none`).toBe(1)
  })

  it('loads and draws the chip once the chat has a profile to offer, or a failed read to report', async () => {
    vi.spyOn(api, 'chatSlotEnvironment').mockResolvedValue({ profile: null, profiles: [DEV] })
    const offered = renderWithProviders(<SessionEnvironmentChip slot="chat-3" />)
    expect(await screen.findByTestId('composer-environment-chip', {}, { timeout: CHUNK_SETTLE_TIMEOUT_MS })).toBeInTheDocument()
    expect(chunk.evaluations).toBe(1)
    offered.unmount()

    // A chat still bound to a removed profile keeps its chip.
    vi.spyOn(api, 'chatSlotEnvironment').mockResolvedValue({ profile: 'gone', profiles: [] })
    const bound = renderWithProviders(<SessionEnvironmentChip slot="chat-5" />)
    expect(await screen.findByTestId('composer-environment-chip', {}, { timeout: CHUNK_SETTLE_TIMEOUT_MS })).toBeInTheDocument()
    bound.unmount()

    // Switching from a chat with nothing to offer to one with a profile draws it.
    const switchedReads = vi.spyOn(api, 'chatSlotEnvironment').mockImplementation(async (slot) => (
      slot === 'chat-6' ? { profile: null, profiles: [] } : { profile: null, profiles: [DEV] }
    ))
    const switching = renderWithProviders(<SessionEnvironmentChip slot="chat-6" />)
    await waitFor(() => expect(switching.queryClient.getQueryState(slotEnvironmentQueryKey('chat-6'))?.status).toBe('success'))
    expect(screen.queryByTestId('composer-environment-chip')).toBeNull()
    switching.rerender(<SessionEnvironmentChip slot="chat-7" />)
    expect(await screen.findByTestId('composer-environment-chip', {}, { timeout: CHUNK_SETTLE_TIMEOUT_MS })).toBeInTheDocument()
    // And back: the chip goes, and a turn there sends no read of its own.
    switching.rerender(<SessionEnvironmentChip slot="chat-6" />)
    await waitFor(() => expect(screen.queryByTestId('composer-environment-chip')).toBeNull())
    await act(async () => { switching.rerender(<SessionEnvironmentChip slot="chat-6" disabled />) })
    await act(async () => { switching.rerender(<SessionEnvironmentChip slot="chat-6" />) })
    await waitFor(() => expect(switching.queryClient.isFetching({ queryKey: slotEnvironmentQueryKey('chat-6') })).toBe(0))
    expect(screen.queryByTestId('composer-environment-chip')).toBeNull()
    expect(switchedReads.mock.calls.filter(([slot]) => slot === 'chat-6')).toHaveLength(1)
    switching.unmount()

    const failing = vi.spyOn(api, 'chatSlotEnvironment').mockRejectedValue(new Error('environment read failed'))
    renderWithProviders(<SessionEnvironmentChip slot="chat-4" />)
    expect(await screen.findByRole('alert', {}, { timeout: CHUNK_SETTLE_TIMEOUT_MS })).toHaveTextContent('environment read failed')
    // The first attempt and its two retries (SLOT_ENVIRONMENT_RETRY), as before: no second round.
    expect(failing.mock.calls.filter(([slot]) => slot === 'chat-4')).toHaveLength(3)
  })
})
