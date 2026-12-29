/**
 * The speech-to-text provider vocabulary, and how a refusal to run is rendered.
 *
 * It lives outside the settings page because three surfaces need the same
 * answers: the settings panel names providers in a picker, ChatPage names the
 * configured one when the mic cannot start, and the backend's availability
 * `code` has to become a sentence in both. One table means they cannot disagree
 * about what `local` is called or about what a missing wheel means. The live
 * dictation socket reports its own failures by `code` too, so its vocabulary
 * is here beside the availability one rather than inlined in the hook.
 */
import { fmtBytes, fmtLanguageName, fmtPercent } from '../i18n/format'
import { i18nT } from '../i18n/t'
import { speechProviderRefusal } from './speechProviders'

/** Resident speech recogniser inside the gateway process. The default, every OS. */
export const PROVIDER_LOCAL = 'local'
/** Apple's on-device speech. macOS 26+, nothing to download. */
export const PROVIDER_APPLE = 'apple'
/** AWS Transcribe: off-host and paid, behind the AWS consent gate. */
export const PROVIDER_TRANSCRIBE = 'transcribe'
/** Codex's experimental hosted voice transport, using its own ChatGPT login. */
export const PROVIDER_CODEX = 'codex'
/** Any OpenAI-compatible speech server; its address and key are vault secrets. */
export const PROVIDER_OPENAI_COMPATIBLE = 'openai_compatible'

/**
 * Providers that detect the spoken language themselves, so the Language picker
 * offers `auto`. Mirrors the backend's `stt_provider_detects_language`.
 */
export const AUTO_LANGUAGE_PROVIDERS: readonly string[] = [
  PROVIDER_LOCAL,
  PROVIDER_OPENAI_COMPATIBLE,
]

/**
 * What the picker offers when the backend serves no provider list. `local` and
 * `transcribe` only: `apple` exists on macOS 26+ alone, so advertising it
 * unconditionally would offer a provider that cannot start on most hosts.
 */
export const FALLBACK_PROVIDERS = [PROVIDER_LOCAL, PROVIDER_TRANSCRIBE]

/**
 * Which providers stream partial transcripts, used only while the backend has
 * served no `streaming_providers` capability list. All three of them do, so the
 * honest fallback is all three; the served list stays authoritative the moment
 * it arrives, which is what keeps a newly streaming provider from having its
 * own toggle hidden by this file.
 */
export const FALLBACK_STREAMING_PROVIDERS = [
  PROVIDER_LOCAL,
  PROVIDER_APPLE,
  PROVIDER_TRANSCRIBE,
  PROVIDER_CODEX,
  PROVIDER_OPENAI_COMPATIBLE,
]

/**
 * Which providers identify languages among `transcribe_languages`, used only
 * while the backend has served no `language_identification_providers` list.
 * Of the built-ins only Transcribe does; an edition provider joins through the
 * served list.
 */
export const FALLBACK_LANGUAGE_IDENTIFICATION_PROVIDERS = [PROVIDER_TRANSCRIBE]

/**
 * Providers whose model is a name from the downloadable catalog, so the model
 * picker and its download control apply to them. Apple ships its model with the
 * OS and Transcribe runs the model on AWS, so neither has one to choose.
 *
 * A membership set rather than `provider === PROVIDER_LOCAL`: a second
 * catalog-backed provider joins by adding a row here, and it reads as a
 * capability rather than as the absence of the other two.
 */
export const CATALOG_MODEL_PROVIDERS = [PROVIDER_LOCAL]

/**
 * Catalog KEY for each provider's dropdown label.
 *
 * Keys, not resolved strings: the table is evaluated at module load, so an
 * `i18nT()` call here would freeze the boot language and never re-resolve on a
 * language switch. The lookup happens in `providerLabel()`, which runs during
 * render. Flat `Record` of full literal keys indexed inline at the `i18nT()`
 * call, the only shape `scripts/check-i18n-keys.mjs` resolves statically.
 */
