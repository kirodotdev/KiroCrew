/**
 * Settings > Developer > Feature Previews > Chats that act on their own: eight config
 * switches on their own keys, one restart note for the group, a restart badge
 * against the gateway's start values, and the waiting-updates row locked while
 * the switch above it is off.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, cleanup, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import React from 'react'
import { MemoryRouter } from 'react-router-dom'

vi.mock('../../api/client', () => ({
  api: {
    kirocrewConfig: vi.fn(),
    patchConfig: vi.fn(),
    status: vi.fn(),
    viewerOwnerOk: vi.fn(),
    viewerOwnerOnlyActions: vi.fn(),
  },
}))

import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import { claimOutageBanner, noteTransportRejection } from '../../api/transportHealth'
import { DevSwitchesSection } from './DevSwitchesSection'
import { __resetLockedControlsForTests, __setFeaturePreviewLockKnownForTests, applyLockedControls, LOCKED_FEATURE_PREVIEWS } from '../../utils/editionLocks'

const EVENTS = { name: /Let tools on this computer message a chat on their own/ }
const RESOURCES = { name: /Tell a chat when a file or page it follows changes/ }
const DURABLE = { name: /File and page updates wait safely for a busy chat/ }
const INBOX = { name: /Messages from other programs wait safely for a busy chat/ }
const LOOPS = { name: /Keep a chat's loops running through a restart/ }
const CLAIM = { name: /Recheck scheduled messages that wait/ }
const LISTEN = { name: /^Slack listening rules/ }
const LISTEN_EFFECT = "On: a Bot with listening rules hears only what they allow. Off: it hears nobody; its saved rules are kept."
const WAKE = { name: /Keep waiting messages with the chat's scheduled wake-ups/ }
const MISSED = { name: /Send a recurring message missed while Kiro Crew was stopped/ }
const PATROL = { name: /Resend work reports cut off by a Kiro Crew restart/ }
const NEEDS_PARENT = 'Needs the switch above: it works only while that switch is on.'
const NEEDS_PARENT_SAVED_ON = 'Off for now: saved on, but it works only while the switch above is on.'
const NEEDS_SETUP = 'Setup needed: it cannot work until a one-time setup is done.'
const SETUP_DOC = 'https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/configuration.md#chat-inbox-for-events'
/** Any row's own line on what it does, whichever row it is. */
const EFFECT = /^(The chat then acts|Off, a restart loses|Turning it off changes|One that is no longer|On, one due in the 10 minutes)/
const UNATTENDED = 'The chat then acts on it with no one watching.'
const DURABLE_OFF = 'Off, a restart loses those waiting updates.'
const INBOX_OFF = 'Off, a restart loses those waiting messages.'
const RESTART_NOTE = /A tag on a switch says how it changes at the next restart\./

// What `/api/status` reports: only the switch that waits for a restart. The three
// `mcp_gateway` switches apply on the running gateway and have no start value.
const ALL_OFF = {
  'channel_servers.webhook_inbox': false,
  'channel_servers.loops_on_schedule': false,
  'channel_servers.slack_listen_rules': false,
  'channel_servers.wake_policy_at_claim': false,
  'channel_servers.webhook_wake_inbox': false,
  'channel_servers.missed_minute_at_start': false,
  'channel_servers.patrol_wake_outbox': false,
  'channel_servers.watches_on_events': false,
}

let qc: QueryClient
const wrap = (ui: React.ReactElement) => render(<MemoryRouter><QueryClientProvider client={qc}>{ui}</QueryClientProvider></MemoryRouter>)
const rowOf = (el: HTMLElement) => el.closest('[data-setting-key]') as HTMLElement
// The row with the reason drawn under it, outside the part that fades (one wrapper per
// row that can be held back; the plain row otherwise).
const areaOf = (el: HTMLElement) => {
  const row = rowOf(el)
  const up = row.parentElement as HTMLElement
  return up.hasAttribute('data-settings-box') ? row : up
}

beforeEach(() => {
  // A reset, not a clear: no answer one test sets reaches the next.
  vi.resetAllMocks()
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  vi.mocked(api.patchConfig).mockResolvedValue({ ok: true })
  // The owner's own tab, unless a test says otherwise.
  vi.mocked(api.viewerOwnerOk).mockResolvedValue(true)
  vi.mocked(api.status).mockResolvedValue({ dev_switches_at_start: ALL_OFF, dev_switches_wake_inbox: true, dev_switches_local_wake_inbox: true })
  // The edition is known, as it is once the schema has answered.
  __setFeaturePreviewLockKnownForTests(true)
})

afterEach(async () => {
  // Every read the section started lands before the test ends (its last barrier).
  await waitFor(() => expect(qc.isFetching() + qc.isMutating()).toBe(0))
  // Unmount first: resetting the edition locks notifies a mounted section otherwise.
  cleanup()
  applyLockedControls([])
  __resetLockedControlsForTests()
})

