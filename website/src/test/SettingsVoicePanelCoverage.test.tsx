/**
 * Coverage pass over Settings ▸ Voice (`pages/settings/VoicePanel.tsx`).
 *
 * Nothing mounted this panel before, so every branch was unexecuted: the load
 * error + retry arm, the skeleton arm, both provider field sets (the built-in
 * engine and Amazon Polly), the optimistic `voice-config-changed` broadcast, the rollback
 * on a failed save, the engine-compatibility fold when a voice changes, and the
 * live Polly catalogue vs. the offline fallback list.
 *
 * Harness notes:
 *  - `api` is a plain object literal, so `vi.spyOn` on the three voice methods
 *    is enough; the module stays real.
 *  - `SttSettings` is stubbed. It is a sibling panel with its own queries and
 *    its own tests (`SttSettings.streaming.test.tsx`); mounting it here would
 *    add unrelated fetches and duplicate copy to every query in this file.
 *  - `renderWithProviders` supplies a QueryClient with `retry: false`, so a
 *    rejected query surfaces on the first attempt.
 */
import { Profiler } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, fireEvent, waitFor } from '@testing-library/react'

import { renderWithProviders } from './helpers'
import { initI18n } from '../i18n'
import { api } from '../api/client'
import { VoicePanel } from '../pages/settings/VoicePanel'
import ConnectionBanner from '../components/ConnectionBanner'
import { noteTransportRejection } from '../api/transportHealth'

vi.mock('../pages/settings/SttSettings', () => ({
  default: () => <div data-testid="stt-settings-stub" />,
}))

/* ── timers ───────────────────────────────────────────────────────────────── */