export const PROVIDER_LABEL_KEY: Record<string, string> = {
  local: 'pages.settings.sttSettings.provider_local',
  apple: 'pages.settings.sttSettings.provider_apple',
  transcribe: 'pages.settings.sttSettings.provider_transcribe',
  codex: 'pages.settings.sttSettings.provider_codex',
  openai_compatible: 'pages.settings.sttSettings.provider_openai_compatible',
  // No recogniser; also where the backend lands an unknown stored provider.
  off: 'pages.settings.sttSettings.provider_off',
}

/** Localised dropdown label for a provider id, falling back to the raw id. */
export function providerLabel(provider: string): string {
  // `hasOwnProperty`, not `in`: the id list arrives over the wire, so a backend
  // reporting `toString` would otherwise resolve to an inherited
  // Object.prototype member and hand a function to i18next.
  return Object.prototype.hasOwnProperty.call(PROVIDER_LABEL_KEY, provider)
    ? i18nT(PROVIDER_LABEL_KEY[provider])
    : provider
}

/**
 * Catalog KEY for each machine-readable reason speech-to-text cannot run,
 * as reported by the backend's availability probe.
 *
 * One key per code because the ACTIONS differ: installing an extra, installing a
 * C++ toolchain, upgrading macOS and downloading a model are four unrelated
 * things, and collapsing them into "not installed" is what makes a feature read
 * as broken rather than as unconfigured. Same keys-not-strings reasoning as
 * `PROVIDER_LABEL_KEY`.
 */
export const UNAVAILABLE_CODE_KEY: Record<string, string> = {
  stt_disabled: 'pages.settings.sttSettings.unavailable_disabled',
  stt_provider_off: 'pages.settings.sttSettings.unavailable_provider_off',
  stt_extra_missing: 'pages.settings.sttSettings.unavailable_extra_missing',
  stt_no_wheel_for_platform: 'pages.settings.sttSettings.unavailable_no_wheel',
  stt_import_failed: 'pages.settings.sttSettings.unavailable_import_failed',
  stt_custom_model_unusable: 'pages.settings.sttSettings.unavailable_custom_model',
  stt_unsupported_cpu: 'pages.settings.sttSettings.unavailable_unsupported_cpu',
  stt_load_crashed: 'pages.settings.sttSettings.unavailable_load_crashed',
  stt_native_probe_crashed: 'pages.settings.sttSettings.unavailable_native_probe_crashed',
  stt_model_missing: 'pages.settings.sttSettings.unavailable_model_missing',
  stt_apple_unsupported: 'pages.settings.sttSettings.unavailable_apple_unsupported',
  stt_apple_needs_toolchain: 'pages.settings.sttSettings.unavailable_apple_needs_toolchain',
  stt_codex_missing: 'pages.settings.sttSettings.unavailable_codex_missing',
  stt_codex_extra_missing: 'pages.settings.sttSettings.unavailable_codex_extra',
  stt_codex_login_required: 'pages.settings.sttSettings.unavailable_codex_login',
  stt_codex_voice_unavailable: 'pages.settings.sttSettings.unavailable_codex_voice',
  stt_codex_failed: 'pages.settings.sttSettings.unavailable_codex_failed',
  stt_codex_sandbox_unavailable: 'pages.settings.sttSettings.unavailable_codex_sandbox',
  stt_codex_cli_unresolved: 'pages.settings.sttSettings.unavailable_codex_cli_unresolved',
  stt_openai_not_configured: 'pages.settings.sttSettings.unavailable_openai_not_configured',
  stt_openai_auth_failed: 'pages.settings.sttSettings.unavailable_openai_auth_failed',
  stt_openai_failed: 'pages.settings.sttSettings.unavailable_openai_failed',
}

/**
 * Refusals where the recogniser IS installed but could not be, or would not be, loaded.
 * The Status badge shows "not working" for these, not "not installed".
 */
/**
 * A registered provider's own check said it cannot run now. Nothing is missing
 * from the host, so the Status badge says "unavailable", not "not installed".
 */
