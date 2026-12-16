/**
 * Coverage pass over Settings ▸ Webex (`pages/settings/WebexPanel.tsx`).
 *
 * Nothing mounted this panel before — `ChannelsPanel.test.tsx` only asserts that
 * the settings nav routes to it — so every branch in the file was unexecuted:
 * the two query states, the three status pills, both connection hints, the
 * read-only remote view, the email allowlist editor (add / reject / dedupe /
 * remove), the save payload's folder and credential folding, and both mutation
 * arms with all four of their message shapes.
 *
 * Harness notes:
 *  - `api` is a plain object literal, so `vi.spyOn` on the two Webex methods is
 *    enough; the module stays real and nothing else in the tree is stubbed.
 *  - `renderWithProviders` supplies the QueryClient with `retry: false`, so a
 *    rejected query or mutation surfaces on the first attempt.
 *  - Credentials here are obvious placeholders. The panel only forwards them to
 *    a mocked writer, and `SecretField` never renders a stored secret back, so
 *    there is nothing real to put in this file.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, fireEvent, waitFor, act } from '@testing-library/react'

import { renderWithProviders } from './helpers'
import { api, type WebexConfigData } from '../api/client'
import { WebexPanel } from '../pages/settings/WebexPanel'

/* ── timers ───────────────────────────────────────────────────────────────── */