// Radix Select (used by every SettingsSelect here) schedules deferred work on
// open/close. On the real clock those callbacks can fire after vitest tears the
// environment down and throw "window is not defined" as an UNHANDLED error —
// every test passing and the run still exiting non-zero. `shouldAdvanceTime`
// keeps the clock moving so `findBy*` behaves as it does with real timers.
// Testing Library ticks a fake clock inside act() for every `findBy*` and `waitFor` only when it sees a
// `jest` global, and vitest's `vi` has the same API: the panel's chained reads (config, then the chosen
// provider's voice list) and the Radix selects they mount all commit inside that act().
beforeEach(async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  vi.stubGlobal('jest', vi)
  await initI18n('en')
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.clearAllTimers()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

/* ── fixtures ─────────────────────────────────────────────────────────────── */

type VoiceConfig = Awaited<ReturnType<typeof api.voiceConfig>>

function config(over: Record<string, unknown> = {}) {
  return {
    enabled: false,
    provider: 'system',
    voice: 'Ruth',
    engine: 'generative',
    rate: '100%',
    autoSpeak: false,
    aws_profile: '',
    region: '',
    system_voice: '',
    ...over,
  } as VoiceConfig
}

/** Two voices whose engine lists differ, so the compatibility fold is reachable. */
const CATALOGUE = {
  voices: [
    { id: 'Ruth', name: 'Ruth', language: 'English (US)', languageCode: 'en-US', gender: 'Female', engines: ['generative', 'neural'] },
    { id: 'Brian', name: 'Brian', language: 'English (UK)', languageCode: 'en-GB', gender: 'Male', engines: ['standard'] },
  ],
}

/** The host engine's listing, as `/api/voice/system-voices` returns it. */
const SYSTEM_VOICES = {
  available: true,
  voices: [
    { id: 'Alex', name: 'Alex', language: 'en-US' },
    { id: 'Tingting', name: 'Tingting', language: 'zh-CN' },
  ],
}

interface SeedOpts {
  /** Reject the config query instead of resolving it. */
  configFails?: boolean
  /** Never settle the config query, leaving the skeleton on screen. */
  configPending?: boolean
  /** Reject the Polly catalogue query. */
  voicesFail?: boolean
  /** Answer the catalogue with no voices, as the gateway does before AWS consent. */
  voicesEmpty?: boolean
  /** Reject the save, driving the `onError` rollback arm. */
  saveFails?: boolean
  /** Report a host with no built-in speech engine. */
  systemUnavailable?: boolean
  /** Reject the host-voice probe, driving the inline notice + retry. */
  systemVoicesFail?: boolean
  /** Called once per commit of the panel, after the DOM is written. */
  onCommit?: () => void
}

function seed(over: Record<string, unknown> = {}, opts: SeedOpts = {}) {
  const cfg = config(over)

  const load = vi.spyOn(api, 'voiceConfig')
  if (opts.configFails) load.mockRejectedValue(new Error('config unavailable'))
  else if (opts.configPending) load.mockReturnValue(new Promise<VoiceConfig>(() => {}))
  else load.mockResolvedValue(cfg)

  const voices = vi.spyOn(api, 'voiceVoices')
  if (opts.voicesFail) voices.mockRejectedValue(new Error('no aws cli'))
  else if (opts.voicesEmpty) voices.mockResolvedValue({ voices: [] })
  else voices.mockResolvedValue(CATALOGUE)

  const systemVoices = vi.spyOn(api, 'voiceSystemVoices')
  if (opts.systemVoicesFail) systemVoices.mockRejectedValue(new Error('probe failed'))
  else systemVoices.mockResolvedValue(
    opts.systemUnavailable ? { available: false, voices: [] } : SYSTEM_VOICES,
  )

  const save = vi.spyOn(api, 'updateVoiceConfig')
  if (opts.saveFails) save.mockRejectedValue(new Error('write refused'))
  else save.mockImplementation(async (patch: object) => ({ ...cfg, ...patch }) as VoiceConfig)

  // `onRender` runs in the commit phase, after the DOM is written and before
  // passive effects, so a probe there sees exactly what one commit shows.
  const view = renderWithProviders(
    <Profiler id="voice" onRender={() => opts.onCommit?.()}>
      <VoicePanel />
    </Profiler>,
  )
  return { ...view, cfg, load, voices, systemVoices, save }
}

/** A field's label proves the success branch rendered. */
const field = (name: string | RegExp) => screen.findByText(name)

/** Locate a `SettingsSelect` by its accessible name (several are on screen). */
const select = (name: RegExp) => screen.getByRole('combobox', { name })

/** Radix Select ignores a `change` event on the trigger — open, then click. */
async function pick(name: RegExp, option: string | RegExp) {
  fireEvent.click(select(name))
  const opt = await screen.findByRole('option', { name: option }, { timeout: 5_000 })
  fireEvent.click(opt)
}

/* ── load states ──────────────────────────────────────────────────────────── */

describe('VoicePanel load states', () => {
  it('keeps only the connection Retry when the voice list fails during an outage', async () => {
    vi.setSystemTime(new Date('2026-01-01T00:00:00Z'))
    const { voices, queryClient, rerender } = seed({ provider: 'acme' })
    voices.mockImplementation(async () => {
      const error = new TypeError('Failed to fetch')
      noteTransportRejection('/api/voice/voices', error, 0)
      throw error
    })
    rerender(<><ConnectionBanner covered={false} /><VoicePanel /></>)

    expect(await screen.findByRole('button', { name: 'Retry now' })).toBeInTheDocument()
    await waitFor(() => expect(queryClient.getQueryState(['voiceVoices', 'acme', ''])?.status).toBe('error'))
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    expect(screen.queryByText('Could not load the voice list.')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
  })

  it('shows the failure text with a retry that refetches', async () => {
    const { load } = seed({}, { configFails: true })
    await screen.findByText('Failed to load voice config.', undefined, { timeout: 5_000 })

    const calls = load.mock.calls.length
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(load.mock.calls.length).toBeGreaterThan(calls))
  })

  it('renders the skeleton while the config is in flight', async () => {
    seed({}, { configPending: true })
    // Section headers come from the panel itself, not the loaded branch.
    await screen.findByRole('heading', { name: 'Text-to-Speech' })
    expect(screen.queryByRole('switch', { name: 'Auto-speak Responses' })).toBeNull()
    expect(screen.queryByRole('combobox', { name: /Provider/ })).toBeNull()
  })

  it('mounts the speech-to-text section alongside text-to-speech', async () => {
    seed()
    expect(await screen.findByTestId('stt-settings-stub')).toBeTruthy()
    await screen.findByRole('heading', { name: 'Speech-to-Text' })
  })
})

/* ── System (built-in engine, the default provider) ───────────────────────── */

describe('VoicePanel system fields', () => {
  it('renders the built-in field set and no other provider fields', async () => {
    seed({ provider: 'system' })
    expect(await screen.findByRole('combobox', { name: /^Voice$/ })).toBeTruthy()
    expect(select(/^Speed$/)).toBeTruthy()
    expect(screen.queryByRole('combobox', { name: /^Engine$/ })).toBeNull()
    expect(screen.queryByText('AWS Profile (Amazon Polly)')).toBeNull()
  })

  it('does not fetch the Polly catalogue for a built-in-engine user', async () => {
    const { voices } = seed({ provider: 'system' })
    await screen.findByRole('combobox', { name: /^Voice$/ })
    expect(voices).not.toHaveBeenCalled()
  })

  it('says that Amazon Polly sends the text to AWS only while it is the provider', async () => {
    const line = 'Amazon Polly sends the text to AWS.'
    const { unmount } = seed({ provider: 'system' })
    await screen.findByRole('combobox', { name: /^Voice$/ })
    expect(screen.queryByText(line)).toBeNull()
    unmount()
    seed({ provider: 'polly' })
    expect(await screen.findByText(line)).toBeTruthy()
    // Read out with the picker, not only drawn beside it.
    expect(select(/^Provider$/)).toHaveAccessibleDescription(line)
  })

  it('does not probe the host engine while another provider is selected', async () => {
    const { systemVoices } = seed({ provider: 'polly' })
    await field('AWS Profile (Amazon Polly)')
    expect(systemVoices).not.toHaveBeenCalled()
  })

  it('offers the OS default alongside each enumerated voice', async () => {
    seed({ provider: 'system' })
    await screen.findByRole('combobox', { name: /^Voice$/ })
    // The picker is off until the host has listed its voices, asked for once the config has come.
    await waitFor(() => expect(select(/^Voice$/)).not.toBeDisabled(), { timeout: 5000 })
    expect(select(/^Voice$/)).toHaveTextContent('System default')
    fireEvent.click(select(/^Voice$/))
    expect(await screen.findByRole('option', { name: 'Alex (en-US)' })).toBeTruthy()
    expect(screen.getByRole('option', { name: 'Tingting (zh-CN)' })).toBeTruthy()
  })

  it('saves the picked built-in voice', async () => {
    const { save } = seed({ provider: 'system' })
    await screen.findByRole('combobox', { name: /^Voice$/ })
    await pick(/^Voice$/, 'Tingting (zh-CN)')
    await waitFor(() => expect(save).toHaveBeenCalledWith({ system_voice: 'Tingting' }))
  })

  it('saves speed as the shared rate percentage, not length_scale', async () => {
    const { save } = seed({ provider: 'system' })
    await screen.findByRole('combobox', { name: /^Voice$/ })
    await pick(/^Speed$/, '120%')
    await waitFor(() => expect(save).toHaveBeenCalledWith({ rate: '120%' }))
  })

  it('reports a missing engine neutrally, not as an error, and offers a neutral re-check rather than a failure Retry', async () => {
    // A probe that SUCCEEDED and found no engine is status, not a failure, so
    // it must not render through the error surface. The re-check is what makes
    // the "install espeak-ng" instruction actionable: the voices query caches
    // for an hour, so following it would otherwise change nothing until a
    // full reload.
    const { systemVoices } = seed({ provider: 'system' }, { systemUnavailable: true })
    const line = await screen.findByTestId('system-engine-absent', undefined, { timeout: 5_000 })
    expect(line.textContent).toMatch(/no built-in speech engine/i)
    expect(line.querySelector('[role="alert"]')).toBeNull()
    await waitFor(() => {
      expect(select(/^Voice$/).getAttribute('data-disabled')).not.toBeNull()
    })
    const calls = systemVoices.mock.calls.length
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }))
    await waitFor(() => expect(systemVoices.mock.calls.length).toBeGreaterThan(calls))
  })

  it('tells a teammate the Crew has no engine without the install command for a host they cannot reach', async () => {
    vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(false)
    seed({ provider: 'system' }, { systemUnavailable: true })
    await waitFor(() => {
      expect(screen.getByTestId('system-engine-absent').textContent).toMatch(/Crew's computer has no built-in speech engine/)
    }, { timeout: 5_000 })
    expect(screen.getByTestId('system-engine-absent').textContent).not.toMatch(/sudo|install espeak-ng/)
  })

  it('disables the re-fetch button while the probe is in flight', async () => {
    // The probe spawns a subprocess, so it takes real time. Leaving the button
    // idle and the notice unchanged makes the click look ignored and invites
    // re-clicks, each spawning another probe.
    const { systemVoices } = seed({ provider: 'system' }, { systemUnavailable: true })
    await screen.findByTestId('system-engine-absent', undefined, { timeout: 5_000 })
    let release: (() => void) | undefined
    systemVoices.mockImplementationOnce(
      () => new Promise(resolve => { release = () => resolve({ available: false, voices: [] }) }),
    )
    const btn = screen.getByRole('button', { name: 'Check again' })
    expect(btn.hasAttribute('disabled')).toBe(false)
    fireEvent.click(btn)
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Check again' }).hasAttribute('disabled')).toBe(true),
    )
    release?.()
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Check again' }).hasAttribute('disabled')).toBe(false),
    )
  })

  it('surfaces a failed voice probe instead of a silent default-only picker', async () => {
    // Without this the dropdown collapses to one entry and reads as "this host
    // has a single voice" rather than as a failure.
    const { systemVoices } = seed({ provider: 'system' }, { systemVoicesFail: true })
    await screen.findByText(/Could not read the host's voice list/i, undefined, { timeout: 5_000 })
    // A real failure DOES render as an error, and hands off to the agent: this
    // branch mounts no editable field, so the navigation destroys no draft.
    expect(screen.getByRole('button', { name: /ask.*agent/i })).toBeTruthy()
    // One label for one operation: both branches trigger the same refetch, so
    // a returning user does not learn two words for the same act.
    const calls = systemVoices.mock.calls.length
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(systemVoices.mock.calls.length).toBeGreaterThan(calls))
  })

  it('switches provider to Amazon Polly from the dropdown', async () => {
    const { save } = seed({ provider: 'system' })
    await screen.findByRole('combobox', { name: /^Voice$/ })
    await pick(/^Provider$/, 'Amazon Polly (cloud)')
    await waitFor(() => expect(save).toHaveBeenCalledWith({ provider: 'polly' }))
  })

  it('offers only the built-in engine and Amazon Polly', async () => {
    // Piper was removed (#23154); the dropdown must not offer a provider the
    // gateway no longer accepts.
    seed({ provider: 'system' })
    await screen.findByRole('combobox', { name: /^Voice$/ })
    fireEvent.click(select(/^Provider$/))
    const options = await screen.findAllByRole('option', undefined, { timeout: 5_000 })
    expect(options.map(o => o.textContent)).toEqual(['System (built-in)', 'Amazon Polly (cloud)'])
  })
})

