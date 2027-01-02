/**
 * Governed settings entries: what a search may OFFER.
 *
 * `settingsRegistry.gen.ts` is codegen'd from the static settings tree, so it lists
 * every entry the build ships whether or not the running gateway offers it. The
 * Decisions toggle is governed by `capabilities.decisions`: under a pin
 * the card draws only the administrator's notice, and an unfiltered corpus would then hand
 * the user a search result that navigates to a section where the row is absent —
 * which reads as a broken page rather than a feature the fleet withdrew.
 *
 * Both search surfaces (the Search Everywhere palette provider and the in-page
 * Settings search) share one predicate, so they cannot drift into a state where one
 * offers what the other hides. These cases pin the predicate and the palette
 * provider's use of it; `decisionsCard.test.tsx` pins the card's own half.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

import { createElement, type ReactNode } from 'react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'

import { api, ApiError } from '../../api/client'
import * as basePath from '../../lib/basePath'
import { createTestStore } from '../../test/helpers'
import { updateInfoQuery } from '../../api/updateInfoQuery'
import { useUpdateSubscription } from '../../hooks/useUpdateSubscription'
import { sharedCrewKeys } from '../../hooks/sharedCrew/sharedCrewSocket'
import { useSettingsSearchGovernance } from './useSettingsSearchGovernance'
import { sseStatus } from '../../store/dashboardSlice'
import type { ResourceProvider } from './types'
import { PREVIEW_CREW_CLIENT, PREVIEW_EXPLORE, setPreviewFlag } from '../../utils/previewFlags'

import { createSettingsProvider, useSettingsProvider } from './providers/settingsProvider'
import { SETTINGS_REGISTRY } from './settingsRegistry.gen'
import {
  AUTO_CONNECT_CREWS_SETTING_ID,
  DECISIONS_SETTING_ID,
  DECISIONS_SETTING_IDS,
  ENABLE_REMOTE_CREWS_SETTING_ID,
  FAVORITE_SESSIONS_SETTING_ID,
  FEATURE_TIPS_SETTING_ID,
  GATEWAY_AUTO_UPDATE_SETTING_ID,
  REOPEN_LAST_PAGE_SETTING_ID,
  SLACK_TOOLS_SWITCH_KEY,
  settingEntryOffered,
  SHOW_CURSOR_MOTION_SETTING_ID,
  POINT_SWITCH_SETTINGS,
  drawnPointSwitches,
  SUB_AGENT_TASKS_SETTING_ID,
  WATCHING_LOOP_SETTING_ID,
  TERMINAL_CTRL_COPY_PASTE_SETTING_ID,
  TOUCH_LAYOUT_SETTING_ID,
  type SettingsSearchGovernance,
} from './settingsSearchCore'
import { extractFromSource } from '../../../scripts/settingsExtract'
import { turnOffCrewModeAsLts } from '../../test/crewModeOff'
import { KIRO_SIGN_IN_SETTING_ID } from './kiroSignInSettingId'
import type { SettingEntry } from './settingsTypes'

const platform = vi.hoisted(() => ({ mac: false }))
vi.mock('../../utils/platform', async importOriginal => ({
  ...(await importOriginal<typeof import('../../utils/platform')>()),
  get isMac() { return platform.mac },
}))
const relay = vi.hoisted(() => ({ relayed: false }))
vi.mock('../../lib/basePath', async importOriginal => ({
  ...(await importOriginal<typeof import('../../lib/basePath')>()),
  isRelayedPane: () => relay.relayed,
}))

const decisionsEntry = (): SettingEntry => {
  const entry = SETTINGS_REGISTRY.find(e => e.id === DECISIONS_SETTING_ID)
  if (!entry) throw new Error(`${DECISIONS_SETTING_ID} missing from the registry`)
  return entry
}

const entryById = (id: string): SettingEntry => {
  const entry = SETTINGS_REGISTRY.find(e => e.id === id)
  if (!entry) throw new Error(`${id} missing from the registry`)
  return entry
}

const tipsEntry = (): SettingEntry => {
  const entry = SETTINGS_REGISTRY.find(e => e.id === FEATURE_TIPS_SETTING_ID)
  if (!entry) throw new Error(`${FEATURE_TIPS_SETTING_ID} missing from the registry`)
  return entry
}

/** Display > View's Channels switch, drawn only while Channels is on. */
const CHANNELS_SETTING_ID = 'display.show-channels'

/** Every id some governance answer can withhold. */
const GOVERNED_IDS = new Set([
  ...DECISIONS_SETTING_IDS, FAVORITE_SESSIONS_SETTING_ID, FEATURE_TIPS_SETTING_ID, GATEWAY_AUTO_UPDATE_SETTING_ID,
  KIRO_SIGN_IN_SETTING_ID, ENABLE_REMOTE_CREWS_SETTING_ID, AUTO_CONNECT_CREWS_SETTING_ID, CHANNELS_SETTING_ID,
  REOPEN_LAST_PAGE_SETTING_ID,
  TERMINAL_CTRL_COPY_PASTE_SETTING_ID,
  TOUCH_LAYOUT_SETTING_ID,
  SHOW_CURSOR_MOTION_SETTING_ID,
  'chat.default-approval-mode',
  'instances.phone-access',
  'display.terminal-panel',
])

/** Any OTHER entry, as the control: the predicate must gate one card, not the corpus. */
const otherEntry = (): SettingEntry => {
  const entry = SETTINGS_REGISTRY.find(e => !GOVERNED_IDS.has(e.id))
  if (!entry) throw new Error('registry has only the governed entries')
  return entry
}

const BOTH_SWITCHES = { app: true, gateway: true }
const ON: SettingsSearchGovernance = { decisionsEnabled: true, tipsEnabled: true, updateSwitches: BOTH_SWITCHES }
const OFF: SettingsSearchGovernance = { ...ON, decisionsEnabled: false }
const TIPS_OFF: SettingsSearchGovernance = { ...ON, tipsEnabled: false }

describe('the governed ids', () => {
  it('all name a row the registry has, so a relabel cannot silently re-offer it', () => {
    const ids = new Set(SETTINGS_REGISTRY.map(e => e.id))
    expect([...GOVERNED_IDS].filter(id => !ids.has(id))).toEqual([])
  })
})