// The panel schedules two deferred resets (saved pill 6s, save error 8s). On the
// real clock those callbacks fire after vitest tears the environment down and
// throw "window is not defined" as an UNHANDLED error — every test passing and
// the run still exiting non-zero. Fake timers keep them off the wall clock and
// `clearAllTimers` drops the pending ones at teardown; `shouldAdvanceTime` keeps
// the clock moving so `findBy*` behaves as it does with real timers.
beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
})
afterEach(() => {
  vi.clearAllTimers()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

/* ── fixtures ─────────────────────────────────────────────────────────────── */

type SaveResult = Awaited<ReturnType<typeof api.saveWebexConfig>>

const OK: SaveResult = { ok: true, restart_required: false, verify_warning: '' }

const CREATE_BOT_URL = 'https://developer.webex.com/my-apps/new/bot'
const SETUP_GUIDE =
  'https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/webex-integration.md'

/** Configured, not connected, nothing stored — the most branch-rich start. */
function config(over: Partial<WebexConfigData> = {}): WebexConfigData {
  return {
    connected: false,
    connect_error: '',
    configured: true,
    read_only: false,
    bot_token_set: false,
    bot_token_preview: '',
    enabled: false,
    allowed_emails: ['first@example.com'],
    // Group spaces default OFF with a deny-all room list: the state the channel
    // ships in, and the one the security copy describes.
    allow_group_rooms: false,
    allowed_room_ids: [],
    reply_in_thread: true,
    soft_threshold_pct: 80,
    hard_threshold_pct: 95,
    ...over,
  }
}

interface SeedOpts {
  /** Result of a save, a rejection to drive `onError`, or a never-settling write. */
  save?: SaveResult | { reject: unknown } | { pending: true }
}

/** Install both Webex API seams and mount the panel. */
function seed(cfgOver: Partial<WebexConfigData> = {}, opts: SeedOpts = {}) {
  vi.spyOn(api, 'getWebexConfig').mockResolvedValue(config(cfgOver))

  const save = vi.spyOn(api, 'saveWebexConfig')
  let settle: (v: SaveResult) => void = () => {}
  const want = opts.save ?? OK
  if (want && typeof want === 'object' && 'reject' in want) {
    save.mockRejectedValue(want.reject)
  } else if (want && typeof want === 'object' && 'pending' in want) {
    save.mockReturnValue(new Promise<SaveResult>(r => { settle = r }))
  } else {
    save.mockResolvedValue(want as SaveResult)
  }

  const view = renderWithProviders(<WebexPanel />)
  return { ...view, save, settle }
}

/** Resolve once the query has hydrated and the form is on screen. */
async function hydrated() {
  return await screen.findByRole('heading', { name: 'Webex', level: 3 }, { timeout: 5_000 })
}

/** The save button, which only exists on a writable session. */
function saveBtn() {
  return screen.getByRole('button', { name: 'Save Webex settings' })
}

/** The allowlist's own text input, keyed off its placeholder. */
function emailInput() {
  return screen.getByPlaceholderText('you@example.com')
}

/* ── query states ─────────────────────────────────────────────────────────── */

describe('WebexPanel query states', () => {
  it('shows the loading line until the config query settles', () => {
    vi.spyOn(api, 'getWebexConfig').mockReturnValue(new Promise<WebexConfigData>(() => {}))
    renderWithProviders(<WebexPanel />)
    expect(screen.getByText('Loading Webex config…')).toBeInTheDocument()
  })

  it('shows the gateway hint when the config query fails', async () => {
    vi.spyOn(api, 'getWebexConfig').mockRejectedValue(new Error('offline'))
    renderWithProviders(<WebexPanel />)
    expect(
      await screen.findByText('Cannot load Webex config. Is the gateway running?', undefined, {
        timeout: 5_000,
      }),
    ).toBeInTheDocument()
  })
})

/* ── status pill + connection hint ────────────────────────────────────────── */

describe('WebexPanel connection status', () => {
  it('reads Active with no hint when the gateway holds a live socket', async () => {
    seed({ connected: true })
    await hydrated()
    expect(screen.getByText('Active')).toBeInTheDocument()
    expect(screen.queryByText(/Restart the gateway to connect/)).not.toBeInTheDocument()
  })

  it('reads Needs setup and stays silent when no credential is configured', async () => {
    seed({ configured: false })
    await hydrated()
    expect(screen.getByText('Needs setup')).toBeInTheDocument()
    expect(screen.queryByText(/Restart the gateway to connect/)).not.toBeInTheDocument()
  })

  it('explains a saved-but-inactive channel as needing a restart', async () => {
    seed()
    await hydrated()
    expect(screen.getByText('Not active')).toBeInTheDocument()
    expect(
      screen.getByText(
        'Settings are saved but the channel is not running. Restart the gateway to connect.',
      ),
    ).toBeInTheDocument()
  })

  it('surfaces a startup failure with its own error string', async () => {
    seed({ connect_error: 'dns_failure' })
    await hydrated()
    expect(screen.getByText(/Webex connection failed \(dns_failure\)/)).toBeInTheDocument()
  })
})

/* ── credentials guide ────────────────────────────────────────────────────── */

describe('WebexPanel credentials guide', () => {
  it('links the developer portal, the setup guide, and the token help icon', async () => {
    seed()
    await hydrated()

    expect(screen.getByRole('link', { name: /Create Webex bot/ })).toHaveAttribute(
      'href',
      CREATE_BOT_URL,
    )
    expect(screen.getByRole('link', { name: /^Setup guide/ })).toHaveAttribute('href', SETUP_GUIDE)
    expect(screen.getByRole('link', { name: 'Where to find the bot token' })).toHaveAttribute(
      'href',
      SETUP_GUIDE,
    )
  })
})

/* ── read-only remote session ─────────────────────────────────────────────── */

describe('WebexPanel read-only session', () => {
  it('drops every writer and shows the stored preview only', async () => {
    seed({
      read_only: true,
      bot_token_set: true,
      bot_token_preview: 'Zm9v••••abcd',
      allowed_emails: [],
    })
    await hydrated()

    expect(
      screen.getByText(
        'Webex settings are managed on the machine running Kiro Crew and are read-only from remote sessions.',
      ),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Save Webex settings' })).not.toBeInTheDocument()
    expect(screen.getByText('Zm9v••••abcd')).toBeInTheDocument()
    // An empty allowlist under read-only renders the placeholder, not an editor.
    expect(screen.getByText('(none)')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Add' })).not.toBeInTheDocument()
  })

  it('renders the unset credential row and hides the per-tag remove button', async () => {
    seed({ read_only: true, allowed_emails: ['remote@example.com'] })
    await hydrated()

    expect(screen.getByText('(not set)')).toBeInTheDocument()
    expect(screen.getByText('remote@example.com')).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: 'Remove remote@example.com' }),
    ).not.toBeInTheDocument()
  })
})

/* ── allowed-email editor ─────────────────────────────────────────────────── */

describe('WebexPanel allowed-email editor', () => {
  it('adds an address on click and keeps Add disabled while the draft is blank', async () => {
    seed()
    await hydrated()

    expect(screen.getByRole('button', { name: 'Add' })).toBeDisabled()
    fireEvent.change(emailInput(), { target: { value: '  second@example.com  ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))

    expect(screen.getByText('second@example.com')).toBeInTheDocument()
    expect(emailInput()).toHaveValue('')
  })

  it('adds on Enter and rejects an address with no @ sign', async () => {
    seed()
    await hydrated()

    fireEvent.change(emailInput(), { target: { value: 'nobody' } })
    fireEvent.keyDown(emailInput(), { key: 'Enter' })
    // A hint about the typed value, tied to the box: not an alert.
    await waitFor(() => expect(emailInput()).toHaveAccessibleDescription(/is not a valid ID/), { timeout: 5_000 })
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.queryByText('nobody')).not.toBeInTheDocument()

    // A well-shaped one clears the hint and lands as a tag.
    fireEvent.change(emailInput(), { target: { value: 'second@example.com' } })
    fireEvent.keyDown(emailInput(), { key: 'Enter' })
    expect(screen.getByText('second@example.com')).toBeInTheDocument()
    expect(screen.queryByText(/is not a valid ID/)).not.toBeInTheDocument()
  })

  it('rejects whitespace, a leading @, a doubled @, a dotless domain and an over-long address', async () => {
    seed()
    await hydrated()

    for (const bad of [
      'two words@example.com',
      '@example.com',
      'you@@example.com',
      'you@localhost',
      `${'a'.repeat(250)}@example.com`,
    ]) {
      fireEvent.change(emailInput(), { target: { value: bad } })
      fireEvent.keyDown(emailInput(), { key: 'Enter' })
      await waitFor(() => expect(emailInput()).toHaveAccessibleDescription(/is not a valid ID/), { timeout: 5_000 })
    }
    // Nothing was accepted: the seeded address is still the only tag.
    expect(screen.getByText('first@example.com')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Remove first@example.com' })).toBeInTheDocument()
  })

  it('ignores a blank submit and de-dupes an address already on the list', async () => {
    seed()
    await hydrated()

    fireEvent.keyDown(emailInput(), { key: 'Enter' })
    fireEvent.keyDown(emailInput(), { key: 'a' })
    expect(screen.getAllByText(/^first@example\.com$/)).toHaveLength(1)

    fireEvent.change(emailInput(), { target: { value: 'first@example.com' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    expect(screen.getAllByText(/^first@example\.com$/)).toHaveLength(1)
    expect(emailInput()).toHaveValue('')
  })

  it('removes a tag and sends the shortened list on save', async () => {
    const { save } = seed({ allowed_emails: ['first@example.com', 'second@example.com'] })
    await hydrated()

    fireEvent.click(screen.getByRole('button', { name: 'Remove first@example.com' }))
    expect(screen.queryByText('first@example.com')).not.toBeInTheDocument()

    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ allowed_emails: ['second@example.com'] })
  })
})

/* ── save payload ─────────────────────────────────────────────────────────── */

describe('WebexPanel save payload', () => {
  it('keeps an address added while the save was in flight', async () => {
    const { settle } = seed({}, { save: { pending: true } })
    await hydrated()
    // The refetch after the save answers a changed config (now connected)
    // that still holds only the first address.
    vi.mocked(api.getWebexConfig).mockResolvedValue(config({ connected: true, configured: true }))
    fireEvent.click(saveBtn())
    fireEvent.change(emailInput(), { target: { value: 'during-save@example.com' } })
    fireEvent.keyDown(emailInput(), { key: 'Enter' })
    await act(async () => { settle(OK) })
    await waitFor(() => expect(vi.mocked(api.getWebexConfig).mock.calls.length).toBeGreaterThan(1))
    await screen.findByText('Active')
    expect(screen.getByText('during-save@example.com')).toBeInTheDocument()
  })
  it('keeps a folder name cleared while a named folder was being saved', async () => {
    const { settle } = seed({ session_folder: 'Work' }, { save: { pending: true } })
    await hydrated()
    vi.mocked(api.getWebexConfig).mockResolvedValue(config({ session_folder: 'Work', connected: true }))
    fireEvent.click(saveBtn())
    fireEvent.change(screen.getByPlaceholderText('Webex'), { target: { value: '' } })
    await act(async () => { settle(OK) })
    await screen.findByText('Active')
    expect(screen.getByPlaceholderText('Webex')).toHaveValue('')
  })
  it('keeps a token typed during the first token save in its editor', async () => {
    const { settle } = seed({}, { save: { pending: true } })
    await hydrated()
    vi.mocked(api.getWebexConfig).mockResolvedValue(
      config({ connected: true, bot_token_set: true, bot_token_preview: 'Zm9v••••abcd' }),
    )
    fireEvent.change(screen.getByLabelText('Webex bot token'), { target: { value: 'first-token' } })
    fireEvent.click(saveBtn())
    fireEvent.change(screen.getByLabelText('Webex bot token'), { target: { value: 'second-token' } })
    await act(async () => { settle(OK) })
    await screen.findByText('Active')
    expect(screen.getByLabelText('Webex bot token')).toHaveValue('second-token')
  })
  it('forwards the enable toggle with an unfiled folder and reports success', async () => {
    const { save } = seed()
    await hydrated()

    fireEvent.click(screen.getByRole('switch', { name: 'Enable Webex channel' }))
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    // toEqual, not toMatchObject: the payload is the whole contract with the
    // save endpoint, so a field silently dropped from it — which is how a setting
    // stops persisting while the UI still shows the new value — fails here.
    expect(save.mock.calls[0][0]).toEqual({
      enabled: true,
      allowed_emails: ['first@example.com'],
      allow_group_rooms: false,
      allowed_room_ids: [],
      reply_in_thread: true,
      soft_threshold_pct: 80,
      hard_threshold_pct: 95,
      session_folder: '',
    })
    expect(await screen.findByText('Saved.', undefined, { timeout: 5_000 })).toBeInTheDocument()
  })

  it('falls back to the channel name when the folder is on but unnamed', async () => {
    const { save } = seed()
    await hydrated()

    fireEvent.click(screen.getByRole('switch', { name: 'File sessions in a folder' }))
    expect(screen.getByPlaceholderText('Webex')).toHaveValue('')
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ session_folder: 'Webex' })
  })

  it('derives the folder toggle from a stored name and saves an edited one trimmed', async () => {
    const { save } = seed({ session_folder: 'Inbox' })
    await hydrated()

    expect(screen.getByRole('switch', { name: 'File sessions in a folder' })).toHaveAttribute(
      'aria-checked',
      'true',
    )
    fireEvent.change(screen.getByPlaceholderText('Webex'), { target: { value: ' Team Inbox ' } })
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ session_folder: 'Team Inbox' })
  })

  it('keeps the folder name out of the payload once the toggle is switched off', async () => {
    const { save } = seed({ session_folder: 'Inbox' })
    await hydrated()

    fireEvent.click(screen.getByRole('switch', { name: 'File sessions in a folder' }))
    expect(screen.queryByPlaceholderText('Webex')).not.toBeInTheDocument()
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ session_folder: '' })
  })

  it('sends a pasted credential trimmed and confirms it was verified with Webex', async () => {
    const { save } = seed({}, { save: { ok: true, restart_required: true, verify_warning: '' } })
    await hydrated()

    fireEvent.change(screen.getByLabelText('Webex bot token'), {
      target: { value: '  not-a-real-webex-token  ' },
    })
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ bot_token: 'not-a-real-webex-token' })
    expect(
      await screen.findByText('Verified with Webex and saved. Restart the gateway to connect.', undefined, {
        timeout: 5_000,
      }),
    ).toBeInTheDocument()
  })

  it('omits the restart hint when a verified save applied live', async () => {
    // restart_required=false is the hot-reload path: the credential verified AND
    // the channel is already running it, so a restart claim would be a lie.
    const { save } = seed({}, { save: { ok: true, restart_required: false, verify_warning: '' } })
    await hydrated()

    fireEvent.change(screen.getByLabelText('Webex bot token'), {
      target: { value: 'not-a-real-webex-token' },
    })
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(
      await screen.findByText('Verified with Webex and saved.', undefined, { timeout: 5_000 }),
    ).toBeInTheDocument()
    // the restart-flavoured verified text must not also render (a separate
    // channel-not-running banner may legitimately mention a restart)
    expect(
      screen.queryByText('Verified with Webex and saved. Restart the gateway to connect.'),
    ).not.toBeInTheDocument()
  })

  it('reports a restart-only save when no credential was submitted', async () => {
    seed({}, { save: { ok: true, restart_required: true, verify_warning: '' } })
    await hydrated()

    fireEvent.click(saveBtn())
    expect(
      await screen.findByText('Saved. Restart the gateway to apply.', undefined, { timeout: 5_000 }),
    ).toBeInTheDocument()
  })

  it('shows the verify warning beside the saved pill and withholds the verified claim', async () => {
    seed(
      {},
      { save: { ok: true, restart_required: false, verify_warning: 'Token not checked with Webex.' } },
    )
    await hydrated()

    fireEvent.change(screen.getByLabelText('Webex bot token'), {
      target: { value: 'not-a-real-webex-token' },
    })
    fireEvent.click(saveBtn())

    expect(
      await screen.findByText('Token not checked with Webex.', undefined, { timeout: 5_000 }),
    ).toBeInTheDocument()
    expect(screen.getByText('Saved.')).toBeInTheDocument()
  })

  it('retires the saved pill six seconds later', async () => {
    seed()
    await hydrated()

    fireEvent.click(saveBtn())
    expect(await screen.findByText('Saved.', undefined, { timeout: 5_000 })).toBeInTheDocument()

    await act(async () => { vi.advanceTimersByTime(6_100) })
    expect(screen.queryByText('Saved.')).not.toBeInTheDocument()
  })

  it('folds Remove into a clear flag rather than an empty credential string', async () => {
    const { save } = seed({ bot_token_set: true, bot_token_preview: 'Zm9v••••abcd' })
    await hydrated()

    fireEvent.click(screen.getByRole('button', { name: 'Remove' }))
    expect(screen.getByText('Will be removed on save.')).toBeInTheDocument()

    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    const payload = save.mock.calls[0][0]
    expect(payload).toMatchObject({ bot_token_clear: true })
    expect(payload.bot_token).toBeUndefined()
  })

  it('replaces a stored credential in place, keeping the clear flag off', async () => {
    const { save } = seed({ bot_token_set: true, bot_token_preview: 'Zm9v••••abcd' })
    await hydrated()

    fireEvent.click(screen.getByRole('button', { name: 'Replace' }))
    fireEvent.change(screen.getByLabelText('Webex bot token'), {
      target: { value: 'replacement-placeholder' },
    })
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    const payload = save.mock.calls[0][0]
    expect(payload).toMatchObject({ bot_token: 'replacement-placeholder' })
    expect(payload.bot_token_clear).toBeUndefined()
  })

  it('disables the button and reads Saving… while the write is in flight', async () => {
    const { settle } = seed({}, { save: { pending: true } })
    await hydrated()

    fireEvent.click(saveBtn())
    const pending = await screen.findByRole('button', { name: 'Saving…' }, { timeout: 5_000 })
    expect(pending).toBeDisabled()

    await act(async () => { settle(OK) })
    expect(await screen.findByText('Saved.', undefined, { timeout: 5_000 })).toBeInTheDocument()
  })
})