export const CODE_PROVIDER_UNAVAILABLE = 'stt_provider_unavailable'

/** The provider is set to Off: nothing is missing, recognition is switched off. */
export const CODE_PROVIDER_OFF = 'stt_provider_off'

export const INSTALLED_BUT_REFUSED_CODES: ReadonlySet<string> = new Set([
  'stt_import_failed',
  'stt_custom_model_unusable',
  'stt_unsupported_cpu',
  'stt_load_crashed',
  'stt_native_probe_crashed',
  'stt_codex_login_required',
  'stt_codex_voice_unavailable',
  'stt_codex_failed',
  'stt_codex_sandbox_unavailable',
  'stt_codex_cli_unresolved',
  'stt_openai_not_configured',
  'stt_openai_auth_failed',
  'stt_openai_failed',
])

/**
 * Localised explanation for an availability refusal.
 *
 * Falls back to the backend's own `detail` for a code this build does not know:
 * an unrecognised reason with a server sentence beside it is still actionable,
 * whereas a generic "unavailable" throws away the only information there was.
 */
export function unavailableMessage(code: string, detail = ''): string {
  return Object.prototype.hasOwnProperty.call(UNAVAILABLE_CODE_KEY, code)
    ? i18nT(UNAVAILABLE_CODE_KEY[code])
    : detail
}

/**
 * Per-code reason for a surface — the chat mic modal — that can only offer an
 * "Open settings" button, never a provider menu, an enable toggle or a download
 * control.
 *
 * The availability catalog is written for Settings → Voice and several of its
 * sentences point "above"/"below" at a control that lives only there:
 * `stt_disabled` ("Switch it on above"), `stt_provider_off` ("Pick another
 * provider from the Provider menu below"), `stt_unsupported_cpu` /
 * `stt_load_crashed` / `stt_native_probe_crashed` ("pick another provider or
 * Off from the Provider menu below") and `stt_model_missing` ("Download it
 * below"). Pointing the modal user
 * at a control that is not on screen is the dead end this surface removes, so:
 *
 *   - a code whose sentence is self-contained (extra missing, no wheel, import
 *     failed, the user's own model file, the Apple codes) renders that sentence unchanged;
 *   - `stt_model_missing` gets a modal-specific sentence — its generic fallback
 *     would wrongly say "provider isn't installed" when only the model is absent —
 *     naming the real cause and pointing at the modal's own Open settings button;
 *   - `stt_provider_off` gets a modal-specific sentence too: its generic
 *     fallback would call the deliberate "Off" choice a missing install;
 *   - everything else returns '' so the caller shows its generic, button-backed
 *     fallback rather than a "below" the modal does not have.
 */
const MODAL_SAFE_UNAVAILABLE_CODES = new Set([
  'stt_extra_missing',
  'stt_no_wheel_for_platform',
  'stt_import_failed',
  'stt_custom_model_unusable',
  'stt_apple_unsupported',
  'stt_apple_needs_toolchain',
  'stt_codex_missing',
  'stt_codex_extra_missing',
  'stt_codex_login_required',
  'stt_codex_voice_unavailable',
  'stt_codex_failed',
  'stt_codex_sandbox_unavailable',
  'stt_codex_cli_unresolved',
  'stt_openai_not_configured',
  'stt_openai_auth_failed',
  'stt_openai_failed',
])

export function modalUnavailableMessage(code: string): string {
  if (code === 'stt_model_missing') {
    return i18nT('components.voiceDisabledModal.model_not_downloaded_open_settings')
  }
  if (code === CODE_PROVIDER_OFF) {
    return i18nT('components.voiceDisabledModal.provider_off_open_settings')
  }
  return MODAL_SAFE_UNAVAILABLE_CODES.has(code) ? unavailableMessage(code) : ''
}

