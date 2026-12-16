import { useState } from 'react'
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { grants, setupDoc } from '../../test/computerUseSetupFixtures'
import type { ComputerUseConfigData, ComputerUseSetupDoc, ComputerUseSetupState } from '../../api/client'

vi.mock('../../api/client', () => ({
  api: {
    getComputerUseConfig: vi.fn(),
    saveComputerUseConfig: vi.fn(),
    getComputerUseSetup: vi.fn(),
    runComputerUseSetupAction: vi.fn(),
    restartGateway: vi.fn(),
  },
  ApiError: class ApiError extends Error {},
}))

import { api } from '../../api/client'
import { ComputerUseSetupDialog } from './ComputerUseSetupDialog'
import { ComputerUseSetupStatus } from './ComputerUseSetupStatus'
import { privateDesktopAsks, retriesCheck, SETUP_POLL_MAX_MS, SETUP_POLL_MS, viewFor } from './computerUseSetup'
import { COMPUTER_USE_SETUP_QK } from '../../hooks/useComputerUseSetup'
import { securityHints } from './SecurityPanelConfigPending'
import { i18nT } from '../../i18n/t'

const getSetup = api.getComputerUseSetup as ReturnType<typeof vi.fn>
const runAction = api.runComputerUseSetupAction as ReturnType<typeof vi.fn>
const restartGateway = api.restartGateway as ReturnType<typeof vi.fn>

// Every test sets its own answers: none reaches the next test.
beforeEach(() => {
  vi.resetAllMocks()
})
afterEach(() => {
  vi.useRealTimers()
})

type Block = NonNullable<ComputerUseSetupDoc['private_desktop']>

function block(overrides: Partial<Block> = {}): Block {
  return { offered: true, state: 'off', display: '', size: '', missing: [], install_hint: '', apps: 0, reason: '', restart: '', ...overrides }
}

/** The session check's advice on a Linux computer with no desktop session. */
const NO_SESSION_ADVICE = 'start Kiro Crew from inside a desktop session to use computer use'
/** The session check's advice for a display forwarded over the network (`ssh -X`). */
const NETWORK_DISPLAY_ADVICE =
  'DISPLAY localhost:10.0 names an X server over the network, which Kiro Crew does not use. Run Kiro Crew on the computer whose desktop it should control, with a local DISPLAY such as :0.'
const NETWORK_DISPLAY: ComputerUseSetupDoc['session'] = { kind: 'x11', detail: 'X11 display localhost:10.0' }

/** The steps the backend gives: the offer, a desktop that waits or starts, and every
 *  problem, a host refused for good included, are on the check step. */
const VERIFY_CURRENT: ComputerUseSetupDoc['steps'] = [
  { id: 'verify', status: 'current' },
  { id: 'ready', status: 'pending' },
]
const VERIFY_FAILED: ComputerUseSetupDoc['steps'] = [
  { id: 'verify', status: 'failed' },
  { id: 'ready', status: 'pending' },
]

/** The offer's one line: who reaches the desktop, and the switch that ends it, with
 *  where that switch is. */
const OFFER_RISK =
  "Only this computer account can reach it. Apps the agent opens there can use this account's files and network until you turn off Private desktop in Settings › Computer Use."

/** The two refusals that clear only once Kiro Crew restarts, as the gateway words them. */
const UNCONFINED_LINE =
  'An agent session that started while the sandbox was off is still running. Restart Kiro Crew, then start the private desktop.'
const FOLDER_LINE =
  "The private desktop's folder /home/me/.kiro/crew/computer-use-desktop was removed or replaced while the gateway ran. Restart the gateway to use the private desktop."

/** The row's line while the desktop waits for a call, and while Computer Use is off. */
const IDLE_LINE = "Starts on the agent's next Computer Use action."
const CU_OFF_LINE = 'Starts once Computer Use is on.'

const NATIVE: ComputerUseSetupDoc['driver'] = { kind: 'native', version: '', installed: true, healthy: false }
const UPSTREAM: ComputerUseSetupDoc['driver'] = { kind: 'upstream', version: '0.47.8', installed: true, healthy: true }

/** A Linux gateway with no desktop session: the setup document with its block, on the
 *  built-in driver, which Linux `auto` picks and Start sets. */
function linuxDoc(state: ComputerUseSetupState, overrides: Partial<ComputerUseSetupDoc> & { block?: Partial<Block>; code?: string } = {}): ComputerUseSetupDoc {
  const { block: blockOverrides, code, ...rest } = overrides
  return setupDoc(state, {
    platform: 'linux',
    driver: NATIVE,
    session: { kind: 'none', detail: '' },
    steps: code ? VERIFY_FAILED : VERIFY_CURRENT,
    private_desktop: block(blockOverrides),
    problem: code ? { code, message: `reason for ${code}`, recoverable: code !== 'private_desktop_unavailable' } : null,
    ...rest,
  })
}

function config(overrides: Partial<ComputerUseConfigData> = {}): ComputerUseConfigData {
  return {
    enabled: true,
    supported: true,
    platform: 'linux',
    reason: '',
    max_tree_nodes: 1200,
    max_tree_depth: 64,
    text_limit: 500,
    attach_screenshot: true,
    screenshot_max_px: 1280,
    screenshot_jpeg_quality: 55,
    cursor_motion: false,
    cursor_motion_supported: false,
    keep_screen_awake: false,
    allowed_apps: [],
    extra_denied_apps: [],
    permissions: grants({ accessibility: 'unsupported', screen_recording: 'unsupported' }),
    limits: {},
    ...overrides,
  }
}

/** Advance fake time inside act, so every timer-driven update is flushed. */
async function tick(ms = 50) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}

const STARTING = linuxDoc('not_configured', { block: { state: 'starting' } })
const RUNNING = linuxDoc('ready', { block: { state: 'running', display: ':77', size: '1280x800' } })
const FAILED = linuxDoc('error', { code: 'private_desktop_failed', block: { state: 'failed' } })

