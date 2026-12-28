import { useState } from 'react'
import { useIsMutating, useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { SettingsSection, SettingsCard, SettingsToggle, SettingsSelect, SettingsInput, SettingsLearnMore } from '../../components/settings'
import { Btn, FormSkeleton } from '../../components/ui'
import { api } from '../../api/client'
import SttSettings from './SttSettings'
import AwsConsentGate from '../../components/AwsConsentGate'

import { i18nT } from '../../i18n/t'
import { Info } from 'lucide-react'
import ErrorNotice, { HiddenWhileWaiting } from '../../components/ErrorNotice'
import { useViewerIsNotOwner } from '../../hooks/sharedCrew/useSharedCrew'
import SpeechProviderNotice from '../../components/SpeechProviderNotice'
import { parseSpeechProviders, speechProviderNotice, speechProviderOptions } from '../../lib/speechProviders'
import { languageOptionLabel } from '../../lib/sttProviders'
import { VOICE_RATE_OPTIONS } from '../../lib/voiceSpeed'
type VoiceConfig = {
  enabled: boolean; provider: string; voice: string; engine: string; rate: string
  autoSpeak: boolean; aws_profile: string; region: string
  /** Auto-speak only replies to dictated messages; absent on an older gateway. */
  autoSpeakAfterDictation?: boolean
  system_voice: string
  /** BCP-47 tag for spoken replies; `''` is the provider's own default. Absent on an older gateway. */
  language_code?: string
  /** The Language picker's codes, `''` first; absent on an older gateway. */
  language_codes?: string[]
  /** Served provider entries (see lib/speechProviders); absent on an older gateway. */
  providers?: unknown
}

/** The options when the gateway serves no provider list. */
const PROVIDER_OPTIONS = ['system', 'polly']

// Consent-gate service key for Polly; shared so the gate and the cache
// invalidation below cannot drift apart.
const PROVIDER_POLLY = 'polly'
/**
 * Catalog KEY per provider — not the label itself. This table is evaluated at
 * module load, so an `i18nT()` call here would freeze the boot language and
 * never re-resolve on a language switch; the lookup happens per render below.
 *
 * Keyed by the provider VALUE rather than by array position, so the pairing
 * with PROVIDER_OPTIONS cannot silently drift, and indexed inline at the
 * `i18nT()` call because that is the only shape `scripts/check-i18n-keys.mjs`
 * can resolve statically.
 */
const PROVIDER_LABEL_KEY: Record<string, string> = {
  system: 'pages.settings.voicePanel.system_built_in',
  polly: 'pages.settings.voicePanel.amazon_polly_cloud',
}

/** Sentinel for "let the OS pick", which is what an empty `system_voice` means. */
const SYSTEM_VOICE_DEFAULT = ''

/** Sentinel for "the provider's own default language", what an empty `language_code` means. */
const LANGUAGE_PROVIDER_DEFAULT = ''

const VOICE_LIST_KEY = ['voiceVoices'] as const
const VOICE_SAVE_KEY = ['voiceConfigSave'] as const

function voiceListKey(provider: string, language?: string) {
  return [...VOICE_LIST_KEY, provider, language ?? LANGUAGE_PROVIDER_DEFAULT] as const
}

/**
 * Offline stand-in for `aws polly describe-voices` (non-Polly users have no AWS
 * credentials, so the catalogue is never fetched for them).
 *
 * DO NOT TRANSLATE any of these. `value` is the Polly VoiceId sent verbatim to
 * the TTS API, and `label` reproduces the exact shape built from the live
 * catalogue (`${name} (${languageCode} ${gender})`) — provider-supplied data
 * that no catalog can localise. Translating the fallback would make it disagree
 * with the online list the moment Polly is selected.
 */
const VOICE_OPTIONS_FALLBACK = [
  { value: 'Ruth', label: 'Ruth (US F)' },
  { value: 'Matthew', label: 'Matthew (US M)' },
  { value: 'Joanna', label: 'Joanna (US F)' },
  { value: 'Amy', label: 'Amy (UK F)' },
]
/** The voice served when none was chosen: a provider without it speaks with its own default. */
const VOICE_UNCHOSEN = VOICE_OPTIONS_FALLBACK[0].value
const ENGINE_OPTIONS = ['generative', 'neural', 'long-form', 'standard']

/** `Ruth (en-US F)`: provider-supplied data, so nothing here is translated. */
function listedVoiceLabel(v: { name: string; languageCode: string; gender: string }): string {
  const detail = [v.languageCode, v.gender.slice(0, 1)].filter(Boolean).join(' ')
  return detail ? `${v.name} (${detail})` : v.name
}

/**
 * Voice settings — the single home for all voice config:
 *  - Text-to-Speech: spoken replies. Provider is the host's built-in engine
 *    (the default, nothing to install) or Amazon Polly (cloud). The field set switches with the provider.
 *  - Speech-to-Text (Whisper / MLX / Transcribe): dictation + install flow.
 */
export function VoicePanel() {
  const qc = useQueryClient()
  const [saveError, setSaveError] = useState('')
  const [localProfile, setLocalProfile] = useState('')
  const [localRegion, setLocalRegion] = useState('')

  // ── Text-to-Speech config (server-side) ──
  const voiceQ = useQuery<VoiceConfig>({ queryKey: ['voiceConfig'], queryFn: () => api.voiceConfig() })
  const voiceMut = useMutation({
    mutationKey: VOICE_SAVE_KEY,
    mutationFn: (patch: Partial<VoiceConfig>) => api.updateVoiceConfig(patch),
    onMutate: async (patch) => {
      await qc.cancelQueries({ queryKey: ['voiceConfig'] })
      // A list still on its way was asked for the old pair, but the gateway may answer
      // it for the new one: drop it rather than cache it under the old key.
      if ('provider' in patch || 'language_code' in patch) {
        await qc.cancelQueries({ queryKey: VOICE_LIST_KEY })
      }
      const prev = qc.getQueryData<VoiceConfig>(['voiceConfig'])
      if (prev) {
        const next = { ...prev, ...patch }
        qc.setQueryData(['voiceConfig'], next)
        window.dispatchEvent(new CustomEvent('voice-config-changed', { detail: next }))
      }
      return { prev }
    },
    onError: (_err, _vars, ctx) => {
      if (ctx?.prev) {
        qc.setQueryData(['voiceConfig'], ctx.prev)
        window.dispatchEvent(new CustomEvent('voice-config-changed', { detail: ctx.prev }))
      }
      setSaveError(i18nT('pages.settings.voicePanel.failed_to_save_voice_config'))
    },
    onSuccess: (_data, patch) => {
      // The consent gate caches the resolved account under this key; a new
      // profile/region does not touch it, so the gate keeps showing the old
      // account and Confirm 409s on the stale value. Re-probe on a real change.
      if ('aws_profile' in patch || 'region' in patch) {
        qc.invalidateQueries({ queryKey: ['awsConsent', PROVIDER_POLLY] })
      }
    },
    onSettled: () => qc.invalidateQueries({ queryKey: ['voiceConfig'] }),
  })
  // Counts a save started before this panel was reopened too, which voiceMut cannot see.
  const saving = useIsMutating({ mutationKey: VOICE_SAVE_KEY }) > 0

  // `engines` is Polly's; a registered provider picks its own engine and sends none.
  type ListedVoice = { id: string; name: string; languageCode: string; gender: string; engines?: string[] }
  // The gateway answers for the saved provider and language. Use both in the
  // query key and wait for every save to settle before reading the list.
  // Polly's list runs `aws polly describe-voices` there, which is why nothing asks
  // for it while the built-in engine is selected.
  const listedProvider = voiceQ.data?.provider ?? ''
  type VoiceList = { voices: ListedVoice[]; omitted?: number; provider?: string; language_code?: string }
  const listedLanguage = voiceQ.data?.language_code ?? ''
  const voicesQ = useQuery<VoiceList>({
    // Polly's list is the same for every language.
    queryKey: voiceListKey(listedProvider, listedProvider === PROVIDER_POLLY ? undefined : listedLanguage),
    queryFn: async () => {
      const list: VoiceList = await api.voiceVoices()
      // Another tab can save a new pair before this page knows of it. Only a registered
      // provider's list is named: another list with voices is Polly's, an empty one fits any.
      const answered = list.provider ?? (list.voices.length ? PROVIDER_POLLY : listedProvider)
      if (answered !== listedProvider || (list.language_code ?? listedLanguage) !== listedLanguage) {
        throw new Error('voice list is for other settings')
      }
      return list
    },
    // A provider's own list can change with its account; Polly's costs an AWS call. An empty
    // list that names no provider can be another one's answer, so it is read again.
    staleTime: query => listedProvider === PROVIDER_POLLY ? 3600_000 : query.state.data?.provider ? 60_000 : 0,
    enabled: !!listedProvider && listedProvider !== 'system' && !saving && !voiceQ.isFetching,
  })
  const voiceListError = voicesQ.isError ? i18nT('pages.settings.voicePanel.voice_list_failed') : ''
  type SystemVoice = { id: string; name: string; language: string }
  // Enumerating the host engine's voices costs a subprocess, so it is fetched
  // only while that provider is selected — the same rule the Polly catalogue
  // follows above.
  const systemVoicesQ = useQuery<{ available: boolean; voices: SystemVoice[] }>({ queryKey: ['voiceSystemVoices'], queryFn: () => api.voiceSystemVoices(), staleTime: 3600_000, enabled: voiceQ.data?.provider === 'system' })

  // The served config seeds the editable rows ONCE, in the render that first has
  // it. Setting state during render is React's shape for state derived from a
  // value that just arrived: the in-progress output is discarded and the
  // component re-renders before anything commits, so the commit that first shows
  // the Polly rows already shows the stored profile and region in them. Seeding
  // from an effect instead commits one frame where the rows are on screen and
  // empty, which a user can see and a test can land on.
  const [seeded, setSeeded] = useState(false)
  if (voiceQ.data && !seeded) {
    setSeeded(true)
    setLocalProfile(voiceQ.data.aws_profile || '')
    setLocalRegion(voiceQ.data.region || '')
  }

  // `voice` takes the first fallback entry rather than respelling the VoiceId:
  // one source for the same value, and the id is provider-supplied data that no
  // catalog can localise.
  const voiceCfg = voiceQ.data ?? { enabled: false, provider: 'system', voice: VOICE_OPTIONS_FALLBACK[0].value, engine: 'generative', rate: '100%', autoSpeak: false, aws_profile: '', region: '', system_voice: '' }
  const isPolly = voiceCfg.provider === 'polly'
  const isSystem = voiceCfg.provider === 'system'
  const isRegistered = !isPolly && !isSystem
  const servedProviders = parseSpeechProviders(voiceCfg.providers)
  const providerChoices = speechProviderOptions(servedProviders, PROVIDER_OPTIONS, p =>
    Object.prototype.hasOwnProperty.call(PROVIDER_LABEL_KEY, p) ? i18nT(PROVIDER_LABEL_KEY[p]) : p)
  const providerNotice = speechProviderNotice(servedProviders, voiceCfg.provider)
  // A host with no built-in engine is a real state the user has to act on
  // (install one, or switch provider), so it is surfaced rather than left to a
  // failed synthesis. Only claimed once the probe has actually answered.
  const systemUnavailable = isSystem && systemVoicesQ.isSuccess && !systemVoicesQ.data.available
  // The engine is installed on the Crew's computer, which a teammate cannot reach,
  // so they get the same status without the install command.
  const { notOwner } = useViewerIsNotOwner()
  // A failed probe would otherwise collapse to a picker offering only the OS
  // default, which reads as "this host has one voice" rather than as a failure.
  const systemVoicesFailed = isSystem && systemVoicesQ.isError
  // The list grows from 1 entry to dozens when the probe lands, so opening it
  // early would show a host that appears to have a single voice.
  const systemVoicesLoading = isSystem && systemVoicesQ.isPending
  const systemVoiceOptions = [SYSTEM_VOICE_DEFAULT, ...(systemVoicesQ.data?.voices ?? []).map(v => v.id)]
  const systemVoiceLabels = [
    i18nT('pages.settings.sttSettings.system_default'),
    ...(systemVoicesQ.data?.voices ?? []).map(v => `${v.name} (${v.language})`),
  ]
  // An empty list is what the gateway answers before AWS consent or without the
  // AWS CLI, so it takes the fallback too: an empty picker leaves no voice to pick.
  const listedVoices = (voicesQ.data?.voices ?? []).map(v => ({ value: v.id, label: listedVoiceLabel(v), engines: v.engines ?? ENGINE_OPTIONS }))
  const voiceOptions = listedVoices.length
    ? listedVoices
    : VOICE_OPTIONS_FALLBACK.map(v => ({ ...v, engines: ENGINE_OPTIONS }))
  const selectedVoiceEngines = voiceOptions.find(v => v.value === voiceCfg.voice)?.engines ?? ENGINE_OPTIONS
  // Keep the saved ID selected even when the provider does not list it.
  const isListedVoice = listedVoices.some(v => v.value === voiceCfg.voice)
  // A provider without the unchosen voice speaks with its own default, so it is offered as that.
  const unchosenVoice = listedVoices.some(v => v.value === VOICE_UNCHOSEN)
    ? []
    : [{ value: VOICE_UNCHOSEN, label: i18nT('pages.settings.voicePanel.language_provider_default') }]
  const unlistedVoice = !isListedVoice && voiceCfg.voice && voiceCfg.voice !== VOICE_UNCHOSEN ? voiceCfg.voice : ''
  const registeredVoiceOptions = [
    ...unchosenVoice,
    ...(unlistedVoice ? [{ value: unlistedVoice, label: unlistedVoice }] : []),
    ...listedVoices,
  ]
  // A voice missing from a list that is not whole may still be on offer, so nothing says to replace it.
  const voiceListNote = voicesQ.data?.omitted
    ? i18nT('pages.settings.voicePanel.voice_list_partial')
    : listedVoices.length > 0 && unlistedVoice && i18nT('pages.settings.voicePanel.voice_not_listed', { voice: unlistedVoice })
  // An older gateway serves no list; offering only the default keeps the select
  // from naming a language it cannot save.
  const languageCodes = voiceCfg.language_codes?.length ? voiceCfg.language_codes : [LANGUAGE_PROVIDER_DEFAULT]
  const languageLabels = languageCodes.map(code => code === LANGUAGE_PROVIDER_DEFAULT
    ? i18nT('pages.settings.voicePanel.language_provider_default')
    : languageOptionLabel(code))

  // Controls only render in the voiceQ.isSuccess branch, so gate on the save
  // mutation instead — disables the fields briefly during a save to avoid
  // double-submits.
  const voiceDisabled = saving
  // Re-reading the settings can change the pair, and with it the list.
  const voiceListBusy = saving || voiceQ.isFetching || voicesQ.isFetching
  const setVoice = (patch: Partial<VoiceConfig>) => voiceMut.mutate(patch)
  // A voice the chosen engine cannot speak switches to an engine that can.
  const pickPollyVoice = (v: string) => {
    const engines = voiceOptions.find(o => o.value === v)?.engines ?? ENGINE_OPTIONS
    const patch: Partial<VoiceConfig> = { voice: v }
    if (!engines.includes(voiceCfg.engine)) patch.engine = engines[0]
    setVoice(patch)
  }
  // Every branch below picks from its own list; a registered provider that lists no voices has no choice to offer.
  const registeredPicker = listedVoices.length > 0 && !voicesQ.isError ? {
    value: voiceCfg.voice || VOICE_UNCHOSEN,
    options: registeredVoiceOptions.map(o => o.value),
    labels: registeredVoiceOptions.map(o => o.label),
    // A menu already open stays open while the list is read again.
    pick: (v: string) => { if (!voiceListBusy) setVoice({ voice: v }) },
    disabled: voiceListBusy,
  } : null
  const voicePicker = isPolly ? {
    value: voiceCfg.voice,
    options: voiceOptions.map(o => o.value),
    labels: voiceOptions.map(o => o.label),
    pick: pickPollyVoice,
    disabled: voiceDisabled,
  } : isSystem ? {
    value: voiceCfg.system_voice,
    options: systemVoiceOptions,
    labels: systemVoiceLabels,
    pick: (v: string) => setVoice({ system_voice: v }),
    disabled: voiceDisabled || systemUnavailable || systemVoicesLoading,
  } : registeredPicker

  return (
    <>
      {/* No hand-off: a failed save leaves the profile or region draft in the
          fields so it can be retried. */}
      <ErrorNotice message={saveError} onDismiss={() => setSaveError('')} className="mb-4 animate-rise" />

      <SettingsSection title={i18nT('pages.settings.voicePanel.text_to_speech')}>
        <SettingsCard>
          {voiceQ.isError ? (
            // Load failure: no control is mounted in this branch, so the
            // hand-off is on. Retry stays as a sibling.
            <div className="flex flex-wrap items-center gap-2 mb-2">
              <ErrorNotice variant="inline" message={i18nT('pages.settings.voicePanel.failed_to_load_voice_config')} askAgent />
              <Btn danger disabled={voiceQ.isFetching} onClick={() => voiceQ.refetch()}>{i18nT('pages.settings.voicePanel.retry')}</Btn>
            </div>
          ) : !voiceQ.isSuccess ? (
            <FormSkeleton rows={['toggle', 'field', 'field', 'field', 'field', 'field']} />
          ) : (
            <>
              <SettingsToggle label={i18nT('pages.settings.voicePanel.auto_speak_responses')} checked={voiceCfg.autoSpeak} onChange={v => setVoice({ autoSpeak: v, ...(v ? { enabled: true } : {}) })} disabled={voiceDisabled} />
              <SettingsToggle
                /* no-config-key: voice_reply is saved through /api/voice/config, not the config schema */
                label={i18nT('pages.settings.voicePanel.auto_speak_only_replies_to_dictated_messages')}
                checked={voiceCfg.autoSpeakAfterDictation === true}
                onChange={v => setVoice({ autoSpeakAfterDictation: v })}
                disabled={voiceDisabled || !voiceCfg.autoSpeak}
              />
              <SettingsSelect settingId="voice.provider-2" label={i18nT('pages.settings.voicePanel.provider')} description={isPolly ? i18nT('pages.settings.voicePanel.provider_note') : undefined} value={voiceCfg.provider} options={providerChoices.options} optionLabels={providerChoices.labels} onChange={v => setVoice({ provider: v })} disabled={voiceDisabled} />
              {/* Hand-off on: with a registered provider selected, no Polly
                  field is mounted, and every control left commits on change. */}
              {providerNotice && <SpeechProviderNotice entry={providerNotice} testId="tts-provider-notice" askAgent />}
              {isSystem && (
                <>
                  {systemUnavailable && (
                    /* Not an ErrorNotice: the probe SUCCEEDED and simply
                       reported no engine, so this is status text about
                       something that has not failed. It carries default
                       foreground weight rather than muted, because it is the
                       only thing explaining why both selects below are
                       disabled. The re-check is what makes the instruction
                       actionable — the voices query caches for an hour, so a
                       user who installs espeak-ng would otherwise stare at this
                       line until a full reload. */
                    <div className="flex flex-wrap items-center gap-2 mb-2 text-[13px]" data-testid="system-engine-absent">
                      <span className="flex items-center gap-1.5"><Info size={13} className="lucide-inline" /> {notOwner
                        ? i18nT('pages.settings.voicePanel.no_engine_teammate')
                        : i18nT('pages.settings.voicePanel.this_host_has_no_built_in_speech_engine_install_es')}</span>
                      {/* "Check again", not "Retry": nothing failed here. The engine is
                          absent, so this re-runs detection after the user installs one --
                          the two genuine fetch failures below keep "Retry". */}
                      <Btn disabled={systemVoicesQ.isFetching} onClick={() => systemVoicesQ.refetch()}>{i18nT('pages.settings.voicePanel.recheck')}</Btn>
                    </div>
                  )}
                  {systemVoicesFailed && (
                    <div className="flex flex-wrap items-center gap-2 mb-2">
                      {/* askAgent ON: this branch mounts no editable field —
                          both selects below commit on change, so there is no
                          draft the navigation could destroy. */}
                      <ErrorNotice variant="inline" message={i18nT('pages.settings.voicePanel.could_not_read_the_hosts_voice_list_only_the_operat')} askAgent />
                      {/* Same label as the no-engine branch: both trigger the
                          same one refetch, so one term covers the one act. */}
                      <Btn danger disabled={systemVoicesQ.isFetching} onClick={() => systemVoicesQ.refetch()}>{i18nT('pages.settings.voicePanel.retry')}</Btn>
                    </div>
                  )}
                </>
              )}
              {isPolly && (
                <>
                  <AwsConsentGate
                    service={PROVIDER_POLLY}
                    onConsentChange={() => qc.invalidateQueries({ queryKey: VOICE_LIST_KEY })}
                  />
                  {/* The catalogue read failed and the picker below is showing the
                      offline fallback list, not Polly's. No hand-off: the profile /
                      region inputs further down commit on blur, so a click here
                      mid-edit would drop what is in them. */}
                  {voicesQ.isError && (
                    <ErrorNotice variant="inline" className="mb-2" message={i18nT('pages.settings.voicePanel.voice_catalogue_unavailable')} />
                  )}
                </>
              )}
              {isRegistered && (
                /* Edition providers only: Polly and the built-in engine speak
                   the language of the voice picked below, so a Language select
                   on their branches would be a control that changes nothing. */
                <>
                  <SettingsSelect settingId="voice.language-2" label={i18nT('pages.settings.voicePanel.language')} description={i18nT('pages.settings.voicePanel.language_for_spoken_replies')} value={voiceCfg.language_code ?? LANGUAGE_PROVIDER_DEFAULT} options={languageCodes} optionLabels={languageLabels} onChange={v => setVoice({ language_code: v })} disabled={voiceDisabled} />
                  {voiceListError && (
                    <div className="flex flex-wrap items-center gap-2 mb-2">
                      {/* No hand-off: leaving Voice can discard the unsaved dictation model digest. */}
                      <ErrorNotice variant="inline" message={voiceListError} read />
                      <HiddenWhileWaiting message={voiceListError} read>
                        <Btn disabled={voiceListBusy} onClick={() => { void voiceQ.refetch().then(() => qc.invalidateQueries({ queryKey: VOICE_LIST_KEY })) }}>{i18nT('pages.settings.voicePanel.retry')}</Btn>
                      </HiddenWhileWaiting>
                    </div>
                  )}
                </>
              )}
              {/* One Voice row for every provider: only one shows at a time. */}
              {voicePicker && (
                <SettingsSelect
                  label={i18nT('pages.settings.voicePanel.voice')}
                  value={voicePicker.value}
                  options={voicePicker.options}
                  optionLabels={voicePicker.labels}
                  onChange={voicePicker.pick}
                  disabled={voicePicker.disabled}
                />
              )}
              {isRegistered && voiceListNote && !voicesQ.isFetching && !voicesQ.isError && (
                <div role="status" className="flex items-center gap-1.5 mb-2 text-[13px]" data-testid="voice-list-note">
                  <Info size={13} className="lucide-inline" /> {voiceListNote}
                </div>
              )}
              {isPolly && <SettingsSelect label={i18nT('pages.settings.voicePanel.engine')} value={voiceCfg.engine} options={selectedVoiceEngines} onChange={v => setVoice({ engine: v })} disabled={voiceDisabled} />}
              {!isRegistered && <SettingsSelect label={i18nT('pages.settings.voicePanel.speed')} value={voiceCfg.rate} options={VOICE_RATE_OPTIONS} onChange={v => setVoice({ rate: v })} disabled={voiceDisabled || systemUnavailable} />}
              {isPolly && (
                <>
                  <SettingsInput label={i18nT('pages.settings.voicePanel.aws_profile_polly')} value={localProfile} onChange={setLocalProfile} onBlur={() => setVoice({ aws_profile: localProfile.trim() })} placeholder={i18nT('pages.settings.voicePanel.default')} disabled={voiceDisabled} />
                  <SettingsInput label={i18nT('pages.settings.voicePanel.aws_region_polly')} value={localRegion} onChange={setLocalRegion} onBlur={() => setVoice({ region: localRegion.trim() })} placeholder={i18nT('pages.settings.voicePanel.us_east_1')} disabled={voiceDisabled} />
                </>
              )}
            </>
          )}
        </SettingsCard>
      </SettingsSection>

      <SettingsSection title={i18nT('pages.settings.voicePanel.speech_to_text')}>
        <SttSettings cardIndex={1} />
      </SettingsSection>
      <SettingsLearnMore doc="configuration.md#speech-to-text" />
    </>
  )
}