/* ── save failure ─────────────────────────────────────────────────────────── */

describe('WebexPanel save failure', () => {
  it('unwraps the server error field out of a JSON response body', async () => {
    seed({}, { save: { reject: new Error(JSON.stringify({ error: 'token rejected by Webex' })) } })
    await hydrated()

    fireEvent.click(saveBtn())
    expect(
      await screen.findByText('token rejected by Webex', undefined, { timeout: 5_000 }),
    ).toBeInTheDocument()
  })

  it('keeps the raw body when the JSON response carries no error field', async () => {
    const body = JSON.stringify({ detail: 'no error key here' })
    seed({}, { save: { reject: new Error(body) } })
    await hydrated()

    fireEvent.click(saveBtn())
    expect(await screen.findByText(body, undefined, { timeout: 5_000 })).toBeInTheDocument()
  })

  it('shows a non-JSON error message verbatim and keeps it up until the next attempt', async () => {
    seed({}, { save: { reject: new Error('502 Bad Gateway') } })
    await hydrated()

    fireEvent.click(saveBtn())
    expect(
      await screen.findByText('502 Bad Gateway', undefined, { timeout: 5_000 }),
    ).toBeInTheDocument()

    // No timer retires it: the rejected token draft is still in the field, and a
    // notice that erased itself left a quiet form that read as saved.
    await act(async () => { vi.advanceTimersByTime(8_100) })
    expect(screen.getByText('502 Bad Gateway')).toBeInTheDocument()
  })

  it('falls back to the gateway hint when the rejection is not an Error', async () => {
    seed({}, { save: { reject: 'connection reset' } })
    await hydrated()

    fireEvent.click(saveBtn())
    expect(
      await screen.findByText('Save failed. Is the gateway running?', undefined, { timeout: 5_000 }),
    ).toBeInTheDocument()
  })

  it('falls back to the gateway hint for an Error with an empty message', async () => {
    seed({}, { save: { reject: new Error('') } })
    await hydrated()

    fireEvent.click(saveBtn())
    expect(
      await screen.findByText('Save failed. Is the gateway running?', undefined, { timeout: 5_000 }),
    ).toBeInTheDocument()
  })
})