/** Reads of the setup document `ms` from now bring, with *doc* their answer from here on. */
async function readsWithin(ms: number, doc?: ComputerUseSetupDoc): Promise<number> {
  if (doc) getSetup.mockResolvedValue(doc)
  const before = getSetup.mock.calls.length
  await tick(ms)
  return getSetup.mock.calls.length - before
}

async function openDialog(doc: ComputerUseSetupDoc, cfg: ComputerUseConfigData = config()) {
  getSetup.mockResolvedValue(doc)
  renderWithProviders(<ComputerUseSetupDialog open onOpenChange={vi.fn()} config={cfg} />)
  const dialog = await screen.findByTestId('cu-setup-dialog')
  await waitFor(() => expect(dialog.getAttribute('data-view')).not.toBe('loading'))
  return dialog
}

/** The view's actions: every button but the dialog's own close and a notice's
 *  hand-off. */
function footerButtons(dialog: HTMLElement): string[] {
  return within(dialog)
    .getAllByRole('button')
    .map(b => b.textContent?.trim() ?? '')
    .filter(text => text && text !== 'Close' && text !== 'Ask the agent')
}

const PRIVATE_CODES = [
  'private_desktop_missing',
  'private_desktop_unavailable',
  'private_desktop_failed',
  'private_desktop_crash_loop',
  'private_desktop_stuck',
]

describe('which view the private desktop asks for', () => {
  it('asks for its own view for the offer and for each of its problems', () => {
    expect(viewFor(linuxDoc('not_configured'))).toBe('private_desktop')
    for (const code of PRIVATE_CODES) {
      const state = code === 'private_desktop_unavailable' ? 'unsupported' : 'error'
      expect(viewFor(linuxDoc(state, { code })), code).toBe('private_desktop')
    }
  })

  it('keeps its own view when a refused Start puts the action\'s problem on the offer', () => {
    for (const code of ['action_failed', 'keystone_unreadable']) {
      const offer = linuxDoc('not_configured', { code })
      expect(privateDesktopAsks(offer), code).toBe(true)
      expect(viewFor(offer), code).toBe('private_desktop')
    }
  })

  it('tells Start from a desktop the next call starts by its key and driver, both on the check step', () => {
    for (const driver of [NATIVE, UPSTREAM]) {
      const offer = linuxDoc('not_configured', { driver })
      expect(offer.steps, driver.kind).toEqual(VERIFY_CURRENT)
      expect(privateDesktopAsks(offer), driver.kind).toBe(true)
    }
    expect(privateDesktopAsks(linuxDoc('not_configured', { block: { state: 'idle' } }))).toBe(false)
    expect(privateDesktopAsks(linuxDoc('not_configured', { block: { state: 'starting' } }))).toBe(false)
    // Another driver set while the key is on: Start sets the built-in one again.
    const another = linuxDoc('not_configured', { driver: UPSTREAM, block: { state: 'idle' } })
    expect(privateDesktopAsks(another)).toBe(true)
    expect(viewFor(another)).toBe('private_desktop')
  })

  it('leaves the desktop check its own views once the next call can start the desktop', () => {
    const idle = linuxDoc('not_configured', { block: { state: 'idle' } })
    expect(privateDesktopAsks(idle)).toBe(false)
    expect(viewFor(idle)).toBe('verify')
    const noApps = linuxDoc('error', { code: 'private_desktop_no_apps', block: { state: 'running' } })
    expect(viewFor(noApps)).toBe('error')
    expect(viewFor(linuxDoc('error', { code: 'verify_failed', block: { state: 'running' } }))).toBe('error')
    expect(viewFor(linuxDoc('ready', { block: { state: 'running' } }))).toBe('ready')
    // A check passed on an earlier start still holds while the desktop waits.
    expect(viewFor(linuxDoc('ready', { block: { state: 'idle' } }))).toBe('ready')
  })

  it('answers before the block for a disabled document and without a block', () => {
    expect(viewFor(linuxDoc('disabled'))).toBe('intro')
    expect(viewFor(linuxDoc('disabled', { code: 'private_desktop_missing' }))).toBe('intro')
    const plain = setupDoc('not_configured', { platform: 'linux' })
    expect(privateDesktopAsks(plain)).toBe(false)
    expect(viewFor(plain)).toBe('install')
  })

  it('counts an empty private desktop among the desktop checks that only a new check clears', () => {
    expect(retriesCheck(linuxDoc('error', { code: 'verify_failed' }))).toBe(true)
    expect(retriesCheck(linuxDoc('error', { code: 'private_desktop_no_apps' }))).toBe(true)
    expect(retriesCheck(linuxDoc('error', { code: 'private_desktop_failed' }))).toBe(false)
    expect(retriesCheck(linuxDoc('not_configured'))).toBe(false)
  })
})

