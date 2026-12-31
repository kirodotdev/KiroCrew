/**
 * Coverage pass over Settings ▸ Slack (`pages/settings/SlackPanel.tsx`).
 *
 * Nothing mounted this panel before: `ChannelsPanel.test.tsx` and
 * `SettingsPage.test.tsx` only assert that the nav routes to it. So every branch
 * in the file was unexecuted — the three status pills, the connection
 * hints, the manifest card's loaded and failed shapes, the read-only remote
 * view, the whole `TagListEditor` (add / reject / dedupe / remove), the save
 * payload's folder and credential folding, and both mutation arms.
 *
 * Harness notes:
 *  - `api` is a plain object literal, so `vi.spyOn` on the three Slack methods
 *    is enough; the module stays real and nothing else in the tree is stubbed.
 *  - `renderWithProviders` supplies the QueryClient with `retry: false`, so a
 *    rejected query or mutation surfaces on the first attempt.
 *  - Credentials in this file are obvious placeholders. The panel only ever
 *    forwards them to a mocked writer, and `SecretField` never renders a stored
 *    secret back, so there is nothing real to put here.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { cleanup, screen, fireEvent, waitFor, within, act } from '@testing-library/react'

import { renderWithProviders } from './helpers'
import { api, type SlackConfigData } from '../api/client'
import { ApiError } from '../api/apiError'
import { SlackPanel } from '../pages/settings/SlackPanel'
import { slackConfigServer } from './slackConfigServer'

/* ── timers ───────────────────────────────────────────────────────────────── */

