/**
 * The Ask Kiro Crew card's row for the approval mode of a new chat. The touch path
 * renders a native <select>, which jsdom can drive directly.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { api } from '../../api/client'
import { claimOutageBanner, noteTransportRejection, noteTransportResponse } from '../../api/transportHealth'
import { ApiError } from '../../api/apiError'
import { createTestStore, renderWithProviders } from '../../test/helpers'
import { i18nT } from '../../i18n/t'
import DesktopAgentStartModeRow from './DesktopAgentStartModeRow'

const device = vi.hoisted(() => ({ touch: true }))
vi.mock('../../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => device.touch }))

const LABEL = 'Approval mode for new chats'
const KEY = 'computer_use.desktop_agent.start_mode'
let stored: string | undefined
let allChats: string

/** The config as a read and a save both answer it. */
const inEffect = () => ({ computer_use: { desktop_agent: { start_mode: stored } }, dashboard: { default_approval_mode: allChats } })

function renderRow(disabled: string[] = []) {
  const store = createTestStore({ dashboard: { status: { disabled_approval_modes: disabled } } as never })
  return renderWithProviders(<DesktopAgentStartModeRow />, { store })
}

const row = () => screen.getByRole<HTMLSelectElement>('combobox', { name: LABEL })

/** The select once the mode is read: the touch path mounts another one then. */
async function select(): Promise<HTMLSelectElement> {
  await waitFor(() => expect(row()).not.toBeDisabled())
  return row()
}

/** Each mode with its one line, as the open list has them. */
const ROWS = ['Normal \u2014 Asks before making changes.', 'Reads \u2014 Also searches memory and past chats.', 'Approve for me \u2014 Approves routine actions. When unsure, asks or refuses.']

const shownIn = (el: HTMLSelectElement) => el.selectedOptions[0].textContent
const offered = (el: HTMLSelectElement) => Array.from(el.options).filter(o => !o.hidden).map(o => o.textContent)

beforeEach(() => {
  device.touch = true
  stored = 'approve_for_me'
  allChats = 'off'
  vi.spyOn(api, 'kirocrewConfig').mockImplementation(async () => inEffect())
  vi.spyOn(api, 'patchConfig').mockImplementation(async (_path, value) => { stored = String(value); return inEffect() as never })
})

afterEach(() => { vi.restoreAllMocks() })