/* ── auto-speak toggle ────────────────────────────────────────────────────── */

describe('VoicePanel auto-speak', () => {
  it('turns voice on implicitly when auto-speak is enabled', async () => {
    const { save } = seed({ autoSpeak: false, enabled: false })
    const toggle = await screen.findByRole('switch', { name: 'Auto-speak Responses' })
    fireEvent.click(toggle)
    await waitFor(() => expect(save).toHaveBeenCalledWith({ autoSpeak: true, enabled: true }))
  })

  it('offers "Auto-speak only replies to dictated messages" only while auto-speak is on, and saves just that flag', async () => {
    const off = seed({ autoSpeak: false })
    // Toggle marks a disabled switch aria-disabled (tabIndex -1), not native disabled.
    expect(await screen.findByRole('switch', { name: 'Auto-speak only replies to dictated messages' })).toHaveAttribute('aria-disabled', 'true')
    off.unmount()
    const { save } = seed({ autoSpeak: true, enabled: true })
    const sw = await screen.findByRole('switch', { name: 'Auto-speak only replies to dictated messages' })
    expect(sw).not.toHaveAttribute('aria-disabled')
    fireEvent.click(sw)
    await waitFor(() => expect(save).toHaveBeenCalledWith({ autoSpeakAfterDictation: true }))
  })

  it('leaves `enabled` alone when auto-speak is switched off', async () => {
    const { save } = seed({ autoSpeak: true, enabled: true })
    const toggle = await screen.findByRole('switch', { name: 'Auto-speak Responses' })
    fireEvent.click(toggle)
    await waitFor(() => expect(save).toHaveBeenCalledWith({ autoSpeak: false }))
  })

  it('broadcasts the optimistic config on voice-config-changed', async () => {
    const heard: unknown[] = []
    const onChanged = (e: Event) => heard.push((e as CustomEvent).detail)
    window.addEventListener('voice-config-changed', onChanged)
    try {
      seed({ autoSpeak: false })
      const toggle = await screen.findByRole('switch', { name: 'Auto-speak Responses' })
      fireEvent.click(toggle)
      await waitFor(() => expect(heard.length).toBeGreaterThan(0))
      expect(heard[0]).toMatchObject({ autoSpeak: true, enabled: true })
    } finally {
      window.removeEventListener('voice-config-changed', onChanged)
    }
  })
})