// The panel schedules three deferred resets (copied pill 1.5s, saved pill 6s,
// save error 8s). On the real clock those callbacks fire after vitest tears the
// environment down and throw "window is not defined" as an UNHANDLED error —
// every test passing and the run still exiting non-zero. Fake timers keep them
// off the wall clock and `clearAllTimers` drops the pending ones at teardown;
// `shouldAdvanceTime` keeps the clock moving so `findBy*` behaves as it does
// with real timers.
/** What GET /api/config/schema answers: slack.command is the one boot-only field. */
const SCHEMA_ENTRIES = [
  { path: 'slack.command', type: 'string', requiresRestart: true },
  { path: 'slack.show_thinking', type: 'boolean' },
]

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  // The panel's restart badge fetches the schema; without a server that fetch
  // fails and the badge honestly renders an error notice (role="alert"), which
  // would collide with the save-error assertions below.
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: true,
    json: async () => ({ entries: SCHEMA_ENTRIES }),
  })) as unknown as typeof fetch)
})
afterEach(() => {
  vi.clearAllTimers()
  vi.useRealTimers()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

/* ── fixtures ─────────────────────────────────────────────────────────────── */

type SaveResult = Awaited<ReturnType<typeof api.saveSlackConfig>>

const MANIFEST = {
  alias: 'tester',
  manifest: 'display_information:\n  name: KiroCrew-tester\n',  // brand-ok: product emits KiroCrew-<alias> (slack-manifest.yaml)
  create_url: 'https://example.invalid/apps/new',
}

/** Not-connected, fully configured, nothing stored — the most branch-rich start. */
function config(over: Partial<SlackConfigData> = {}): SlackConfigData {
  return {
    connected: false,
    connect_error: '',
    configured: true,
    read_only: false,
    bot_token_set: false,
    app_token_set: false,
    bot_token_preview: '',
    app_token_preview: '',
    owner_id: 'U000OWNER',
    command: 'kirocrew',
    allowed_enterprise_ids: ['E000ONE'],
    reactions_enabled: false,
    show_thinking: false,
    ...over,
  }
}

const OK: SaveResult = { ok: true, restart_required: false, verify_warning: '' }

interface SeedOpts {
  /** Fail the manifest query instead of resolving it. */
  manifestFails?: boolean
  /** Result of a save, or a rejection to drive the `onError` arm. */
  save?: SaveResult | { reject: unknown } | { pending: true }
}

/** Install the three Slack API seams and mount the panel. */
function seed(cfgOver: Partial<SlackConfigData> = {}, opts: SeedOpts = {}) {
  const want = opts.save ?? OK
  // GET answers what the saves stored, as the gateway does: the page shows it.
  const server = slackConfigServer(config(cfgOver), want as SaveResult)
  vi.spyOn(api, 'getSlackConfig').mockImplementation(server.get)

  const manifest = vi.spyOn(api, 'getSlackManifest')
  if (opts.manifestFails) manifest.mockRejectedValue(new Error('manifest unavailable'))
  else manifest.mockResolvedValue(MANIFEST)

  const save = vi.spyOn(api, 'saveSlackConfig')
  let settle: (v: SaveResult) => void = () => {}
  if (want && typeof want === 'object' && 'reject' in want) {
    save.mockRejectedValue(want.reject)
  } else if (want && typeof want === 'object' && 'pending' in want) {
    save.mockReturnValue(new Promise<SaveResult>(r => { settle = r }))
  } else {
    save.mockImplementation(server.put)
  }

  const view = renderWithProviders(<SlackPanel />)
  return { ...view, save, settle }
}

/** Resolve once the query has hydrated and the form is on screen. */
async function hydrated() {
  return await screen.findByRole('heading', { name: 'Slack', level: 3 })
}

/** The save button, which only exists on a writable session. */
function saveBtn() {
  return screen.getByRole('button', { name: 'Save Slack settings' })
}

/** Type a slash command, so the Save button has a field to store. */
function editCommand(value = 'crew') {
  fireEvent.change(screen.getByPlaceholderText('kirocrew'), { target: { value } })
}

/** The row of the switch named *name*. */
function switchRow(name: string) {
  return screen.getByRole('switch', { name }).closest('[data-setting-label]') as HTMLElement
}

/** Install a clipboard whose `writeText` is observable (happy-dom's is getter-only). */
function stubClipboard(impl: () => Promise<void>) {
  const writeText = vi.fn(impl)
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
  return writeText
}

/* ── query states ─────────────────────────────────────────────────────────── */

describe('SlackPanel query states', () => {
  it('shows the loading line until the config query settles', async () => {
    vi.spyOn(api, 'getSlackConfig').mockReturnValue(new Promise<SlackConfigData>(() => {}))
    vi.spyOn(api, 'getSlackManifest').mockResolvedValue(MANIFEST)
    renderWithProviders(<SlackPanel />)
    expect(screen.getByText('Loading Slack config…')).toBeInTheDocument()
  })

  it('shows the gateway hint when the config query fails', async () => {
    vi.spyOn(api, 'getSlackConfig').mockRejectedValue(new Error('offline'))
    vi.spyOn(api, 'getSlackManifest').mockResolvedValue(MANIFEST)
    renderWithProviders(<SlackPanel />)
    expect(
      await screen.findByText('Cannot load Slack config. Is the gateway running?', undefined, { timeout: 5_000 }),
    ).toBeInTheDocument()
  })
})

/* ── status pill + connection hint ────────────────────────────────────────── */

describe('SlackPanel connection status', () => {
  it('reads Connected with no hint when the gateway holds a live socket', async () => {
    seed({ connected: true })
    await hydrated()
    expect(screen.getByText('Connected')).toBeInTheDocument()
    expect(screen.queryByText(/Click Reconnect to connect/)).not.toBeInTheDocument()
  })

  it('says on the row who can read what Show thinking posts', async () => {
    seed({ connected: true })
    await hydrated()
    const row = screen.getByRole('switch', { name: 'Show thinking' }).closest('[data-setting-label]') as HTMLElement
    expect(row).toHaveTextContent('Everyone in the thread can read it.')
  })

  it('reads Needs setup when no credentials are configured yet', async () => {
    seed({ configured: false })
    await hydrated()
    expect(screen.getByText('Needs setup')).toBeInTheDocument()
    expect(screen.queryByText(/not yet active/)).not.toBeInTheDocument()
  })

  it('names the missing owner id when both tokens are saved without one', async () => {
    seed({
      configured: false,
      bot_token_set: true,
      app_token_set: true,
      owner_id: '',
      connect_error: 'KIROCREW_OWNER_ID is not set',
    })
    await hydrated()
    expect(screen.getByText('Needs setup')).toBeInTheDocument()
    expect(
      screen.getByText('Slack stays off until an owner is set. Add your Owner Slack member ID (KIROCREW_OWNER_ID) below.'),
    ).toBeInTheDocument()
    expect(screen.queryByText(/Slack connection failed/)).not.toBeInTheDocument()
  })

  it('explains a saved-but-inactive channel as needing a reconnect', async () => {
    seed()
    await hydrated()
    expect(screen.getByText('Not connected')).toBeInTheDocument()
    expect(
      screen.getByText('Tokens are saved but not yet active. Click Reconnect to connect.'),
    ).toBeInTheDocument()
  })

  it('calls out rejected credentials for invalid_auth specifically', async () => {
    seed({ connect_error: 'invalid_auth' })
    await hydrated()
    expect(screen.getByText(/Slack rejected the stored tokens \(invalid_auth\)/)).toBeInTheDocument()
  })

  it('surfaces any other recorded failure with its own error string', async () => {
    seed({ connect_error: 'dns_failure' })
    await hydrated()
    expect(screen.getByText(/Slack connection failed \(dns_failure\)/)).toBeInTheDocument()
  })
})

/* ── manifest card ────────────────────────────────────────────────────────── */

describe('SlackPanel manifest card', () => {
  it('links the one-click create URL and copies the YAML, reverting the pill after 1.5s', async () => {
    const writeText = stubClipboard(() => Promise.resolve())
    // An existing install: the setup wizard starts closed, so the card's own Create shows.
    seed({ connected: true, bot_token_set: true })
    await hydrated()

    expect(screen.getByRole('link', { name: 'Create Slack app' })).toHaveAttribute('href', MANIFEST.create_url)
    expect(screen.getByText(/Create the Slack app from the manifest below/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Copy manifest YAML' }))
    expect(writeText).toHaveBeenCalledWith(MANIFEST.manifest)
    expect(await screen.findByText('Copied', undefined, { timeout: 5_000 })).toBeInTheDocument()

    await act(async () => { vi.advanceTimersByTime(1_600) })
    expect(screen.getByRole('button', { name: 'Copy manifest YAML' })).toBeInTheDocument()
  })

  it('says what the bot reads in a private channel, unless code channels let it read all', async () => {
    seed({ connected: true, bot_token_set: true })
    await hydrated()
    expect(screen.getByTestId('slack-private-channel-note')).toHaveTextContent('only messages that mention it')
    cleanup()
    seed({ connected: true, bot_token_set: true, code_channels: true })
    await hydrated()
    expect(screen.queryByTestId('slack-private-channel-note')).toBeNull()
  })

  it('keeps the pill unchanged when the clipboard write is refused', async () => {
    stubClipboard(() => Promise.reject(new Error('clipboard denied')))
    // An existing install: the setup wizard starts closed, so the card's own Create shows.
    seed({ connected: true, bot_token_set: true })
    await hydrated()

    fireEvent.click(screen.getByRole('button', { name: 'Copy manifest YAML' }))
    await act(async () => { vi.advanceTimersByTime(50) })
    expect(screen.getByRole('button', { name: 'Copy manifest YAML' })).toBeInTheDocument()
    expect(screen.queryByText('Copied')).not.toBeInTheDocument()
  })

  it('inertly disables create + copy while the manifest is unavailable', async () => {
    const writeText = stubClipboard(() => Promise.resolve())
    seed({ connected: true, bot_token_set: true }, { manifestFails: true })
    await hydrated()

    const create = screen.getByRole('link', { name: 'Create Slack app' })
    expect(create).toHaveAttribute('href', '#')
    expect(create).toHaveAttribute('aria-disabled', 'true')

    const copy = screen.getByRole('button', { name: 'Copy manifest YAML' })
    expect(copy).toBeDisabled()
    expect(screen.getByText(/Create the Slack app from the manifest below/)).toBeInTheDocument()

    fireEvent.click(copy)
    expect(writeText).not.toHaveBeenCalled()
  })
})

/* ── read-only remote session ─────────────────────────────────────────────── */

describe('SlackPanel read-only session', () => {
  it('drops every writer and shows stored previews only', async () => {
    seed({
      read_only: true,
      bot_token_set: true,
      bot_token_preview: 'xoxb-••••aaaa',
      allowed_enterprise_ids: [],
    })
    await hydrated()

    expect(
      screen.getByText(
        'Slack settings are managed on the machine running Kiro Crew and are read-only from remote sessions.',
      ),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Save Slack settings' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Reconnect' })).not.toBeInTheDocument()
    expect(screen.getByText('xoxb-••••aaaa')).toBeInTheDocument()
    // The app-level credential is unset, so its read-only row says so.
    expect(screen.getByText('(not set)')).toBeInTheDocument()
    // An empty list under read-only renders the placeholder, not an editor:
    // the enterprise allowlist and the tracked channels.
    expect(screen.getAllByText('(none)')).toHaveLength(2)
    expect(screen.queryByRole('button', { name: 'Add' })).not.toBeInTheDocument()
  })

  it('hides the per-tag remove button while read-only', async () => {
    seed({ read_only: true, allowed_enterprise_ids: ['E000ONE'] })
    await hydrated()
    expect(screen.getByText('E000ONE')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Remove E000ONE' })).not.toBeInTheDocument()
  })
})

/* ── placeholder tone ─────────────────────────────────────────────────────── */

describe('SlackPanel placeholder tone', () => {
  // The colour itself is measured per palette in SlackPanel.placeholderTone.test.ts;
  // this pins that every placeholder the panel renders sits under the class.
  it('puts every field with a placeholder under the faded-placeholder class', async () => {
    const { container } = seed({ session_folder: 'Slack' })
    await hydrated()

    const fields = [...container.querySelectorAll<HTMLElement>('input[placeholder], textarea[placeholder]')]
    expect(fields.map(f => f.getAttribute('placeholder'))).toEqual(expect.arrayContaining([
      'U0123ABC456', 'E0123ABC456', 'kirocrew',
    ]))
    const bare = fields
      .filter(f => !f.closest('[class*="[&_:is(input,textarea)::placeholder]:text-muted/"]'))
      .map(f => f.getAttribute('placeholder'))
    expect(bare).toEqual([])
  })
})

/* ── TagListEditor ────────────────────────────────────────────────────────── */

describe('SlackPanel enterprise allowlist editor', () => {
  /** The allowlist's own text input, keyed off its placeholder. */
  function tagInput() {
    return screen.getByPlaceholderText('E0123ABC456')
  }
  /** This editor's Add button; the tracked-channels editor has its own. */
  function addBtn() {
    return within(tagInput().closest('[data-setting-label]') as HTMLElement).getByRole('button', { name: 'Add' })
  }

  it('adds an org on click and keeps Add disabled while the draft is blank', async () => {
    seed()
    await hydrated()

    expect(addBtn()).toBeDisabled()
    fireEvent.change(tagInput(), { target: { value: ' T000TWO ' } })
    fireEvent.click(addBtn())

    expect(screen.getByText('T000TWO')).toBeInTheDocument()
    expect(tagInput()).toHaveValue('')
  })

  it('adds on Enter and rejects an ID that fails the E/T shape', async () => {
    seed()
    await hydrated()

    fireEvent.change(tagInput(), { target: { value: 'lower' } })
    fireEvent.keyDown(tagInput(), { key: 'Enter' })
    // A hint about the typed value, tied to the box: not an alert.
    await waitFor(() => expect(tagInput()).toHaveAccessibleDescription(/is not a valid ID/), { timeout: 5_000 })
    expect(tagInput()).toHaveAttribute('aria-invalid', 'true')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.queryByText('lower')).not.toBeInTheDocument()

    // A valid one clears the hint and lands as a tag.
    fireEvent.change(tagInput(), { target: { value: 'E000TWO' } })
    fireEvent.keyDown(tagInput(), { key: 'Enter' })
    expect(screen.getByText('E000TWO')).toBeInTheDocument()
    expect(screen.queryByText(/is not a valid ID/)).not.toBeInTheDocument()
    expect(tagInput()).not.toHaveAttribute('aria-invalid')
  })

  it('ignores a blank submit and de-dupes an org already on the list', async () => {
    seed()
    await hydrated()

    fireEvent.keyDown(tagInput(), { key: 'Enter' })
    fireEvent.keyDown(tagInput(), { key: 'a' })
    expect(screen.getAllByText(/^E000ONE$/)).toHaveLength(1)

    fireEvent.change(tagInput(), { target: { value: 'E000ONE' } })
    fireEvent.click(addBtn())
    expect(screen.getAllByText(/^E000ONE$/)).toHaveLength(1)
    expect(tagInput()).toHaveValue('')
  })

  it('removes a tag and sends the shortened list on save', async () => {
    const { save } = seed({ allowed_enterprise_ids: ['E000ONE', 'T000TWO'] })
    await hydrated()

    fireEvent.click(screen.getByRole('button', { name: 'Remove E000ONE' }))
    expect(screen.queryByText('E000ONE')).not.toBeInTheDocument()

    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ allowed_enterprise_ids: ['T000TWO'] })
  })
})