describe('settingEntryOffered', () => {
  it('withholds the Decisions entry when the ceiling withdrew the feature', () => {
    expect(settingEntryOffered(decisionsEntry(), OFF)).toBe(false)
  })

  it('offers it when the ceiling permits', () => {
    expect(settingEntryOffered(decisionsEntry(), ON)).toBe(true)
  })

  it('gates that one entry and nothing else', () => {
    // The control. Without it, a predicate that returned `decisionsEnabled` for
    // EVERY entry would pass both cases above and empty the whole corpus under a pin.
    expect(settingEntryOffered(otherEntry(), OFF)).toBe(true)
    expect(settingEntryOffered(otherEntry(), ON)).toBe(true)
  })

  it('withholds the Feature Tips entry when the instance config turned tips off', () => {
    // With tips off the Chat rail can drop its Discovery group entirely, and the
    // sub-nav self-heals `sub=discovery` to the first group -- a hit would land the
    // reader on a page without the toggle.
    expect(settingEntryOffered(tipsEntry(), TIPS_OFF)).toBe(false)
    expect(settingEntryOffered(tipsEntry(), ON)).toBe(true)
  })

  it('offers Reopen where I left off only in the installed app, where DisplayPanel draws it', () => {
    const entry = entryById(REOPEN_LAST_PAGE_SETTING_ID)
    const standalone = (on: boolean) => vi.spyOn(window, 'matchMedia').mockImplementation(
      (query: string) => ({ matches: on && query === '(display-mode: standalone)', media: query } as unknown as MediaQueryList),
    )
    standalone(false)
    expect(settingEntryOffered(entry, ON)).toBe(false)
    standalone(true)
    expect(settingEntryOffered(entry, ON)).toBe(true)
    vi.restoreAllMocks()
  })

  it('offers Touch screen layout only on a touch-first device, where DisplayPanel draws it', () => {
    const entry = entryById(TOUCH_LAYOUT_SETTING_ID)
    const touch = (on: boolean) => vi.spyOn(window, 'matchMedia').mockImplementation(
      (query: string) => ({ matches: on && (query === '(pointer: coarse)' || query === '(hover: none)'), media: query } as unknown as MediaQueryList),
    )
    touch(false)
    expect(settingEntryOffered(entry, ON)).toBe(false)
    touch(true)
    expect(settingEntryOffered(entry, ON)).toBe(true)
    vi.restoreAllMocks()
  })

  it('offers Start New Chats in conductor mode with no preview on, and not in an LTS build', () => {
    const entry = SETTINGS_REGISTRY.find(e => e.configKey === 'dashboard.new_chat_crew_mode')
    if (!entry) throw new Error('dashboard.new_chat_crew_mode missing from the registry')
    expect(settingEntryOffered(entry, ON)).toBe(true)
    turnOffCrewModeAsLts()
    expect(settingEntryOffered(entry, ON)).toBe(false)
  })

  it('has no out-of-date fields switch: the mark and the wake are always on', () => {
    expect(SETTINGS_REGISTRY.some(e => e.labelKey.startsWith('pages.developer.featurePreviewsTab.dashboard_stale'))).toBe(false)
  })

  it('the two governed answers do not leak into each other', () => {
    expect(settingEntryOffered(tipsEntry(), OFF)).toBe(true)
    expect(settingEntryOffered(decisionsEntry(), TIPS_OFF)).toBe(true)
    expect(settingEntryOffered(otherEntry(), TIPS_OFF)).toBe(true)
  })

  it('offers the overnight switch wherever About draws it, under either updater', () => {
    const overnight = entryById(GATEWAY_AUTO_UPDATE_SETTING_ID)
    const only = (updateSwitches: SettingsSearchGovernance['updateSwitches']) => ({ ...ON, updateSwitches })
    expect(settingEntryOffered(overnight, only({ app: true, gateway: false }))).toBe(true)
    expect(settingEntryOffered(overnight, only({ app: false, gateway: true }))).toBe(true)
    expect(settingEntryOffered(overnight, only({ app: false, gateway: false }))).toBe(false)
    expect(settingEntryOffered(otherEntry(), only({ app: false, gateway: false }))).toBe(true)
  })

  it('offers the Kiro sign-in entry unless KAS is known to be off the harness list', () => {
    const signIn = entryById(KIRO_SIGN_IN_SETTING_ID)
    expect(settingEntryOffered(signIn, ON)).toBe(true)
    expect(settingEntryOffered(signIn, { ...ON, kiroSignInOffered: true })).toBe(true)
    expect(settingEntryOffered(signIn, { ...ON, kiroSignInOffered: false })).toBe(false)
    expect(settingEntryOffered(otherEntry(), { ...ON, kiroSignInOffered: false })).toBe(true)
  })

  it('offers the Channels switch only once Channels is known to be on', () => {
    const channels = entryById(CHANNELS_SETTING_ID)
    expect(channels.configKey).toBe('dashboard.channels_enabled')
    expect(settingEntryOffered(channels, ON)).toBe(false)
    expect(settingEntryOffered(channels, { ...ON, channelsOn: false })).toBe(false)
    expect(settingEntryOffered(channels, { ...ON, channelsOn: true })).toBe(true)
    expect(settingEntryOffered(otherEntry(), { ...ON, channelsOn: false })).toBe(true)
  })

  it('offers a point switch only while the Decisions card draws it', () => {
    const all = [...POINT_SWITCH_SETTINGS.keys()]
    const at = (decisionsSwitchesDrawn: SettingsSearchGovernance['decisionsSwitchesDrawn']) => ({ ...ON, modelRouteDeriveOn: true, decisionsSwitchesDrawn })
    const offered = (drawn: SettingsSearchGovernance['decisionsSwitchesDrawn']) => all.filter(id => settingEntryOffered(entryById(id), at(drawn)))
    const points = [...POINT_SWITCH_SETTINGS.values()].map(id => ({ id, status: 'active' }))
    const consent = { configured_endpoint: 'https://a.example', enabled: true, permits: true, browser: true, points }
    expect(all).toHaveLength(5)
    expect(offered(drawnPointSwitches(consent))).toEqual(all)
    for (const none of [{ enabled: false, permits: false }, { permits: false }, { permits: false, withdrawn: true }, { points: undefined }]) {
      expect(offered(drawnPointSwitches({ ...consent, ...none }))).toEqual([])
    }
    // Outlines off: the panel draws no screenshot switch under them.
    expect(offered(drawnPointSwitches({ ...consent, browser: false }))).toEqual(all.filter(id => !id.includes('screenshots')))
    // A point this gateway does not list has no panel.
    expect(offered(drawnPointSwitches({ ...consent, points: points.filter(p => p.id !== 'nudge.wake') }))).toEqual(all.filter(id => id !== WATCHING_LOOP_SETTING_ID))
    // Before the answer the result could open a panel without it. The card's other rows do not depend on it.
    expect(offered(undefined)).toEqual([])
    expect(settingEntryOffered(decisionsEntry(), at(new Set()))).toBe(true)
    expect(settingEntryOffered(entryById('developer.which-judge-answers'), at(new Set()))).toBe(true)
  })

  it('offers the sub-agent task switch only once decisions.model_route_derive is known to be on', () => {
    // The card draws it only then, because nothing else routes a sub-agent start.
    const tasks = entryById(SUB_AGENT_TASKS_SETTING_ID)
    const drawn = { decisionsSwitchesDrawn: new Set([SUB_AGENT_TASKS_SETTING_ID]) }
    expect(settingEntryOffered(tasks, { ...ON, ...drawn })).toBe(false)
    expect(settingEntryOffered(tasks, { ...ON, ...drawn, modelRouteDeriveOn: false })).toBe(false)
    expect(settingEntryOffered(tasks, { ...ON, ...drawn, modelRouteDeriveOn: true })).toBe(true)
    // Still a Decisions row: the ceiling withdraws it whatever the config says.
    expect(settingEntryOffered(tasks, { ...OFF, ...drawn, modelRouteDeriveOn: true })).toBe(false)
    expect(settingEntryOffered(otherEntry(), { ...ON, modelRouteDeriveOn: false })).toBe(true)
  })

  it('offers Kiro Managed Environments once the gateway says it is set up or its switch is on', () => {
    const managedEnv = entryById('developer.kiro-managed-environments')
    localStorage.removeItem(PREVIEW_CREW_CLIENT)
    expect(settingEntryOffered(managedEnv, ON)).toBe(false)
    expect(settingEntryOffered(managedEnv, { ...ON, managedEnvAvailable: false })).toBe(false)
    expect(settingEntryOffered(managedEnv, { ...ON, managedEnvAvailable: true })).toBe(true)
    setPreviewFlag(PREVIEW_CREW_CLIENT, true)
    expect(settingEntryOffered(managedEnv, { ...ON, managedEnvAvailable: false })).toBe(true)
    localStorage.removeItem(PREVIEW_CREW_CLIENT)
  })

  it('withholds the Slack tools switch only once Settings > Slack is known not to draw it', () => {
    const slackTools = SETTINGS_REGISTRY.find(e => e.configKey === SLACK_TOOLS_SWITCH_KEY)!
    expect(slackTools).toBeDefined()
    expect(settingEntryOffered(slackTools, ON)).toBe(true)
    expect(settingEntryOffered(slackTools, { ...ON, slackToolsShown: true })).toBe(true)
    expect(settingEntryOffered(slackTools, { ...ON, slackToolsShown: false })).toBe(false)
    expect(settingEntryOffered(otherEntry(), { ...ON, slackToolsShown: false })).toBe(true)
  })

  it('offers Remote Control only while Remote Crew draws its card (Bug Bash row 60)', () => {
    // The card is drawn only while the setting is on or the relay runs; a hit
    // that opens the page without it lands on nothing to highlight.
    const card = entryById('instances.remote-control')
    expect(settingEntryOffered(card, ON)).toBe(false)
    expect(settingEntryOffered(card, { ...ON, remoteControlShown: false })).toBe(false)
    expect(settingEntryOffered(card, { ...ON, remoteControlShown: true })).toBe(true)
    expect(settingEntryOffered(otherEntry(), { ...ON, remoteControlShown: false })).toBe(true)
  })

  it('offers Default Approval Mode only through the shared approval-mode gate', () => {
    // The row is drawn by `useCanSetApprovalModes`; a teammate's hit would land on nothing.
    const row = entryById('chat.default-approval-mode')
    expect(settingEntryOffered(row, { ...ON, approvalModesShown: true })).toBe(true)
    expect(settingEntryOffered(row, { ...ON, approvalModesShown: false })).toBe(false)
    expect(settingEntryOffered(otherEntry(), { ...ON, approvalModesShown: false })).toBe(true)
  })

  it('withholds Show cursor motion only once Computer Use is known not to draw it', () => {
    const cursor = entryById(SHOW_CURSOR_MOTION_SETTING_ID)
    expect(settingEntryOffered(cursor, ON)).toBe(true)
    expect(settingEntryOffered(cursor, { ...ON, cursorMotionShown: true })).toBe(true)
    expect(settingEntryOffered(cursor, { ...ON, cursorMotionShown: false })).toBe(false)
    expect(settingEntryOffered(otherEntry(), { ...ON, cursorMotionShown: false })).toBe(true)
  })

  it('offers Display > Explore only while the Explore preview is on', () => {
    const explore = SETTINGS_REGISTRY.find(e => e.configKey === 'dashboard.milestones_enabled')!
    expect(explore).toBeDefined()
    try {
      setPreviewFlag(PREVIEW_EXPLORE, false)
      expect(settingEntryOffered(explore, ON)).toBe(false)
      expect(settingEntryOffered(otherEntry(), ON)).toBe(true)
      setPreviewFlag(PREVIEW_EXPLORE, true)
      expect(settingEntryOffered(explore, ON)).toBe(true)
    } finally {
      setPreviewFlag(PREVIEW_EXPLORE, false)
    }
  })
})