/* ── Amazon Polly ─────────────────────────────────────────────────────────── */

describe('VoicePanel polly fields', () => {
  it('renders the Polly field set and fetches the catalogue', async () => {
    const { voices } = seed({ provider: 'polly' })
    await field('AWS Profile (Amazon Polly)')
    await field('AWS Region (Amazon Polly)')
    expect(select(/^Voice$/)).toBeTruthy()
    expect(select(/^Engine$/)).toBeTruthy()
    await waitFor(() => expect(voices).toHaveBeenCalled())
  })

  it('shows the stored profile and region in the first commit that has the rows', async () => {
    // The rows are seeded from the served config in the render that first has
    // it, not latched by a later effect: a commit showing the rows empty is a
    // frame a user can see and a test can land on.
    const commits: { rows: boolean; profile: string | null; region: string | null }[] = []
    seed({ provider: 'polly', aws_profile: 'voice-prod', region: 'eu-west-1' }, {
      onCommit: () => {
        const profile = screen.queryByLabelText('AWS Profile (Amazon Polly)') as HTMLInputElement | null
        const region = screen.queryByLabelText('AWS Region (Amazon Polly)') as HTMLInputElement | null
        commits.push({ rows: profile !== null, profile: profile?.value ?? null, region: region?.value ?? null })
      },
    })
    await field('AWS Profile (Amazon Polly)')
    const first = commits.find(c => c.rows)
    expect(first).toEqual({ rows: true, profile: 'voice-prod', region: 'eu-west-1' })
  })

  it('labels catalogue voices as name (locale gender-initial)', async () => {
    seed({ provider: 'polly' })
    await field('AWS Profile (Amazon Polly)')
    fireEvent.click(select(/^Voice$/))
    expect(await screen.findByRole('option', { name: 'Brian (en-GB M)' }, { timeout: 5_000 })).toBeTruthy()
    expect(screen.getByRole('option', { name: 'Ruth (en-US F)' })).toBeTruthy()
  })

  it('offers the offline fallback list when the catalogue call fails', async () => {
    seed({ provider: 'polly' }, { voicesFail: true })
    await field('AWS Profile (Amazon Polly)')
    fireEvent.click(select(/^Voice$/))
    expect(await screen.findByRole('option', { name: 'Matthew (US M)' }, { timeout: 5_000 })).toBeTruthy()
  })

  it('offers the offline fallback list when the catalogue answers with no voices', async () => {
    // The gateway answers `[]` before AWS consent and without the AWS CLI; an
    // empty picker there leaves the user no voice to choose.
    const { voices } = seed({ provider: 'polly' }, { voicesEmpty: true })
    await field('AWS Profile (Amazon Polly)')
    // Read the picker after the empty answer lands, not in the loading window,
    // where the fallback shows on any version of the panel.
    await waitFor(() => expect(voices).toHaveBeenCalled())
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    fireEvent.click(select(/^Voice$/))
    expect(await screen.findByRole('option', { name: 'Matthew (US M)' }, { timeout: 5_000 })).toBeTruthy()
    expect(screen.getByRole('option', { name: 'Ruth (US F)' })).toBeTruthy()
  })

  it('keeps the catalogue when the language of another provider changes', async () => {
    const { voices, queryClient } = seed({ provider: 'polly' })
    await waitFor(() => expect(voices).toHaveBeenCalledTimes(1), { timeout: 5_000 })
    const cfg = await api.voiceConfig()
    vi.spyOn(api, 'voiceConfig').mockResolvedValue({ ...cfg, language_code: 'fr-FR' })
    await act(async () => { await queryClient.invalidateQueries({ queryKey: ['voiceConfig'] }) })
    await act(async () => { await vi.advanceTimersByTimeAsync(100) })
    expect(queryClient.getQueryData<{ language_code?: string }>(['voiceConfig'])?.language_code).toBe('fr-FR')
    expect(voices).toHaveBeenCalledTimes(1)
  })

  it('folds the engine to the first supported one when the new voice cannot do it', async () => {
    // Brian supports only `standard`, so keeping `generative` would send a
    // combination Polly rejects.
    const { save } = seed({ provider: 'polly', voice: 'Ruth', engine: 'generative' })
    await field('AWS Profile (Amazon Polly)')
    await pick(/^Voice$/, 'Brian (en-GB M)')
    await waitFor(() => expect(save).toHaveBeenCalledWith({ voice: 'Brian', engine: 'standard' }))
  })

  it('keeps the engine when the new voice still supports it', async () => {
    const { save } = seed({ provider: 'polly', voice: 'Brian', engine: 'neural' })
    await field('AWS Profile (Amazon Polly)')
    await pick(/^Voice$/, 'Ruth (en-US F)')
    await waitFor(() => expect(save).toHaveBeenCalledWith({ voice: 'Ruth' }))
  })

  it('limits the engine dropdown to what the selected voice supports', async () => {
    seed({ provider: 'polly', voice: 'Brian', engine: 'standard' })
    await field('AWS Profile (Amazon Polly)')
    fireEvent.click(select(/^Engine$/))
    expect(await screen.findByRole('option', { name: 'standard' }, { timeout: 5_000 })).toBeTruthy()
    expect(screen.queryByRole('option', { name: 'generative' })).toBeNull()
  })

  it('saves an engine change', async () => {
    const { save } = seed({ provider: 'polly', voice: 'Ruth', engine: 'generative' })
    await field('AWS Profile (Amazon Polly)')
    await pick(/^Engine$/, 'neural')
    await waitFor(() => expect(save).toHaveBeenCalledWith({ engine: 'neural' }))
  })

  it('saves a speech-rate change', async () => {
    const { save } = seed({ provider: 'polly' })
    await field('AWS Profile (Amazon Polly)')
    await pick(/^Speed$/, '120%')
    await waitFor(() => expect(save).toHaveBeenCalledWith({ rate: '120%' }))
  })

  it('saves trimmed profile and region on blur', async () => {
    const { save } = seed({ provider: 'polly' })
    await field('AWS Profile (Amazon Polly)')

    const profile = screen.getByPlaceholderText('default')
    fireEvent.change(profile, { target: { value: ' work ' } })
    fireEvent.blur(profile)
    await waitFor(() => expect(save).toHaveBeenCalledWith({ aws_profile: 'work' }))

    const region = screen.getByPlaceholderText('us-east-1')
    fireEvent.change(region, { target: { value: ' us-west-2 ' } })
    fireEvent.blur(region)
    await waitFor(() => expect(save).toHaveBeenCalledWith({ region: 'us-west-2' }))
  })
})