describe('SlackPanel tracked channels editor', () => {
  function trackInput() {
    return screen.getByPlaceholderText('C0123ABC456')
  }
  function trackRow() {
    return trackInput().closest('[data-setting-label]') as HTMLElement
  }

  it('lists the stored channels under Tracked channels', async () => {
    seed({ tracking_channels: ['C000KEEP'] })
    await hydrated()
    expect(trackRow()).toHaveAttribute('data-setting-label', 'Tracked channels')
    expect(within(trackRow()).getByText('C000KEEP')).toBeInTheDocument()
  })

  it('saves only what was added and removed, so a channel added in Slack meanwhile stays', async () => {
    const { save } = seed({ tracking_channels: ['C000KEEP', 'C000GONE'] })
    await hydrated()

    fireEvent.click(within(trackRow()).getByRole('button', { name: 'Remove C000GONE' }))
    fireEvent.change(trackInput(), { target: { value: 'G000PRIV' } })
    fireEvent.click(within(trackRow()).getByRole('button', { name: 'Add' }))

    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({
      tracking_channels_add: ['G000PRIV'],
      tracking_channels_remove: ['C000GONE'],
    })
  })

  it('sends the removal of a channel the last save added', async () => {
    const { save } = seed({ tracking_channels: ['C000KEEP'] })
    await hydrated()
    vi.mocked(api.getSlackConfig).mockResolvedValue(config({ tracking_channels: ['C000KEEP', 'C000NEW'] }))
    fireEvent.change(trackInput(), { target: { value: 'C000NEW' } })
    fireEvent.click(within(trackRow()).getByRole('button', { name: 'Add' }))
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ tracking_channels_add: ['C000NEW'] })
    await screen.findByText('Saved.', undefined, { timeout: 5_000 })
    fireEvent.click(within(trackRow()).getByRole('button', { name: 'Remove C000NEW' }))
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(save.mock.calls[1][0]).toMatchObject({ tracking_channels_remove: ['C000NEW'] })
    expect(save.mock.calls[1][0]).not.toHaveProperty('tracking_channels_add')
  })

  it('sends no tracking edit when the list was not touched', async () => {
    const { save } = seed({ tracking_channels: ['C000KEEP'] })
    await hydrated()
    editCommand()
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ command: 'crew' })
    expect(save.mock.calls[0][0]).not.toHaveProperty('tracking_channels_add')
    expect(save.mock.calls[0][0]).not.toHaveProperty('tracking_channels_remove')
  })

  it('shows a channel added elsewhere during a save of another field as saved, not as an edit', async () => {
    const { queryClient, settle } = seed({ tracking_channels: ['C000KEEP'] }, { save: { pending: true } })
    await hydrated()
    editCommand()
    fireEvent.click(saveBtn())
    // While the save is on its way, a channel is added in Slack and the page reads it.
    vi.mocked(api.getSlackConfig).mockResolvedValue(config({ tracking_channels: ['C000KEEP', 'C000ELSE'] }))
    await act(async () => { await queryClient.refetchQueries({ queryKey: ['slack-config'] }) })
    expect(await within(trackRow()).findByText('C000ELSE')).toBeInTheDocument()
    // The refetch after the save answers the stored command (and Connected, to wait on).
    vi.mocked(api.getSlackConfig).mockResolvedValue(config({ connected: true, command: 'crew', tracking_channels: ['C000KEEP', 'C000ELSE'] }))
    await act(async () => { settle(OK) })
    await screen.findByText('Connected')
    expect(within(trackRow()).getByText('C000ELSE')).toBeInTheDocument()
    expect(screen.getByPlaceholderText('kirocrew')).toHaveValue('crew')
    expect(screen.queryByTestId('slack-unsaved')).toBeNull()
    expect(saveBtn()).toBeDisabled()
  })

  it('refuses an ID that is not a channel (a DM or a person)', async () => {
    seed()
    await hydrated()
    fireEvent.change(trackInput(), { target: { value: 'D000DM' } })
    fireEvent.keyDown(trackInput(), { key: 'Enter' })
    await waitFor(() => expect(trackInput()).toHaveAccessibleDescription(/is not a valid ID/), { timeout: 5_000 })
    expect(within(trackRow()).queryByRole('alert')).not.toBeInTheDocument()
    expect(within(trackRow()).queryByText('D000DM')).not.toBeInTheDocument()
  })
})

/* ── save payload ─────────────────────────────────────────────────────────── */