describe('the terminal Ctrl+C / Ctrl+V switch follows the platform DisplayPanel draws it on', () => {
  afterEach(() => { platform.mac = false })

  it('withholds it on macOS and offers it elsewhere', () => {
    const entry = entryById(TERMINAL_CTRL_COPY_PASTE_SETTING_ID)
    platform.mac = true
    expect(settingEntryOffered(entry, ON)).toBe(false)
    expect(settingEntryOffered(otherEntry(), ON)).toBe(true)
    platform.mac = false
    expect(settingEntryOffered(entry, ON)).toBe(true)
  })
})

describe('the Terminal panel switch is offered to whom DisplayPanel draws it for', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    relay.relayed = false
  })

  // DisplayPanel draws the switch for the host owner outside a relayed Remote Crew
  // pane only (`useTerminalHostOwner`); anyone else would land on a tab without it.
  const offered = async (owner: boolean, relayed: boolean) => {
    relay.relayed = relayed
    vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: true } as never)
    vi.spyOn(api, 'tipsStatus').mockResolvedValue({ enabled_config: true } as never)
    vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(owner as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData([...sharedCrewKeys.viewer, 'owner-ok'], owner)
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(Provider, { store: createTestStore() },
        createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, children)))
    const { result } = renderHook(() => useSettingsProvider(), { wrapper })
    await waitFor(() => expect(client.getQueryState(['tipsStatus'])?.status).not.toBe('pending'))
    return (result.current.search('terminal panel') as { id?: string }[])
      .some(r => (r.id ?? '').endsWith('display.terminal-panel'))
  }

  it.each([
    ['the host owner', true, false, true],
    ['a teammate', false, false, false],
    ['the host owner through a relayed pane', true, true, false],
  ])('for %s', async (_label, owner, relayed, expected) => {
    expect(await offered(owner, relayed)).toBe(expected)
  })
})

