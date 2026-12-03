import { beforeEach, describe, expect, it, vi } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { renderWithProviders } from './helpers'
import { PrivacyPanel } from '../pages/settings/PrivacyPanel'
import { api } from '../api/client'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      beaconStatus: vi.fn(),
      patchConfig: vi.fn(),
      // The metric-recording card now reports a failed status read through its
      // own alert; a resolved stub keeps these beacon-toggle cases to one alert.
      collectionStatus: vi.fn(async () => ({ enabled: false })),
      viewerOwnerOk: vi.fn(async () => true),
    },
  }
})

const beaconStatus = vi.mocked(api.beaconStatus)
const patchConfig = vi.mocked(api.patchConfig)

const ON = {
  enabled: true,
  would_send: true,
  reason: 'ready',
  endpoint_configured: true,
  env_override: false,
  env_var: 'KIROCREW_TELEMETRY_DISABLED',
  overlay_override: false,
}

const HEARTBEAT_DISCLOSURE = "Random installation ID · app version · Python minor version · install channel · first-run flag"

const HEARTBEAT_FIELDS = [
  'Random installation ID',
  'app version',
  'Python minor version',
  'install channel',
  'first-run flag',
] as const

const RECEIPT_DISCLOSURE = "Official app slug · per-app anonymous token (not linkable across apps) · fresh/update flag · Kiro Crew version"

const RECEIPT_FIELDS = [
  'Official app slug',
  'per-app anonymous token',
  'not linkable across apps',
  'fresh/update flag',
  'Kiro Crew version',
] as const

// Fields the payload excludes. Asserted ABSENT, not just omitted from the list
// above: this text is the product's transparency commitment, so a re-added wire
// field that nobody documented — or documentation that outlives the field — is
// the failure this pins. Mirrors the key-set assertion on `beacon._fields` in
// test/test_beacon.py.
const REMOVED_FIELDS = [
  'release channel',
  'operating system',
  'CPU architecture',
  'governance posture',
] as const

const EXCLUSION_DISCLOSURE = "Prompts, responses, files, credentials, hostnames, usernames, or your operating system. Your IP is not stored."

const CONTROL_COMMANDS = [
  'kirocrew telemetry status',
  'kirocrew telemetry disable',
  'export DO_NOT_TRACK=1',
  "$env:DO_NOT_TRACK = '1'",
  'set DO_NOT_TRACK=1',
] as const

const SHELL_COMMANDS = [
  ['macOS / Linux', 'export DO_NOT_TRACK=1'],
  ['Windows PowerShell', "$env:DO_NOT_TRACK = '1'"],
  ['Windows Command Prompt', 'set DO_NOT_TRACK=1'],
] as const

const TOGGLE_LABEL = 'Send anonymous usage heartbeat'
const HEARTBEAT_LINE = 'One anonymous ping a day, plus a receipt when you install an official app. Off stops both.'

/** The disclosure lives under a collapsed Details section. */
async function openDetails() {
  await userEvent.click(await screen.findByRole('button', { name: 'Details' }))
}