/* ── group spaces + behavior controls ─────────────────────────────────────── */

describe('WebexPanel group spaces', () => {
  it('hides the space allow-list until group spaces are enabled', async () => {
    seed()
    await hydrated()

    // The allow-list is meaningless while the channel is DM-only, and showing it
    // would suggest naming a space is enough on its own.
    expect(screen.queryByText('Allowed space IDs')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('switch', { name: 'Answer in group spaces' }))

    expect(screen.getByText('Allowed space IDs')).toBeInTheDocument()
  })

  it('says that enabling group spaces alone grants nothing', async () => {
    // The copy IS the security contract here: the switch plus an empty room list
    // answers no space at all, and a reader has to be able to tell.
    seed({ allow_group_rooms: true })
    await hydrated()

    expect(screen.getByText('Empty means no space is answered.')).toBeInTheDocument()
    expect(
      screen.getByTitle(/turning the switch on alone grants nothing/i),
    ).toBeInTheDocument()
  })

  it('forwards an added space id', async () => {
    const { save } = seed({ allow_group_rooms: true })
    await hydrated()

    fireEvent.change(screen.getByPlaceholderText(/^Y2lzY29zcGFyazovL3VzL1JPT00v/), {
      target: { value: 'Y2lzY29zcGFyazovL3VzL1JPT00vZXhhbXBsZQ' },
    })
    fireEvent.click(screen.getAllByRole('button', { name: /add/i })[1])
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({
      allow_group_rooms: true,
      allowed_room_ids: ['Y2lzY29zcGFyazovL3VzL1JPT00vZXhhbXBsZQ'],
    })
  })

  it('renders the group-space switch off by default', async () => {
    seed()
    await hydrated()
    expect(screen.getByRole('switch', { name: 'Answer in group spaces' })).not.toBeChecked()
  })

  it('warns in amber while the switch is on and no space is named', async () => {
    // The switch ON with an empty list is a configuration that silently does
    // nothing, so it earns a warning rather than the grey description alone.
    seed({ allow_group_rooms: true })
    await hydrated()

    expect(screen.getByText(/Add the bot to the space, then paste/i)).toBeInTheDocument()
  })

  it('drops the warning once a space is named', async () => {
    seed({ allow_group_rooms: true, allowed_room_ids: ['ROOMID'] })
    await hydrated()

    expect(screen.queryByText(/Add the bot to the space, then paste/i)).not.toBeInTheDocument()
  })

  it('shows how to obtain a space id', async () => {
    // A Webex room id is an opaque blob with no UI that reveals it, so without
    // this the field cannot be filled in at all.
    seed({ allow_group_rooms: true })
    await hydrated()

    expect(screen.getByTitle(/webexapis\.com\/v1\/rooms/)).toBeInTheDocument()
  })
})

