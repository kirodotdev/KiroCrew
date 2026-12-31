/**
 * The install approval offers the Bot memory of an app whose Crew API grant holds
 * `bots:chat`: `read` by default, `read_write` only when the owner picks it, and the
 * trust gate stores `read_write` alone (`PUT /api/apps/{name}/bot-memory`).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, cleanup, fireEvent, render, renderHook, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'

const api = vi.hoisted(() => ({
  trustApp: vi.fn(),
  untrustApp: vi.fn(),
  getApp: vi.fn(),
  setAppBotMemory: vi.fn(),
}))
vi.mock('../api/client', () => ({ api }))
vi.mock('../i18n/t', () => ({
  i18nT: (key: string, vars?: Record<string, unknown>) =>
    vars && Object.keys(vars).length ? `${key} ${Object.values(vars).join(' ')}` : key,
}))

import TrustAppModal, { useTrustGate, type TrustAppTarget } from '../components/appstore/TrustAppModal'
import { trustGrants } from '../components/appstore/trustGrants'

const K = 'components.appstore.botMemoryChoice'

const BASE: TrustAppTarget = {
  name: 'bridge',
  displayName: 'Bridge',
  origin: 'registry',
  trustRepository: 'https://git.example.test/org/bridge',
  retryInstalls: true,
}

function renderModal(app: TrustAppTarget, onConfirm = vi.fn()) {
  render(<TrustAppModal app={app} pending={false} failed={false} granted={false} onCancel={() => {}} onConfirm={onConfirm} />)
  return { dialog: within(screen.getByRole('dialog')), onConfirm }
}

function confirmButton(dialog: ReturnType<typeof within>) {
  const buttons = dialog.getAllByRole('button')
  return buttons[buttons.length - 1]
}

beforeEach(() => { vi.resetAllMocks() })

describe('TrustAppModal Bot memory choice', () => {
  it('starts at read, and a read and write pick is what the approval sends', () => {
    const { dialog, onConfirm } = renderModal({ ...BASE, ...trustGrants({ crewApi: ['bots:chat'] }) })
    const choice = dialog.getByTestId('trust-bot-memory')
    expect(within(choice).getByText(`${K}.heading`)).toBeTruthy()
    const [read, readWrite] = within(choice).getAllByRole('radio') as HTMLInputElement[]
    expect([read.checked, readWrite.checked]).toEqual([true, false])
    fireEvent.click(confirmButton(dialog))
    expect(onConfirm).toHaveBeenLastCalledWith({ botMemory: 'read' })
    const scopes = dialog.getByTestId('trust-crew-api-scopes')
    // The scope line says what the choice gives: read only, then read and save.
    expect(within(scopes).getByText(/crew_api_scope_bots_chat /)).toBeTruthy()
    fireEvent.click(readWrite)
    expect(within(scopes).getByText(/crew_api_scope_bots_chat_writes /)).toBeTruthy()
    fireEvent.click(confirmButton(dialog))
    expect(onConfirm).toHaveBeenLastCalledWith({ botMemory: 'read_write' })
  })

  it('offers no choice to an app whose grant runs no Bot turn', () => {
    for (const crewApi of [['bots:read'], ['responses:write'], []]) {
      const { dialog, onConfirm } = renderModal({ ...BASE, ...trustGrants({ crewApi }) })
      expect(dialog.queryByTestId('trust-bot-memory')).toBeNull()
      fireEvent.click(confirmButton(dialog))
      expect(onConfirm).toHaveBeenLastCalledWith(undefined)
      cleanup()
    }
  })
})

describe('useTrustGate Bot memory', () => {
  function wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>
  }

  it('stores read and write after the approved action, and writes nothing for read', async () => {
    api.trustApp.mockResolvedValue({})
    api.setAppBotMemory.mockResolvedValue({ memory: 'read_write' })
    const retry = vi.fn().mockResolvedValue(undefined)
    const { result } = renderHook(() => useTrustGate(retry), { wrapper })
    act(() => { result.current.open(BASE) })
    await act(async () => { await result.current.confirm({ botMemory: 'read' }) })
    expect(retry).toHaveBeenCalledWith('bridge')
    expect(api.setAppBotMemory).not.toHaveBeenCalled()
    act(() => { result.current.open(BASE) })
    await act(async () => { await result.current.confirm({ botMemory: 'read_write' }) })
    expect(api.setAppBotMemory).toHaveBeenCalledWith('bridge', 'read_write')
    expect(api.setAppBotMemory.mock.invocationCallOrder[0]).toBeGreaterThan(retry.mock.invocationCallOrder[1])
  })

  it('stores no memory when the approved action failed', async () => {
    api.trustApp.mockResolvedValue({})
    api.getApp.mockResolvedValue({ name: 'bridge' })
    const retry = vi.fn().mockRejectedValue(new Error('install failed'))
    const { result } = renderHook(() => useTrustGate(retry), { wrapper })
    act(() => { result.current.open(BASE) })
    await act(async () => { await result.current.confirm({ botMemory: 'read_write' }) })
    expect(api.setAppBotMemory).not.toHaveBeenCalled()
  })
})