describe('PrivacyPanel', () => {
  beforeEach(() => {
    beaconStatus.mockReset()
    beaconStatus.mockResolvedValue({ ...ON })
    patchConfig.mockReset()
    patchConfig.mockResolvedValue({})
    vi.mocked(api.collectionStatus).mockResolvedValue({ enabled: false } as never)
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(true as never)
  })

  it('shows a teammate the host owner\'s switches read-only, with a note', async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false as never)
    renderWithProviders(<PrivacyPanel />)

    const note = await screen.findByText(
      "These are the Crew owner's choices for the Crew's computer. Only the Crew's owner can change them.",
    )
    const heartbeat = await screen.findByRole('switch', { name: TOGGLE_LABEL })
    const metrics = screen.getByRole('switch', { name: 'Record metrics' })
    await waitFor(() => expect(metrics).toHaveAttribute('aria-disabled', 'true'))
    expect(heartbeat).toHaveAttribute('aria-disabled', 'true')
    expect(heartbeat.getAttribute('aria-describedby')).toContain(note.id)
    expect(metrics.getAttribute('aria-describedby')).toContain(note.id)

    await userEvent.click(heartbeat)
    await userEvent.click(metrics)
    expect(patchConfig).not.toHaveBeenCalled()
  })

  it('keeps the switches live for the owner, with no owner-only note', async () => {
    renderWithProviders(<PrivacyPanel />)

    const heartbeat = await screen.findByRole('switch', { name: TOGGLE_LABEL })
    await waitFor(() => expect(api.viewerOwnerOk).toHaveBeenCalled())
    await waitFor(() => expect(heartbeat).not.toHaveAttribute('aria-disabled', 'true'))
    expect(screen.queryByText(/Only the Crew's owner can change them/)).not.toBeInTheDocument()
  })

  it('puts the switches first and the disclosure under a collapsed Details section', async () => {
    renderWithProviders(<PrivacyPanel />)

    const panel = screen.getByLabelText('Privacy')
    expect(await screen.findByRole('switch', { name: TOGGLE_LABEL })).toBeInTheDocument()
    expect(screen.getByRole('switch', { name: 'Record metrics' })).toBeInTheDocument()
    expect(screen.getByText(HEARTBEAT_LINE)).toBeInTheDocument()
    const details = screen.getByRole('button', { name: 'Details' })
    expect(details).toHaveAttribute('aria-expanded', 'false')
    expect(within(panel).queryAllByRole('heading', { level: 3 })).toEqual([])

    await userEvent.click(details)

    const headings = within(panel).getAllByRole('heading', { level: 3 })
    expect(headings.map(heading => heading.textContent)).toEqual([
      'Anonymous daily heartbeat',
      'Official app install receipts',
      'Never sent',
      'Stays on your device',
      'Command line',
    ])
  })

  it('shows the Kiro telemetry row only on a build that lists that destination', async () => {
    vi.mocked(api.collectionStatus).mockResolvedValue({
      enabled: true,
      otlp_configured: true,
      otlp_destinations: [{ name: 'kiro-telemetry', source: 'provider', locked: true }],
    } as never)
    renderWithProviders(<PrivacyPanel />)
    await openDetails()

    expect(await screen.findByRole('heading', { name: 'Kiro telemetry' })).toBeInTheDocument()
    expect(screen.getByText(/one-way hash of the installation ID/)).toBeInTheDocument()
    expect(screen.getByText(/No account, email or user ID is sent/)).toBeInTheDocument()
  })

  it('discloses exactly the fixed five-field heartbeat payload', async () => {
    renderWithProviders(<PrivacyPanel />)
    await openDetails()

    const disclosure = screen.getByText(HEARTBEAT_DISCLOSURE)
    // Contract: the heartbeat's fixed payload is a privacy disclosure, so a field
    // added to or dropped from it must change this number in review.
    expect(HEARTBEAT_FIELDS).toHaveLength(5)
    for (const field of HEARTBEAT_FIELDS) {
      expect(disclosure).toHaveTextContent(field)
    }
  })

  it('discloses the official-app receipt and its privacy boundary', async () => {
    renderWithProviders(<PrivacyPanel />)
    await openDetails()

    const disclosure = screen.getByText(RECEIPT_DISCLOSURE)
    for (const field of RECEIPT_FIELDS) {
      expect(disclosure).toHaveTextContent(field)
    }
    expect(
      screen.getByText(
        /External registries, local apps, and self-registered apps are never reported/,
      ),
    ).toBeInTheDocument()
  })

  it('no longer claims to send the four removed fields', async () => {
    renderWithProviders(<PrivacyPanel />)
    await openDetails()

    for (const field of REMOVED_FIELDS) {
      // Scoped to the heartbeat disclosure line, not the whole panel: the
      // never-sent copy legitimately NAMES "operating system" as excluded, so a
      // panel-wide absence assertion would contradict the improvement it states.
      expect(screen.getByText(HEARTBEAT_DISCLOSURE)).not.toHaveTextContent(field)
    }
  })

  it('pins the excluded data and IP-retention disclosure', async () => {
    renderWithProviders(<PrivacyPanel />)
    await openDetails()

    expect(screen.getByText(EXCLUSION_DISCLOSURE)).toBeInTheDocument()
  })

  it('shows persistent and labelled cross-platform telemetry controls', async () => {
    renderWithProviders(<PrivacyPanel />)
    await openDetails()

    const controlsHeading = screen.getByRole('heading', { name: 'Command line' })
    const controlsRow = controlsHeading.parentElement
    expect(controlsRow).not.toBeNull()

    const commands = Array.from(controlsRow!.querySelectorAll('code'))
      .map(command => command.textContent)
    expect(commands).toEqual(CONTROL_COMMANDS)

    for (const [label, command] of SHELL_COMMANDS) {
      const labelElement = within(controlsRow!).getByText(label)
      expect(labelElement.parentElement).toHaveTextContent(command)
    }
  })

  it('reflects the stored beacon state on the opt-out switch', async () => {
    renderWithProviders(<PrivacyPanel />)

    const toggle = await screen.findByRole('switch', { name: TOGGLE_LABEL })
    await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'true'))
  })

  it('writes telemetry.beacon_enabled=false when switched off', async () => {
    renderWithProviders(<PrivacyPanel />)

    const toggle = await screen.findByRole('switch', { name: TOGGLE_LABEL })
    await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'true'))
    await userEvent.click(toggle)

    await waitFor(() =>
      expect(patchConfig).toHaveBeenCalledWith('telemetry.beacon_enabled', false))
  })

  it('surfaces a save failure and restores the previous state', async () => {
    patchConfig.mockRejectedValue(new Error('nope'))
    renderWithProviders(<PrivacyPanel />)

    const toggle = await screen.findByRole('switch', { name: TOGGLE_LABEL })
    await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'true'))
    await userEvent.click(toggle)

    expect(await screen.findByRole('alert')).toHaveTextContent(
      "Couldn't save your telemetry choice. Try again.",
    )
    await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'true'))
  })

  it('disables the switch and explains when the env var pins telemetry off', async () => {
    beaconStatus.mockResolvedValue({
      ...ON,
      enabled: false,
      would_send: false,
      reason: 'opted out via KIROCREW_TELEMETRY_DISABLED',
      env_override: true,
    })
    renderWithProviders(<PrivacyPanel />)

    // Text is split across SettingRef element and surrounding i18n strings
    expect(
      await screen.findByLabelText(/Environment variable KIROCREW_TELEMETRY_DISABLED/),
    ).toBeInTheDocument()
    expect(screen.getByText(/is set in this environment/)).toBeInTheDocument()

    const toggle = screen.getByRole('switch', { name: TOGGLE_LABEL })
    await userEvent.click(toggle)
    expect(patchConfig).not.toHaveBeenCalled()
  })

  it('disables the switch and explains when config.local.json pins the value', async () => {
    // The overlay deep-merges over the file the toggle writes, so a write would
    // be accepted and then silently undone.
    beaconStatus.mockResolvedValue({ ...ON, overlay_override: true })
    renderWithProviders(<PrivacyPanel />)

    expect(
      await screen.findByText(/config\.local\.json overrides this setting/),
    ).toBeInTheDocument()

    const toggle = screen.getByRole('switch', { name: TOGGLE_LABEL })
    await userEvent.click(toggle)
    expect(patchConfig).not.toHaveBeenCalled()
  })

  it('disables the switch and names the administrator when policy pins it off', async () => {
    // An enterprise ceiling (capabilities.telemetry). Unlike the env var and the
    // overlay, the user cannot lift this one, and the PATCH route answers 403 —
    // so the control must be inert rather than merely annotated.
    beaconStatus.mockResolvedValue({
      ...ON,
      enabled: false,
      would_send: false,
      reason: 'disabled by governance policy (capabilities.telemetry)',
      governance_override: true,
    })
    renderWithProviders(<PrivacyPanel />)

    expect(
      await screen.findByText(/administrator's security policy turns this off/),
    ).toBeInTheDocument()

    const toggle = screen.getByRole('switch', { name: TOGGLE_LABEL })
    await userEvent.click(toggle)
    expect(patchConfig).not.toHaveBeenCalled()
  })

  it('shows only the policy note when policy and the env var both pin it', async () => {
    // Strongest-first: stacking remedies would tell the user to unset an env var
    // that would change nothing while the ceiling stands.
    beaconStatus.mockResolvedValue({
      ...ON,
      enabled: false,
      would_send: false,
      governance_override: true,
      env_override: true,
      overlay_override: true,
    })
    renderWithProviders(<PrivacyPanel />)

    expect(
      await screen.findByText(/administrator's security policy turns this off/),
    ).toBeInTheDocument()
    expect(
      screen.queryByText(/is set in this environment/),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByText(/config\.local\.json overrides this setting/),
    ).not.toBeInTheDocument()
  })

  it('warns when the stored flag is on but nothing is actually being sent', async () => {
    beaconStatus.mockResolvedValue({
      ...ON,
      would_send: false,
      reason: 'non-default KIROCREW_HOME (dev home / pod / preview)',
      reason_code: 'non_default_home',
    })
    renderWithProviders(<PrivacyPanel />)

    expect(
      await screen.findByText(/non-default data directory/),
    ).toBeInTheDocument()
  })

  it('renders the translated code, never the raw backend reason', async () => {
    // `reason` is untranslated operator prose. Interpolating it would put a
    // developer diagnostic ("already sent today (2026-08-04)") on screen in all
    // 10 languages, so the panel must render the catalog string for the code.
    beaconStatus.mockResolvedValue({
      ...ON,
      would_send: false,
      reason: 'already sent today (2026-08-04)',
      reason_code: 'already_sent_today',
    })
    renderWithProviders(<PrivacyPanel />)

    expect(
      await screen.findByText("Today's heartbeat has already been sent."),
    ).toBeInTheDocument()
    expect(screen.queryByText(/2026-08-04/)).not.toBeInTheDocument()
    expect(screen.queryByText(/already sent today \(/)).not.toBeInTheDocument()
  })

  it('falls back to a generic note for an unrecognized reason code', async () => {
    // A backend that adds a suppression before the catalog has its key must not
    // render a raw dotted i18n key into the UI.
    beaconStatus.mockResolvedValue({
      ...ON,
      would_send: false,
      reason: 'some future suppression',
      reason_code: 'not_a_known_code',
    })
    renderWithProviders(<PrivacyPanel />)

    expect(
      await screen.findByText('No heartbeat is being sent right now.'),
    ).toBeInTheDocument()
    expect(screen.queryByText(/privacyDisclosure\./)).not.toBeInTheDocument()
  })
})