describe('WebexPanel threshold validation', () => {
  it('refuses a non-numeric threshold instead of substituting the default', async () => {
    // `Number(x) || 80` silently replaced a typo with the default, so the field
    // showed a number the user never chose after a "successful" save.
    const { save } = seed()
    await hydrated()

    fireEvent.change(screen.getByDisplayValue('80'), { target: { value: '8 5' } })
    fireEvent.click(saveBtn())

    expect(save).not.toHaveBeenCalled()
    expect(await screen.findByText(/Soft context threshold must be a whole number/i)).toBeInTheDocument()
  })

  it('refuses an out-of-range hard threshold', async () => {
    const { save } = seed()
    await hydrated()

    fireEvent.change(screen.getByDisplayValue('95'), { target: { value: '140' } })
    fireEvent.click(saveBtn())

    expect(save).not.toHaveBeenCalled()
    const error = await screen.findByText(/Hard context threshold must be a whole number/i)
    // Announced, and tied to the hard field it is about, not to the valid soft one.
    const alert = error.closest('[role="alert"]') as HTMLElement
    expect(alert).not.toBeNull()
    expect(screen.getByDisplayValue('140')).toHaveAttribute('aria-describedby', alert.id)
    expect(screen.getByDisplayValue('140')).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByDisplayValue('80')).not.toHaveAttribute('aria-invalid')
  })

  it('refuses an inverted pair rather than letting the server reorder it', async () => {
    // The hard threshold is checked first, so a soft value above it would never
    // be reached — the server normalizes the pair, and doing that silently
    // changes auto-compaction behaviour the user believes they set.
    const { save } = seed()
    await hydrated()

    fireEvent.change(screen.getByDisplayValue('80'), { target: { value: '96' } })
    fireEvent.click(saveBtn())

    expect(save).not.toHaveBeenCalled()
    expect(await screen.findByText(/must not be higher than the hard one/i)).toBeInTheDocument()
  })

  it('accepts a valid pair and forwards it as numbers', async () => {
    const { save } = seed()
    await hydrated()

    fireEvent.change(screen.getByDisplayValue('80'), { target: { value: '70' } })
    fireEvent.change(screen.getByDisplayValue('95'), { target: { value: '90' } })
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({
      soft_threshold_pct: 70,
      hard_threshold_pct: 90,
    })
  })
})