describe('a read that did not succeed is not a denial', () => {
  // Driven through `useSettingsProvider`, not through a restatement of its own
  // expression: the first version of this block recomputed
  // `!isSuccess || data?.decisions_enabled === true` locally and asserted THAT, so
  // reverting the production line left it green. Mutation-checked now.
  const renderProvider = async (
    dashboardConfig: () => Promise<unknown>,
    tipsStatus: () => Promise<unknown> = () => Promise.resolve({ enabled_config: true }),
    autoEffect?: string,
    /** The updater's answer, as `useUpdateSubscription` seeds it at boot. */
    info?: Record<string, unknown>,
  ) => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    if (info) client.setQueryData(updateInfoQuery.queryKey, info)
    vi.spyOn(api, 'dashboardConfig').mockImplementation(dashboardConfig as never)
    vi.spyOn(api, 'tipsStatus').mockImplementation(tipsStatus as never)
    const store = createTestStore()
    store.dispatch(sseStatus({ uptime: '1m', sessions: 0, messages: 0, update_auto_effect: autoEffect } as never))
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(Provider, { store },
        createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, children)))
    const hook = renderHook(() => useSettingsProvider(), { wrapper })
    await waitFor(() => {
      expect(client.getQueryState(['dashboardConfig'])?.status).not.toBe('pending')
      expect(client.getQueryState(['tipsStatus'])?.status).not.toBe('pending')
    })
    return hook
  }

  it.each([
    ['off', { enabled: false, permits: false }, false],
    ['on for another address', { enabled: true, permits: false }, false],
    ['on', { enabled: true, permits: true, browser: true, points: [{ id: 'nudge.wake', status: 'active' }] }, true],
    ['refused to a teammate', new ApiError(403, 'refused'), false],
    ['not readable', new Error('down'), false],
  ])('a point switch is found by its name with Decisions %s', async (_name, consent, offered) => {
    vi.spyOn(api, 'getDecisionsConsent').mockImplementation(
      (async () => { if (consent instanceof Error) throw consent; return { endpoint: '', configured_endpoint: 'https://a.example', ...consent } }) as never,
    )
    const { result } = await renderProvider(() => Promise.resolve({ decisions_enabled: true }))
    await waitFor(() => expect(api.getDecisionsConsent).toHaveBeenCalledTimes(1))
    // By the words of its label, and by those of the label it had before.
    const found = () => ['loop reads from the session', 'watching loop has found'].map(words =>
      (result.current.search(words) as { id?: string }[]).some(r => (r.id ?? '').includes(WATCHING_LOOP_SETTING_ID)))
    await waitFor(() => expect(found()).toEqual([offered, offered]))
  })

  const offersDecisions = (provider: ResourceProvider) =>
    (provider.search('Decisions') as { id?: string }[]).some(r =>
      (r.id ?? '').includes(DECISIONS_SETTING_ID),
    )

  const offersTips = (provider: ResourceProvider) =>
    (provider.search('Feature Tips') as { id?: string }[]).some(r =>
      (r.id ?? '').endsWith(FEATURE_TIPS_SETTING_ID),
    )

  afterEach(() => {
    vi.restoreAllMocks()
    delete window.updateAPI
  })

  const offers = (provider: ResourceProvider, id: string) =>
    (provider.search('auto-update') as { id?: string }[]).some(r => (r.id ?? '').endsWith(id))
  const ok = () => Promise.resolve({ decisions_enabled: true })
  const desktopShell = (over: Partial<UpdateAPI> = {}): UpdateAPI => ({
    onState: () => () => {},
    check: vi.fn().mockResolvedValue({ ok: true }),
    install: vi.fn().mockResolvedValue({ ok: true }),
    getInfo: vi.fn().mockResolvedValue({}),
    setAutoDownload: vi.fn().mockResolvedValue({ ok: true }),
    ...over,
  })

  // The rule's case table is `utils/updateSwitches.test.ts`; these prove the
  // search feeds it this window's bridge, the cached updater answer and the effect.
  it("offers the overnight switch in a desktop window whose app updater owns a notify-only gateway", async () => {
    window.updateAPI = desktopShell()
    const { result } = await renderProvider(ok, undefined, 'notify', { autoDownload: true })
    expect(offers(result.current, GATEWAY_AUTO_UPDATE_SETTING_ID)).toBe(true)
  })

  it("offers a self-updating gateway's switch, not the app's, where the cached answer says the updater is disabled", async () => {
    // A translocated or dev build attached to a cli.sh service: the gateway
    // still installs and restarts, so its switch is still the way to stop it.
    window.updateAPI = desktopShell()
    const { result } = await renderProvider(ok, undefined, 'install', { disabled: 'dev' })
    expect(offers(result.current, GATEWAY_AUTO_UPDATE_SETTING_ID)).toBe(true)
  })

  it('costs one getInfo() at startup, shared with the update subscription', async () => {
    const shell = desktopShell()
    window.updateAPI = shell
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: true } as never)
    vi.spyOn(api, 'tipsStatus').mockResolvedValue({ enabled_config: true } as never)
    const store = createTestStore()
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(Provider, { store },
        createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, children)))
    renderHook(() => { useUpdateSubscription(); return useSettingsProvider() }, { wrapper })
    await waitFor(() => expect(client.getQueryState(updateInfoQuery.queryKey)?.status).toBe('success'))
    expect(shell.getInfo).toHaveBeenCalledTimes(1)
  })

  it('does not retry a failed boot read of the updater', async () => {
    // Best-effort: a rejection (old preload, IPC teardown) is left alone, even
    // under a client whose queries retry.
    const shell = desktopShell({ getInfo: vi.fn().mockRejectedValue(new Error('zzq')) })
    window.updateAPI = shell
    const client = new QueryClient({ defaultOptions: { queries: { retry: 1, retryDelay: 0 } } })
    const store = createTestStore()
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(Provider, { store },
        createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, children)))
    renderHook(() => useUpdateSubscription(), { wrapper })
    await waitFor(() => expect(client.getQueryState(updateInfoQuery.queryKey)?.status).toBe('error'))
    await new Promise(r => setTimeout(r, 20))
    expect(shell.getInfo).toHaveBeenCalledTimes(1)
  })

  it("reads the updater's answer from the cache only", async () => {
    // `useUpdateSubscription` reads getInfo() once at boot; a search must not add a second IPC.
    const shell = desktopShell()
    window.updateAPI = shell
    await renderProvider(ok, undefined, 'notify')
    expect(shell.getInfo).not.toHaveBeenCalled()
  })

  it('re-reads an answer over 30 s old when the search opens', async () => {
    // Tips turned off mid-session must not stay offered for the whole session.
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const old = Date.now() - 31_000
    client.setQueryData(['tipsStatus'], { enabled_config: true }, { updatedAt: old })
    client.setQueryData(['dashboardConfig'], { decisions_enabled: true }, { updatedAt: old })
    const tips = vi.spyOn(api, 'tipsStatus').mockResolvedValue({ enabled_config: false } as never)
    vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: true } as never)
    const store = createTestStore()
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(Provider, { store },
        createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, children)))
    const { result } = renderHook(() => useSettingsProvider(), { wrapper })
    await waitFor(() => expect(offersTips(result.current)).toBe(false))
    expect(tips).toHaveBeenCalledTimes(1)
  })

  it('offers the entry when the config read FAILED', async () => {
    // Nothing was denied — the dashboard does not know. Reporting the setting as absent
    // would be a stronger claim than it can make, and the card this leads to renders the
    // read-failed notice itself.
    const { result } = await renderProvider(() => Promise.reject(new Error('offline')))
    expect(offersDecisions(result.current)).toBe(true)
  })

  it('withholds it on a SUCCESSFUL read that says otherwise', async () => {
    const { result } = await renderProvider(() => Promise.resolve({ decisions_enabled: false }))
    expect(offersDecisions(result.current)).toBe(false)
  })

  it('withholds it on a successful read from a gateway that omits the field', async () => {
    // Answered, and the answer names no ceiling: there is nothing to honour and no card
    // to land on, so this is a definite "not offered" rather than an unknown.
    const { result } = await renderProvider(() => Promise.resolve({}))
    expect(offersDecisions(result.current)).toBe(false)
  })

  it('offers it on a successful read that permits', async () => {
    const { result } = await renderProvider(() => Promise.resolve({ decisions_enabled: true }))
    expect(offersDecisions(result.current)).toBe(true)
  })

  it('withholds Feature Tips when the tips read SUCCEEDED with the config off', async () => {
    const { result } = await renderProvider(
      () => Promise.resolve({ decisions_enabled: true }),
      () => Promise.resolve({ enabled_config: false, opted_out: false }),
    )
    expect(offersTips(result.current)).toBe(false)
  })

  it('offers Feature Tips when the tips read FAILED', async () => {
    const { result } = await renderProvider(
      () => Promise.resolve({ decisions_enabled: true }),
      () => Promise.reject(new Error('offline')),
    )
    expect(offersTips(result.current)).toBe(true)
  })

  it('offers Feature Tips on a successful read with the config on', async () => {
    const { result } = await renderProvider(
      () => Promise.resolve({ decisions_enabled: true }),
      () => Promise.resolve({ enabled_config: true, opted_out: true }),
    )
    expect(offersTips(result.current)).toBe(true)
  })
})