/* ── consent-gate re-probe on credential change ───────────────────────────── */

describe('VoicePanel polly consent-gate invalidation', () => {
  // The AwsConsentGate reads its resolved account from ['awsConsent','polly'].
  // Saving a new profile/region must re-probe it, or the gate keeps showing the
  // old account and Confirm 409s on the stale value.
  const consentKey = ['awsConsent', 'polly']
  const seedPolly = () => {
    vi.spyOn(api, 'awsConsent').mockResolvedValue({
      service: 'polly', serviceLabel: 'Amazon Polly', profile: '', credentialSource: '',
      region: '', account: '', arn: '', identityResolved: false, identityDetail: '',
      granted: false, reason: '', revokedOnAccountChange: false, grant: null,
    })
    return seed({ provider: 'polly' })
  }
  const invalidatedKeys = (spy: ReturnType<typeof vi.spyOn>) =>
    spy.mock.calls.map(c => JSON.stringify((c[0] as { queryKey?: unknown[] })?.queryKey))

  it('re-probes the consent gate when the profile changes', async () => {
    const view = seedPolly()
    await field('AWS Profile (Amazon Polly)')
    const spy = vi.spyOn(view.queryClient, 'invalidateQueries')
    const profile = screen.getByPlaceholderText('default')
    fireEvent.change(profile, { target: { value: 'work' } })
    fireEvent.blur(profile)
    await waitFor(() => expect(invalidatedKeys(spy)).toContain(JSON.stringify(consentKey)))
  })

  it('re-probes the consent gate when the region changes', async () => {
    const view = seedPolly()
    await field('AWS Profile (Amazon Polly)')
    const spy = vi.spyOn(view.queryClient, 'invalidateQueries')
    const region = screen.getByPlaceholderText('us-east-1')
    fireEvent.change(region, { target: { value: 'us-west-2' } })
    fireEvent.blur(region)
    await waitFor(() => expect(invalidatedKeys(spy)).toContain(JSON.stringify(consentKey)))
  })

  it('does not re-probe the consent gate on an unrelated save', async () => {
    const view = seedPolly()
    await field('AWS Profile (Amazon Polly)')
    const spy = vi.spyOn(view.queryClient, 'invalidateQueries')
    await pick(/^Speed$/, '120%')
    await waitFor(() => expect(view.save).toHaveBeenCalledWith({ rate: '120%' }))
    expect(invalidatedKeys(spy)).not.toContain(JSON.stringify(consentKey))
  })
})