/**
 * Catalog KEY for each machine-readable reason a live dictation STREAM failed.
 *
 * The `error` frame's `code` is the contract and its `message` is advisory English,
 * so a surface that renders the message shows English in a 12-language UI. These are
 * the codes only the streaming path can produce, plus `stt_model_missing`, which
 * reaches the socket too and needs different words there: the settings panel's
 * version says "Download it below", and below the composer there is no "below".
 *
 * `stt_consent_required` is the AWS consent gate refusing a Transcribe stream, with
 * the gateway's refusal reason as its advisory English `message`. It is re-checked
 * live on every stream, so an expired credential on an already-confirmed profile
 * lands here too, not only a first use — which is why the notice points to the
 * settings page rather than describing a one-time confirmation.
 *
 * Keys, not resolved strings, for the same reason as `PROVIDER_LABEL_KEY` — the
 * table is evaluated at module load, so an `i18nT()` here would freeze the boot
 * language.
 */
export const STREAM_ERROR_CODE_KEY: Record<string, string> = {
  stt_decode_failed: 'lib.sttProviders.stream_error_decode_failed',
  stt_session_failed: 'lib.sttProviders.stream_error_session_failed',
  stt_aws_access_denied: 'lib.sttProviders.stream_error_aws_access_denied',
  stt_max_duration_exceeded: 'lib.sttProviders.stream_error_max_duration',
  stt_model_missing: 'lib.sttProviders.stream_error_model_missing',
  stt_consent_required: 'lib.sttProviders.stream_error_consent_required',
  // Amazon Transcribe refused the chosen custom vocabulary. Retrying cannot help,
  // so the sentence names the setting that can.
  stt_transcribe_vocabulary_rejected: 'lib.sttProviders.stream_error_vocabulary_rejected',
  // Mixed languages are picked but the gateway's amazon-transcribe package predates
  // the parameters they need. Upgrading it, or picking one language, is the fix.
  stt_transcribe_sdk_outdated: 'lib.sttProviders.stream_error_sdk_outdated',
  // The desktop agent panel's duplex voice provider (`lib/duplexVoice.ts`).
  duplex_failed: 'desktopAgent.panel.live_voice_failed',
}

/**
 * The language part of a locale code: `vi` for `vi-VN`, `ckb` for `ckb-IQ`.
 *
 * Amazon Transcribe identifies at most one dialect per language in a stream, so
 * this is the identity the mixed-language picker keeps unique.
 */
export function localeLanguage(code: string): string {
  return code.split('-', 1)[0]
}

/**
 * A locale code as a picker option: the language's name in the app language for
 * the reader, then the code, which is what tells two dialects apart. Shared by
 * the Speech-to-Text and Text-to-Speech Language pickers.
 */
export function languageOptionLabel(code: string): string {
  return i18nT('pages.settings.sttSettings.language_option', {
    name: fmtLanguageName(localeLanguage(code)),
    code,
  })
}

/**
 * The mixed-language candidates after one option is ticked or unticked.
 *
 * Ticking a second dialect of a language replaces the first rather than joining
 * it, because a stream may carry only one dialect per language (`en-US` beside
 * `en-GB` fails it). The order is the order of ticking, which is also the order
 * the backend stores and sends.
 */
export function nextTranscribeLanguages(
  current: readonly string[],
  code: string,
  selected: boolean,
): string[] {
  const others = current.filter(c => c !== code)
  if (!selected) return others
  return [...others.filter(c => localeLanguage(c) !== localeLanguage(code)), code]
}

/**
 * Localised text for a streaming `error` frame, or `''` when nothing is known.
 *
 * Three tiers, narrowest first: a stream-specific key, then the availability
 * vocabulary (a missing extra, no wheel, an import failure and the Apple codes all
 * travel through the socket unchanged, and their remedy is the same sentence the
 * settings panel already shows), then the server's own `detail`. An unrecognised
 * code with a server sentence beside it is still actionable; the caller supplies
 * the generic last resort when even that is empty.
 *
 * A registered provider that cannot run now says its own reason, and `account` is
 * what it asks the person to sign in to (`speechProviderRefusal`).
 */