describe('the palette provider honours it', () => {
  const nav = vi.fn()
  const ids = (results: { id?: string }[]) => results.map(r => r.id ?? '')
  const search = (g: SettingsSearchGovernance, q: string) =>
    createSettingsProvider(nav, g).search(q) as { id?: string }[]

  it('withdraws Favorite sessions from relay keyword searches and the Chat listing', ({ onTestFinished }) => {
    const relay = vi.spyOn(basePath, 'isRelayedPane').mockReturnValue(false)
    onTestFinished(() => relay.mockRestore())
    const id = `settings:${FAVORITE_SESSIONS_SETTING_ID}`
    const queries = ['saved new chat presets', 'chat:']
    for (const query of queries) expect(ids(search(ON, query))).toContain(id)
    relay.mockReturnValue(true)
    for (const query of queries) expect(ids(search(ON, query))).not.toContain(id)
  })

  it('drops the entry from a full-corpus query under a pin', () => {
    // Typing its name is the obvious path to it.
    const permitted = ids(search(ON, 'Decisions'))
    expect(permitted.some(id => id.includes(DECISIONS_SETTING_ID))).toBe(true)
    const withdrawn = ids(search(OFF, 'Decisions'))
    expect(withdrawn.some(id => id.includes(DECISIONS_SETTING_ID))).toBe(false)
  })

  it('drops it from a tab LISTING too, where nobody typed its name', () => {
    // `developer:` with an empty remainder lists the tab wholesale. This is the path
    // that would surface a withdrawn entry unprompted, and it is a different code
    // branch from the corpus search above.
    const permitted = ids(search(ON, 'developer:'))
    expect(permitted.some(id => id.includes(DECISIONS_SETTING_ID))).toBe(true)
    const withdrawn = ids(search(OFF, 'developer:'))
    expect(withdrawn.some(id => id.includes(DECISIONS_SETTING_ID))).toBe(false)
    // The rest of the tab is still listed: the filter removed the card's rows, not
    // the tab. Counted against the governed set rather than a literal, so adding a
    // control to the card moves both sides of this assertion together.
    // The palette namespaces its result ids (`settings:<registry id>`), so membership
    // is tested on the suffix rather than on the whole string.
    const governedInTab = permitted.filter(id =>
      [...DECISIONS_SETTING_IDS].some(governed => id.endsWith(governed)),
    ).length
    expect(withdrawn.length).toBeGreaterThan(0)
    expect(governedInTab).toBeGreaterThan(1)
    expect(withdrawn.length).toBe(permitted.length - governedInTab)
  })

  it('drops every OTHER row the card owns, not only the one named Decisions', () => {
    // The leak this set exists to close: under a pin the card is not rendered at all,
    // so a hit on its credential row or its address field lands the reader on a
    // section where nothing is there. Searching for the ROW's own words is the path,
    // because nobody looking for an API key types "Decisions".
    const hasKeyRow = (results: string[]) =>
      results.some(id => id.endsWith('developer.jev-api-key'))
    expect(hasKeyRow(ids(search(ON, 'Jev API key')))).toBe(true)
    expect(hasKeyRow(ids(search(OFF, 'Jev API key')))).toBe(false)
  })

  it('drops the judge provider and judge model selects when decisions are withdrawn', () => {
    // These two entries come from `DecisionsPointPanel.tsx`, the card's detail half,
    // which only mounts when the card is rendered. The ceiling that withdraws the
    // card also withdraws these — a governance pin covers the whole point panel.
    const judgeProviderEntry = entryById('developer.which-judge-answers')
    const judgeModelEntry = entryById('developer.model-for-the-small-model-judge')
    const hasId = (results: string[], id: string) => results.some(r => r.endsWith(id))
    // Both surfaces: enabled means offered, disabled means withheld.
    expect(hasId(ids(search(ON, judgeProviderEntry.label)), 'developer.which-judge-answers')).toBe(true)
    expect(hasId(ids(search(OFF, judgeProviderEntry.label)), 'developer.which-judge-answers')).toBe(false)
    expect(hasId(ids(search(ON, judgeModelEntry.label)), 'developer.model-for-the-small-model-judge')).toBe(true)
    expect(hasId(ids(search(OFF, judgeModelEntry.label)), 'developer.model-for-the-small-model-judge')).toBe(false)
  })

  it('drops Feature Tips from both the corpus query and the chat tab listing', () => {
    const hasTips = (results: string[]) => results.some(id => id.endsWith(FEATURE_TIPS_SETTING_ID))
    expect(hasTips(ids(search(ON, 'Feature Tips')))).toBe(true)
    expect(hasTips(ids(search(TIPS_OFF, 'Feature Tips')))).toBe(false)
    expect(hasTips(ids(search(ON, 'chat:')))).toBe(true)
    const listed = ids(search(TIPS_OFF, 'chat:'))
    expect(hasTips(listed)).toBe(false)
    expect(listed.length).toBe(ids(search(ON, 'chat:')).length - 1)
  })
})