/* ── save failure ─────────────────────────────────────────────────────────── */

describe('VoicePanel save failure', () => {
  it('surfaces the save error and keeps the profile draft', async () => {
    const { save } = seed({ provider: 'polly', aws_profile: 'original' }, { saveFails: true })
    await field('AWS Profile (Amazon Polly)')

    const profile = screen.getByPlaceholderText('default')
    fireEvent.change(profile, { target: { value: 'typo' } })
    fireEvent.blur(profile)

    await waitFor(() => expect(save).toHaveBeenCalled())
    await screen.findByText('Failed to save voice config', undefined, { timeout: 5_000 })
    await waitFor(() => expect(profile).not.toBeDisabled())
    expect(profile).toHaveValue('typo')
    expect(screen.queryByRole('button', { name: /ask the agent/i })).not.toBeInTheDocument()
  })

  it('keeps the region draft and dismisses the save error banner', async () => {
    seed({ provider: 'polly' }, { saveFails: true })
    await field('AWS Profile (Amazon Polly)')

    const region = screen.getByPlaceholderText('us-east-1')
    fireEvent.change(region, { target: { value: 'eu-west-1' } })
    fireEvent.blur(region)

    const banner = await screen.findByText('Failed to save voice config', undefined, { timeout: 5_000 })
    expect(banner).toBeTruthy()
    await waitFor(() => expect(region).not.toBeDisabled())
    expect(region).toHaveValue('eu-west-1')
    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }))
    await waitFor(() => expect(screen.queryByText('Failed to save voice config')).toBeNull())
  })
})

