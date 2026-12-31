/**
 * A Split View pane that goes offline closes its open agent, model and project
 * pickers, as the main composer does: a pick there needs the gateway, and a
 * picker left open would close on a refused pick as if it had applied.
 */
import { describe, it, expect, vi } from 'vitest'
import { act } from '@testing-library/react'
import { renderHookWithProviders, createTestStore } from './helpers'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))

import { useChatPanePickerModels } from '../components/useChatPanePickers'
import { useProvider } from '../providers'
import { useAppDispatch } from '../store'

describe('Split View pickers offline', () => {
  it('close when the pane drops its link', () => {
    const store = createTestStore()
    const { result } = renderHookWithProviders(() => useChatPanePickerModels({
      slotKey: 'chat-1', paneSlot: undefined as never, provider: useProvider(), dispatch: useAppDispatch(), dashCfg: undefined,
    }), { store })
    act(() => { store.dispatch(sseConnected()) })
    act(() => { result.current.agentDD.setOpen(true); result.current.modelDD.setOpen(true); result.current.setProjectPickerOpen(true) })
    expect(result.current.modelDD.open).toBe(true)
    act(() => { store.dispatch(sseDisconnected()) })
    expect(result.current.agentDD.open).toBe(false)
    expect(result.current.modelDD.open).toBe(false)
    expect(result.current.projectPickerOpen).toBe(false)
  })
})