/**
 * The set and the card cannot drift.
 *
 * The registry carries no source-file field, so the governed ids are spelled out in
 * `settingsSearchCore`. This is what makes that list checkable rather than
 * aspirational: the real extractor reads `DecisionsCard.tsx`, and every label it
 * finds must resolve to a registry entry whose id is in the set. A control added to
 * the card without a line there fails here instead of leaking into a search under a
 * governance pin.
 */
describe('DECISIONS_SETTING_IDS covers the whole card', () => {
  it('names every entry the extractor finds in DecisionsCard.tsx', () => {
    const source = readFileSync(
      resolve(__dirname, '../../pages/settings/DecisionsCard.tsx'),
      'utf-8',
    )
    const { entries } = extractFromSource(source, 'DecisionsCard.tsx')
    // The extractor's own pass assigns no ids (that happens in the global pass), so
    // the entries are matched back by LABEL — which is also what a collision-suffixed
    // id would be matched by anyway.
    expect(entries.length).toBeGreaterThan(0)
    const missing: string[] = []
    for (const extracted of entries) {
      const real = SETTINGS_REGISTRY.find(
        e => e.tab === 'developer' && e.label === extracted.label,
      )
      if (!real) {
        missing.push(`${extracted.label}: no registry entry`)
      } else if (!DECISIONS_SETTING_IDS.has(real.id)) {
        missing.push(`${real.id}: not in DECISIONS_SETTING_IDS`)
      }
    }
    expect(missing, missing.join('\n')).toEqual([])
  })

  it('names every entry the extractor finds in DecisionsPointPanel.tsx', () => {
    // The point panel is the detail half of the Decisions card and only mounts
    // when the card is rendered. The extractor scans it as part of the developer
    // tab (PANEL_TAB_MAP maps it to 'developer'), so any SettingsSelect/Toggle it
    // finds lands in the registry. A control added to that file without a matching
    // entry in DECISIONS_SETTING_IDS would leak into search under a governance pin.
    const source = readFileSync(
      resolve(__dirname, '../../pages/settings/DecisionsPointPanel.tsx'),
      'utf-8',
    )
    const { entries } = extractFromSource(source, 'DecisionsPointPanel.tsx')
    expect(entries.length).toBeGreaterThan(0)
    const missing: string[] = []
    for (const extracted of entries) {
      const real = SETTINGS_REGISTRY.find(
        e => e.tab === 'developer' && e.label === extracted.label,
      )
      if (!real) {
        missing.push(`${extracted.label}: no registry entry`)
      } else if (!DECISIONS_SETTING_IDS.has(real.id)) {
        missing.push(`${real.id}: not in DECISIONS_SETTING_IDS`)
      }
    }
    expect(missing, missing.join('\n')).toEqual([])
  })

  it('names no id the registry does not have, so a rename is caught', () => {
    const unknown = [...DECISIONS_SETTING_IDS].filter(
      id => !SETTINGS_REGISTRY.some(e => e.id === id),
    )
    expect(unknown, unknown.join('\n')).toEqual([])
  })
})