describe('DesktopAgentStartModeRow', () => {
  it('shows the stored mode and writes a chosen Normal as its own value', async () => {
    renderRow()
    const el = await select()
    expect(el.value).toBe('approve_for_me')
    expect(offered(el)).toEqual(ROWS)
    fireEvent.change(el, { target: { value: 'normal' } })
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith(KEY, 'normal'))
    await waitFor(() => expect(el.value).toBe('normal'))
  })

  it('says what each mode lets through in the open list alone: the row is a name and a control', async () => {
    device.touch = false
    renderRow()
    const trigger = await screen.findByRole('combobox', { name: LABEL })
    await waitFor(() => expect(trigger).toHaveTextContent(/^Approve for me$/))
    expect(document.body).not.toHaveTextContent('Asks before making changes.')
    fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(trigger)
    expect(screen.getAllByRole('option').map(o => o.textContent)).toEqual(ROWS.map(row => row.replace(' \u2014', '')))
  })

  it('is not drawn for a gateway from before the setting, which names no mode', async () => {
    stored = undefined
    renderRow()
    await waitFor(() => expect(screen.queryByRole('combobox', { name: LABEL })).toBeNull())
    expect(api.kirocrewConfig).toHaveBeenCalled()
  })

  it('leaves a failed read to the connection banner while that shows, its Retry too', async () => {
    vi.spyOn(api, 'kirocrewConfig').mockRejectedValue(new Error('offline'))
    noteTransportRejection('/api/status', new TypeError('Failed to fetch'), 0)
    renderRow()
    await screen.findByTestId('desktop-agent-start-mode-retry')
    let release!: () => void
    act(() => { release = claimOutageBanner() })
    try {
      expect(screen.queryByTestId('desktop-agent-start-mode-unread')).toBeNull()
      expect(screen.queryByTestId('desktop-agent-start-mode-retry')).toBeNull()
    } finally {
      act(release)
      await act(() => noteTransportResponse('/api/status', new Response('{}', { status: 200 }), 1))
    }
  })

  it('offers no mode the policy disables and shows Normal in its place', async () => {
    renderRow(['approve_for_me'])
    const el = await select()
    expect(shownIn(el)).toBe('Normal')
    expect(offered(el)).toEqual(ROWS.slice(0, 2))
    // Not picked yet: a pick of the mode it shows is stored, and stays when the policy goes.
    fireEvent.change(el, { target: { value: 'normal' } })
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith(KEY, 'normal'))
  })

  it.each([
    ['approve_for_me', ['approve_for_me'], 'Reads'],
    ['approve_for_me', ['approve_for_me', 'trust_reads'], 'Normal'],
    ['trust_reads', ['trust_reads'], 'Normal'],
  ])('with Reads for all chats, %s with %j disabled shows %s, as the chat starts', async (mode, disabled, shown) => {
    stored = mode
    allChats = 'trust_reads'
    renderRow(disabled)
    expect(shownIn(await select())).toBe(shown)
  })

  it.each([
    ['trust_reads', 'approve_for_me', 'Reads', [false, false, true]],
    ['normal_all_chats', 'approve_for_me', 'Normal', [false, true, true]],
    ['trust_reads', 'normal', 'Normal', [false, false, true]],
    ['trust', 'approve_for_me', 'Approve for me', [false, false, false]],
  ])('with %s for all chats and %s stored shows %s, as the chat starts, and why the wider ones wait', async (every, mode, shown, off) => {
    allChats = every
    stored = mode
    renderRow()
    const el = await select()
    expect(shownIn(el)).toMatch(new RegExp(`^${shown}( \\u2014|$)`))
    const rows = Array.from(el.options).filter(o => !o.hidden)
    expect(rows.map(o => o.disabled)).toEqual(off)
    expect(rows.map(o => o.textContent?.includes('Off while Default Approval Mode is stricter.'))).toEqual(off)
  })

  it('claims no mode while the config is unread, says so and reads it again', async () => {
    const read = vi.spyOn(api, 'kirocrewConfig').mockRejectedValue(new Error('down'))
    renderRow()
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalled())
    expect(row()).toBeDisabled()
    expect(shownIn(row())).toBe('\u2014')
    const retry = await screen.findByTestId('desktop-agent-start-mode-retry')
    expect(screen.getByTestId('desktop-agent-start-mode-unread')).toHaveTextContent(i18nT('pages.settings.notificationsLearnedRules.switch_load_failed'))
    read.mockResolvedValue({ computer_use: { desktop_agent: { start_mode: 'normal' } } })
    fireEvent.click(retry)
    expect((await select()).value).toBe('normal')
    expect(screen.queryByTestId('desktop-agent-start-mode-unread')).toBeNull()
  })

  it('shows a mode saved elsewhere once the person comes back', async () => {
    renderRow()
    const el = await select()
    stored = 'normal'
    fireEvent.focus(window)
    await waitFor(() => expect(el.value).toBe('normal'))
  })

  it('says that the mode it still shows could not be read again', async () => {
    renderRow()
    const el = await select()
    vi.spyOn(api, 'kirocrewConfig').mockRejectedValue(new Error('down'))
    fireEvent.change(el, { target: { value: 'normal' } })
    await screen.findByTestId('desktop-agent-start-mode-unread')
    expect(el.value).toBe('normal')
  })

  it('shows the mode in effect that the save answers, not the one asked for', async () => {
    vi.spyOn(api, 'patchConfig').mockImplementation(async () => {
      vi.spyOn(api, 'kirocrewConfig').mockRejectedValue(new Error('down'))
      return { computer_use: { desktop_agent: { start_mode: 'normal' } }, dashboard: { default_approval_mode: 'off' } } as never
    })
    renderRow()
    const el = await select()
    fireEvent.change(el, { target: { value: 'trust_reads' } })
    await screen.findByTestId('desktop-agent-start-mode-unread')
    expect(el.value).toBe('normal')
  })

  it('a save config.local.json refuses names the file', async () => {
    const error = 'config.local.json sets this key'
    vi.spyOn(api, 'patchConfig').mockRejectedValue(new ApiError(409, error, JSON.stringify({ code: 'config_overlay_owned', error })))
    renderRow()
    fireEvent.change(await select(), { target: { value: 'normal' } })
    await waitFor(() => expect(screen.getByTestId('desktop-agent-start-mode-error')).toHaveTextContent(error))
  })

  it('a save that fails says so with no hand-off and keeps the mode', async () => {
    vi.spyOn(api, 'patchConfig').mockRejectedValue(new Error('down'))
    renderRow()
    const el = await select()
    fireEvent.change(el, { target: { value: 'normal' } })
    const error = await screen.findByTestId('desktop-agent-start-mode-error')
    await waitFor(() => expect(error).toHaveTextContent('Could not save. Try again.'))
    expect(error).not.toHaveTextContent(i18nT('components.askAgent.ask_the_agent'))
    await waitFor(() => expect(el.value).toBe('approve_for_me'))
  })
})
