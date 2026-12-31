/**
 * The desktop agent panel (`/desktop-agent`) and the Permissions card: a
 * summon while a grant is missing shows the card in the panel, with Allow on
 * the row that needs it; with both grants on the panel shows none. Each summon
 * reads the grants again, since the reused panel never takes focus. Restart
 * Kiro Crew quits the app, and the request field's unsent words come back in
 * the relaunched app's panel. The fakes and helpers are
 * `src/test/desktopAgentPageSetup.tsx`'s; the card itself is
 * `PermissionsCard.test.tsx`'s.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { newQueryClient } from '../../api/queryClient'
import { createTestStore } from '../../test/helpers'
import { endDesktopAgentPageCase, field, fx, installBridge, mount, panel, ready, resetDesktopAgentPageCase, shortcut, state, type } from '../../test/desktopAgentPageSetup'
import { PANE_URL } from '../settings/computerUseSetup'
import { i18nT } from '../../i18n/t'
import { INPUT_MODE_STORAGE_KEY, UNSENT_WORDS_STORAGE_KEY } from './useDesktopAgentPanel'

type Readings = Record<string, string>

function installGrantBridge(readings: Readings | (() => Readings), answer: string | Promise<string> = 'asked') {
  const grant = {
    ask: vi.fn(async () => answer),
    state: vi.fn(async () => (typeof readings === 'function' ? readings() : readings)),
  }
  window.computerUseGrantAPI = grant
  return grant
}

/** The dashboard's own query defaults, under which nothing goes stale by itself. */
const APP_QUERIES = { ...newQueryClient().getDefaultOptions().queries }

beforeEach(() => {
  resetDesktopAgentPageCase()
  installBridge()
})

afterEach(() => {
  delete window.computerUseGrantAPI
  delete window.updateAPI
  endDesktopAgentPageCase()
})

/** The desktop app's plain quit and relaunch (`update:relaunch`), accepted. */
function installRelaunch(ok = true) {
  const relaunch = vi.fn(async () => ({ ok }))
  window.updateAPI = { relaunch } as unknown as UpdateAPI
  return relaunch
}

/** The panel's document going away, as it does when the app quits. */
const documentGoes = () => act(() => { window.dispatchEvent(new Event('pagehide')) })