describe('the Kiro sign-in entry follows whether the build offers Kiro sign-in', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  // The search reads the build's harness choices from the `['config-schema']`
  // cache the Settings page fills, so each case seeds that cache (or leaves it
  // empty) beside the harness config.
  const renderWithSchema = async (choices: string[] | undefined, acp_backend = 'kas') => {
    vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: true } as never)
    vi.spyOn(api, 'tipsStatus').mockResolvedValue({ enabled_config: true } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData(['kirocrewConfig'], { agent: { acp_backend } })
    if (choices !== undefined) {
      client.setQueryData(['config-schema'], new Map([
        ['agent.acp_backend', { path: 'agent.acp_backend', type: 'enum', enum: choices }],
      ]))
    }
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(Provider, { store: createTestStore() },
        createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, children)))
    const hook = renderHook(() => useSettingsProvider(), { wrapper })
    await waitFor(() => expect(client.getQueryState(['tipsStatus'])?.status).not.toBe('pending'))
    return hook
  }
  const offersSignIn = (provider: ResourceProvider) =>
    (provider.search('sign out') as { id?: string }[]).some(r => (r.id ?? '').endsWith(KIRO_SIGN_IN_SETTING_ID))

  it.each(['kas', 'kiro', 'claude'])('offers it on the %s harness when the build offers KAS', async backend => {
    const { result } = await renderWithSchema(['kas', 'kiro', 'claude'], backend)
    await waitFor(() => expect(offersSignIn(result.current)).toBe(true))
  })

  it('withholds it on a build whose harness choices do not list KAS', async () => {
    const { result } = await renderWithSchema(['kiro', 'claude'])
    await waitFor(() => expect(offersSignIn(result.current)).toBe(false))
  })

  it('offers it while the build is unknown (no schema in the cache)', async () => {
    const { result } = await renderWithSchema(undefined)
    expect(offersSignIn(result.current)).toBe(true)
  })
})

describe('Kiro Managed Environments follows the cached answer after a failed refetch', () => {
  afterEach(() => { vi.restoreAllMocks() })

  it.each([undefined, false, true])('keeps the cached availability %s', async available => {
    vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: true } as never)
    vi.spyOn(api, 'tipsStatus').mockResolvedValue({ enabled_config: true } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const cached = available === undefined ? undefined : { managed_env_available: available }
    if (cached) client.setQueryData(['kirocrewConfig'], cached)
    await client.prefetchQuery({
      queryKey: ['kirocrewConfig'],
      queryFn: () => Promise.reject(new Error('offline')),
    })
    expect(client.getQueryState(['kirocrewConfig'])?.status).toBe('error')
    expect(client.getQueryData(['kirocrewConfig'])).toEqual(cached)
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(Provider, { store: createTestStore() },
        createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, children)))
    const { result } = renderHook(() => useSettingsProvider(), { wrapper })
    await waitFor(() => expect(client.getQueryState(['tipsStatus'])?.status).not.toBe('pending'))
    const offered = (result.current.search('Kiro Managed Environments') as { id?: string }[])
      .some(r => (r.id ?? '').endsWith('developer.kiro-managed-environments'))
    expect(offered).toBe(available === true)
  })
})

describe('the sub-agent task switch follows the cached decisions.model_route_derive', () => {
  afterEach(() => { vi.restoreAllMocks() })

  // Only a literal `true` routes a sub-agent start, so only it draws the switch.
  it.each([
    ['absent', false, {}],
    ['false', false, { model_route_derive: false }],
    ['the string "true"', false, { model_route_derive: 'true' }],
    ['true', true, { model_route_derive: true }],
  ])('with the key %s, offers it: %s', async (_name, offered, decisions) => {
    vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: true } as never)
    vi.spyOn(api, 'tipsStatus').mockResolvedValue({ enabled_config: true } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData(['kirocrewConfig'], { decisions })
    client.setQueryData(['decisionsConsent'], {
      configured_endpoint: 'https://a.example', enabled: true, permits: true, points: [{ id: 'model.route', status: 'active' }],
    })
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(Provider, { store: createTestStore() },
        createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, children)))
    const { result } = renderHook(() => useSettingsProvider(), { wrapper })
    // The Decisions ceiling comes from its own read: wait for it so a withheld row
    // cannot be that read still pending.
    await waitFor(() => expect(client.getQueryState(['dashboardConfig'])?.status).toBe('success'))
    await waitFor(() => expect(client.getQueryState(['tipsStatus'])?.status).not.toBe('pending'))
    const label = entryById(SUB_AGENT_TASKS_SETTING_ID).label
    const hit = (result.current.search(label) as { id?: string }[])
      .some(r => (r.id ?? '').endsWith(SUB_AGENT_TASKS_SETTING_ID))
    expect(hit).toBe(offered)
  })
})

describe('the Slack tools switch follows what Settings > Slack draws', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  // Settings > Slack draws the switch only while the server says Connections offers
  // the Slack card (`slack_mcp_card`) or the switch is already on. The search reads
  // that answer from the cache the Slack page's own `['slack-config']` read fills,
  // so each case seeds that cache (or leaves it empty) instead of serving a fetch.
  const renderWithSlackConfig = async (cached: unknown) => {
    const slack = vi.spyOn(api, 'getSlackConfig')
    vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: true } as never)
    vi.spyOn(api, 'tipsStatus').mockResolvedValue({ enabled_config: true } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    if (cached !== undefined) client.setQueryData(['slack-config'], cached)
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(Provider, { store: createTestStore() },
        createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, children)))
    const hook = renderHook(() => useSettingsProvider(), { wrapper })
    await waitFor(() => expect(client.getQueryState(['tipsStatus'])?.status).not.toBe('pending'))
    // Cache only: opening a search never asks the gateway for the Slack config.
    expect(slack).not.toHaveBeenCalled()
    return hook
  }
  const offersSlackTools = (provider: ResourceProvider) =>
    (provider.search('Slack tools for your agents') as { id?: string }[])
      .some(r => (r.id ?? '').endsWith('channels.slack-tools-for-your-agents-slack'))

  it.each([
    ['Connections offers the Slack card', { slack_mcp_card: true, slack_mcp: false }, true],
    ['there is no card but the switch is on', { slack_mcp_card: false, slack_mcp: true }, true],
    ['there is no card and the switch is off', { slack_mcp_card: false, slack_mcp: false }, false],
    ['the server reports neither field', {}, false],
  ])('when %s', async (_label, cached, offered) => {
    const { result } = await renderWithSlackConfig(cached)
    await waitFor(() => expect(offersSlackTools(result.current)).toBe(offered))
  })

  it('offers it while the Slack page has not been read (no answer in the cache)', async () => {
    const { result } = await renderWithSlackConfig(undefined)
    expect(offersSlackTools(result.current)).toBe(true)
  })
})