describe('SlackPanel save payload', () => {
  it('shows a default changed elsewhere during a save of another default as saved, not as an edit', async () => {
    vi.spyOn(api, 'chatFolders').mockResolvedValue([])
    vi.spyOn(api, 'getSlackCodeChannelAgents').mockResolvedValue({ agents: ['builder', 'reviewer'] })
    const initial = {
      code_channels: true,
      code_channel_agents: ['builder', 'reviewer'],
      code_channel_defaults: { folder: null, agent: 'builder', model: null, reasoning_effort: null },
    }
    const { queryClient, save, settle } = seed(initial, { save: { pending: true } })
    const card = await screen.findByTestId('slack-code-defaults', undefined, { timeout: 5_000 })
    await act(async () => { fireEvent.click(within(card).getByLabelText('Approval mode')) })
    const reads = await screen.findByRole('option', { name: 'Reads' })
    await act(async () => { fireEvent.click(reads) })
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ code_channel_defaults: { approval_mode: 'trust_reads' } })

    // A read during the save brings in an agent picked elsewhere.
    const elsewhere = { ...initial, code_channel_defaults: { ...initial.code_channel_defaults, agent: 'reviewer' } }
    vi.mocked(api.getSlackConfig).mockResolvedValue(config(elsewhere))
    await act(async () => { await queryClient.refetchQueries({ queryKey: ['slack-config'] }) })
    await waitFor(() => expect(within(card).getByLabelText('Default agent')).toHaveTextContent('reviewer'))
    // Connected identifies the read after the save, with both stored defaults.
    vi.mocked(api.getSlackConfig).mockResolvedValue(config({
      ...elsewhere, connected: true,
      code_channel_defaults: { ...elsewhere.code_channel_defaults, approval_mode: 'trust_reads' },
    }))
    await act(async () => { settle(OK) })
    await screen.findByText('Connected')
    expect(within(card).getByLabelText('Default agent')).toHaveTextContent('reviewer')
    expect(within(card).getByLabelText('Approval mode')).toHaveTextContent('Reads')
    expect(screen.queryAllByTestId('slack-unsaved')).toHaveLength(0)
    expect(saveBtn()).toBeDisabled()
  })

  it('leaves the helper switch as the gateway has it when a Code channels flip does not send it', async () => {
    const { save } = seed({
      code_channel_dispatch: false, code_channel_dispatch_on_enable: true,
      code_channel_dispatch_overlay: true, code_channel_dispatch_overlay_state: 'pinned',
    })
    await hydrated()
    fireEvent.click(screen.getByRole('switch', { name: 'Code channels' }))
    const sub = await screen.findByTestId('slack-code-dispatch')
    expect(within(sub).getByRole('switch', { name: 'Let code channels start helper agents' })).not.toBeChecked()
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ code_channels: true })
  })

  it('trims the typed fields, sends only them, and reports success', async () => {
    const { save } = seed()
    await hydrated()

    fireEvent.change(screen.getByPlaceholderText('U0123ABC456'), { target: { value: '  U000NEW  ' } })
    fireEvent.change(screen.getByPlaceholderText('kirocrew'), { target: { value: ' crew ' } })
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    // A field nobody touched is never written: not the org list, not a switch.
    expect(save.mock.calls[0][0]).toEqual({ owner_id: 'U000NEW', command: 'crew' })
    expect(await screen.findByText('Saved.', undefined, { timeout: 5_000 })).toBeInTheDocument()
  })

  it('saves a switch the moment it is flipped, with only its own key, and says so', async () => {
    const { save } = seed()
    await hydrated()

    fireEvent.click(screen.getByRole('switch', { name: 'Phase reactions' }))
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ reactions_enabled: true })
    // "Saved." sits at the switch that saved, and the save bar says nothing.
    const badge = await within(switchRow('Phase reactions')).findByTestId('slack-switch-saved', undefined, { timeout: 5_000 })
    expect(badge).toHaveTextContent('Saved.')
    expect(badge).toHaveAttribute('role', 'status')
    expect(screen.getAllByTestId('slack-switch-saved')).toHaveLength(1)
    expect(within(screen.getByTestId('slack-save-bar')).queryByText(/Saved/)).toBeNull()

    fireEvent.click(screen.getByRole('switch', { name: 'Show thinking' }))
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(save.mock.calls[1][0]).toEqual({ show_thinking: true })
    // The badge moves to the switch flipped last.
    expect(await within(switchRow('Show thinking')).findByTestId('slack-switch-saved', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(within(switchRow('Phase reactions')).queryByTestId('slack-switch-saved')).toBeNull()
    // The switches stored themselves: nothing on the page waits for Save.
    expect(screen.queryByTestId('slack-unsaved')).toBeNull()
    expect(saveBtn()).toBeDisabled()
  })

  it('never shows "Saved." beside "Not saved yet": a flip with a field typed says Saved at the switch', async () => {
    const { save } = seed()
    await hydrated()
    editCommand()
    fireEvent.click(screen.getByRole('switch', { name: 'Show thinking' }))
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ show_thinking: true })
    expect(await within(switchRow('Show thinking')).findByTestId('slack-switch-saved', undefined, { timeout: 5_000 })).toHaveTextContent('Saved.')
    const bar = screen.getByTestId('slack-save-bar')
    expect(within(bar).getByTestId('slack-unsaved')).toHaveTextContent('Not saved yet')
    expect(within(bar).queryByText(/Saved\./)).toBeNull()
    // The bar says which changes wait for Save, furthest from the button.
    expect(bar.lastElementChild).toBe(within(bar).getByTestId('slack-save-how'))
    expect(within(within(bar).getByTestId('slack-save-how')).getByTitle('Switches are saved when you flip them. This button saves everything else.')).toBeInTheDocument()
    expect(saveBtn()).toBeEnabled()
  })

  it('keeps Save disabled on an untouched form and enables it once a field is edited', async () => {
    seed()
    await hydrated()
    expect(saveBtn()).toBeDisabled()
    editCommand()
    expect(saveBtn()).toBeEnabled()
    editCommand('kirocrew')
    expect(saveBtn()).toBeDisabled()
  })

  it('hides the save bar pill while a field typed after a Save waits for the next one', async () => {
    const { save } = seed()
    await hydrated()
    editCommand()
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    const bar = screen.getByTestId('slack-save-bar')
    expect(await within(bar).findByText('Saved.', undefined, { timeout: 5_000 })).toBeInTheDocument()
    fireEvent.change(screen.getByPlaceholderText('U0123ABC456'), { target: { value: 'U000NEXT' } })
    expect(within(bar).getByTestId('slack-unsaved')).toBeInTheDocument()
    expect(within(bar).queryByText('Saved.')).toBeNull()
  })

  it('marks a typed field "Not saved yet" at the field and beside Save until it is saved', async () => {
    const { save } = seed()
    await hydrated()
    expect(screen.queryByTestId('slack-unsaved')).toBeNull()

    fireEvent.change(screen.getByPlaceholderText('kirocrew'), { target: { value: 'crew' } })
    // One mark under the field, one beside the Save button.
    const marks = screen.getAllByTestId('slack-unsaved')
    expect(marks).toHaveLength(2)
    expect(marks[0]).toHaveTextContent('Not saved yet')
    expect(screen.getByPlaceholderText('kirocrew').closest('[data-setting-label]')).toContainElement(marks[0])
    expect(screen.getByTestId('slack-save-bar')).toContainElement(marks[1])
    expect(screen.getByTestId('slack-save-bar').className).toContain('sticky')
    // Nothing was written yet.
    expect(save).not.toHaveBeenCalled()

    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.queryByTestId('slack-unsaved')).toBeNull())
    expect(screen.getByPlaceholderText('kirocrew')).toHaveValue('crew')
  })

  it('takes a switch back when its save fails, so it never reads as applied', async () => {
    const { save } = seed({}, { save: { reject: new Error(JSON.stringify({ error: 'config.json is corrupt' })) } })
    await hydrated()

    const toggle = screen.getByRole('switch', { name: 'Show thinking' })
    fireEvent.click(toggle)
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(await screen.findByText('config.json is corrupt')).toBeInTheDocument()
    await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'false'))
    // The failure is kept in view with the Save bar.
    expect(screen.getByTestId('slack-save-bar').className).toContain('sticky')
  })

  it('keeps a typed field, still marked, when its save fails', async () => {
    seed({}, { save: { reject: new Error(JSON.stringify({ error: 'command must be alphanumeric/-/_ and at most 32 chars' })) } })
    await hydrated()

    fireEvent.change(screen.getByPlaceholderText('kirocrew'), { target: { value: 'bad command' } })
    fireEvent.click(saveBtn())
    expect(await screen.findByText('command must be alphanumeric/-/_ and at most 32 chars')).toBeInTheDocument()
    expect(screen.getByPlaceholderText('kirocrew')).toHaveValue('bad command')
    expect(screen.getAllByTestId('slack-unsaved')).toHaveLength(2)
  })

  it('shows what the gateway uses after a save, not what was sent, when config.local.json decides the key', async () => {
    // config.local.json pins Show thinking on: the save writes config.json, and
    // the gateway keeps answering the pinned value.
    const { save } = seed({ show_thinking: true })
    await hydrated()
    // Every read answers the same content as the first: nothing in force changed.
    vi.mocked(api.getSlackConfig).mockResolvedValue(config({ show_thinking: true }))
    const reads = vi.mocked(api.getSlackConfig).mock.calls.length

    const toggle = screen.getByRole('switch', { name: 'Show thinking' })
    fireEvent.click(toggle)
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ show_thinking: false })
    await waitFor(() => expect(vi.mocked(api.getSlackConfig).mock.calls.length).toBeGreaterThan(reads))
    await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'true'))
  })

  it('ends on the last flip when an earlier flip of the same switch fails', async () => {
    const { save } = seed()
    await hydrated()
    save.mockRejectedValueOnce(new Error('network down'))

    const toggle = screen.getByRole('switch', { name: 'Show thinking' })
    fireEvent.click(toggle) // on: this save fails
    fireEvent.click(toggle) // off
    fireEvent.click(toggle) // on
    await waitFor(() => expect(save).toHaveBeenCalledTimes(3))
    // One at a time, in click order.
    expect(save.mock.calls.map(c => c[0])).toEqual([{ show_thinking: true }, { show_thinking: false }, { show_thinking: true }])
    await waitFor(async () => expect((await api.getSlackConfig()).show_thinking).toBe(true))
    await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'true'))
    expect(screen.queryByTestId('slack-unsaved')).toBeNull()
  })

  it('takes back only the switch whose save failed when two were flipped', async () => {
    const { save } = seed()
    await hydrated()
    save.mockRejectedValueOnce(new Error('network down'))

    const thinking = screen.getByRole('switch', { name: 'Show thinking' })
    const reactions = screen.getByRole('switch', { name: 'Phase reactions' })
    fireEvent.click(thinking) // this save fails
    fireEvent.click(reactions)
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(thinking).toHaveAttribute('aria-checked', 'false'))
    await waitFor(() => expect(reactions).toHaveAttribute('aria-checked', 'true'))
  })

  it('keeps the form, with a notice, when a later read of the config fails', async () => {
    const { queryClient } = seed()
    await hydrated()
    fireEvent.change(screen.getByPlaceholderText('kirocrew'), { target: { value: 'mine' } })
    fireEvent.change(screen.getByPlaceholderText('E0123ABC456'), { target: { value: 'E000TYPED' } })
    vi.mocked(api.getSlackConfig).mockRejectedValue(new Error('down'))
    await act(async () => { await queryClient.refetchQueries({ queryKey: ['slack-config'] }) })

    expect(await screen.findByText(/Cannot load Slack config/)).toBeInTheDocument()
    // The typed field, and the text typed into a list's add box, are still there.
    expect(screen.getByPlaceholderText('kirocrew')).toHaveValue('mine')
    expect(screen.getByPlaceholderText('E0123ABC456')).toHaveValue('E000TYPED')
    expect(screen.getAllByTestId('slack-unsaved')).toHaveLength(2)
  })

  it('turning the folder switch back on stores the saved name, not one typed and not saved', async () => {
    const { save } = seed({ session_folder: 'Inbox' })
    await hydrated()
    fireEvent.change(screen.getByPlaceholderText('Slack'), { target: { value: 'Typed' } })

    const toggle = screen.getByRole('switch', { name: 'File sessions in a different folder' })
    fireEvent.click(toggle)
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.queryByPlaceholderText('Slack')).not.toBeInTheDocument())
    fireEvent.click(toggle)
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(save.mock.calls[1][0]).toEqual({ session_folder: 'Inbox' })
    // The typed name is still an edit that waits for Save, and says so.
    await waitFor(() => expect(screen.getByPlaceholderText('Slack')).toHaveValue('Typed'))
    expect(screen.getAllByTestId('slack-unsaved')).toHaveLength(2)
  })

  it('shows a change made elsewhere when the config is read again, and keeps a field being edited', async () => {
    // A second browser tab (or the CLI) turned Phase reactions on and renamed the command.
    const { queryClient } = seed()
    await hydrated()
    fireEvent.change(screen.getByPlaceholderText('kirocrew'), { target: { value: 'mine' } })
    vi.mocked(api.getSlackConfig).mockResolvedValue(config({ reactions_enabled: true, command: 'theirs', owner_id: 'U000THEIRS' }))
    await act(async () => { await queryClient.refetchQueries({ queryKey: ['slack-config'] }) })

    await waitFor(() => expect(screen.getByRole('switch', { name: 'Phase reactions' })).toHaveAttribute('aria-checked', 'true'))
    expect(screen.getByPlaceholderText('U0123ABC456')).toHaveValue('U000THEIRS')
    // The field being edited keeps the edit, still marked.
    expect(screen.getByPlaceholderText('kirocrew')).toHaveValue('mine')
    expect(screen.getAllByTestId('slack-unsaved')).toHaveLength(2)
  })

  it('keeps an owner ID edited while the save was in flight', async () => {
    const { settle } = seed({}, { save: { pending: true } })
    await hydrated()
    // The refetch after the save answers a changed config (now connected)
    // that still holds the owner ID loaded before the save.
    vi.mocked(api.getSlackConfig).mockResolvedValue(config({ connected: true, command: 'crew' }))
    fireEvent.change(screen.getByPlaceholderText('kirocrew'), { target: { value: 'crew' } })
    fireEvent.click(saveBtn())
    fireEvent.change(screen.getByPlaceholderText('U0123ABC456'), { target: { value: 'U0DURINGSAVE' } })
    await act(async () => { settle(OK) })
    await waitFor(() => expect(vi.mocked(api.getSlackConfig).mock.calls.length).toBeGreaterThan(1))
    // The form takes the refetch in the effect of the render that shows
    // Connected, and findBy flushes effects before it resolves.
    await screen.findByText('Connected')
    expect(screen.getByPlaceholderText('U0123ABC456')).toHaveValue('U0DURINGSAVE')
  })

  it('does not resend an owner ID the last save stored', async () => {
    const { save } = seed()
    await hydrated()
    fireEvent.change(screen.getByPlaceholderText('U0123ABC456'), { target: { value: 'U000NEW' } })
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ owner_id: 'U000NEW' })
    await screen.findByText('Saved.', undefined, { timeout: 5_000 })
    fireEvent.change(screen.getByPlaceholderText('kirocrew'), { target: { value: 'crew' } })
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(save.mock.calls[1][0]).toEqual({ command: 'crew' })
  })

  it('keeps a bot token typed during the first token save in its editor', async () => {
    const { settle } = seed({}, { save: { pending: true } })
    await hydrated()
    vi.mocked(api.getSlackConfig).mockResolvedValue(config({
      connected: true,
      bot_token_set: true,
      app_token_set: true,
      bot_token_preview: 'xoxb-••••1111',
      app_token_preview: 'xapp-••••2222',
    }))
    fireEvent.change(screen.getByLabelText('Slack bot token'), { target: { value: 'xoxb-first' } })
    fireEvent.change(screen.getByLabelText('Slack app token'), { target: { value: 'xapp-first' } })
    fireEvent.click(saveBtn())
    fireEvent.change(screen.getByLabelText('Slack bot token'), { target: { value: 'xoxb-second' } })
    await act(async () => { settle(OK) })
    // Both fields render from the refetch that shows Connected.
    await screen.findByText('Connected')
    expect(screen.getByLabelText('Slack bot token')).toHaveValue('xoxb-second')
    // The app token it sent is cleared: that field shows its stored preview.
    expect(screen.queryByLabelText('Slack app token')).not.toBeInTheDocument()
    expect(screen.getByText('xapp-••••2222')).toBeInTheDocument()
  })

  it('collapses a replaced bot token to its preview while an app token typed during the save stays', async () => {
    const { settle } = seed({ bot_token_set: true, bot_token_preview: 'xoxb-••••aaaa' }, { save: { pending: true } })
    await hydrated()
    vi.mocked(api.getSlackConfig).mockResolvedValue(config({
      connected: true,
      bot_token_set: true,
      app_token_set: true,
      bot_token_preview: 'xoxb-••••1111',
      app_token_preview: 'xapp-••••2222',
    }))
    fireEvent.click(screen.getByRole('button', { name: 'Replace' }))
    fireEvent.change(screen.getByLabelText('Slack bot token'), { target: { value: 'xoxb-replacement' } })
    fireEvent.click(saveBtn())
    fireEvent.change(screen.getByLabelText('Slack app token'), { target: { value: 'xapp-during' } })
    await act(async () => { settle(OK) })
    // Both fields render from the refetch that shows Connected.
    await screen.findByText('Connected')
    expect(screen.queryByLabelText('Slack bot token')).not.toBeInTheDocument()
    expect(screen.getByText('xoxb-••••1111')).toBeInTheDocument()
    expect(screen.getByLabelText('Slack app token')).toHaveValue('xapp-during')
  })

  it('shows the channel name in an unnamed folder once the switch is saved on', async () => {
    const { save } = seed()
    await hydrated()
    fireEvent.click(screen.getByRole('switch', { name: 'File sessions in a different folder' }))
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ session_folder: 'Slack' })
    // The gateway stored the channel's own name for the blank one: the field shows it.
    await waitFor(() => expect(screen.getByPlaceholderText('Slack')).toHaveValue('Slack'))
    expect(screen.queryByTestId('slack-unsaved')).toBeNull()
  })

  it('leaves the owner out of a save that did not edit it, so a claim confirmed meanwhile stays', async () => {
    const { save } = seed()
    await hydrated()

    fireEvent.change(screen.getByPlaceholderText('kirocrew'), { target: { value: 'crew' } })
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).not.toHaveProperty('owner_id')
  })

  it('leaves Slack conversations out by default and saves the switch turned on', async () => {
    const { save } = seed()
    await hydrated()

    const toggle = screen.getByRole('switch', { name: 'Show Slack conversations in the session list' })
    // A gateway that sends no value reads as off, the gateway's own default.
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(toggle)

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ show_in_session_list: true })
  })

  it('shows a stored on as on and saves it turned off', async () => {
    const { save } = seed({ show_in_session_list: true })
    await hydrated()

    const toggle = screen.getByRole('switch', { name: 'Show Slack conversations in the session list' })
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(toggle)

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ show_in_session_list: false })
  })

  it.each([false, undefined])('shows a stored %s as off', async (stored) => {
    seed({ show_in_session_list: stored })
    await hydrated()

    const toggle = screen.getByRole('switch', { name: 'Show Slack conversations in the session list' })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
  })

  it('saves the auto-connect toggle once it is flipped on, with no target to pick', async () => {
    const { save } = seed()
    await hydrated()

    // Where the chats go stays on the row, not only behind the info tip: the
    // switch sends every later chat to another service.
    expect(screen.getByText('Posts every new dashboard chat to your Slack DM with the bot.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('switch', { name: 'Connect new sessions to Slack automatically' }))
    expect(screen.queryByText('Auto-connect target')).not.toBeInTheDocument()

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ auto_link_sessions: true })
  })

  it('falls back to the channel name when a saved folder name is cleared', async () => {
    const { save } = seed({ session_folder: 'Inbox' })
    await hydrated()

    fireEvent.change(screen.getByPlaceholderText('Slack'), { target: { value: '  ' } })
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ session_folder: 'Slack' })
  })

  it('derives the folder toggle from a stored name and saves an edited one', async () => {
    const { save } = seed({ session_folder: 'Inbox' })
    await hydrated()

    expect(screen.getByRole('switch', { name: 'File sessions in a different folder' })).toHaveAttribute(
      'aria-checked',
      'true',
    )
    fireEvent.change(screen.getByPlaceholderText('Slack'), { target: { value: ' Team Inbox ' } })
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ session_folder: 'Team Inbox' })
  })

  it('stores no folder once the toggle is switched off, and the name again when it goes back on', async () => {
    const { save } = seed({ session_folder: 'Inbox' })
    await hydrated()

    const toggle = screen.getByRole('switch', { name: 'File sessions in a different folder' })
    fireEvent.click(toggle)
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ session_folder: '' })
    await waitFor(() => expect(screen.queryByPlaceholderText('Slack')).not.toBeInTheDocument())
    // The flip's "Saved." is at its switch.
    await within(switchRow('File sessions in a different folder')).findByTestId('slack-switch-saved', undefined, { timeout: 5_000 })

    // The page kept the name the gateway no longer has.
    fireEvent.click(toggle)
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(save.mock.calls[1][0]).toEqual({ session_folder: 'Inbox' })
  })

  it('sends pasted credentials and confirms they were verified with Slack', async () => {
    const { save } = seed({}, { save: { ok: true, restart_required: false, reconnect_required: true, verify_warning: '' } })
    await hydrated()

    fireEvent.change(screen.getByLabelText('Slack bot token'), { target: { value: ' xoxb-not-a-real-value ' } })
    fireEvent.change(screen.getByLabelText('Slack app token'), { target: { value: 'xapp-not-a-real-value' } })
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({
      bot_token: 'xoxb-not-a-real-value',
      app_token: 'xapp-not-a-real-value',
    })
    expect(
      await screen.findByText('Verified with Slack and saved. Click Reconnect to connect.', undefined, {
        timeout: 5_000,
      }),
    ).toBeInTheDocument()
  })

  it('wears the schema restart badge on the slash command and nowhere else', async () => {
    // The badge is schema-driven: GET /api/config/schema marks slack.command
    // boot-only and nothing else in the panel, so exactly one pill renders and
    // it sits in the slash-command row, before any save happens.
    seed()
    await hydrated()
    const badge = await screen.findByTestId('restart-required-badge')
    expect(screen.getAllByTestId('restart-required-badge')).toHaveLength(1)
    const card = badge.closest('[data-stagger-index]') ?? badge.parentElement!.parentElement!
    expect(within(card as HTMLElement).getByLabelText('Slash command')).toBeInTheDocument()
  })

  it('omits the restart hint when a verified save applied live', async () => {
    // restart_required=false is the hot-reload path: the tokens verified AND
    // the channel is already running them, so a restart claim would be a lie.
    const { save } = seed({}, { save: { ok: true, restart_required: false, verify_warning: '' } })
    await hydrated()

    fireEvent.change(screen.getByLabelText('Slack bot token'), { target: { value: 'xoxb-not-a-real-value' } })
    fireEvent.change(screen.getByLabelText('Slack app token'), { target: { value: 'xapp-not-a-real-value' } })
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(
      await screen.findByText('Verified with Slack and saved.', undefined, { timeout: 5_000 }),
    ).toBeInTheDocument()
    // the reconnect-flavoured verified text must not also render
    expect(
      screen.queryByText('Verified with Slack and saved. Click Reconnect to connect.'),
    ).not.toBeInTheDocument()
  })

  it('reports a restart-only save when nothing was verified', async () => {
    const { save } = seed({}, { save: { ok: true, restart_required: true, verify_warning: '' } })
    await hydrated()

    editCommand()
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ command: 'crew' })
    expect(
      await screen.findByText('Saved. Restart the gateway to apply.', undefined, { timeout: 5_000 }),
    ).toBeInTheDocument()
  })

  it('says restart and offers no Reconnect for verified tokens saved with an owner change', async () => {
    // Reconnect refuses an owner change, so that save asks for a restart only.
    const { save } = seed({}, { save: { ok: true, restart_required: true, reconnect_required: false, verify_warning: '' } })
    await hydrated()

    fireEvent.change(screen.getByLabelText('Slack bot token'), { target: { value: 'xoxb-not-a-real-value' } })
    fireEvent.change(screen.getByPlaceholderText('U0123ABC456'), { target: { value: 'U000OTHER' } })
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(
      await screen.findByText('Saved. Restart the gateway to apply.', undefined, { timeout: 5_000 }),
    ).toBeInTheDocument()
    expect(screen.queryByText('Verified with Slack and saved.')).not.toBeInTheDocument()
    expect(screen.queryByTestId('slack-reconnect-save-row')).not.toBeInTheDocument()
  })

  it('retires an earlier token save Reconnect offer once an owner change needs a restart', async () => {
    const { save } = seed({}, { save: { ok: true, restart_required: false, reconnect_required: true, verify_warning: '' } })
    await hydrated()
    editCommand()
    fireEvent.click(saveBtn())
    expect(await screen.findByTestId('slack-reconnect-save-row', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(save.mock.calls[0][0]).toEqual({ command: 'crew' })

    save.mockResolvedValue({ ok: true, restart_required: true, reconnect_required: false, verify_warning: '' })
    fireEvent.change(screen.getByPlaceholderText('U0123ABC456'), { target: { value: 'U000OTHER' } })
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(
      await screen.findByText('Saved. Restart the gateway to apply.', undefined, { timeout: 5_000 }),
    ).toBeInTheDocument()
    expect(screen.queryByTestId('slack-reconnect-save-row')).not.toBeInTheDocument()
    expect(screen.queryByText('The slash command applies after a gateway restart.')).not.toBeInTheDocument()
  })

  it('shows the verify warning alongside the saved pill and withholds the verified claim', async () => {
    seed(
      {},
      { save: { ok: true, restart_required: false, verify_warning: 'App-level credential not checked.' } },
    )
    await hydrated()

    fireEvent.change(screen.getByLabelText('Slack bot token'), { target: { value: 'xoxb-not-a-real-value' } })
    fireEvent.click(saveBtn())

    expect(
      await screen.findByText('App-level credential not checked.', undefined, { timeout: 5_000 }),
    ).toBeInTheDocument()
    expect(screen.getByText('Saved.')).toBeInTheDocument()
  })

  it('folds Remove into clear flags rather than empty credential strings', async () => {
    const { save } = seed({
      bot_token_set: true,
      app_token_set: true,
      bot_token_preview: 'xoxb-••••aaaa',
      app_token_preview: 'xapp-••••bbbb',
    })
    await hydrated()

    // Two stored credentials, so two identically-labelled Remove buttons: bot
    // first in DOM order, app second.
    const removes = screen.getAllByRole('button', { name: 'Remove' })
    expect(removes).toHaveLength(2)
    fireEvent.click(removes[0])
    fireEvent.click(removes[1])
    expect(screen.getAllByText('Will be removed on save.')).toHaveLength(2)

    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    const payload = save.mock.calls[0][0]
    expect(payload).toMatchObject({ bot_token_clear: true, app_token_clear: true })
    expect(payload.bot_token).toBeUndefined()
    expect(payload.app_token).toBeUndefined()
  })

  it('replaces a stored credential in place, keeping the clear flag off', async () => {
    const { save } = seed({ bot_token_set: true, bot_token_preview: 'xoxb-••••aaaa' })
    await hydrated()

    fireEvent.click(screen.getByRole('button', { name: 'Replace' }))
    fireEvent.change(screen.getByLabelText('Slack bot token'), { target: { value: 'xoxb-replacement' } })
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    const payload = save.mock.calls[0][0]
    expect(payload).toMatchObject({ bot_token: 'xoxb-replacement' })
    expect(payload.bot_token_clear).toBeUndefined()
  })

  it('disables the button and reads Saving… while the write is in flight', async () => {
    const { settle, save } = seed({}, { save: { pending: true } })
    await hydrated()

    editCommand()
    fireEvent.click(saveBtn())
    const pendingBtn = await screen.findByRole('button', { name: 'Saving…' }, { timeout: 5_000 })
    expect(pendingBtn).toBeDisabled()
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ command: 'crew' })

    await act(async () => { settle(OK) })
    expect(await screen.findByText('Saved.', undefined, { timeout: 5_000 })).toBeInTheDocument()
  })
})