describe('WebexPanel connection hint', () => {
  it('names the empty email allow-list as the missing piece', async () => {
    // `configured` counts the allow-list, so a token with no email reads as "not
    // configured" — and returning early on that leaves this operator with no
    // explanation at all while every other channel names what is missing.
    seed({ configured: false, bot_token_set: true, enabled: true, allowed_emails: [] })
    await hydrated()

    expect(screen.getByText(/No allowed emails/i)).toBeInTheDocument()
  })

  it('says nothing when the token itself is missing', async () => {
    // Nothing is wrong yet: the panel's own setup steps are the guidance.
    seed({ configured: false, bot_token_set: false, enabled: true, allowed_emails: [] })
    await hydrated()

    expect(screen.queryByText(/No allowed emails/i)).not.toBeInTheDocument()
  })
})

describe('WebexPanel behavior controls', () => {
  it('forwards a changed threshold pair', async () => {
    const { save } = seed()
    await hydrated()

    fireEvent.change(screen.getByDisplayValue('80'), { target: { value: '60' } })
    fireEvent.change(screen.getByDisplayValue('95'), { target: { value: '90' } })
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({
      soft_threshold_pct: 60,
      hard_threshold_pct: 90,
    })
  })

  it('keeps a half-typed threshold as typed rather than coercing it', async () => {
    // The draft holds strings on purpose: a number-typed draft turns a partial "6"
    // into 6 and fights the user mid-edit.
    seed()
    await hydrated()

    const soft = screen.getByDisplayValue('80')
    fireEvent.change(soft, { target: { value: '' } })

    expect(soft).toHaveValue('')
  })

  it('refuses a cleared threshold rather than persisting it', async () => {
    // An empty field must not persist as 0 — that would make every turn look
    // over-threshold and compact immediately. It is REFUSED rather than silently
    // filled with the default, so the user learns the field is still empty
    // instead of finding a number they did not type.
    const { save } = seed()
    await hydrated()

    fireEvent.change(screen.getByDisplayValue('80'), { target: { value: '' } })
    fireEvent.click(saveBtn())

    expect(save).not.toHaveBeenCalled()
    expect(
      await screen.findByText(/Soft context threshold must be a whole number/i),
    ).toBeInTheDocument()
  })

  it('forwards the threading toggle', async () => {
    const { save } = seed()
    await hydrated()

    fireEvent.click(screen.getByRole('switch', { name: 'Reply in thread' }))
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ reply_in_thread: false })
  })
})