export function streamErrorMessage(code: string, detail = '', account = ''): string {
  if (code === CODE_PROVIDER_UNAVAILABLE) return speechProviderRefusal(detail, account)
  return Object.prototype.hasOwnProperty.call(STREAM_ERROR_CODE_KEY, code)
    ? i18nT(STREAM_ERROR_CODE_KEY[code])
    : unavailableMessage(code, detail)
}

/**
 * Localised "downloading the audio decoder, N% (x of y)" line.
 *
 * A separate key from the model transfer's, not a shared "downloading {{what}}"
 * with a substituted noun: a sentence assembled from a translated fragment
 * inflects wrongly in most of the twelve languages, and these two transfers can
 * be in flight at the same time — so each bar has to name what it is.
 */
export function decoderDownloadLabel(download: { done: number; total: number }): string {
  return i18nT('lib.sttProviders.downloading_decoder', {
    done: fmtBytes(download.done),
    total: fmtBytes(download.total),
    pct: fmtPercent(downloadRatio(download), { maximumFractionDigits: 0 }),
  })
}

/**
 * The prompt handed to an agent session when the decoder fetch has failed.
 *
 * A catalog value, not a template built here, because the whole thing is text the
 * user reads in the composer before they press send — so it is translated like any
 * other copy, and a reader who works in Japanese is not asked to approve a
 * paragraph of English. The variables are the four facts the agent cannot
 * otherwise obtain from the page: the machine-readable failure `code`, the
 * backend's own `detail`, and the GATEWAY's OS and architecture (which are not the
 * browser's — the dashboard may be open against a remote host).
 *
 * `detail` can be empty when a failure carried only a code, and an empty
 * interpolation would read as a dangling dash; the code alone is substituted then.
 */
export function decoderRepairPrompt(failure: {
  code: string
  detail: string
  os: string
  arch: string
}): string {
  return i18nT('pages.settings.sttSettings.decoder_agent_prompt', {
    code: failure.code || i18nT('pages.settings.sttSettings.decoder_failure_unknown'),
    detail: failure.detail || i18nT('pages.settings.sttSettings.decoder_failure_unknown'),
    os: failure.os,
    arch: failure.arch,
  })
}

/**
 * Fraction of a model transfer that has arrived, in [0, 1].
 *
 * A zero `total` means the transfer has been announced but its size has not been
 * reported yet, so this answers 0 rather than dividing by it. One owner for that
 * guard, because the settings panel draws a progress bar from the same number the
 * label below renders as a percentage.
 */
export function downloadRatio(download: { done: number; total: number }): number {
  return download.total > 0 ? download.done / download.total : 0
}

/**
 * What the recogniser is doing while a session waits for it.
 *
 * Two stages reach the user, and they need different sentences: a weight transfer
 * has bytes to report, and loading those weights into memory has none. The stage
 * is carried explicitly because a zero `total` cannot tell them apart — an
 * announced transfer whose size is not known yet also reads as zero.
 */
export interface SttModelProgress {
  done: number
  total: number
  /** Omitted means a byte transfer, which is what the settings panel polls. */
  stage?: 'downloading' | 'preparing'
}

/**
 * Localised line for the model a session is waiting on: "downloading, N% (x of
 * y)" while the weights arrive, "loading" while they are read into memory.
 *
 * Here rather than in either surface that shows it: the recording chrome and the
 * settings panel both report the SAME work, and two keys for one event is how
 * they end up describing it differently in ten languages. Absolute bytes as well
 * as a percentage, because a percentage alone hides how much is left on a slow
 * link, and this transfer runs from 78 MB to 1.6 GB.
 */
export function downloadLabel(download: SttModelProgress): string {
  if (download.stage === 'preparing') return i18nT('lib.sttProviders.loading_speech_model')
  return i18nT('lib.sttProviders.downloading_speech_model', {
    done: fmtBytes(download.done),
    total: fmtBytes(download.total),
    pct: fmtPercent(downloadRatio(download), { maximumFractionDigits: 0 }),
  })
}