/* ── Language (edition providers) ────────────────────────────────────────── */

/** A registered edition provider: the only kind that reads `language_code`. */
const EDITION_PROVIDERS = [
  { name: 'system', label: 'system', builtin: true, available: true, reason: null, action: null },
  { name: 'polly', label: 'polly', builtin: true, available: true, reason: null, action: null },
  { name: 'acme', label: 'Acme Speech', builtin: false, available: true, reason: null, action: null },
]
const LANGUAGE_CODES = ['', 'en-US', 'ja-JP', 'zh-CN']

describe('VoicePanel language picker', () => {
  it('offers the served codes with the provider default first, and saves the pick', async () => {
    const { save } = seed({ provider: 'acme', providers: EDITION_PROVIDERS, language_code: '', language_codes: LANGUAGE_CODES })
    const language = await screen.findByRole('combobox', { name: /^Language$/ }, { timeout: 5_000 })
    expect(language).toHaveTextContent('Provider default')

    await pick(/^Language$/, 'Japanese (ja-JP)')
    await waitFor(() => expect(save).toHaveBeenCalledWith({ language_code: 'ja-JP' }))
  })

  it('carries its own setting id, so search highlights it and not the STT Language row', async () => {
    seed({ provider: 'acme', providers: EDITION_PROVIDERS, language_code: '', language_codes: LANGUAGE_CODES })
    const language = await screen.findByRole('combobox', { name: /^Language$/ }, { timeout: 5_000 })
    expect(language.closest('[data-setting-id]')?.getAttribute('data-setting-id')).toBe('voice.language-2')
  })

  it('shows a stored code as the selection', async () => {
    seed({ provider: 'acme', providers: EDITION_PROVIDERS, language_code: 'zh-CN', language_codes: LANGUAGE_CODES })
    const language = await screen.findByRole('combobox', { name: /^Language$/ }, { timeout: 5_000 })
    expect(language).toHaveTextContent('Chinese (zh-CN)')
  })

  it('leaves when a built-in provider is picked, since those speak the voice\'s own language', async () => {
    const { cfg, load } = seed({ provider: 'acme', providers: EDITION_PROVIDERS, language_code: '', language_codes: LANGUAGE_CODES })
    await screen.findByRole('combobox', { name: /^Language$/ }, { timeout: 5_000 })

    // The refetch after the save must read the saved provider, as the gateway would.
    load.mockResolvedValue({ ...cfg, provider: 'system' })
    await pick(/^Provider$/, 'System (built-in)')
    // Both kinds of provider can show a Voice picker, so its presence says nothing.
    await waitFor(() => expect(screen.queryByRole('combobox', { name: /^Language$/ })).toBeNull(), { timeout: 5_000 })
    expect(screen.getByRole('combobox', { name: /^Voice$/ })).toHaveTextContent('System default')
  })
})