describe('desktop agent panel: the Permissions card', () => {
  it('shows in the panel while a grant is missing, and its Allow asks from the click', async () => {
    const grant = installGrantBridge({ accessibility: 'missing', screen_recording: 'granted' })
    mount(state('idle'))
    await ready()
    const card = await screen.findByTestId('permissions-card')
    expect(within(screen.getByTestId('desktop-agent-island')).getByTestId('permissions-card')).toBe(card)
    expect(within(card).getByTestId('permissions-row-screen_recording')).toHaveAttribute('data-view', 'on')
    expect(grant.ask).not.toHaveBeenCalled()
    fireEvent.click(within(card).getByTestId('permissions-allow-accessibility'))
    await waitFor(() => expect(grant.ask).toHaveBeenCalledWith('accessibility'))
  })

  it('a missing grant is a mark on the icon, and a screen reader hears it there', async () => {
    fx.attends = false
    installGrantBridge({ accessibility: 'missing', screen_recording: 'granted' })
    mount(state('idle'))
    await ready()
    await waitFor(() => expect(screen.getByTestId('desktop-agent-icon-mark')).toHaveAttribute('data-mark', 'warning'))
    expect(screen.queryByTestId('permissions-card')).toBeNull()
    expect(screen.getByTestId('desktop-agent-note-said')).toHaveTextContent('Needs permission')
  })

  it('an Allow the app could not make keeps its way out while the panel is the icon', async () => {
    fx.attends = false
    installGrantBridge({ accessibility: 'missing', screen_recording: 'granted' }, 'unsupported')
    mount(state('idle'))
    await ready()
    const frame = screen.getByTestId('desktop-agent-frame')
    fireEvent.pointerEnter(frame, { pointerType: 'mouse' })
    fireEvent.click(await screen.findByTestId('permissions-allow-accessibility'))
    await screen.findByTestId('permissions-open-accessibility')
    fireEvent.pointerLeave(frame, { pointerType: 'mouse' })
    await waitFor(() => expect(screen.queryByTestId('permissions-card')).toBeNull())
    fireEvent.pointerEnter(frame, { pointerType: 'mouse' })
    await screen.findByTestId('permissions-card')
    expect(screen.getByTestId('permissions-open-accessibility')).toBeInTheDocument()
  })

  it('an Allow still out stays busy once the panel was the icon', async () => {
    fx.attends = false
    installGrantBridge({ accessibility: 'missing', screen_recording: 'granted' }, new Promise<string>(() => {}))
    mount(state('idle'))
    await ready()
    const frame = screen.getByTestId('desktop-agent-frame')
    fireEvent.pointerEnter(frame, { pointerType: 'mouse' })
    fireEvent.click(await screen.findByTestId('permissions-allow-accessibility'))
    await waitFor(() => expect(screen.getByTestId('permissions-allow-accessibility')).toBeDisabled())
    fireEvent.pointerLeave(frame, { pointerType: 'mouse' })
    await waitFor(() => expect(screen.queryByTestId('permissions-card')).toBeNull())
    fireEvent.pointerEnter(frame, { pointerType: 'mouse' })
    expect(await screen.findByTestId('permissions-allow-accessibility')).toBeDisabled()
  })

  it('during a run the icon has no mark for a grant, which the run\'s row could not explain', async () => {
    fx.attends = false
    const grant = installGrantBridge({ accessibility: 'missing', screen_recording: 'granted' })
    mount(state('running'))
    await waitFor(() => expect(screen.getByTestId('desktop-agent-ring')).toHaveAttribute('data-ring', 'working'))
    await waitFor(() => expect(grant.state).toHaveBeenCalled())
    await act(async () => {})
    expect(screen.queryByTestId('desktop-agent-icon-mark')).toBeNull()
  })

  it('a restart the app refused still says so once the panel was the icon', async () => {
    fx.attends = false
    installRelaunch(false)
    installGrantBridge({ accessibility: 'granted', screen_recording: 'restart' })
    mount(state('idle'))
    await ready()
    const frame = screen.getByTestId('desktop-agent-frame')
    fireEvent.pointerEnter(frame, { pointerType: 'mouse' })
    fireEvent.click(await screen.findByTestId('permissions-restart-screen_recording'))
    fireEvent.pointerLeave(frame, { pointerType: 'mouse' })
    await waitFor(() => expect(screen.queryByTestId('permissions-card')).toBeNull())
    fireEvent.pointerEnter(frame, { pointerType: 'mouse' })
    expect(await screen.findByText(i18nT('desktopAgent.permissions.restart_failed'))).toBeInTheDocument()
  })

  it('shows nothing while both grants are on', async () => {
    const grant = installGrantBridge({ accessibility: 'granted', screen_recording: 'granted' })
    mount(state('idle'))
    await ready()
    await waitFor(() => expect(grant.state).toHaveBeenCalled())
    expect(screen.queryByTestId('permissions-card')).toBeNull()
  })

  it('a summon reads the grants again: a grant turned on elsewhere drops the card, one turned off brings it back', async () => {
    // Typing, so a second press summons again rather than ending a listen.
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    let readings: Readings = { accessibility: 'missing', screen_recording: 'granted' }
    const grant = installGrantBridge(() => readings)
    mount(state('idle'), createTestStore(), APP_QUERIES)
    await ready()
    await screen.findByTestId('permissions-card')
    readings = { accessibility: 'granted', screen_recording: 'granted' }
    act(() => shortcut())
    await waitFor(() => expect(screen.queryByTestId('permissions-card')).toBeNull())
    readings = { accessibility: 'missing', screen_recording: 'granted' }
    act(() => shortcut())
    expect(await screen.findByTestId('permissions-allow-accessibility')).toBeInTheDocument()
    expect(grant.ask).not.toHaveBeenCalled()
  })

  it('a grant read that fails says so in the panel, with Retry and no hand-off', async () => {
    const grant = installGrantBridge({ accessibility: 'granted', screen_recording: 'granted' })
    grant.state.mockRejectedValueOnce(new Error('computer-use:grant-state is restricted to the local dashboard'))
    mount(state('idle'))
    await ready()
    const notice = await screen.findByTestId('permissions-read-error')
    expect(within(screen.getByTestId('desktop-agent-island')).getByTestId('permissions-read-error')).toBe(notice)
    expect(notice).toHaveTextContent('Could not check permissions')
    expect(within(notice).queryByRole('button', { name: /ask the agent/i })).toBeNull()
    // Both grants read on once the read answers, so the card goes.
    fireEvent.click(screen.getByTestId('permissions-retry'))
    await waitFor(() => expect(screen.queryByTestId('permissions-card')).toBeNull())
  })

  it('after an ask the app could not make, Open System Settings opens the pane from the panel', async () => {
    installGrantBridge({ accessibility: 'missing', screen_recording: 'granted' }, 'unsupported')
    mount(state('idle'))
    await ready()
    const card = await screen.findByTestId('permissions-card')
    fireEvent.click(within(card).getByTestId('permissions-allow-accessibility'))
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    fireEvent.click(await within(card).findByTestId('permissions-open-accessibility'))
    // The panel's window-open handler hands exactly this URL to the OS (desktop-agent-panel.test.js).
    expect(open).toHaveBeenCalledWith(PANE_URL.accessibility, '_blank', 'noopener,noreferrer')
  })

  it('keeps the empty typing face open with its card when the field loses the keys, as when Open System Settings takes them', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    installGrantBridge({ accessibility: 'missing', screen_recording: 'granted' })
    mount(state('idle'))
    await ready()
    await screen.findByTestId('permissions-card')
    expect(panel()).toHaveAttribute('data-view', 'pill')
    act(() => { fireEvent.blur(field(), { relatedTarget: null }) })
    await act(async () => {})
    expect(panel()).toHaveAttribute('data-view', 'pill')
    expect(screen.getByTestId('permissions-card')).toBeInTheDocument()
    expect(field()).toBeInTheDocument()
  })
})