/* ── save failure ─────────────────────────────────────────────────────────── */

describe('SlackPanel save failure', () => {
  it('unwraps the server error field out of a JSON response body', async () => {
    seed({}, { save: { reject: new Error(JSON.stringify({ error: 'bot credential rejected by Slack' })) } })
    await hydrated()

    editCommand()
    fireEvent.click(saveBtn())
    expect(await screen.findByRole('alert', undefined, { timeout: 5_000 })).toHaveTextContent(
      'bot credential rejected by Slack',
    )
  })

  it('keeps the raw body when the JSON response carries no error field', async () => {
    const body = JSON.stringify({ detail: 'no error key here' })
    seed({}, { save: { reject: new Error(body) } })
    await hydrated()

    editCommand()
    fireEvent.click(saveBtn())
    expect(await screen.findByRole('alert', undefined, { timeout: 5_000 })).toHaveTextContent(body)
  })

  it('shows a non-JSON error message verbatim', async () => {
    seed({}, { save: { reject: new Error('502 Bad Gateway') } })
    await hydrated()

    editCommand()
    fireEvent.click(saveBtn())
    expect(await screen.findByRole('alert', undefined, { timeout: 5_000 })).toHaveTextContent('502 Bad Gateway')
  })

  it('falls back to the gateway hint when the rejection is not an Error', async () => {
    seed({}, { save: { reject: 'connection reset' } })
    await hydrated()

    editCommand()
    fireEvent.click(saveBtn())
    expect(await screen.findByRole('alert', undefined, { timeout: 5_000 })).toHaveTextContent(
      'Save failed. Is the gateway running?',
    )
  })

  it('clears a previous error when the next save is attempted', async () => {
    seed({}, { save: { reject: new Error('502 Bad Gateway') } })
    await hydrated()

    editCommand()
    fireEvent.click(saveBtn())
    const alert = await screen.findByRole('alert', undefined, { timeout: 5_000 })
    expect(alert).toHaveTextContent('502 Bad Gateway')

    // handleSave clears the banner before dispatching, so the row is briefly clean.
    vi.mocked(api.saveSlackConfig).mockReturnValue(new Promise<SaveResult>(() => {}))
    fireEvent.click(saveBtn())
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
    expect(within(screen.getByRole('button', { name: 'Saving…' })).queryByRole('alert')).toBeNull()
  })
})

