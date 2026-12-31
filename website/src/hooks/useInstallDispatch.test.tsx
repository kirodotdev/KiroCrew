/**
 * The desktop install action shared by About and the agent install latch:
 * the dispatch latch, the armed state, and the Restart now action with the
 * shell's canRelaunch answer.
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, onlineManager } from '@tanstack/react-query'
import type { ReactNode } from 'react'

import { useInstallDispatch } from './useInstallDispatch'
import type { UpdateState } from './useUpdateSubscription'
import { api } from '../api/client'
import { WorkConfirmDeclined } from '../utils/workInFlight'

const original = window.updateAPI

function mount(update: UpdateState | null) {
  const qc = new QueryClient({ defaultOptions: { mutations: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  return renderHook((u: UpdateState | null) => useInstallDispatch(u), { initialProps: update, wrapper })
}

const downloaded = (extra: Partial<UpdateState> = {}) => ({ state: 'downloaded', version: '2.0.0', ...extra }) as UpdateState

// Nothing is running: with no gateway at all the button asks first.
beforeEach(() => { vi.spyOn(api, 'confirmRestartIfWorkRunning').mockResolvedValue() })

afterEach(() => {
  window.updateAPI = original
  vi.restoreAllMocks()
})

describe('useInstallDispatch', () => {
  it('latches after the install resolves, and resets when the state moves on', async () => {
    window.updateAPI = { install: vi.fn().mockResolvedValue({ ok: true }) } as unknown as UpdateAPI
    const hook = mount(downloaded())
    act(() => { hook.result.current.dispatchInstall() })
    await waitFor(() => expect(hook.result.current.installMutation.isSuccess).toBe(true))
    expect(hook.result.current.dispatched).toBe(true)
    // A newer version superseded the clicked one: the latch lets go.
    hook.rerender(downloaded({ version: '2.0.1' }))
    await waitFor(() => expect(hook.result.current.dispatched).toBe(false))
  })

  it('an armed update ends the latch and offers Restart now when the shell accepts it', async () => {
    const relaunch = vi.fn().mockResolvedValue({ ok: true })
    const canRelaunch = vi.fn().mockResolvedValue(true)
    window.updateAPI = { install: vi.fn(), relaunch, canRelaunch, armsOnQuit: true } as unknown as UpdateAPI
    const hook = mount(downloaded({ armed: true }))
    expect(hook.result.current.armed).toBe(true)
    expect(hook.result.current.dispatched).toBe(false)
    expect(hook.result.current.canArmOnQuit).toBe(true)
    await waitFor(() => expect(hook.result.current.canRestartNow).toBe(true))
    // Focus asks again; a refusal hides the action.
    canRelaunch.mockResolvedValue(false)
    act(() => { window.dispatchEvent(new Event('focus')) })
    await waitFor(() => expect(hook.result.current.canRestartNow).toBe(false))
    canRelaunch.mockResolvedValue(true)
    act(() => { document.dispatchEvent(new Event('visibilitychange')) })
    await waitFor(() => expect(hook.result.current.canRestartNow).toBe(true))
    act(() => { hook.result.current.restartNow() })
    await waitFor(() => expect(hook.result.current.restartNowPending).toBe(true))
    expect(relaunch).toHaveBeenCalledTimes(1)
    hook.unmount()
  })

  it('a refused relaunch, or a shell without relaunch, reports a failure', async () => {
    window.updateAPI = { install: vi.fn(), relaunch: vi.fn().mockResolvedValue({ ok: false, error: 'not here' }) } as unknown as UpdateAPI
    const hook = mount(downloaded({ armed: true }))
    expect(hook.result.current.canRestartNow).toBe(true)
    act(() => { hook.result.current.restartNow() })
    await waitFor(() => expect(hook.result.current.restartNowFailed).toBe(true))

    window.updateAPI = { install: vi.fn() } as unknown as UpdateAPI
    const bare = mount(downloaded({ armed: true }))
    expect(bare.result.current.canRestartNow).toBe(false)
    act(() => { bare.result.current.restartNow() })
    await waitFor(() => expect(bare.result.current.restartNowFailed).toBe(true))
  })

  it('Restart now asks while work is running: a no leaves the app open and shows no error', async () => {
    const relaunch = vi.fn().mockResolvedValue({ ok: true })
    window.updateAPI = { install: vi.fn(), relaunch } as unknown as UpdateAPI
    const ask = vi.spyOn(api, 'confirmRestartIfWorkRunning').mockRejectedValueOnce(new WorkConfirmDeclined('no'))
    const hook = mount(downloaded({ armed: true }))
    const press = async () => {
      await act(async () => { hook.result.current.restartNow() })
      await waitFor(() => expect(hook.result.current.restartNowPending).toBe(false))
    }
    await press()
    expect(ask).toHaveBeenCalledTimes(1)
    expect(hook.result.current.restartNowFailed).toBe(false)
    // The gateway's refusal of any restart is no "no": it shows.
    ask.mockRejectedValueOnce(new Error('the policy file is unreadable'))
    await press()
    await waitFor(() => expect(hook.result.current.restartNowFailed).toBe(true))
    expect(relaunch).not.toHaveBeenCalled()
    act(() => { hook.result.current.restartNow() })
    await waitFor(() => expect(relaunch).toHaveBeenCalledTimes(1))
  })

  it('Restart now asks and restarts while the browser is offline', async () => {
    onTestFinished(() => onlineManager.setOnline(true))
    onlineManager.setOnline(false)
    const relaunch = vi.fn().mockResolvedValue({ ok: true })
    window.updateAPI = { install: vi.fn(), relaunch } as unknown as UpdateAPI
    const ask = vi.spyOn(api, 'confirmRestartIfWorkRunning').mockResolvedValue()
    const hook = mount(downloaded({ armed: true }))
    act(() => { hook.result.current.restartNow() })
    await waitFor(() => expect(relaunch).toHaveBeenCalledTimes(1))
    expect(ask).toHaveBeenCalledTimes(1)
  })

  it('a failed canRelaunch probe hides Restart now', async () => {
    window.updateAPI = {
      install: vi.fn(),
      relaunch: vi.fn(),
      canRelaunch: vi.fn().mockRejectedValue(new Error('probe')),
    } as unknown as UpdateAPI
    const hook = mount(downloaded({ armed: true }))
    await waitFor(() => expect(window.updateAPI!.canRelaunch).toHaveBeenCalled())
    expect(hook.result.current.canRestartNow).toBe(false)
  })
})