describe('desktop agent panel: Restart Kiro Crew keeps the unsent request', () => {
  const WORDS = 'open the quarterly report in Numbers'

  it('the request field\'s unsent words are in the relaunched panel\'s field, and parked no longer', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    installGrantBridge({ accessibility: 'granted', screen_recording: 'restart' })
    const relaunch = installRelaunch()
    const before = mount(state('idle'))
    await ready()
    type(WORDS)
    fireEvent.click(await screen.findByTestId('permissions-restart-screen_recording'))
    await waitFor(() => expect(relaunch).toHaveBeenCalledTimes(1))
    documentGoes()
    before.unmount()
    expect(localStorage.getItem(UNSENT_WORDS_STORAGE_KEY)).toBe(WORDS)

    mount(state('idle'))
    await ready()
    expect(field()).toHaveValue(WORDS)
    expect(localStorage.getItem(UNSENT_WORDS_STORAGE_KEY), 'taken back once').toBeNull()
  })

  it('a later document gets them only once, and an empty field parks nothing', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    installGrantBridge({ accessibility: 'granted', screen_recording: 'granted' })
    localStorage.setItem(UNSENT_WORDS_STORAGE_KEY, WORDS)
    const first = mount(state('idle'))
    await ready()
    expect(field()).toHaveValue(WORDS)
    expect(localStorage.getItem(UNSENT_WORDS_STORAGE_KEY)).toBeNull()
    type('')
    first.unmount()

    const second = mount(state('idle'))
    await ready()
    expect(field()).toHaveValue('')
    type('   ')
    documentGoes()
    second.unmount()
    expect(localStorage.getItem(UNSENT_WORDS_STORAGE_KEY)).toBeNull()
  })

  it('a page shown again from the back/forward cache keeps its words in its own field only', async () => {
    localStorage.setItem(INPUT_MODE_STORAGE_KEY, 'typing')
    installGrantBridge({ accessibility: 'granted', screen_recording: 'granted' })
    mount(state('idle'))
    await ready()
    type(WORDS)
    documentGoes()
    expect(localStorage.getItem(UNSENT_WORDS_STORAGE_KEY)).toBe(WORDS)
    act(() => { window.dispatchEvent(Object.defineProperty(new Event('pageshow'), 'persisted', { value: true })) })
    expect(localStorage.getItem(UNSENT_WORDS_STORAGE_KEY)).toBeNull()
    expect(field()).toHaveValue(WORDS)
  })
})