/* ── the saved line follows the latest save ───────────────────────────────── */

describe('WebexPanel the saved line follows the latest save', () => {
  it('drops the Saved line when the next save is rejected', async () => {
    const { save } = seed()
    await hydrated()

    fireEvent.click(saveBtn())
    expect(await screen.findByText('Saved.', undefined, { timeout: 5_000 })).toBeInTheDocument()

    save.mockRejectedValue(new Error('502 Bad Gateway'))
    fireEvent.click(saveBtn())
    expect(await screen.findByText('502 Bad Gateway', undefined, { timeout: 5_000 })).toBeInTheDocument()
    expect(screen.queryByText('Saved.')).not.toBeInTheDocument()
  })

  it('drops the Saved line when the next save fails the threshold check', async () => {
    const { save } = seed()
    await hydrated()

    fireEvent.click(saveBtn())
    expect(await screen.findByText('Saved.', undefined, { timeout: 5_000 })).toBeInTheDocument()

    fireEvent.change(screen.getByDisplayValue('80'), { target: { value: '8 5' } })
    fireEvent.click(saveBtn())
    expect(await screen.findByText(/Soft context threshold must be a whole number/i)).toBeInTheDocument()
    expect(save).toHaveBeenCalledTimes(1)
    expect(screen.queryByText('Saved.')).not.toBeInTheDocument()
  })

  it("keeps the second save's line for its own six seconds", async () => {
    const { save } = seed()
    await hydrated()

    fireEvent.click(saveBtn())
    expect(await screen.findByText('Saved.', undefined, { timeout: 5_000 })).toBeInTheDocument()

    await act(async () => { await vi.advanceTimersByTimeAsync(4_000) })
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    await act(async () => { await vi.advanceTimersByTimeAsync(1_000) })
    expect(screen.getByText('Saved.')).toBeInTheDocument()

    // Seven seconds after the first save, past where its own timer would have fired.
    await act(async () => { await vi.advanceTimersByTimeAsync(2_000) })
    expect(screen.getByText('Saved.')).toBeInTheDocument()

    // Ten and a bit after the first save, six after the second.
    await act(async () => { await vi.advanceTimersByTimeAsync(3_100) })
    expect(screen.queryByText('Saved.')).not.toBeInTheDocument()
  })
})

describe('WebexPanel threshold text is read whole', () => {
  // `Number()` reads "1e1" as 10, "0x32" as 50 and "+50" as 50: values the reader
  // never typed in that form, saved while the field keeps showing the typed text.
  it.each(['1e1', '0x32', '0b101', '+50'])('refuses %s instead of saving its numeric value', async (typed) => {
    const { save } = seed()
    await hydrated()

    fireEvent.change(screen.getByDisplayValue('80'), { target: { value: typed } })
    fireEvent.click(saveBtn())

    expect(await screen.findByText(/Soft context threshold must be a whole number/i)).toBeInTheDocument()
    expect(save).not.toHaveBeenCalled()
  })

  it('still accepts a padded whole number and an all-zero fraction', async () => {
    const { save } = seed()
    await hydrated()

    fireEvent.change(screen.getByDisplayValue('80'), { target: { value: ' 70 ' } })
    fireEvent.change(screen.getByDisplayValue('95'), { target: { value: '90.0' } })
    fireEvent.click(saveBtn())

    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ soft_threshold_pct: 70, hard_threshold_pct: 90 })
  })
})
