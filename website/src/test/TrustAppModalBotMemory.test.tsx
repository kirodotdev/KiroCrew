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
  getAppBotMemory: vi.fn(),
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

beforeEach(() => {
  vi.resetAllMocks()
  // A fresh install has no record yet: the read answers 404.
  api.getAppBotMemory.mockRejectedValue(Object.assign(new Error('not installed'), { code: 'app_not_installed' }))
})

describe('TrustAppModal Bot memory choice', () => {
  it('starts a fresh install at read, and a read and write pick is what the approval sends', async () => {
    const { dialog, onConfirm } = renderModal({ ...BASE, ...trustGrants({ crewApi: ['bots:chat'] }) })
    const choice = dialog.getByTestId('trust-bot-memory')
    expect(within(choice).getByText(`${K}.heading`)).toBeTruthy()
    const [read, readWrite] = within(choice).getAllByRole('radio') as HTMLInputElement[]
    await vi.waitFor(() => expect(read.checked).toBe(true))
    expect(readWrite.checked).toBe(false)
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

  it('starts an installed app at the choice it holds, so read only narrows it', async () => {
    api.getAppBotMemory.mockResolvedValue({ memory: 'read_write' })
    const { dialog, onConfirm } = renderModal({ ...BASE, ...trustGrants({ crewApi: ['bots:chat'] }) })
    const [read, readWrite] = within(dialog.getByTestId('trust-bot-memory')).getAllByRole('radio') as HTMLInputElement[]
    await vi.waitFor(() => expect(readWrite.checked).toBe(true))
    fireEvent.click(read)
    fireEvent.click(confirmButton(dialog))
    expect(onConfirm).toHaveBeenLastCalledWith({ botMemory: 'read' })
  })

  it('holds the choice and the confirm while the setting cannot be read', async () => {
    api.getAppBotMemory.mockRejectedValue(new Error('Bot memory could not be read'))
    const { dialog, onConfirm } = renderModal({ ...BASE, ...trustGrants({ crewApi: ['bots:chat'] }) })
    expect(await dialog.findByText('Bot memory could not be read')).toBeTruthy()
    const group = dialog.getByTestId('trust-bot-memory') as HTMLFieldSetElement
    expect(group.disabled).toBe(true)
    for (const radio of within(group).getAllByRole('radio') as HTMLInputElement[]) expect(radio.checked).toBe(false)
    expect((confirmButton(dialog) as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(confirmButton(dialog))
    expect(onConfirm).not.toHaveBeenCalled()
  })

  it('says only the Bot memory was not saved when the approved action went through', () => {
    render(<TrustAppModal app={{ ...BASE, ...trustGrants({ crewApi: ['bots:chat'] }) }} pending={false} failed granted memoryUnsaved onCancel={() => {}} onConfirm={() => {}} />)
    const dialog = within(screen.getByRole('dialog'))
    expect(dialog.getByText(`${K}.not_saved`)).toBeTruthy()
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

  it('saves the confirmed choice after the approved action, read too', async () => {
    api.trustApp.mockResolvedValue({})
    api.setAppBotMemory.mockImplementation(async (_n: string, memory: string) => ({ memory }))
    const retry = vi.fn().mockResolvedValue(undefined)
    const { result } = renderHook(() => useTrustGate(retry), { wrapper })
    act(() => { result.current.open(BASE) })
    await act(async () => { await result.current.confirm({ botMemory: 'read' }) })
    expect(retry).toHaveBeenCalledWith('bridge')
    expect(api.setAppBotMemory).toHaveBeenLastCalledWith('bridge', 'read')
    act(() => { result.current.open(BASE) })
    await act(async () => { await result.current.confirm({ botMemory: 'read_write' }) })
    expect(api.setAppBotMemory).toHaveBeenLastCalledWith('bridge', 'read_write')
    expect(api.setAppBotMemory.mock.invocationCallOrder[1]).toBeGreaterThan(retry.mock.invocationCallOrder[1])
    // No choice on the modal (no bots:chat): nothing is written.
    act(() => { result.current.open(BASE) })
    await act(async () => { await result.current.confirm() })
    expect(api.setAppBotMemory).toHaveBeenCalledTimes(2)
  })

  it('saves nothing when the approved action failed or did not complete', async () => {
    api.trustApp.mockResolvedValue({})
    api.getApp.mockResolvedValue({ name: 'bridge' })
    for (const retry of [vi.fn().mockRejectedValue(new Error('install failed')), vi.fn().mockResolvedValue(false)]) {
      const { result, unmount } = renderHook(() => useTrustGate(retry), { wrapper })
      act(() => { result.current.open(BASE) })
      await act(async () => { await result.current.confirm({ botMemory: 'read_write' }) })
      expect(retry).toHaveBeenCalled()
      unmount()
    }
    expect(api.setAppBotMemory).not.toHaveBeenCalled()
  })

  it('says a failed save and Try again saves only the choice', async () => {
    api.trustApp.mockResolvedValue({})
    api.setAppBotMemory.mockRejectedValueOnce(new Error('busy')).mockResolvedValueOnce({ memory: 'read_write' })
    const retry = vi.fn().mockResolvedValue(undefined)
    const { result } = renderHook(() => useTrustGate(retry), { wrapper })
    act(() => { result.current.open(BASE) })
    await act(async () => { await result.current.confirm({ botMemory: 'read_write' }) })
    expect(result.current.failed).toBe(true)
    expect(result.current.memoryUnsaved).toBe(true)
    expect(result.current.target).not.toBeNull()
    // Try again with the owner now on read only: that choice is the one saved.
    await act(async () => { await result.current.confirm({ botMemory: 'read' }) })
    expect(retry).toHaveBeenCalledTimes(1)
    expect(api.setAppBotMemory).toHaveBeenLastCalledWith('bridge', 'read')
    expect(result.current.target).toBeNull()
  })
})