describe('the Instances rows follow whether remote crews are on', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  // RemoteCrewPanel draws the enable card only while `['instances']` fails with
  // `instances_disabled`, and the auto-connect switch only once it succeeds. The search
  // reads that answer from the cache the shell's tab bar fills.
  const renderWithInstances = async (seed: (client: QueryClient) => Promise<unknown> | void) => {
    const list = vi.spyOn(api, 'listInstances')
    vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: true } as never)
    vi.spyOn(api, 'tipsStatus').mockResolvedValue({ enabled_config: true } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    await seed(client)
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(Provider, { store: createTestStore() },
        createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, children)))
    const { result } = renderHook(() => useSettingsProvider(), { wrapper })
    await waitFor(() => expect(client.getQueryState(['tipsStatus'])?.status).not.toBe('pending'))
    expect(list).not.toHaveBeenCalled()
    const offers = (query: string, id: string) =>
      (result.current.search(query) as { id?: string }[]).some(r => (r.id ?? '').endsWith(id))
    return {
      enable: offers('enable remote crew management', ENABLE_REMOTE_CREWS_SETTING_ID),
      autoConnect: offers('auto-connect crews', AUTO_CONNECT_CREWS_SETTING_ID),
    }
  }
  const disabled = new ApiError(403, 'Instances feature is disabled',
    JSON.stringify({ error: 'Instances feature is disabled', code: 'instances_disabled' }))

  it('offers the Use Remote Crew switch and the auto-connect switch while remote crews are on', async () => {
    const rows = await renderWithInstances(client => { client.setQueryData(['instances'], { instances: [], active: true }) })
    expect(rows).toEqual({ enable: true, autoConnect: true })
  })

  it('offers only the Use Remote Crew switch while remote crews are off', async () => {
    const rows = await renderWithInstances(client =>
      client.prefetchQuery({ queryKey: ['instances'], queryFn: () => Promise.reject(disabled) }))
    expect(rows).toEqual({ enable: true, autoConnect: false })
  })

  it('offers both while the answer is unknown', async () => {
    expect(await renderWithInstances(() => {})).toEqual({ enable: true, autoConnect: true })
  })
})

describe('Phone access follows whether the gateway called the viewer not the owner', () => {
  afterEach(() => { vi.restoreAllMocks() })

  const OWNER_OK = [...sharedCrewKeys.viewer, 'owner-ok']
  const render = (client: QueryClient, fetch: boolean) => {
    vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: true } as never)
    vi.spyOn(api, 'tipsStatus').mockResolvedValue({ enabled_config: true } as never)
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(Provider, { store: createTestStore() },
        createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, children)))
    const { result } = renderHook(() => useSettingsSearchGovernance({ fetch }), { wrapper })
    return () => settingEntryOffered(entryById('instances.phone-access'), result.current)
  }
  const newClient = () => new QueryClient({ defaultOptions: { queries: { retry: false } } })

  it.each([
    ['the owner', () => Promise.resolve(true), true],
    ['not the owner', () => Promise.resolve(false), false],
    ['unknown, the read failed', () => Promise.reject(new Error('offline')), true],
  ])('for %s', async (_name, answer, offered) => {
    vi.spyOn(api, 'viewerOwnerOk').mockImplementation(answer)
    const client = newClient()
    const isOffered = render(client, true)
    // Until the gateway has answered, the hit stays.
    expect(isOffered()).toBe(true)
    await waitFor(() => expect(client.getQueryState(OWNER_OK)?.status).not.toBe('pending'))
    await waitFor(() => expect(isOffered()).toBe(offered))
  })

  it.each([[false, false], [undefined, true]])('reads only the kept answer (%s) where the search may not fetch', (kept, offered) => {
    const read = vi.spyOn(api, 'viewerOwnerOk')
    const client = newClient()
    if (kept !== undefined) client.setQueryData(OWNER_OK, kept)
    expect(render(client, false)()).toBe(offered)
    expect(read).not.toHaveBeenCalled()
  })
})

describe('Show cursor motion follows what Settings > Computer Use draws', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  // ComputerUsePanel draws the row only while the driver is supported, Computer Use
  // is on and the gateway reports `cursor_motion_supported` (macOS and Windows). The
  // search withholds it only on the two host facts, never on `enabled`. The search
  // reads the panel's `['computer-use-config']` cache, so each case seeds it (and the
  // gateway platform the prerequisite gate caches) instead of serving a fetch.
  const renderWithComputerUse = async (cached: unknown, gatewayPlatform?: string) => {
    const computerUse = vi.spyOn(api, 'getComputerUseConfig')
    vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: true } as never)
    vi.spyOn(api, 'tipsStatus').mockResolvedValue({ enabled_config: true } as never)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    if (cached !== undefined) client.setQueryData(['computer-use-config'], cached)
    if (gatewayPlatform !== undefined) client.setQueryData(['kiro-prerequisite'], { platform: gatewayPlatform })
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(Provider, { store: createTestStore() },
        createElement(QueryClientProvider, { client }, createElement(MemoryRouter, null, children)))
    const { result } = renderHook(() => useSettingsProvider(), { wrapper })
    await waitFor(() => expect(client.getQueryState(['tipsStatus'])?.status).not.toBe('pending'))
    // Cache only: opening a search never runs the gateway's permission probe.
    expect(computerUse).not.toHaveBeenCalled()
    return (result.current.search('cursor motion') as { id?: string }[])
      .some(r => (r.id ?? '').endsWith(SHOW_CURSOR_MOTION_SETTING_ID))
  }
  const config = (over: Record<string, unknown>) =>
    ({ supported: true, enabled: true, cursor_motion_supported: true, ...over })

  it.each([
    ['a macOS gateway with Computer Use on', config({}), 'macOS', true],
    ['a Windows gateway with Computer Use on', config({}), 'Windows', true],
    ['a gateway without the overlay', config({ cursor_motion_supported: false }), 'Linux', false],
    ['the overlay supported but Computer Use off', config({ enabled: false }), 'macOS', true],
    ['a gateway with no driver', config({ supported: false, cursor_motion_supported: false }), 'Linux', false],
  ])('on %s', async (_label, cached, gatewayPlatform, offered) => {
    expect(await renderWithComputerUse(cached, gatewayPlatform)).toBe(offered)
  })

  it.each([['macOS'], ['Windows'], [undefined]])('offers it while unread on a %s gateway', async gatewayPlatform => {
    expect(await renderWithComputerUse(undefined, gatewayPlatform)).toBe(true)
  })

  // A known limit, not wanted behaviour: a Linux gateway never draws the row, but the
  // platform alone cannot say so, so the entry stays offered until Computer Use is read.
  it('still offers it while unread on a Linux gateway, as on main', async () => {
    expect(await renderWithComputerUse(undefined, 'Linux')).toBe(true)
  })
})