/* ── Reconnect ────────────────────────────────────────────────────────────── */

type ReconnectResult = Awaited<ReturnType<typeof api.reconnectSlack>>

/** The header's Reconnect button (the save row may render a second one). */
function headerReconnect() {
  return screen.getByTestId('slack-reconnect')
}

describe('SlackPanel Reconnect', () => {
  it('re-runs the handshake in place and confirms the connection', async () => {
    seed()
    const reconnect = vi.spyOn(api, 'reconnectSlack').mockResolvedValue({ connected: true, connect_error: '' })
    await hydrated()

    fireEvent.click(headerReconnect())
    expect(await screen.findByText('Connected to Slack.', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(reconnect).toHaveBeenCalledTimes(1)
    // The recorded "saved but not yet active" hint steps aside for the click's answer.
    expect(screen.queryByText(/not yet active/)).not.toBeInTheDocument()
  })

  it('reads Reconnecting… and is disabled while the handshake runs', async () => {
    seed({ connect_error: 'invalid_auth' })
    let settle: (v: ReconnectResult) => void = () => {}
    vi.spyOn(api, 'reconnectSlack').mockReturnValue(new Promise<ReconnectResult>(r => { settle = r }))
    await hydrated()

    fireEvent.click(headerReconnect())
    const pending = await screen.findByRole('button', { name: 'Reconnecting…' }, { timeout: 5_000 })
    expect(pending).toBeDisabled()
    // The recorded failure is off screen while the retry is in flight.
    expect(screen.queryByText(/Slack rejected the stored tokens/)).not.toBeInTheDocument()

    await act(async () => { settle({ connected: true, connect_error: '' }) })
    expect(await screen.findByText('Connected to Slack.', undefined, { timeout: 5_000 })).toBeInTheDocument()
  })

  it('labels a declined reconnect in the same words as a recorded failure, as the only notice', async () => {
    seed({ connect_error: 'invalid_auth' })
    const reconnect = vi.spyOn(api, 'reconnectSlack')
      .mockResolvedValue({ connected: false, connect_error: 'invalid_auth' })
    await hydrated()

    fireEvent.click(headerReconnect())
    // The recorded failure already reads the same words, so wait for the
    // click's own answer: the call returned and the button is usable again.
    await waitFor(() => expect(reconnect).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(headerReconnect()).not.toBeDisabled(), { timeout: 5_000 })
    expect(screen.getByText(/^Reconnect failed\. Slack rejected the stored tokens \(invalid_auth\)/)).toBeInTheDocument()
    expect(screen.getAllByText(/Slack rejected the stored tokens/)).toHaveLength(1)
  })

  it.each([
    ['owner_id_missing', /The owner Slack member ID is missing/],
    ['tokens_missing', /The bot token or the app-level token is missing/],
    ['enterprise_validation_failed', /not in the allowed enterprise orgs/],
    ['denied_by_policy', /A channels policy on this machine does not allow Slack/],
    ['workspace_switch_needs_restart', /Restart the gateway to switch workspaces/],
    ['owner_change_needs_restart', /Restart the gateway to change the owner/],
  ])('explains the %s decline', async (code, text) => {
    seed()
    vi.spyOn(api, 'reconnectSlack').mockResolvedValue({ connected: false, connect_error: code })
    await hydrated()

    fireEvent.click(headerReconnect())
    expect(await screen.findByText(text, undefined, { timeout: 5_000 })).toBeInTheDocument()
  })

  it('shows a refusal that left the connection up as a refusal, not a success', async () => {
    seed({}, { save: { ok: true, restart_required: false, reconnect_required: true, verify_warning: '' } })
    vi.spyOn(api, 'reconnectSlack').mockResolvedValue({ connected: true, connect_error: 'workspace_switch_needs_restart' })
    await hydrated()
    editCommand()
    fireEvent.click(saveBtn())
    expect(await screen.findByTestId('slack-reconnect-save-row', undefined, { timeout: 5_000 })).toBeInTheDocument()

    fireEvent.click(headerReconnect())
    expect(
      await screen.findByText(/Restart the gateway to switch workspaces/, undefined, { timeout: 5_000 }),
    ).toBeInTheDocument()
    expect(screen.queryByText('Connected to Slack.')).not.toBeInTheDocument()
    // The saved credentials are still not live, so the reminder stays.
    expect(screen.getByTestId('slack-reconnect-save-row')).toBeInTheDocument()
  })

  it('drops the last reconnect outcome when a later save changes the credentials', async () => {
    seed({}, { save: { ok: true, restart_required: false, reconnect_required: true, verify_warning: '' } })
    vi.spyOn(api, 'reconnectSlack').mockResolvedValue({ connected: true, connect_error: '' })
    await hydrated()
    fireEvent.click(headerReconnect())
    expect(await screen.findByText('Connected to Slack.', undefined, { timeout: 5_000 })).toBeInTheDocument()

    editCommand()
    fireEvent.click(saveBtn())
    expect(await screen.findByTestId('slack-reconnect-save-row', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(screen.queryByText('Connected to Slack.')).not.toBeInTheDocument()
  })

  it.each([
    ['slack_reconnect_unavailable', 503, 'This server does not run the Slack connection.'],
    ['credential_store_unreadable', 500, 'The saved Slack credentials could not be read. Check the credential store, then try again.'],
  ])('shows the gateway refusal %s in its own words', async (code, status, text) => {
    seed()
    vi.spyOn(api, 'reconnectSlack').mockRejectedValue(
      new ApiError(status, 'refused', JSON.stringify({ error: 'refused', code })),
    )
    await hydrated()

    fireEvent.click(headerReconnect())
    expect(await screen.findByText(text, undefined, { timeout: 5_000 })).toBeInTheDocument()
  })

  it.each([
    ['a network error', new Error('Failed to fetch')],
    ['an unstructured 5xx', new ApiError(502, 'Bad Gateway', '<html>proxy</html>')],
  ])('asks whether the gateway is running after %s', async (_label, err) => {
    seed()
    vi.spyOn(api, 'reconnectSlack').mockRejectedValue(err)
    await hydrated()

    fireEvent.click(headerReconnect())
    expect(
      await screen.findByText('Reconnect failed. Is the gateway running?', undefined, { timeout: 5_000 }),
    ).toBeInTheDocument()
  })

  it('points a credential save at Reconnect and keeps the save-row button until it succeeds', async () => {
    const { save } = seed({}, { save: { ok: true, restart_required: false, reconnect_required: true, verify_warning: '' } })
    const reconnect = vi.spyOn(api, 'reconnectSlack').mockResolvedValue({ connected: false, connect_error: 'invalid_auth' })
    await hydrated()

    fireEvent.change(screen.getByPlaceholderText('U0123ABC456'), { target: { value: 'U000NEW' } })
    fireEvent.click(saveBtn())
    expect(await screen.findByText('Saved. Click Reconnect to apply.', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(screen.getByTestId('slack-reconnect-save-row')).toBeInTheDocument()

    // A later config-only save does not hide the reminder.
    save.mockResolvedValue({ ok: true, restart_required: false, reconnect_required: false, verify_warning: '' })
    editCommand()
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(screen.getByTestId('slack-reconnect-save-row')).toBeInTheDocument()

    // A failed reconnect keeps it; a successful one retires it.
    fireEvent.click(screen.getByTestId('slack-reconnect-save-row'))
    expect(await screen.findByText(/^Reconnect failed\. Slack rejected the stored tokens/, undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(screen.getByTestId('slack-reconnect-save-row')).toBeInTheDocument()
    reconnect.mockResolvedValue({ connected: true, connect_error: '' })
    fireEvent.click(screen.getByTestId('slack-reconnect-save-row'))
    expect(await screen.findByText('Connected to Slack.', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(screen.queryByTestId('slack-reconnect-save-row')).not.toBeInTheDocument()
  })

  it('keeps the reminder for a credential save that lands while an earlier reconnect runs', async () => {
    seed({}, { save: { ok: true, restart_required: false, reconnect_required: true, verify_warning: '' } })
    let settle: (v: ReconnectResult) => void = () => {}
    vi.spyOn(api, 'reconnectSlack').mockReturnValue(new Promise<ReconnectResult>(r => { settle = r }))
    await hydrated()

    fireEvent.click(headerReconnect())
    await screen.findByRole('button', { name: 'Reconnecting…' }, { timeout: 5_000 })
    fireEvent.change(screen.getByPlaceholderText('U0123ABC456'), { target: { value: 'U000NEW' } })
    fireEvent.click(saveBtn())
    expect(await screen.findByTestId('slack-reconnect-save-row', undefined, { timeout: 5_000 })).toBeInTheDocument()

    // The earlier attempt read the credentials from before this save.
    await act(async () => { settle({ connected: true, connect_error: '' }) })
    expect(await screen.findByText('Connected to Slack.', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(screen.getByTestId('slack-reconnect-save-row')).toBeInTheDocument()
  })

  it('names the slash-command restart beside a save that also needs a reconnect', async () => {
    seed({}, { save: { ok: true, restart_required: true, reconnect_required: true, verify_warning: '' } })
    await hydrated()

    editCommand()
    fireEvent.click(saveBtn())
    expect(await screen.findByText('Saved. Click Reconnect to apply.', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(screen.getByText('The slash command applies after a gateway restart.')).toBeInTheDocument()
  })
})

/* ── setup wizard gating ──────────────────────────────────────────────────── */

describe('SlackPanel setup wizard', () => {
  const wizard = () => screen.queryByTestId('slack-wizard')
  /** The wizard is behind React.lazy: config hydration -> dynamic import of
   *  SlackSetupWizard -> its first render. The default 1s find timeout can be
   *  shorter than that chain on a loaded CI runner, so the wait is explicit. */
  const findWizard = () => screen.findByTestId('slack-wizard', undefined, { timeout: 10_000 })

  /** Open it the only way it opens: the header's Setup wizard button. */
  async function openWizard() {
    fireEvent.click(screen.getByTestId('slack-wizard-open'))
    return await findWizard()
  }

  it('stays closed by default on a new setup, with the card exactly as before', async () => {
    seed({ connected: false, configured: false, bot_token_set: false })
    await hydrated()
    expect(wizard()).not.toBeInTheDocument()
    expect(screen.getByTestId('slack-wizard-open')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Create Slack app' })).toHaveAttribute('href', MANIFEST.create_url)
    expect(screen.getByText(/Create the Slack app from the manifest below/)).toBeInTheDocument()
  })

  it('offers no Setup wizard button to a read-only remote session', async () => {
    seed({ read_only: true, connected: false, configured: false, bot_token_set: false })
    await hydrated()
    expect(screen.queryByTestId('slack-wizard-open')).not.toBeInTheDocument()
    expect(wizard()).not.toBeInTheDocument()
  })

  it('stays closed by default on an existing install whose connection dropped', async () => {
    seed({ connected: false, bot_token_set: true, app_token_set: true, owner_id: 'U0123ABC456' })
    await hydrated()
    expect(screen.getByTestId('slack-wizard-open')).toBeInTheDocument()
    expect(wizard()).not.toBeInTheDocument()
  })

  it('keeps Copy manifest YAML reachable while disconnected with the wizard open', async () => {
    const writeText = stubClipboard(() => Promise.resolve())
    seed({ connected: false, configured: false, bot_token_set: false })
    await hydrated()
    await openWizard()
    // The card points at the wizard, and its own Create link steps aside;
    // Copy manifest YAML and the setup guide stay.
    expect(screen.queryByRole('link', { name: 'Create Slack app' })).not.toBeInTheDocument()
    expect(screen.getByText(/The setup wizard above creates your Slack app/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Copy manifest YAML' }))
    expect(writeText).toHaveBeenCalledWith(MANIFEST.manifest)
    expect(screen.getByRole('link', { name: 'Setup guide' })).toBeInTheDocument()
  })

  it('opens from the button, closes on the first step, and the card comes back', async () => {
    seed({ connected: false, configured: false, bot_token_set: false })
    await hydrated()
    await openWizard()
    expect(screen.queryByTestId('slack-wizard-open')).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('slack-wizard-close-header'))
    expect(wizard()).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Create Slack app' })).toHaveAttribute('href', MANIFEST.create_url)
    await openWizard()
  })

  it('keeps the command the wizard saved at Create in a later Save Slack settings', async () => {
    const { save } = seed({ connected: false, configured: false, bot_token_set: false })
    vi.mocked(api.getSlackManifest).mockResolvedValue({ ...MANIFEST, alias: 'jdoe', command: 'kirocrew-jdoe' })
    await hydrated()
    const shown = await openWizard()
    fireEvent.click(screen.getByRole('button', { name: /I have a workspace/ }))
    fireEvent.change(screen.getByTestId('slack-wizard-alias'), { target: { value: 'jdoe' } })
    const created = screen.getByRole('button', { name: /I created the app/ })
    await waitFor(() => expect(created).toBeEnabled())
    fireEvent.click(created)
    await waitFor(() => expect(shown).toHaveAttribute('data-step', 'bot_token'))
    expect(save).toHaveBeenCalledTimes(1)
    expect(save.mock.calls[0][0]).toEqual({ command: 'kirocrew-jdoe' })
    // The form shows the command the wizard stored, as saved, and a later save
    // of the form does not write the older one back.
    await waitFor(() => expect(screen.getByPlaceholderText('kirocrew')).toHaveValue('kirocrew-jdoe'))
    expect(screen.queryByTestId('slack-unsaved')).toBeNull()
    fireEvent.change(screen.getByPlaceholderText('U0123ABC456'), { target: { value: 'U000NEW' } })
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(save.mock.calls[1][0]).toEqual({ owner_id: 'U000NEW' })
  })

  it('stays open after Slack connects, so the test step is reachable', async () => {
    vi.spyOn(api, 'getSlackManifestStatus').mockResolvedValue({
      features: [], required_scopes: [], required_events: [], required_features: [], feature_changes: {},
      install: { status: 'up_to_date', missing_scopes: [], extra_scopes: [], disabled_features: [], app_id: 'A0123ABCD', team_id: 'T0456EFGH', reason: '' },
      app_manifest_url: null, app_basic_info_url: null, app_dm_url: null,
    })
    const reconnect = vi.spyOn(api, 'reconnectSlack').mockResolvedValue({ connected: true, connect_error: '' })
    seed({ connected: false, configured: false, bot_token_set: false })
    await hydrated()
    await openWizard()
    // A refetch now answers "connected": the wizard must not vanish.
    vi.mocked(api.getSlackConfig).mockResolvedValue(config({ connected: true, bot_token_set: true, app_token_set: true, owner_id: 'U0123ABC456' }))
    fireEvent.click(screen.getByTestId('slack-reconnect'))
    await waitFor(() => expect(reconnect).toHaveBeenCalled())
    await waitFor(() => expect(screen.getByText('Connected')).toBeInTheDocument())
    expect(wizard()).toBeInTheDocument()
  })
})