describe('DevSwitchesSection', () => {
  it('writes each switch to its own existing config key', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ mcp_gateway: { resource_subscriptions: { enabled: true } } })
    wrap(<DevSwitchesSection />)
    const pairs: Array<[{ name: RegExp }, string]> = [
      [EVENTS, 'mcp_gateway.event_subscriptions.enabled'],
      [DURABLE, 'mcp_gateway.resource_subscriptions.event_service'],
      [INBOX, 'channel_servers.webhook_inbox'],
      [LOOPS, 'channel_servers.loops_on_schedule'],
      [LISTEN, 'channel_servers.slack_listen_rules'],
      [CLAIM, 'channel_servers.wake_policy_at_claim'],
      [MISSED, 'channel_servers.missed_minute_at_start'],
      [PATROL, 'channel_servers.patrol_wake_outbox'],
      [{ name: /Use the new checker for pull request goals in chats/ }, 'channel_servers.watches_on_events'],
    ]
    for (const [name, key] of pairs) {
      const toggle = await screen.findByRole('switch', name)
      await waitFor(() => expect(toggle).not.toHaveAttribute('aria-disabled'))
      expect(rowOf(toggle)).toHaveAttribute('data-setting-key', key)
      fireEvent.click(toggle)
      await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith(key, true))
    }
  })

  it('writes the wake inbox switch to its own key, and says what on and off do and that it waits for a restart', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ channel_servers: { webhook_inbox: true } })
    wrap(<DevSwitchesSection />)
    const toggle = await screen.findByRole('switch', WAKE)
    await waitFor(() => expect(toggle).not.toHaveAttribute('aria-disabled'))
    expect(rowOf(toggle)).toHaveAttribute('data-setting-key', 'channel_servers.webhook_wake_inbox')
    expect(within(areaOf(toggle)).getByText(/^On, waiting messages wait with the chat's scheduled wake-ups\.$/)).toBeInTheDocument()
    fireEvent.click(toggle)
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith('channel_servers.webhook_wake_inbox', true))
  })

  it.each([[true, 'turns on at restart'], [false, 'turns off at restart']] as const)(
    'tags the wake inbox switch saved %s with the way it goes at the next restart',
    async (savedOn, tag) => {
      vi.mocked(api.kirocrewConfig).mockResolvedValue({ channel_servers: { webhook_inbox: true, webhook_wake_inbox: savedOn } })
      vi.mocked(api.status).mockResolvedValue({ dev_switches_at_start: { ...ALL_OFF, 'channel_servers.webhook_inbox': true, 'channel_servers.webhook_wake_inbox': !savedOn }, dev_switches_wake_inbox: true, dev_switches_local_wake_inbox: true })
      wrap(<DevSwitchesSection />)
      const wake = await screen.findByRole('switch', WAKE)
      await waitFor(() => expect(within(areaOf(wake)).getByTestId('restart-required-badge')).toHaveTextContent(tag))
    },
  )

  it('tags no restart change on the wake inbox switch while its parent is off: nothing turns on', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ channel_servers: { webhook_inbox: false, webhook_wake_inbox: true } })
    vi.mocked(api.status).mockResolvedValue({ dev_switches_at_start: ALL_OFF, dev_switches_wake_inbox: true, dev_switches_local_wake_inbox: true })
    wrap(<DevSwitchesSection />)
    const wake = await screen.findByRole('switch', WAKE)
    await waitFor(() => expect(within(areaOf(wake)).getByText(/^Saved on, but off until/)).toBeInTheDocument())
    expect(within(areaOf(wake)).queryByTestId('restart-required-badge')).toBeNull()
  })

  it('on an LTS build holds the wake inbox switch off, says why, and turns a saved on off from its own button', async () => {
    applyLockedControls([LOCKED_FEATURE_PREVIEWS])
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ channel_servers: { webhook_wake_inbox: true } })
    wrap(<DevSwitchesSection />)
    const wake = await screen.findByRole('switch', WAKE)
    expect(wake).toHaveAttribute('aria-disabled', 'true')
    const row = within(areaOf(wake))
    expect(row.getByText('Not in this edition: this edition does not run it. It is still saved on; Turn off clears that saved value.')).toBeInTheDocument()
    expect(row.queryByText(EFFECT)).toBeNull()
    const off = screen.getByTestId('dev-switches-lts-off-channel_servers.webhook_wake_inbox')
    await waitFor(() => expect(off).not.toBeDisabled())
    fireEvent.click(off)
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith('channel_servers.webhook_wake_inbox', false))
  })

  it('shows the restart badge only on a switch saved unlike the gateway started', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ channel_servers: { webhook_inbox: true } })
    wrap(<DevSwitchesSection />)
    const inbox = await screen.findByRole('switch', INBOX)
    await waitFor(() => expect(within(areaOf(inbox)).getByTestId('restart-required-badge')).toBeInTheDocument())
    expect(within(areaOf(screen.getByRole('switch', EVENTS))).queryByTestId('restart-required-badge')).toBeNull()
    // The badge is the one restart signal; the event row says what it does when on.
    expect(within(areaOf(screen.getByRole('switch', EVENTS))).getByText(UNATTENDED)).toBeInTheDocument()
    expect(screen.queryByText(/Restart .* to apply/)).toBeNull()
  })

  it.each([[true, 'turns on at restart'], [false, 'turns off at restart']] as const)(
    'tags the inbox switch saved %s with the way it goes at the next restart',
    async (savedOn, tag) => {
      vi.mocked(api.kirocrewConfig).mockResolvedValue({ channel_servers: { webhook_inbox: savedOn } })
      vi.mocked(api.status).mockResolvedValue({ dev_switches_at_start: { 'channel_servers.webhook_inbox': !savedOn }, dev_switches_wake_inbox: true })
      wrap(<DevSwitchesSection />)
      const inbox = await screen.findByRole('switch', INBOX)
      await waitFor(() => expect(within(areaOf(inbox)).getByTestId('restart-required-badge')).toHaveTextContent(tag))
    },
  )

  it('tags no switch that applies on the running gateway, right after it is flipped', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    const events = await screen.findByRole('switch', EVENTS)
    await waitFor(() => expect(screen.getByRole('switch', RESOURCES)).not.toHaveAttribute('aria-disabled'))
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ mcp_gateway: { resource_subscriptions: { enabled: true, event_service: true } } })
    fireEvent.click(screen.getByRole('switch', RESOURCES))
    await waitFor(() => expect(screen.getByRole('switch', RESOURCES)).toHaveAttribute('aria-checked', 'true'))
    for (const name of [EVENTS, RESOURCES, DURABLE]) {
      expect(within(areaOf(screen.getByRole('switch', name))).queryByTestId('restart-required-badge')).toBeNull()
    }
    expect(events).toBeInTheDocument()
  })

  it('draws the loops row off by default, says what moves and what off keeps, and tags a change for the restart', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    const loops = await screen.findByRole('switch', LOOPS)
    expect(loops).toHaveAttribute('aria-checked', 'false')
    expect(within(areaOf(loops)).getByText('Off, a restart can pause a new loop until you press Resume loop.')).toBeInTheDocument()
    expect(within(areaOf(loops)).queryByTestId('restart-required-badge')).toBeNull()
    cleanup()
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ channel_servers: { loops_on_schedule: true } })
    wrap(<DevSwitchesSection />)
    const saved = await screen.findByRole('switch', LOOPS)
    await waitFor(() => expect(within(areaOf(saved)).getByTestId('restart-required-badge')).toHaveTextContent('turns on at restart'))
  })

  it('says nothing about a restart while no switch waits for one', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    await screen.findByRole('switch', INBOX)
    await waitFor(() => expect(api.status).toHaveBeenCalled())
    await waitFor(() => expect(qc.isFetching()).toBe(0))
    expect(screen.queryByText(RESTART_NOTE)).toBeNull()
    expect(screen.queryByTestId('restart-required-badge')).toBeNull()
  })

  it('says once, for the whole group, what a tag means while a switch waits for a restart', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ channel_servers: { webhook_inbox: true } })
    wrap(<DevSwitchesSection />)
    const inbox = await screen.findByRole('switch', INBOX)
    await waitFor(() => expect(within(areaOf(inbox)).getByTestId('restart-required-badge')).toBeInTheDocument())
    expect(screen.getAllByText(RESTART_NOTE)).toHaveLength(1)
    for (const name of [EVENTS, RESOURCES, DURABLE, INBOX, LOOPS]) {
      expect(within(areaOf(screen.getByRole('switch', name))).queryByText(RESTART_NOTE)).toBeNull()
    }
    // The note links to the About page, whose restart works for every gateway.
    expect(screen.getByRole('link', { name: 'Settings › About' })).toHaveAttribute('href', expect.stringContaining('about'))
  })

  it('says when the start values cannot be read, keeps the saved values, and Retry reads again', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ channel_servers: { webhook_inbox: true } })
    vi.mocked(api.status).mockRejectedValueOnce(new Error('boom'))
    wrap(<DevSwitchesSection />)
    await screen.findByTestId('dev-switches-status-error')
    expect(screen.getByRole('switch', INBOX)).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(screen.getByTestId('dev-switches-status-retry'))
    const inbox = screen.getByRole('switch', INBOX)
    await waitFor(() => expect(within(areaOf(inbox)).getByTestId('restart-required-badge')).toBeInTheDocument())
    expect(screen.queryByTestId('dev-switches-status-error')).toBeNull()
  })

  it.each(['config', 'status'] as const)('hides the %s read error while the connection banner shows', async (read) => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    vi.mocked(read === 'config' ? api.kirocrewConfig : api.status).mockRejectedValueOnce(new Error('offline'))
    noteTransportRejection('/api/status', new TypeError('Failed to fetch'), 0)
    wrap(<DevSwitchesSection />)
    const id = `dev-switches-${read}-error`
    await screen.findByTestId(id)
    let release!: () => void
    act(() => { release = claimOutageBanner() })
    try {
      expect(screen.queryByTestId(id)).toBeNull()
    } finally {
      act(release)
    }
  })

  it('keeps the switches busy until the refetch shows the saved values', async () => {
    let answer: (v: unknown) => void = () => {}
    vi.mocked(api.kirocrewConfig).mockResolvedValueOnce({ mcp_gateway: { resource_subscriptions: { enabled: true } } })
    wrap(<DevSwitchesSection />)
    const resources = await screen.findByRole('switch', RESOURCES)
    await waitFor(() => expect(resources).not.toHaveAttribute('aria-disabled'))
    vi.mocked(api.kirocrewConfig).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    fireEvent.click(resources)
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith('mcp_gateway.resource_subscriptions.enabled', false))
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalledTimes(2))
    expect(screen.getByRole('switch', DURABLE)).toHaveAttribute('aria-disabled', 'true')
    answer({ mcp_gateway: { resource_subscriptions: { enabled: false } } })
    await waitFor(() => expect(screen.getByRole('switch', RESOURCES)).toHaveAttribute('aria-checked', 'false'))
  })

  it.each([true, false])('locks the change-notice row while the switch above is off, shows its saved value (%s) and says it in one dependency line', async (savedOn) => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ mcp_gateway: { resource_subscriptions: { enabled: false, event_service: savedOn } } })
    wrap(<DevSwitchesSection />)
    const durable = await screen.findByRole('switch', DURABLE)
    expect(durable).toHaveAttribute('aria-disabled', 'true')
    expect(durable).toHaveAttribute('aria-checked', String(savedOn))
    const row = within(areaOf(durable))
    // Saved on, the faded switch alone does not say so: the line does.
    expect(row.getAllByText(savedOn ? NEEDS_PARENT_SAVED_ON : NEEDS_PARENT)).toHaveLength(1)
    expect(row.queryByText(savedOn ? NEEDS_PARENT : NEEDS_PARENT_SAVED_ON)).toBeNull()
    expect(screen.getByRole('switch', RESOURCES)).toHaveAttribute('aria-checked', 'false')
  })

  it('says in one line on every row that a chat acts unattended, or what off loses', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ mcp_gateway: { resource_subscriptions: { enabled: true } } })
    wrap(<DevSwitchesSection />)
    await screen.findByRole('switch', INBOX)
    for (const [name, line] of [[EVENTS, UNATTENDED], [RESOURCES, UNATTENDED], [DURABLE, DURABLE_OFF], [INBOX, INBOX_OFF]] as const) {
      expect(within(areaOf(screen.getByRole('switch', name))).getByText(line)).toBeInTheDocument()
    }
  })

  it('shows only the dependency line on the waiting-updates row while the switch above holds it', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    const durable = await screen.findByRole('switch', DURABLE)
    expect(within(areaOf(durable)).getByText(NEEDS_PARENT)).toBeInTheDocument()
    expect(within(areaOf(durable)).queryByText(EFFECT)).toBeNull()
  })

  it('on an LTS build draws an inbox row locked, says a saved on in words, and turns it off from its own button, never on', async () => {
    applyLockedControls([LOCKED_FEATURE_PREVIEWS])
    vi.mocked(api.kirocrewConfig).mockResolvedValue({
      mcp_gateway: { event_subscriptions: { enabled: true }, resource_subscriptions: { enabled: true, event_service: false } },
      channel_servers: { webhook_inbox: true, loops_on_schedule: true },
    })
    wrap(<DevSwitchesSection />)
    // Saved on: locked like the dependent row, the line says it, and its button turns it off.
    for (const [name, key] of [[EVENTS, 'mcp_gateway.event_subscriptions.enabled'], [INBOX, 'channel_servers.webhook_inbox'], [LOOPS, 'channel_servers.loops_on_schedule']] as const) {
      const sw = await screen.findByRole('switch', name)
      expect(sw).toHaveAttribute('aria-checked', 'true')
      expect(sw).toHaveAttribute('aria-disabled', 'true')
      const row = within(areaOf(sw))
      expect(row.getByText('Not in this edition: this edition does not run it. It is still saved on; Turn off clears that saved value.')).toBeInTheDocument()
      // No line on what it does beside it: this edition does not do it.
      expect(row.queryByText(EFFECT)).toBeNull()
      expect(row.queryByTestId('restart-required-badge')).toBeNull()
      // Under the faded row, so it does not fade with it.
      const off = screen.getByTestId(`dev-switches-lts-off-${key}`)
      expect(off).toHaveTextContent('Turn off')
      // Named for its switch, for a screen reader that reaches it alone.
      expect(off).toHaveAccessibleName(`Turn off “${name.name.source}”`)
      expect(rowOf(sw).contains(off)).toBe(false)
      await waitFor(() => expect(off).not.toBeDisabled())
      fireEvent.click(off)
      await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith(key, false))
    }
    // A click on the locked switch itself changes nothing.
    vi.mocked(api.patchConfig).mockClear()
    fireEvent.click(screen.getByRole('switch', INBOX))
    // Saved off: locked, no button, so it cannot be turned on.
    const durable = screen.getByRole('switch', DURABLE)
    expect(durable).toHaveAttribute('aria-checked', 'false')
    expect(durable).toHaveAttribute('aria-disabled', 'true')
    expect(within(areaOf(durable)).getByText('Not in this edition: this edition does not run it.')).toBeInTheDocument()
    expect(screen.queryByTestId('dev-switches-lts-off-mcp_gateway.resource_subscriptions.event_service')).toBeNull()
    fireEvent.click(durable)
    expect(api.patchConfig).not.toHaveBeenCalled()
    // The resource row is not held by the edition, and applies live: on, with no tag.
    const resources = screen.getByRole('switch', RESOURCES)
    expect(resources).toHaveAttribute('aria-checked', 'true')
    expect(within(areaOf(resources)).queryByTestId('restart-required-badge')).toBeNull()
  })

  it('on an LTS build takes no "on" on the loops row saved off', async () => {
    applyLockedControls([LOCKED_FEATURE_PREVIEWS])
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    const loops = await screen.findByRole('switch', LOOPS)
    expect(loops).toHaveAttribute('aria-disabled', 'true')
    expect(within(areaOf(loops)).getByText('Not in this edition: this edition does not run it.')).toBeInTheDocument()
    expect(within(areaOf(loops)).queryByText(EFFECT)).toBeNull()
    fireEvent.click(loops)
    expect(api.patchConfig).not.toHaveBeenCalled()
  })

  it("keeps the loops row the owner's: a teammate reads it held, the other rows stay theirs", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.viewerOwnerOnlyActions).mockResolvedValue(['config.security'])
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    const loops = await screen.findByRole('switch', LOOPS)
    await waitFor(() => expect(loops.closest('fieldset')).toBeDisabled())
    // The webhook messages row, nested under its parent, is the owner's too, with its own notice.
    expect(screen.getAllByTestId('owner-only-notice').length).toBeGreaterThan(1)
    // The loops row's notice names the one switch it holds.
    expect(screen.getByText("Only this Crew's owner can change the loops switch below.")).toBeInTheDocument()
    expect(screen.getByRole('switch', WAKE).closest('fieldset')).toBeDisabled()
    expect(screen.getByRole('switch', INBOX).closest('fieldset')).toBeNull()
  })

  it('draws the Slack listening rules row off by default, says what it does, and tags a change for the restart', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    const listen = await screen.findByRole('switch', LISTEN)
    expect(listen).toHaveAttribute('aria-checked', 'false')
    expect(rowOf(listen)).toHaveAttribute('data-setting-key', 'channel_servers.slack_listen_rules')
    expect(areaOf(listen).textContent).toContain(LISTEN_EFFECT)
    expect(within(areaOf(listen)).queryByTestId('restart-required-badge')).toBeNull()
    cleanup()
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ channel_servers: { slack_listen_rules: true } })
    wrap(<DevSwitchesSection />)
    const saved = await screen.findByRole('switch', LISTEN)
    await waitFor(() => expect(within(areaOf(saved)).getByTestId('restart-required-badge')).toHaveTextContent('turns on at restart'))
  })

  it('on an LTS build leaves the Slack listening rules row live: it needs no schedule or inbox', async () => {
    applyLockedControls([LOCKED_FEATURE_PREVIEWS])
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    const listen = await screen.findByRole('switch', LISTEN)
    await waitFor(() => expect(listen).not.toHaveAttribute('aria-disabled'))
    expect(areaOf(listen).textContent).toContain(LISTEN_EFFECT)
    expect(within(areaOf(listen)).queryByText(/Not in this edition/)).toBeNull()
    fireEvent.click(listen)
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith('channel_servers.slack_listen_rules', true))
  })

  it("keeps the Slack listening rules row the owner's: a teammate reads it held, the other rows stay theirs", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.viewerOwnerOnlyActions).mockResolvedValue(['config.security'])
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    const listen = await screen.findByRole('switch', LISTEN)
    await waitFor(() => expect(listen.closest('fieldset')).toBeDisabled())
    expect(screen.getByRole('switch', INBOX).closest('fieldset')).toBeNull()
  })

  it('draws the wake check row off by default, says what changes, and tags a change for the restart', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    const claim = await screen.findByRole('switch', CLAIM)
    expect(claim).toHaveAttribute('aria-checked', 'false')
    expect(within(areaOf(claim)).getByText('On, one that is no longer allowed never runs.')).toBeInTheDocument()
    expect(within(areaOf(claim)).queryByTestId('restart-required-badge')).toBeNull()
    cleanup()
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ channel_servers: { wake_policy_at_claim: true } })
    wrap(<DevSwitchesSection />)
    const saved = await screen.findByRole('switch', CLAIM)
    await waitFor(() => expect(within(areaOf(saved)).getByTestId('restart-required-badge')).toHaveTextContent('turns on at restart'))
  })

  it('draws the missed message row off by default, says what on does, and tags a change for the restart', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    const missed = await screen.findByRole('switch', MISSED)
    expect(missed).toHaveAttribute('aria-checked', 'false')
    expect(within(areaOf(missed)).getByText('On, one due in the 10 minutes before Kiro Crew started comes once, late. Off, it is skipped.')).toBeInTheDocument()
    expect(within(areaOf(missed)).queryByTestId('restart-required-badge')).toBeNull()
    cleanup()
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ channel_servers: { missed_minute_at_start: true } })
    wrap(<DevSwitchesSection />)
    const saved = await screen.findByRole('switch', MISSED)
    await waitFor(() => expect(within(areaOf(saved)).getByTestId('restart-required-badge')).toHaveTextContent('turns on at restart'))
  })

  it('on an LTS build takes no "on" on the missed message row saved off', async () => {
    applyLockedControls([LOCKED_FEATURE_PREVIEWS])
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    const missed = await screen.findByRole('switch', MISSED)
    expect(missed).toHaveAttribute('aria-disabled', 'true')
    expect(within(areaOf(missed)).getByText('Not in this edition: this edition does not run it.')).toBeInTheDocument()
    fireEvent.click(missed)
    expect(api.patchConfig).not.toHaveBeenCalled()
  })

  it("keeps the missed message row the owner's: a teammate reads it held", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.viewerOwnerOnlyActions).mockResolvedValue(['config.security'])
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    const missed = await screen.findByRole('switch', MISSED)
    await waitFor(() => expect(missed.closest('fieldset')).toBeDisabled())
    expect(screen.getByRole('switch', INBOX).closest('fieldset')).toBeNull()
  })

  it('on an LTS build takes no "on" on the wake check row saved off', async () => {
    applyLockedControls([LOCKED_FEATURE_PREVIEWS])
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    const claim = await screen.findByRole('switch', CLAIM)
    expect(claim).toHaveAttribute('aria-disabled', 'true')
    expect(within(areaOf(claim)).getByText('Not in this edition: this edition does not run it.')).toBeInTheDocument()
    fireEvent.click(claim)
    expect(api.patchConfig).not.toHaveBeenCalled()
  })

  it("keeps the wake check row the owner's: a teammate reads it held, the other rows stay theirs", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.viewerOwnerOnlyActions).mockResolvedValue(['config.security'])
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    const claim = await screen.findByRole('switch', CLAIM)
    await waitFor(() => expect(claim.closest('fieldset')).toBeDisabled())
    expect(screen.getAllByTestId('owner-only-notice').length).toBeGreaterThan(0)
    expect(screen.getByRole('switch', INBOX).closest('fieldset')).toBeNull()
  })

  it('draws the patrol wake row off by default, says what on keeps, and tags a change for the restart', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    const patrol = await screen.findByRole('switch', PATROL)
    expect(patrol).toHaveAttribute('aria-checked', 'false')
    expect(within(areaOf(patrol)).getByText('On, dashboard chats that hand out work keep their reports through a restart. Slack and Discord chats do not.')).toBeInTheDocument()
    expect(within(areaOf(patrol)).queryByTestId('restart-required-badge')).toBeNull()
    cleanup()
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ channel_servers: { patrol_wake_outbox: true } })
    wrap(<DevSwitchesSection />)
    const saved = await screen.findByRole('switch', PATROL)
    await waitFor(() => expect(within(areaOf(saved)).getByTestId('restart-required-badge')).toHaveTextContent('turns on at restart'))
  })

  it('on an LTS build takes no "on" on the patrol wake row saved off', async () => {
    applyLockedControls([LOCKED_FEATURE_PREVIEWS])
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    const patrol = await screen.findByRole('switch', PATROL)
    expect(patrol).toHaveAttribute('aria-disabled', 'true')
    expect(within(areaOf(patrol)).getByText('Not in this edition: this edition does not run it.')).toBeInTheDocument()
    fireEvent.click(patrol)
    expect(api.patchConfig).not.toHaveBeenCalled()
  })

  it("keeps the patrol wake row the owner's: a teammate reads it held", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
    vi.mocked(api.viewerOwnerOnlyActions).mockResolvedValue(['config.security'])
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    wrap(<DevSwitchesSection />)
    const patrol = await screen.findByRole('switch', PATROL)
    await waitFor(() => expect(patrol.closest('fieldset')).toBeDisabled())
  })

  it.each([
    [false, /^Needs “Messages from other programs wait safely for a busy chat” on: it is a choice under that switch\.$/],
    [true, /^Saved on, but off until “Messages from other programs wait safely for a busy chat” is on\.$/],
  ] as const)('holds the webhook messages row under its parent while that is off (saved on: %s), with that one reason only', async (savedOn, reason) => {
    // No chat inbox either: only the first missing step shows.
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ channel_servers: { webhook_inbox: false, webhook_wake_inbox: savedOn } })
    vi.mocked(api.status).mockResolvedValue({ dev_switches_at_start: ALL_OFF, dev_switches_wake_inbox: false, dev_switches_local_wake_inbox: false })
    wrap(<DevSwitchesSection />)
    const wake = await screen.findByRole('switch', WAKE)
    await waitFor(() => expect(within(areaOf(wake)).getByText(reason)).toBeInTheDocument())
    expect(areaOf(wake)).not.toHaveTextContent(NEEDS_SETUP)
    expect(within(areaOf(wake)).queryByText(/scheduled wake-ups\./)).toBeNull()
    expect(wake).toHaveAttribute('aria-checked', String(savedOn))
    expect(wake).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(wake)
    expect(api.patchConfig).not.toHaveBeenCalled()
    // Drawn nested, right under its parent.
    const child = screen.getByTestId('dev-switches-webhook-wake-inbox-child')
    expect(child).toContainElement(wake)
  })

  it.each([
    // A remote inbox: the event rows have theirs, this row has none on this computer.
    ['a remote chat inbox', true, false],
    // Schedules off: neither.
    ['schedules off', false, false],
  ] as const)('with %s the webhook messages row shows one reason, takes no "on" and promises nothing', async (_case, events, local) => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ mcp_gateway: { resource_subscriptions: { enabled: true } }, channel_servers: { webhook_inbox: true } })
    vi.mocked(api.status).mockResolvedValue({ dev_switches_at_start: ALL_OFF, dev_switches_wake_inbox: events, dev_switches_local_wake_inbox: local })
    wrap(<DevSwitchesSection />)
    const wake = await screen.findByRole('switch', WAKE)
    // On another computer no setup fits: it says so. With none at all, the setup line.
    const reason = events ? /works only with one on this computer/ : NEEDS_SETUP
    await waitFor(() => expect(areaOf(wake)).toHaveTextContent(reason))
    expect(within(areaOf(wake)).queryAllByText(/Setup needed/)).toHaveLength(events ? 0 : 1)
    expect(within(areaOf(wake)).queryByText(/scheduled wake-ups\./)).toBeNull()
    expect(wake).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(wake)
    expect(api.patchConfig).not.toHaveBeenCalled()
    // The event row reads its own status, not this one.
    if (events) expect(screen.getByRole('switch', EVENTS)).not.toHaveAttribute('aria-disabled', 'true')
    else expect(screen.getByRole('switch', EVENTS)).toHaveAttribute('aria-disabled', 'true')
  })

  it('with the default local chat inbox only, the webhook messages row takes an "on" while the event rows point at the setup', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ channel_servers: { webhook_inbox: true } })
    vi.mocked(api.status).mockResolvedValue({ dev_switches_at_start: ALL_OFF, dev_switches_wake_inbox: false, dev_switches_local_wake_inbox: true })
    wrap(<DevSwitchesSection />)
    const wake = await screen.findByRole('switch', WAKE)
    await waitFor(() => expect(wake).not.toHaveAttribute('aria-disabled', 'true'))
    expect(areaOf(wake)).not.toHaveTextContent(NEEDS_SETUP)
    expect(within(areaOf(wake)).getByText(/scheduled wake-ups\./)).toBeInTheDocument()
    expect(areaOf(screen.getByRole('switch', EVENTS))).toHaveTextContent(NEEDS_SETUP)
    fireEvent.click(wake)
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith('channel_servers.webhook_wake_inbox', true))
  })

  it('takes no "on" on an inbox row before the edition is known', async () => {
    __setFeaturePreviewLockKnownForTests(false)
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ mcp_gateway: { resource_subscriptions: { enabled: true } } })
    wrap(<DevSwitchesSection />)
    const resources = await screen.findByRole('switch', RESOURCES)
    await waitFor(() => expect(resources).not.toHaveAttribute('aria-disabled'))
    for (const name of [EVENTS, DURABLE, INBOX]) {
      expect(screen.getByRole('switch', name)).toHaveAttribute('aria-disabled', 'true')
    }
  })

  it('shows no switch when a later config read fails, instead of the values before a save', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValueOnce({})
    wrap(<DevSwitchesSection />)
    const inbox = await screen.findByRole('switch', INBOX)
    await waitFor(() => expect(inbox).not.toHaveAttribute('aria-disabled'))
    vi.mocked(api.kirocrewConfig).mockRejectedValueOnce(new Error('restarting'))
    fireEvent.click(inbox)
    await screen.findByTestId('dev-switches-config-error')
    expect(screen.queryByRole('switch', INBOX)).toBeNull()
  })

  it('drops the badge when a later status read fails, instead of comparing with the old gateway', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ channel_servers: { webhook_inbox: true } })
    wrap(<DevSwitchesSection />)
    const inbox = await screen.findByRole('switch', INBOX)
    await waitFor(() => expect(within(areaOf(inbox)).getByTestId('restart-required-badge')).toBeInTheDocument())
    vi.mocked(api.status).mockRejectedValueOnce(new Error('restarting'))
    await act(async () => { await qc.refetchQueries({ queryKey: ['dev-switches-at-start'] }) })
    await screen.findByTestId('dev-switches-status-error')
    expect(within(areaOf(inbox)).queryByTestId('restart-required-badge')).toBeNull()
  })

  it('without a chat wake inbox locks the event and waiting-updates rows on, links the setup and drops their own line', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ mcp_gateway: { resource_subscriptions: { enabled: true } } })
    vi.mocked(api.status).mockResolvedValue({ dev_switches_at_start: ALL_OFF, dev_switches_wake_inbox: false })
    wrap(<DevSwitchesSection />)
    const eventsSw = await screen.findByRole('switch', EVENTS)
    await waitFor(() => expect(areaOf(eventsSw)).toHaveTextContent(NEEDS_SETUP))
    // The reason sits outside the faded row, and the switch is described by it.
    expect(rowOf(eventsSw)).not.toHaveTextContent(NEEDS_SETUP)
    const reasonIds = (eventsSw.getAttribute('aria-describedby') ?? '').split(' ')
    expect(reasonIds.map(id => document.getElementById(id)?.textContent ?? '').join(' ')).toContain(NEEDS_SETUP)
    for (const name of [EVENTS, DURABLE]) {
      const sw = screen.getByRole('switch', name)
      const row = within(areaOf(sw))
      expect(areaOf(sw)).toHaveTextContent(NEEDS_SETUP)
      expect(row.getByRole('link', { name: 'Show me how' })).toHaveAttribute('href', SETUP_DOC)
      expect(row.queryByText(EFFECT)).toBeNull()
      expect(sw).toHaveAttribute('aria-checked', 'false')
      expect(sw).toHaveAttribute('aria-disabled', 'true')
      fireEvent.click(sw)
    }
    expect(api.patchConfig).not.toHaveBeenCalled()
    for (const name of [RESOURCES, INBOX]) {
      const sw = screen.getByRole('switch', name)
      expect(rowOf(sw)).not.toHaveTextContent(NEEDS_SETUP)
      expect(sw).not.toHaveAttribute('aria-disabled')
    }
    expect(within(areaOf(screen.getByRole('switch', RESOURCES))).getAllByText(EFFECT).length).toBeGreaterThan(0)
  })

  it('without a chat wake inbox still lets a saved-on event row be turned off', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ mcp_gateway: { event_subscriptions: { enabled: true } } })
    vi.mocked(api.status).mockResolvedValue({ dev_switches_at_start: ALL_OFF, dev_switches_wake_inbox: false })
    wrap(<DevSwitchesSection />)
    const sw = await screen.findByRole('switch', EVENTS)
    await waitFor(() => expect(areaOf(sw)).toHaveTextContent(NEEDS_SETUP))
    expect(sw).toHaveAttribute('aria-checked', 'true')
    expect(sw).not.toHaveAttribute('aria-disabled')
    fireEvent.click(sw)
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith('mcp_gateway.event_subscriptions.enabled', false))
  })

  it('without a chat wake inbox shows the dependency line, then the setup line, on a waiting-updates row locked by the switch above', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    vi.mocked(api.status).mockResolvedValue({ dev_switches_at_start: ALL_OFF, dev_switches_wake_inbox: false })
    wrap(<DevSwitchesSection />)
    const sw = await screen.findByRole('switch', DURABLE)
    await waitFor(() => expect(areaOf(sw)).toHaveTextContent(NEEDS_SETUP))
    const text = areaOf(sw).textContent ?? ''
    expect(text.indexOf(NEEDS_PARENT)).toBeGreaterThan(-1)
    expect(text.indexOf(NEEDS_PARENT)).toBeLessThan(text.indexOf(NEEDS_SETUP))
    expect(within(areaOf(sw)).queryByText(EFFECT)).toBeNull()
    expect(sw).toHaveAttribute('aria-disabled', 'true')
  })

  it('takes no "on" on the event and waiting-updates rows while the status read is pending', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ mcp_gateway: { resource_subscriptions: { enabled: true } } })
    let answer: (value: unknown) => void = () => {}
    vi.mocked(api.status).mockReturnValueOnce(new Promise((resolve) => { answer = resolve }) as never)
    wrap(<DevSwitchesSection />)
    const events = await screen.findByRole('switch', EVENTS)
    await waitFor(() => expect(screen.getByRole('switch', INBOX)).not.toHaveAttribute('aria-disabled'))
    expect(events).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByRole('switch', DURABLE)).toHaveAttribute('aria-disabled', 'true')
    expect(screen.queryByText(NEEDS_SETUP)).toBeNull()
    await act(async () => { answer({ dev_switches_at_start: ALL_OFF, dev_switches_wake_inbox: true }) })
    await waitFor(() => expect(events).not.toHaveAttribute('aria-disabled'))
    expect(screen.getByRole('switch', DURABLE)).not.toHaveAttribute('aria-disabled')
  })

  it('takes no "on" on the event and waiting-updates rows while the status read has failed', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ mcp_gateway: { resource_subscriptions: { enabled: true } } })
    vi.mocked(api.status).mockRejectedValueOnce(new Error('boom'))
    wrap(<DevSwitchesSection />)
    await screen.findByTestId('dev-switches-status-error')
    expect(screen.getByRole('switch', EVENTS)).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByRole('switch', DURABLE)).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByRole('switch', INBOX)).not.toHaveAttribute('aria-disabled')
    expect(screen.queryByText(NEEDS_SETUP)).toBeNull()
  })

  it('says nothing about the setup when an inbox is set', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    vi.mocked(api.status).mockResolvedValue({ dev_switches_at_start: ALL_OFF, dev_switches_wake_inbox: true })
    wrap(<DevSwitchesSection />)
    await screen.findByRole('switch', EVENTS)
    await waitFor(() => expect(api.status).toHaveBeenCalled())
    expect(screen.queryByRole('link', { name: 'Show me how' })).toBeNull()
    expect(document.body).not.toHaveTextContent(NEEDS_SETUP)
  })

  it('says nothing more when the PATCH answer is lost but a fresh read shows it saved', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValueOnce({}).mockResolvedValue({ channel_servers: { webhook_inbox: true } })
    vi.mocked(api.patchConfig).mockRejectedValueOnce(new TypeError('Failed to fetch'))
    wrap(<DevSwitchesSection />)
    const toggle = await screen.findByRole('switch', INBOX)
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(toggle)
    await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'true'))
    expect(screen.queryByTestId('dev-switches-save-error')).toBeNull()
  })

  it('says the switch is still off when the PATCH answer is lost and a fresh read shows it unsaved', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    vi.mocked(api.patchConfig).mockRejectedValueOnce(new TypeError('Failed to fetch'))
    wrap(<DevSwitchesSection />)
    const toggle = await screen.findByRole('switch', INBOX)
    await waitFor(() => expect(toggle).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(toggle)
    const notice = await screen.findByTestId('dev-switches-save-error')
    expect(notice).toHaveTextContent('It is still off.')
    expect(within(notice).queryByTestId('dev-switches-save-retry')).toBeNull()
  })

  it('offers Retry only when the PATCH answer and the fresh read are both lost, and Retry reads again', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValueOnce({}).mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ channel_servers: { webhook_inbox: true } })
    vi.mocked(api.patchConfig).mockRejectedValueOnce(new TypeError('Failed to fetch'))
    wrap(<DevSwitchesSection />)
    const toggle = await screen.findByRole('switch', INBOX)
    await waitFor(() => expect(toggle).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(toggle)
    const notice = await screen.findByTestId('dev-switches-save-error')
    expect(notice).toHaveTextContent("Couldn't confirm that “Messages from other programs wait safely for a busy chat” was saved.")
    fireEvent.click(within(notice).getByTestId('dev-switches-save-retry'))
    await waitFor(() => expect(screen.queryByTestId('dev-switches-save-error')).toBeNull())
    await waitFor(() => expect(screen.getByRole('switch', INBOX)).toHaveAttribute('aria-checked', 'true'))
  })

  it('offers no Retry on a refused save, which already says which way the switch stands', async () => {
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    const body = { error: 'only the Crew owner can change this security setting', code: 'owner_only' }
    vi.mocked(api.patchConfig).mockRejectedValueOnce(new ApiError(403, body.error, JSON.stringify(body)))
    wrap(<DevSwitchesSection />)
    const toggle = await screen.findByRole('switch', INBOX)
    await waitFor(() => expect(toggle).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(toggle)
    const notice = await screen.findByTestId('dev-switches-save-error')
    expect(within(notice).queryByTestId('dev-switches-save-retry')).toBeNull()
  })

  it('says a refused save left the switch on when it was on', async () => {
    const body = { error: 'only the Crew owner can change this security setting', code: 'owner_only' }
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ channel_servers: { webhook_inbox: true } })
    vi.mocked(api.patchConfig).mockRejectedValueOnce(new ApiError(403, body.error, JSON.stringify(body)))
    wrap(<DevSwitchesSection />)
    const inbox = await screen.findByRole('switch', INBOX)
    await waitFor(() => expect(inbox).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(inbox)
    expect(await screen.findByTestId('dev-switches-save-error')).toHaveTextContent('It is still on.')
  })

  it('says which way a refused switch stands from the refetch, not from the click (stale page)', async () => {
    const body = { error: 'this key is set in config.local.json', code: 'conflict' }
    // The page read the key off; by the click another file has turned it on.
    vi.mocked(api.kirocrewConfig).mockResolvedValueOnce({}).mockResolvedValue({ channel_servers: { webhook_inbox: true } })
    vi.mocked(api.patchConfig).mockRejectedValueOnce(new ApiError(409, body.error, JSON.stringify(body)))
    wrap(<DevSwitchesSection />)
    const inbox = await screen.findByRole('switch', INBOX)
    await waitFor(() => expect(inbox).not.toHaveAttribute('aria-disabled'))
    expect(inbox).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(inbox)
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith('channel_servers.webhook_inbox', true))
    const notice = await screen.findByTestId('dev-switches-save-error')
    expect(notice).toHaveTextContent('It is still on.')
    expect(notice).toHaveTextContent(body.error)
    await waitFor(() => expect(screen.getByRole('switch', INBOX)).toHaveAttribute('aria-checked', 'true'))
  })

  it('shows the route reason when a save is refused, and keeps the saved value', async () => {
    const body = { error: 'only the dashboard owner can change config', code: 'forbidden' }
    vi.mocked(api.kirocrewConfig).mockResolvedValue({})
    vi.mocked(api.patchConfig).mockRejectedValueOnce(new ApiError(403, body.error, JSON.stringify(body)))
    wrap(<DevSwitchesSection />)
    const toggle = await screen.findByRole('switch', EVENTS)
    await waitFor(() => expect(toggle).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(toggle)
    const notice = await screen.findByTestId('dev-switches-save-error')
    expect(notice).toHaveTextContent('Let tools on this computer message a chat on their own')
    expect(notice).toHaveTextContent('It is still off.')
    expect(notice).toHaveTextContent(body.error)
    expect(toggle).toHaveAttribute('aria-checked', 'false')
  })
})
