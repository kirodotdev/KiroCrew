import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { configureStore } from '@reduxjs/toolkit'
import React from 'react'
import ModelEffortDropdown from '../components/ModelEffortDropdown'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import { api } from '../api/client'
import { i18nT } from '../i18n/t'

/**
 * A Claude Code session in auto mode gets an Auto mode switch in the model picker
 * that only turns off: it reads on, a click moves the session out of auto mode, and
 * once that is answered the switch stays, off and disabled, saying why. A session
 * never in auto mode shows none.
 */

const SLOT = 'dashboard:1'
const CAPS_KEY = ['slot-selection-capabilities', SLOT]

const baseProps = {
  anchorRect: { right: 400, top: 300 } as DOMRect,
  dropdownRef: React.createRef<HTMLDivElement>(),
  inputRef: React.createRef<HTMLInputElement>(),
  models: [{ name: 'claude-opus-4.8' }],
  activeModel: 'claude-opus-4.8',
  onSelectModel: vi.fn(),
  filter: '',
  setFilter: vi.fn(),
  onClose: vi.fn(),
  hasEffort: false,
  slot: SLOT,
  currentEffort: '',
  onListKeyDown: vi.fn(),
}

function wrap(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  qc.setQueryData(CAPS_KEY, { known: true, auto_mode: true })
  const store = configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
  })
  const tree = (node: React.ReactElement) => <Provider store={store}><QueryClientProvider client={qc}>{node}</QueryClientProvider></Provider>
  render(tree(ui))
  return { qc }
}

/** The picker fed from the cached read, as the chat page feeds it. */
function FromRead() {
  const caps = useQuery<{ auto_mode?: boolean }>({ queryKey: CAPS_KEY, queryFn: () => new Promise(() => {}), enabled: false })
  return <ModelEffortDropdown {...baseProps} autoMode={caps.data?.auto_mode} />
}

const autoSwitch = () => screen.getByRole('switch', { name: i18nT('components.autoModeToggle.label') })

function expectOffAndDisabled() {
  const toggle = autoSwitch()
  expect(toggle.getAttribute('aria-checked')).toBe('false')
  expect(toggle.getAttribute('aria-disabled')).toBe('true')
  expect(document.getElementById(toggle.getAttribute('aria-describedby') ?? '')?.textContent)
    .toBe(i18nT('components.autoModeToggle.hint_off'))
}

afterEach(() => { vi.restoreAllMocks() })

describe('ModelEffortDropdown — Auto mode switch', () => {
  it('reads on, turns the session out of auto mode, then stays off and disabled', async () => {
    const leave = vi.spyOn(api, 'chatSlotLeaveAutoMode').mockResolvedValue({ ok: true, auto_mode: false })
    const { qc } = wrap(<FromRead />)
    const toggle = autoSwitch()
    expect(toggle.getAttribute('aria-checked')).toBe('true')
    expect(toggle.getAttribute('aria-disabled')).toBeNull()
    expect(screen.getByText(i18nT('components.autoModeToggle.hint'))).toBeTruthy()

    fireEvent.click(toggle)

    await waitFor(() => expect(leave).toHaveBeenCalledWith(SLOT))
    await waitFor(() => expect(qc.getQueryData<{ auto_mode?: boolean }>(CAPS_KEY)?.auto_mode).toBe(false))
    await waitFor(() => expectOffAndDisabled())
    fireEvent.click(autoSwitch())
    expect(leave).toHaveBeenCalledTimes(1)
  })

  it('draws a switch already turned off in this chat off and disabled', () => {
    wrap(<ModelEffortDropdown {...baseProps} autoMode={false} />)
    expectOffAndDisabled()
  })

  it('shows no switch when the session was never in auto mode', () => {
    wrap(<ModelEffortDropdown {...baseProps} />)
    expect(screen.queryByRole('switch', { name: i18nT('components.autoModeToggle.label') })).toBeNull()
  })
})