describe('the setup dialog on a Linux gateway with no desktop session', () => {
  it('offers Start under who reaches it, with what it is in the title tip, and posts the start', async () => {
    const dialog = await openDialog(linuxDoc('not_configured', { user_action: 'Start the private desktop.' }))
    expect(dialog).toHaveAttribute('data-view', 'private_desktop')
    const heading = within(dialog).getByRole('heading', { name: 'Start a private desktop' })
    const what = 'A hidden screen on this computer where the agent opens apps.'
    const tip = within(heading.parentElement as HTMLElement).getByRole('button', { name: i18nT('components.infoTip.more_information') })
    expect(tip.getAttribute('title')).toBe(what)
    expect(within(dialog).queryByText(what)).toBeNull()
    const section = heading.closest('section') as HTMLElement
    expect(within(section).getAllByText(/./, { selector: 'p' }).map(p => p.textContent)).toEqual([
      OFFER_RISK,
    ])
    expect(screen.queryByTestId('cu-reset')).toBeNull()
    expect(footerButtons(dialog)).toEqual(['Start private desktop'])
    runAction.mockResolvedValue(STARTING)
    fireEvent.click(screen.getByTestId('cu-private-start'))
    await waitFor(() => expect(runAction).toHaveBeenCalledWith('start_private_desktop'))
  })

  it('names the switch that turns it off and where it is, by the labels the page shows', () => {
    const where = `${i18nT('nav.settings')} › ${i18nT('settings.tabs.computerUse.label')}`
    const risk = i18nT('pages.settings.computerUsePrivateDesktop.offer_risk')
    expect(risk).toContain(where)
    expect(risk).toContain(i18nT('pages.settings.computerUsePrivateDesktop.label'))
  })

  it('names the switch and where it is in every catalog, by that catalog\'s own labels', () => {
    const catalogs = import.meta.glob<Record<string, unknown>>('../../i18n/locales/*.json', { eager: true })
    const read = (root: unknown, key: string): string => {
      let at: unknown = root
      for (const part of key.split('.')) at = (at as Record<string, unknown> | undefined)?.[part]
      return typeof at === 'string' ? at : ''
    }
    const broken: string[] = []
    let checked = 0
    for (const [path, mod] of Object.entries(catalogs)) {
      // `en.json` holds none of these sections (`en.manual.json` does), and `en-XA` is
      // the generated pseudolocale, which brackets each value on its own.
      if (path.endsWith('/en.json') || path.endsWith('/en-XA.json')) continue
      const root = (mod as { default?: unknown }).default ?? mod
      const risk = read(root, 'pages.settings.computerUsePrivateDesktop.offer_risk')
      const where = `${read(root, 'nav.settings')} › ${read(root, 'settings.tabs.computerUse.label')}`
      const label = read(root, 'pages.settings.computerUsePrivateDesktop.label')
      checked += 1
      if (!risk || !label || !risk.includes(where) || !risk.includes(label)) broken.push(path)
    }
    expect(broken).toEqual([])
    expect(checked).toBeGreaterThanOrEqual(13)
  })

  it('opens on the offer with its title focused and the title tip closed', async () => {
    // As the card opens it: the offer already read, so the dialog shows it at once.
    const offer = linuxDoc('not_configured', { user_action: 'Start the private desktop.' })
    getSetup.mockResolvedValue(offer)
    const { queryClient, rerender } = renderWithProviders(<ComputerUseSetupDialog open={false} onOpenChange={vi.fn()} config={config()} />)
    queryClient.setQueryData(COMPUTER_USE_SETUP_QK, offer)
    rerender(<ComputerUseSetupDialog open onOpenChange={vi.fn()} config={config()} />)
    const dialog = await screen.findByTestId('cu-setup-dialog')
    expect(dialog).toHaveAttribute('data-view', 'private_desktop')
    const heading = within(dialog).getByRole('heading', { name: 'Start a private desktop' })
    const tip = within(heading.parentElement as HTMLElement).getByRole('button', { name: i18nT('components.infoTip.more_information') })
    await waitFor(() => expect(document.activeElement).toBe(heading))
    expect(tip).toHaveAttribute('aria-expanded', 'false')
    expect(tip.getAttribute('title')).toBe('A hidden screen on this computer where the agent opens apps.')
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it.each([
    ['runs', RUNNING],
    ['fails', FAILED],
  ])('reads the document again while the private desktop starts, until it %s', async (_end, end) => {
    vi.useFakeTimers()
    getSetup.mockResolvedValue(STARTING)
    renderWithProviders(<ComputerUseSetupDialog open onOpenChange={vi.fn()} config={config()} />)
    await tick()
    expect(screen.getByTestId('cu-setup-dialog')).toHaveAttribute('data-view', 'verify')
    expect(screen.getByRole('status')).toHaveTextContent(/^Starting\.$/)
    expect(await readsWithin(SETUP_POLL_MS * 2)).toBeGreaterThan(0)
    await readsWithin(SETUP_POLL_MS, end)
    expect(await readsWithin(SETUP_POLL_MAX_MS)).toBe(0)
  })

  it('stops reading a start that outlasts the bound and says it takes longer', async () => {
    vi.useFakeTimers()
    getSetup.mockResolvedValue(STARTING)
    renderWithProviders(<ComputerUseSetupDialog open onOpenChange={vi.fn()} config={config()} />)
    await tick()
    await tick(SETUP_POLL_MAX_MS + SETUP_POLL_MS)
    expect(screen.getByText(/taking longer than expected/i)).toBeInTheDocument()
    expect(await readsWithin(SETUP_POLL_MAX_MS)).toBe(0)
  })

  it('offers no Run check while the private desktop starts, and Check again once the start outlasts the bound', async () => {
    vi.useFakeTimers()
    getSetup.mockResolvedValue(STARTING)
    renderWithProviders(<ComputerUseSetupDialog open onOpenChange={vi.fn()} config={config()} />)
    await tick()
    const dialog = screen.getByTestId('cu-setup-dialog')
    expect(dialog).toHaveAttribute('data-view', 'verify')
    expect(within(dialog).getByRole('status')).toHaveTextContent(/^Starting\.$/)
    expect(footerButtons(dialog)).toEqual([])
    await tick(SETUP_POLL_MAX_MS + SETUP_POLL_MS)
    expect(footerButtons(dialog)).toEqual(['Check again'])
    // Check again only reads: it posts nothing, and once the start ended Run check is back.
    getSetup.mockResolvedValue(linuxDoc('not_configured', { block: { state: 'running', display: ':77' } }))
    fireEvent.click(within(dialog).getByRole('button', { name: /check again/i }))
    await tick()
    expect(footerButtons(dialog)).toEqual(['Run check'])
    expect(runAction).not.toHaveBeenCalled()
  })

  it('waits on a start that runs under a problem rather than offer Start again', async () => {
    const dialog = await openDialog(linuxDoc('error', { code: 'private_desktop_failed', block: { state: 'starting' } }))
    expect(dialog).toHaveAttribute('data-view', 'private_desktop')
    expect(footerButtons(dialog)).toEqual(['Check again'])
    expect(screen.queryByTestId('cu-private-start')).toBeNull()
  })

  it('shows a refused Start in its own view, never the driver install', async () => {
    const dialog = await openDialog(linuxDoc('not_configured'))
    runAction.mockResolvedValue(linuxDoc('not_configured', { code: 'action_failed' }))
    fireEvent.click(screen.getByTestId('cu-private-start'))
    expect(await within(dialog).findByRole('heading', { name: 'Private desktop is not running' })).toBeInTheDocument()
    expect(dialog).toHaveAttribute('data-view', 'private_desktop')
    expect(within(dialog).getByText('reason for action_failed')).toBeInTheDocument()
    expect(footerButtons(dialog)).toEqual(['Check again'])
    expect(runAction).toHaveBeenCalledTimes(1)
  })

  it('says nothing more than that one line, whatever the app lists hold', async () => {
    const dialog = await openDialog(linuxDoc('not_configured'), config({ allowed_apps: ['gedit', 'Firefox'] }))
    expect(dialog).not.toHaveTextContent(/gedit|Firefox|may open|watches/i)
  })

  it.each([
    ['private_desktop_missing', 'error', 'off', 'Install the missing programs', ['Check again']],
    ['private_desktop_unavailable', 'unsupported', 'off', 'Private desktop cannot run here', []],
    ['private_desktop_failed', 'error', 'off', 'Private desktop is not running', ['Check again']],
    // Stopped with the key on: only Start moves it, and Start checks the host again itself.
    ['private_desktop_failed', 'error', 'failed', 'Private desktop is not running', ['Start private desktop']],
    ['private_desktop_crash_loop', 'error', 'latched', 'Private desktop is not running', ['Start private desktop']],
    // It clears once its programs end, or with the restart its title names.
    ['private_desktop_stuck', 'error', 'stuck', 'Restart Kiro Crew', ['Restart Kiro Crew', 'Check again']],
  ] as const)('answers %s (%s, key %s) with its title and only the action that can move it', async (code, state, blockState, title, buttons) => {
    const dialog = await openDialog(linuxDoc(state, { code, block: { state: blockState }, user_action: 'Next step here.' }))
    expect(dialog).toHaveAttribute('data-view', 'private_desktop')
    expect(within(dialog).getByRole('heading', { name: title })).toBeInTheDocument()
    expect(footerButtons(dialog)).toEqual(buttons)
    // The reason, once, in the view's own notice; the title and the buttons are the step.
    expect(within(dialog).getAllByText(`reason for ${code}`)).toHaveLength(1)
    expect(screen.queryByTestId('cu-setup-problem')).toBeNull()
    expect(screen.queryByTestId('cu-reset')).toBeNull()
  })

  it('gives the command that installs the missing programs under their names', async () => {
    const command = 'Install them with: sudo dnf install -y xorg-x11-server-Xvfb openbox (also recommended: xdotool).'
    const doc = linuxDoc('error', { code: 'private_desktop_missing', block: { missing: ['Xvfb', 'openbox'], install_hint: command }, user_action: command })
    const dialog = await openDialog(doc)
    expect(within(dialog).getByText('reason for private_desktop_missing')).toBeInTheDocument()
    expect(within(dialog).getByTestId('cu-private-install').textContent).toBe(command)
    expect(dialog.textContent?.split(command)).toHaveLength(2)
  })

  it('names three stops as a state and leaves the step to Start', async () => {
    const latched = 'The private desktop stopped three times in ten minutes and no longer starts by itself.'
    const doc = linuxDoc('error', { code: 'private_desktop_crash_loop', block: { state: 'latched' }, user_action: 'Start the private desktop.' })
    const dialog = await openDialog({ ...doc, problem: { code: 'private_desktop_crash_loop', message: latched, recoverable: true } })
    expect(within(dialog).getByRole('heading', { name: 'Private desktop is not running' })).toBeInTheDocument()
    expect(dialog.textContent?.split(latched)).toHaveLength(2)
    expect(dialog.textContent).not.toContain('Start the private desktop')
    expect(within(dialog).getByTestId('cu-private-start')).toHaveTextContent('Start private desktop')
  })

  it.each([
    ['the offer', 'off'],
    ['three stops', 'latched'],
    ['a failed start with the key on', 'failed'],
  ] as const)('shows a running check over %s: no Start and no error until it ends', async (_name, blockState) => {
    const dialog = await openDialog(linuxDoc('validating', { block: { state: blockState } }))
    expect(dialog).toHaveAttribute('data-view', 'verify')
    expect(within(dialog).getByRole('status')).toHaveTextContent('Running the check…')
    expect(screen.queryByTestId('cu-private-start')).toBeNull()
    expect(within(dialog).queryByRole('alert')).toBeNull()
    expect(dialog).not.toHaveTextContent(/A check is running/)
  })

  it('closes from the view of a host refused for good', async () => {
    getSetup.mockResolvedValue(linuxDoc('unsupported', { code: 'private_desktop_unavailable' }))
    const onOpenChange = vi.fn()
    renderWithProviders(<ComputerUseSetupDialog open onOpenChange={onOpenChange} config={config()} />)
    const dialog = await screen.findByTestId('cu-setup-dialog')
    await waitFor(() => expect(dialog).toHaveAttribute('data-view', 'private_desktop'))
    const closes = within(dialog).getAllByRole('button', { name: /^close$/i })
    fireEvent.click(closes[closes.length - 1])
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })

  it('shows a Linux too old as that one plain line, with no tip naming what is too old', async () => {
    const line = 'This Linux version is too old for a private desktop.'
    const reason = 'The accessibility bus launcher on this computer keeps its bus outside XDG_RUNTIME_DIR, so the private desktop cannot run here.'
    const doc = linuxDoc('unsupported', { code: 'private_desktop_unavailable', block: { reason }, user_action: reason })
    const dialog = await openDialog({ ...doc, problem: { code: 'private_desktop_unavailable', message: line, recoverable: false } })
    const heading = within(dialog).getByRole('heading', { name: 'Private desktop cannot run here' })
    expect(within(heading.parentElement as HTMLElement).queryByRole('button', { name: i18nT('components.infoTip.more_information') })).toBeNull()
    expect(dialog.textContent?.split(line)).toHaveLength(2)
    // The cause stays in the document's reason and next step, for support, and is never shown.
    expect(dialog.innerHTML).not.toContain('XDG_RUNTIME_DIR')
    expect(within(dialog).getAllByRole('alert')).toHaveLength(1)
    expect(footerButtons(dialog)).toEqual([])
  })

  it('adds no title tip where the line already is the reason', async () => {
    const reason = 'reason for private_desktop_unavailable'
    const dialog = await openDialog(linuxDoc('unsupported', { code: 'private_desktop_unavailable', block: { reason } }))
    const heading = within(dialog).getByRole('heading', { name: 'Private desktop cannot run here' })
    expect(within(heading.parentElement as HTMLElement).queryByRole('button', { name: i18nT('components.infoTip.more_information') })).toBeNull()
  })

  it('reads the document again on Check again for missing programs', async () => {
    const dialog = await openDialog(linuxDoc('error', { code: 'private_desktop_missing' }))
    const reads = getSetup.mock.calls.length
    getSetup.mockResolvedValue(linuxDoc('not_configured'))
    fireEvent.click(within(dialog).getByRole('button', { name: /check again/i }))
    await waitFor(() => expect(getSetup.mock.calls.length).toBeGreaterThan(reads))
    expect(runAction).not.toHaveBeenCalled()
  })

  it('runs the desktop check again for an empty private desktop', async () => {
    const dialog = await openDialog(linuxDoc('error', { code: 'private_desktop_no_apps', block: { state: 'running' } }))
    expect(dialog).toHaveAttribute('data-view', 'error')
    expect(footerButtons(dialog)).toEqual(['Run check'])
    runAction.mockResolvedValue(linuxDoc('ready', { block: { state: 'running' } }))
    fireEvent.click(within(dialog).getByRole('button', { name: /run check/i }))
    await waitFor(() => expect(runAction).toHaveBeenCalledWith('verify'))
  })

  it.each([
    ['a session the sandbox does not hold', 'off', UNCONFINED_LINE, 'Check again'],
    ['a session the sandbox does not hold', 'failed', UNCONFINED_LINE, 'Start private desktop'],
    ['a folder removed while it ran', 'off', FOLDER_LINE, 'Check again'],
    ['a folder removed while it ran', 'failed', FOLDER_LINE, 'Start private desktop'],
  ] as const)('offers the restart of Kiro Crew, not Apply & Restart, beside %s, key %s', async (_what, state, line, next) => {
    const doc = linuxDoc('error', { code: 'private_desktop_failed', block: { state, restart: 'gateway', reason: line } })
    const dialog = await openDialog({ ...doc, problem: { code: 'private_desktop_failed', message: line, recoverable: true } })
    expect(dialog).toHaveAttribute('data-view', 'private_desktop')
    expect(dialog.textContent?.split(line)).toHaveLength(2)
    expect(footerButtons(dialog)).toEqual(['Restart Kiro Crew', next])
    expect(within(dialog).queryByRole('button', { name: 'Apply & Restart' })).toBeNull()
    // The restart is the one primary: Start is refused again until it ran.
    expect(within(dialog).getByTestId('cu-private-restart')).toHaveClass('busy-cue-primary')
    expect(within(dialog).getByRole('button', { name: next })).not.toHaveClass('busy-cue-primary')
    restartGateway.mockResolvedValue({ ok: true })
    const restart = within(dialog).getByTestId('cu-private-restart')
    fireEvent.click(restart)
    fireEvent.click(restart)
    await waitFor(() => expect(restartGateway).toHaveBeenCalledTimes(1))
    expect(runAction).not.toHaveBeenCalled()
  })

  it('offers no restart for any other refusal or failed start, nor beside another problem', async () => {
    const dialog = await openDialog(linuxDoc('error', { code: 'private_desktop_failed', block: { state: 'failed' } }))
    expect(footerButtons(dialog)).toEqual(['Start private desktop'])
    expect(within(dialog).getByTestId('cu-private-start')).toHaveClass('busy-cue-primary')
    cleanup()
    const off = await openDialog(linuxDoc('error', { code: 'private_desktop_failed' }))
    expect(footerButtons(off)).toEqual(['Check again'])
    cleanup()
    // The gateway's restart is the one a refusal waits on: a block word the gateway never
    // sends names no restart, so nothing but the reason's own step is offered.
    const other = await openDialog(linuxDoc('error', { code: 'private_desktop_failed', block: { state: 'failed', restart: 'sessions' as unknown as Block['restart'] } }))
    expect(footerButtons(other)).toEqual(['Start private desktop'])
    expect(within(other).getByTestId('cu-private-start')).toHaveClass('busy-cue-primary')
    cleanup()
    // Three stops lead with Start again, whatever the host check says now.
    const latched = await openDialog(linuxDoc('error', { code: 'private_desktop_crash_loop', block: { state: 'latched', restart: 'gateway' } }))
    expect(footerButtons(latched)).toEqual(['Start private desktop'])
    expect(within(latched).getByTestId('cu-private-start')).toHaveClass('busy-cue-primary')
  })

  it('restarts Kiro Crew for a stuck desktop on the second press, as the About tab does', async () => {
    const dialog = await openDialog(linuxDoc('error', { code: 'private_desktop_stuck', block: { state: 'stuck' } }))
    restartGateway.mockResolvedValue({ ok: true })
    const restart = within(dialog).getByTestId('cu-private-restart')
    fireEvent.click(restart)
    expect(restartGateway).not.toHaveBeenCalled()
    expect(restart).toHaveTextContent('Click again to restart')
    fireEvent.click(restart)
    await waitFor(() => expect(restartGateway).toHaveBeenCalledTimes(1))
    expect(runAction).not.toHaveBeenCalled()
  })

  it('says when the restart of Kiro Crew was refused', async () => {
    const dialog = await openDialog(linuxDoc('error', { code: 'private_desktop_stuck', block: { state: 'stuck' } }))
    restartGateway.mockRejectedValue(new Error('network'))
    const restart = within(dialog).getByTestId('cu-private-restart')
    fireEvent.click(restart)
    fireEvent.click(restart)
    expect(await within(dialog).findByText('Restart failed')).toBeInTheDocument()
  })
})

describe('the private desktop on the Settings card', () => {
  /** The card alone; its Set up and its switch's turn on call the returned spy. */
  function renderCard(doc: ComputerUseSetupDoc, part: 'summary' | 'details' = 'summary') {
    getSetup.mockResolvedValue(doc)
    const onOpenSetup = vi.fn()
    renderWithProviders(<ComputerUseSetupStatus onOpenSetup={onOpenSetup} permissions={grants()} part={part} />)
    return onOpenSetup
  }

  /** The card with the setup dialog it opens, as the Computer Use tab mounts them. */
  function CardWithDialog() {
    const [open, setOpen] = useState(false)
    return (
      <>
        <ComputerUseSetupStatus onOpenSetup={() => setOpen(true)} permissions={grants()} part="summary" />
        {open && <ComputerUseSetupDialog open onOpenChange={setOpen} config={config()} />}
      </>
    )
  }

  /** The private desktop's own switch on the card: the one switch the card has. */
  function privateSwitch(): HTMLElement {
    return screen.getByRole('switch', { name: 'Private desktop' })
  }

  /** The row, once the switch shows *checked* with *line* as its description. With
   *  *line* null the row has no line and the switch no description: off, the switch
   *  already says it, so the row reads its name alone. */
  async function rowShows(state: string, checked: boolean, line: string | null) {
    await waitFor(() => expect(screen.getByTestId('cu-private-row')).toHaveAttribute('data-state', state))
    const sw = privateSwitch()
    expect(sw).toHaveAttribute('aria-checked', String(checked))
    if (line === null) {
      expect(sw).not.toHaveAttribute('aria-describedby')
      expect(sw).toHaveAccessibleDescription('')
      expect(screen.queryByTestId('cu-private-status')).toBeNull()
      expect(screen.getByTestId('cu-private-row')).toHaveTextContent(/^Private desktop$/)
      return
    }
    expect(sw).toHaveAccessibleDescription(line)
    expect(screen.getByTestId('cu-private-status').textContent).toBe(line)
  }

  it('shows the running desktop as its switch, on, and switching it off stops it and keeps the row, off', async () => {
    renderCard(linuxDoc('ready', { block: { state: 'running', display: ':77', size: '1280x800', apps: 2 } }))
    const row = await screen.findByTestId('cu-private-row')
    await rowShows('running', true, 'Running.')
    // The switch is the row's one control, and its line is the only text under the name.
    expect(within(row).queryAllByRole('button')).toEqual([])
    expect(row).not.toHaveTextContent(/closes every app|stop|apps open/i)
    runAction.mockResolvedValue(linuxDoc('not_configured'))
    fireEvent.click(privateSwitch())
    await waitFor(() => expect(runAction).toHaveBeenCalledWith('stop_private_desktop'))
    await rowShows('off', false, null)
    expect(runAction).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('cu-open-setup')).toHaveTextContent('Continue setup')
  })

  it('keeps the row, off and with no line, while the key is off, and switching it on opens setup and posts nothing', async () => {
    const onOpenSetup = renderCard(linuxDoc('not_configured'))
    await rowShows('off', false, null)
    expect(privateSwitch()).not.toHaveAttribute('aria-disabled')
    fireEvent.click(privateSwitch())
    expect(onOpenSetup).toHaveBeenCalledTimes(1)
    expect(runAction).not.toHaveBeenCalled()
    await rowShows('off', false, null)
  })

  it('opens the offer with its line and Start on switching on, and reads on only once Start went through', async () => {
    getSetup.mockResolvedValue(linuxDoc('not_configured', { user_action: 'Start the private desktop.' }))
    renderWithProviders(<CardWithDialog />)
    await rowShows('off', false, null)
    fireEvent.click(privateSwitch())
    const dialog = await screen.findByTestId('cu-setup-dialog')
    await waitFor(() => expect(dialog).toHaveAttribute('data-view', 'private_desktop'))
    expect(within(dialog).getByTestId('cu-private-risk')).toHaveTextContent(
      OFFER_RISK,
    )
    expect(runAction).not.toHaveBeenCalled()
    expect(screen.getByTestId('cu-private-row')).toHaveAttribute('data-state', 'off')
    runAction.mockResolvedValue(STARTING)
    getSetup.mockResolvedValue(STARTING)
    fireEvent.click(within(dialog).getByTestId('cu-private-start'))
    await waitFor(() => expect(runAction).toHaveBeenCalledWith('start_private_desktop'))
    expect(runAction).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(screen.getByTestId('cu-private-row')).toHaveAttribute('data-state', 'starting'))
    // The dialog is modal, so the card's switch is read through it.
    expect(screen.getByRole('switch', { name: 'Private desktop', hidden: true })).toHaveAttribute('aria-checked', 'true')
  })

  it('leaves the switch off when the Start the switch opened is refused', async () => {
    getSetup.mockResolvedValue(linuxDoc('not_configured'))
    renderWithProviders(<CardWithDialog />)
    await rowShows('off', false, null)
    fireEvent.click(privateSwitch())
    const dialog = await screen.findByTestId('cu-setup-dialog')
    await waitFor(() => expect(dialog).toHaveAttribute('data-view', 'private_desktop'))
    runAction.mockResolvedValue(linuxDoc('not_configured', { code: 'action_failed' }))
    fireEvent.click(within(dialog).getByTestId('cu-private-start'))
    expect(await within(dialog).findByText('reason for action_failed')).toBeInTheDocument()
    expect(screen.getByTestId('cu-private-row')).toHaveAttribute('data-state', 'off')
    expect(screen.getByRole('switch', { name: 'Private desktop', hidden: true })).toHaveAttribute('aria-checked', 'false')
  })

  it('holds the switch off where Start is not offered or the policy locks Computer Use', async () => {
    const onOpenSetup = renderCard(linuxDoc('unsupported', { code: 'private_desktop_unavailable', block: { offered: false } }))
    await rowShows('off', false, null)
    expect(privateSwitch()).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(privateSwitch())
    expect(onOpenSetup).not.toHaveBeenCalled()
    cleanup()
    getSetup.mockResolvedValue(linuxDoc('not_configured'))
    renderWithProviders(<ComputerUseSetupStatus locked onOpenSetup={vi.fn()} permissions={grants()} part="summary" />)
    await rowShows('off', false, null)
    expect(privateSwitch()).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(privateSwitch())
    expect(runAction).not.toHaveBeenCalled()
    cleanup()
    // A desktop that is on still turns off under the lock.
    getSetup.mockResolvedValue(RUNNING)
    renderWithProviders(<ComputerUseSetupStatus locked onOpenSetup={vi.fn()} permissions={grants()} part="summary" />)
    await rowShows('running', true, 'Running.')
    expect(privateSwitch()).not.toHaveAttribute('aria-disabled')
  })

  it.each([
    ['running', 'Running.'],
    ['idle', IDLE_LINE],
    ['starting', 'Starting.'],
    ['failed', 'On, but not running.'],
    ['latched', 'On, but not running.'],
    ['stuck', 'On, but not running.'],
    ['unavailable', 'On, but not running.'],
  ] as const)('says what a %s desktop is doing under its switch, on, and switching it off sends the stop', async (state, text) => {
    renderCard(linuxDoc('error', { block: { state, apps: 1 }, code: 'private_desktop_failed' }))
    await rowShows(state, true, text)
    runAction.mockResolvedValue(linuxDoc('not_configured'))
    fireEvent.click(privateSwitch())
    await waitFor(() => expect(runAction).toHaveBeenCalledWith('stop_private_desktop'))
    expect(runAction).toHaveBeenCalledTimes(1)
    await rowShows('off', false, null)
  })

  it.each([
    ['failed', 'private_desktop_failed'],
    ['latched', 'private_desktop_crash_loop'],
    ['stuck', 'private_desktop_stuck'],
  ] as const)('follows "On, but not running." for a %s desktop with its cause', async (state, code) => {
    renderCard(linuxDoc('error', { block: { state }, code }))
    await rowShows(state, true, 'On, but not running.')
    const cause = screen.getByTestId('cu-status-problem')
    expect(cause).toHaveTextContent(`reason for ${code}`)
    expect(screen.getByTestId('cu-private-row').compareDocumentPosition(cause) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('reads Ready, with no Continue setup, for a waiting desktop whose check passed', async () => {
    renderCard(linuxDoc('ready', { block: { state: 'idle' } }))
    await rowShows('idle', true, IDLE_LINE)
    expect(screen.getByText(i18nT('pages.settings.computerUseSetup.readiness_ready'))).toBeInTheDocument()
    expect(screen.queryByText(i18nT('pages.settings.computerUseSetup.readiness_needs_setup'))).toBeNull()
    expect(screen.queryByTestId('cu-open-setup')).toBeNull()
  })

  it('keeps the switch on and stoppable while Computer Use is off, with the key on', async () => {
    // What the gateway answers then: Computer Use is off and the desktop waits, not running.
    renderCard(linuxDoc('disabled', { steps: [], block: { state: 'idle', offered: false } }))
    await rowShows('idle', true, CU_OFF_LINE)
    expect(privateSwitch()).not.toHaveAttribute('aria-disabled')
    runAction.mockResolvedValue(linuxDoc('disabled', { steps: [], block: { offered: false } }))
    fireEvent.click(privateSwitch())
    await waitFor(() => expect(runAction).toHaveBeenCalledWith('stop_private_desktop'))
    await rowShows('off', false, null)
  })

  it.each([
    // A start taken just before Computer Use turned off: the owner stops it, never runs it.
    ['starting', CU_OFF_LINE],
    // The desktop still running while Computer Use turns off, until the owner stops it.
    ['running', 'Running.'],
  ] as const)('says what a %s desktop does while Computer Use is off, never that it is not running', async (state, line) => {
    renderCard(linuxDoc('disabled', { steps: [], block: { state, offered: false } }))
    await rowShows(state, true, line)
    expect(screen.getByTestId('cu-private-row')).not.toHaveTextContent('On, but not running.')
  })

  it('holds the switch while the stop is in flight, and a second press sends nothing', async () => {
    renderCard(linuxDoc('ready', { block: { state: 'running', display: ':77', size: '1280x800', apps: 1 } }))
    await screen.findByTestId('cu-private-row')
    let answer: (doc: ComputerUseSetupDoc) => void = () => {}
    runAction.mockReturnValue(new Promise<ComputerUseSetupDoc>(resolve => { answer = resolve }))
    fireEvent.click(privateSwitch())
    await waitFor(() => expect(privateSwitch()).toHaveAttribute('aria-busy', 'true'))
    expect(privateSwitch()).toHaveAttribute('aria-disabled', 'true')
    expect(privateSwitch()).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(privateSwitch())
    fireEvent.keyDown(privateSwitch(), { key: ' ' })
    expect(runAction).toHaveBeenCalledTimes(1)
    await act(async () => {
      answer(linuxDoc('not_configured'))
    })
    await rowShows('off', false, null)
  })

  it('keeps the switch on when the stop is refused', async () => {
    renderCard(linuxDoc('ready', { block: { state: 'running', display: ':77', size: '1280x800', apps: 1 } }))
    await screen.findByTestId('cu-private-row')
    // The answer of a refused stop: the key is still on, with the refusal as its problem.
    runAction.mockResolvedValue(linuxDoc('ready', { code: 'action_failed', block: { state: 'running', display: ':77', size: '1280x800', apps: 1 } }))
    fireEvent.click(privateSwitch())
    expect(await screen.findByText('reason for action_failed')).toBeInTheDocument()
    expect(screen.getByTestId('cu-private-row')).toHaveAttribute('data-state', 'running')
    expect(privateSwitch()).toHaveAttribute('aria-checked', 'true')
    expect(privateSwitch()).not.toHaveAttribute('aria-busy')
  })

  it('shows the advice for a missing desktop session only where the private desktop cannot run', async () => {
    renderCard(linuxDoc('not_configured', { limitations: [NO_SESSION_ADVICE] }), 'details')
    expect(await screen.findByTestId('cu-setup-status')).not.toHaveTextContent(NO_SESSION_ADVICE)
    cleanup()
    renderCard(linuxDoc('unsupported', { code: 'private_desktop_unavailable', limitations: [NO_SESSION_ADVICE] }), 'details')
    expect(await screen.findByTestId('cu-setup-status')).toHaveTextContent(NO_SESSION_ADVICE)
  })

  it('shows no advice for a display forwarded over the network where the private desktop is offered', async () => {
    renderCard(linuxDoc('not_configured', { session: NETWORK_DISPLAY, limitations: [NETWORK_DISPLAY_ADVICE] }), 'details')
    expect(await screen.findByTestId('cu-setup-status')).not.toHaveTextContent(NETWORK_DISPLAY_ADVICE)
  })

  it('shows no row on a computer without the block', async () => {
    renderCard(setupDoc('ready', { platform: 'linux' }))
    await screen.findByTestId('cu-setup-status')
    expect(screen.queryByTestId('cu-private-row')).toBeNull()
  })

  it('says when the stop did not go through, and keeps the switch on', async () => {
    renderCard(linuxDoc('ready', { block: { state: 'running', display: ':77', size: '1280x800', apps: 1 } }))
    runAction.mockRejectedValue(new Error('network'))
    await screen.findByTestId('cu-private-row')
    fireEvent.click(privateSwitch())
    expect(await screen.findByText('Make sure Kiro Crew is running, then try again.')).toBeInTheDocument()
    expect(screen.getByTestId('cu-private-row')).toBeInTheDocument()
    expect(privateSwitch()).toHaveAttribute('aria-checked', 'true')
    expect(privateSwitch()).not.toHaveAttribute('aria-disabled')
  })

  it('offers Ask the agent on a stop that did not go through only when the host allows the hand-off', async () => {
    const doc = linuxDoc('ready', { block: { state: 'running', display: ':77', size: '1280x800', apps: 1 } })
    runAction.mockRejectedValue(new Error('network'))
    getSetup.mockResolvedValue(doc)
    const withHandoff = renderWithProviders(<ComputerUseSetupStatus handoff onOpenSetup={vi.fn()} permissions={grants()} part="summary" />)
    await screen.findByTestId('cu-private-row')
    fireEvent.click(privateSwitch())
    const notice = await screen.findByTestId('cu-private-stop-error')
    expect(within(notice).getByRole('button', { name: /ask the agent/i })).toBeInTheDocument()
    withHandoff.unmount()

    renderCard(doc)
    await screen.findByTestId('cu-private-row')
    fireEvent.click(privateSwitch())
    const plain = await screen.findByTestId('cu-private-stop-error')
    expect(within(plain).queryByRole('button', { name: /ask the agent/i })).toBeNull()
  })

  it.each([
    ['runs', STARTING, RUNNING],
    ['fails', STARTING, FAILED],
    ['clears', linuxDoc('error', { code: 'private_desktop_stuck', block: { state: 'stuck' } }), linuxDoc('not_configured', { block: { state: 'idle' } })],
  ])('reads the document again while the private desktop moves, however long the card was open, until it %s', async (_end, moving, end) => {
    vi.useFakeTimers()
    getSetup.mockResolvedValue(linuxDoc('not_configured'))
    const { queryClient } = renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} part="summary" />)
    await tick()
    expect(await readsWithin(SETUP_POLL_MAX_MS * 2)).toBe(0)
    getSetup.mockResolvedValue(moving)
    // An action's answer replaces the shared document, as Start in the dialog does.
    await act(async () => {
      queryClient.setQueryData(COMPUTER_USE_SETUP_QK, moving)
    })
    expect(await readsWithin(SETUP_POLL_MS * 2)).toBeGreaterThan(0)
    await readsWithin(SETUP_POLL_MS, end)
    await tick()
    expect(screen.getByTestId('cu-private-row')).toHaveAttribute('data-state', end.private_desktop?.state)
    expect(await readsWithin(SETUP_POLL_MAX_MS)).toBe(0)
  })

  it('stops reading a start on the card at the same bound', async () => {
    vi.useFakeTimers()
    getSetup.mockResolvedValue(STARTING)
    renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} part="summary" />)
    await tick()
    expect(screen.getByTestId('cu-private-status')).toHaveTextContent(/^Starting\.$/)
    await tick(SETUP_POLL_MAX_MS + SETUP_POLL_MS)
    expect(await readsWithin(SETUP_POLL_MAX_MS)).toBe(0)
  })

  it('leaves the switch the one control on the card while the private desktop starts', async () => {
    const starts = [
      // What Start answers.
      STARTING,
      // A failed check beside a start, which would otherwise offer Run check.
      linuxDoc('error', { code: 'private_desktop_no_apps', block: { state: 'starting' } }),
    ]
    for (const doc of starts) {
      getSetup.mockResolvedValue(doc)
      renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} />)
      await screen.findByTestId('cu-private-row')
      expect(privateSwitch()).toHaveAttribute('aria-checked', 'true')
      expect(screen.queryByTestId('cu-open-setup')).toBeNull()
      expect(screen.queryByRole('button', { name: /run check/i })).toBeNull()
      cleanup()
    }
    // The same documents once the desktop waits for the next call keep both.
    getSetup.mockResolvedValue(linuxDoc('not_configured', { block: { state: 'idle' } }))
    renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} />)
    expect(await screen.findByTestId('cu-open-setup')).toHaveTextContent('Continue setup')
    cleanup()
    getSetup.mockResolvedValue(linuxDoc('error', { code: 'private_desktop_no_apps', block: { state: 'running' } }))
    renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} />)
    expect(await screen.findByRole('button', { name: /run check/i })).toBeInTheDocument()
  })

  it('offers Run check after an empty private desktop failed the check', async () => {
    renderCard(linuxDoc('error', { code: 'private_desktop_no_apps', block: { state: 'running' } }), 'details')
    expect(await screen.findByRole('button', { name: /run check/i })).toBeInTheDocument()
  })
})

describe('the private desktop in the review of a hand edit', () => {
  it('turning the private desktop on asks first; turning it off does not', () => {
    expect(securityHints('computer_use.json', { path: ['virtual_desktop'], change: 'changed', before: false, after: true }))
      .toEqual([i18nT('pages.settings.securityPanel.configPending.hint_private_desktop_on')])
    expect(securityHints('computer_use.json', { path: ['virtual_desktop'], change: 'changed', before: true, after: false }))
      .toEqual([])
  })
})
