import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api } from '../../api/client'
import { ApiError, apiErrorCode, isNotFoundError } from '../../api/apiError'
import type {
  DecisionsLocalModel,
  DecisionsLocalRuntimeData,
  DecisionsModelEntry,
  DecisionsProviderData,
  DecisionsRuntimeStatus,
  DecisionsSageMakerTarget,
  DecisionsSageMakerTestResult,
} from '../../api/client/decisions'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn, Input } from '../../components/ui'
import { fmtPercent, fmtUnit } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { reportForError } from '../../utils/errorReport'
import { useKiroSignInOfferedQuery } from '../developer/useKiroSignInOffered'
import { useOpenKiroSignIn } from '../developer/useOpenKiroSignIn'
import { DecisionsHostedKeyField } from './DecisionsHostedKeyField'
import {
  DECISIONS_PROVIDER_QUERY_KEY,
  DECISIONS_RUNTIME_QUERY_KEY,
  PRESET_HOSTED,
  PRESET_NONE,
  RUNTIME_BUSY,
  allModelsRefused,
  isRefusedHostedDefault,
  isRefusedSageMaker,
  providerPermitted,
  savedEntryNotAnswering,
  refreshDecisionsReads,
  stillSendingSentence,
} from './decisionsProviderQuery'

/** Preset id for the hosted provider; the gateway's `local_models.PRESET_JEV`. */
export const PRESET_JEV = PRESET_HOSTED
/** The picker's id for a SageMaker endpoint; the gateway's `PRESET_SAGEMAKER`. */
export const PRESET_SAGEMAKER = 'sagemaker'
/** What the SageMaker option asks to install when the gateway has no boto3. */
/** The settings-search anchor of the hosted provider's entry: the registry id of its
 *  API key, which lives in that entry (`settingsManual.ts` points the id here). */
const HOSTED_ENTRY_SETTING_ID = 'developer.jev-api-key'
const BOTO3_INSTALL = 'pip install "boto3>=1.34,<2"'
const EMPTY_SAGEMAKER: DecisionsSageMakerTarget = { endpoint_name: '', region: '', profile: '' }

const sameSageMaker = (a: DecisionsSageMakerTarget, b: DecisionsSageMakerTarget | null | undefined) =>
  !!b && a.endpoint_name === b.endpoint_name && a.region === b.region && a.profile === b.profile

/** The field a refused SageMaker body names (`endpoint_name`, `region`, `profile`), or `''`. */
function refusedField(e: unknown): string {
  if (!(e instanceof ApiError)) return ''
  try {
    const field = (JSON.parse(e.body) as { field?: unknown }).field
    return typeof field === 'string' ? field : ''
  } catch {
    return ''
  }
}

/**
 * The sentence for a refused SageMaker save or test, from the gateway's code and
 * field, or `null` when the refusal is not about the SageMaker fields.
 */
function sageMakerRefusal(e: unknown): string | null {
  const code = apiErrorCode(e)
  if (code === 'decisions_provider_sagemaker_unknown_profile') {
    return i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_unknown_profile')
  }
  if (code === 'decisions_provider_sagemaker_unavailable') {
    return i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_boto3_missing', { command: BOTO3_INSTALL })
  }
  if (code !== 'decisions_provider_sagemaker_invalid') return null
  const field = refusedField(e)
  if (field === 'region') return i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_invalid_region')
  if (field === 'profile') return i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_invalid_profile')
  return i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_invalid_name')
}

/** The sentence for a connection test that ran and got no answer, by the gateway's fixed word. */
function testFailure(error: string): string {
  switch (error) {
    case 'credentials':
      return i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_test_credentials')
    case 'not_found':
      return i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_test_not_found')
    case 'timeout':
      return i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_test_timeout')
    case 'throttled':
      return i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_test_throttled')
    case 'unavailable':
      return i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_test_unavailable')
    case 'model_error':
      return i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_test_model_error')
    case 'protocol':
      return i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_test_protocol')
    default:
      return i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_test_failed')
  }
}

/**
 * The three fields that name a SageMaker endpoint, and the connection test.
 *
 * The card sends the parts, never an address: the gateway checks each one and
 * builds the `sagemaker://` address itself.
 */
function SageMakerFields({
  value,
  onChange,
  disabled,
  available,
  notSending,
}: {
  value: DecisionsSageMakerTarget
  onChange: (next: DecisionsSageMakerTarget) => void
  disabled: boolean
  available: boolean
  /** The saved endpoint is shown and has no consent yet, so nothing reaches it. */
  notSending: boolean
}) {
  const baseId = useId()
  const testMut = useMutation<DecisionsSageMakerTestResult, unknown, DecisionsSageMakerTarget>({
    mutationFn: target => api.testDecisionsSageMaker(target),
  })
  // A result describes the fields it was run with; editing them retires it.
  const edit = (patch: Partial<DecisionsSageMakerTarget>) => {
    testMut.reset()
    onChange({ ...value, ...patch })
  }
  const complete = value.endpoint_name.trim() !== '' && value.region.trim() !== ''
  const field = (key: keyof DecisionsSageMakerTarget, label: string, placeholder: string) => (
    <label htmlFor={`${baseId}-${key}`} className="flex flex-col gap-0.5 text-[12px] text-text">
      {label}
      <Input
        id={`${baseId}-${key}`}
        type="text"
        autoComplete="off"
        spellCheck={false}
        className="font-mono text-[12px]"
        placeholder={placeholder}
        value={value[key]}
        disabled={disabled || !available}
        onChange={e => edit({ [key]: e.target.value.trim() })}
      />
    </label>
  )
  const result = testMut.data
  return (
    <div className="flex flex-col gap-1.5 rounded-md border border-border bg-bg-accent px-2.5 py-1.5">
      {!available && (
        <p className="text-[12px] text-warn m-0" role="status">
          {i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_boto3_missing', { command: BOTO3_INSTALL })}
        </p>
      )}
      {/* The switch and the screenshot toggle are named by their own labels, so the
          line points at exactly what the reader sees on this card. */}
      {notSending && (
        <p className="text-[12px] text-warn m-0" role="status">
          {i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_not_sending', {
            switch: i18nT('pages.developer.featurePreviewsTab.decisions'),
            screenshots: i18nT('pages.developer.featurePreviewsTab.decisions_browser_images'),
            point: i18nT('pages.developer.featurePreviewsTab.decisions_point_browser_step'),
          })}
        </p>
      )}
      {field('endpoint_name', i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_name'), 'my-endpoint')}
      {field('region', i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_region'), 'us-west-2')}
      {/* No placeholder: a greyed "default" reads as a value already set. */}
      {field('profile', i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_profile'), '')}
      <p className="text-[12px] text-muted m-0">
        {i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_profile_hint')}
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Btn disabled={disabled || !available || !complete || testMut.isPending} onClick={() => testMut.mutate(value)}>
          {testMut.isPending
            ? i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_testing')
            : i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_test')}
        </Btn>
        {result?.ok && (
          <span className="text-[12px] text-accent" role="status">
            {i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_test_ok', {
              latency: fmtUnit(result.latency_ms / 1000, 'second', { maximumFractionDigits: 1 }),
            })}
          </span>
        )}
      </div>
      {result && !result.ok && (
        // The gateway's own fixed text goes below the translated reason: it names the
        // AWS error code, and it never quotes the request or a credential.
        // No hand-off: the typed SageMaker fields are an unsaved draft, and asking
        // the agent unmounts the card.
        <ErrorNotice
          variant="block"
          title={result.message ? testFailure(result.error) : undefined}
          message={result.message || testFailure(result.error)}
          messagePlacement="below"
          messageClassName="font-mono text-[11px] break-words"
        />
      )}
      {/* No hand-off, for the same unsaved draft as the notice above. */}
      {testMut.isError && (
        <ErrorNotice
          variant="inline"
          message={
            sageMakerRefusal(testMut.error) ??
            i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_test_request_failed')
          }
        />
      )}
    </div>
  )
}

// The gateway reports memory in GiB after firmware and kernel reserve, so a 24 GB
// machine reads about 23.5; the nominal threshold is met within this slack.
const RAM_REPORT_SLACK_GB = 1.5
/** How often the card re-reads the runtime while a model is being prepared. */
export const RUNTIME_POLL_MS = 2000

export { DECISIONS_PROVIDER_QUERY_KEY, PRESET_NONE }

const gigabytes = (bytes: number) => fmtUnit(bytes / 1e9, 'gigabyte', { maximumFractionDigits: 1 })

/**
 * The preset recommended for a machine with `totalGb` of memory: the first local
 * preset, in the gateway's order, whose threshold the machine meets, else the hosted
 * provider. An unknown size recommends the hosted provider, because suggesting a
 * model the machine cannot hold is worse than suggesting nothing local.
 */
export function recommendedPreset(presets: DecisionsLocalModel[], totalGb: number | null | undefined): string {
  if (typeof totalGb !== 'number' || !Number.isFinite(totalGb) || totalGb <= 0) return PRESET_JEV
  return presets.find(p => totalGb + RAM_REPORT_SLACK_GB >= p.recommended_total_ram_gb)?.id ?? PRESET_JEV
}

/** What the gateway is doing with the model it runs: progress, ready, or why it stopped. */
function RuntimeStatus({
  status,
  onRetry,
  retryDisabled,
  consentOn,
  refused = false,
}: {
  status: DecisionsRuntimeStatus
  onRetry: () => void
  retryDisabled: boolean
  consentOn: boolean
  /** The administrator's policy refuses this model: say so instead of giving steps. */
  refused?: boolean
}) {
  // While a refused model is prepared, the note says why it will not answer, not when.
  const preparingNote = refused
    ? i18nT('pages.developer.featurePreviewsTab.decisions_configured_blocked')
    : i18nT('pages.developer.featurePreviewsTab.decisions_runtime_preparing_note')
  if (status.state === 'downloading') {
    const total = Math.max(status.bytes_total, 1)
    return (
      <div className="flex flex-col gap-1">
        <p className="text-[12px] text-text m-0">
          {i18nT('pages.developer.featurePreviewsTab.decisions_runtime_downloading', {
            done: gigabytes(status.bytes_done),
            total: gigabytes(status.bytes_total),
          })}
        </p>
        <progress
          className="w-full h-1.5 accent-[var(--accent)]"
          max={total}
          value={Math.min(status.bytes_done, total)}
          aria-label={i18nT('pages.developer.featurePreviewsTab.decisions_runtime_downloading_label')}
        />
        <p className="text-[12px] text-muted m-0">{preparingNote}</p>
      </div>
    )
  }
  if (status.state === 'installing') {
    return (
      <div className="flex flex-col gap-1" role="status">
        <p className="text-[12px] text-text m-0">
          {i18nT('pages.developer.featurePreviewsTab.decisions_runtime_installing')}
        </p>
        <p className="text-[12px] text-muted m-0">{preparingNote}</p>
      </div>
    )
  }
  if (status.state === 'starting') {
    return (
      <p className="text-[12px] text-text m-0" role="status">
        {i18nT('pages.developer.featurePreviewsTab.decisions_runtime_starting')}
      </p>
    )
  }
  if (status.state === 'running') {
    return (
      // Running is not answering: the server is up, but nothing reaches it while the
      // main switch is off, and the line must not read as if it were in use.
      <p className={`text-[12px] m-0 ${consentOn ? 'text-accent' : 'text-muted'}`} role="status">
        {consentOn
          ? i18nT('pages.developer.featurePreviewsTab.decisions_runtime_running')
          : i18nT('pages.developer.featurePreviewsTab.decisions_runtime_running_off')}
      </p>
    )
  }
  if (status.state === 'error') {
    return (
      <div className="flex flex-col gap-1">
        {/* Nothing to lose here -- the card holds no draft -- so the hand-off is
            offered, and the runtime's own reason (the server log's tail) is the
            message it carries, so the agent sees why the model would not start. */}
        <ErrorNotice
          variant="block"
          askAgent
          title={i18nT('pages.developer.featurePreviewsTab.decisions_runtime_error')}
          message={status.error || i18nT('pages.developer.featurePreviewsTab.decisions_runtime_error')}
          messagePlacement="below"
          messageClassName="max-h-40 overflow-auto whitespace-pre-wrap break-words font-mono text-[11px]"
        />
        <div>
          <Btn disabled={retryDisabled} onClick={onRetry}>
            {i18nT('pages.developer.featurePreviewsTab.decisions_runtime_retry')}
          </Btn>
        </div>
      </div>
    )
  }
  return null
}

/** The gateway's refusal of a pick of an edition entry that is not available now. */
const CODE_ENTRY_UNAVAILABLE = 'decisions_provider_entry_unavailable'

/**
 * The one step an edition's entry offers while it is not available. Only a sign-in
 * step is defined, and it means the Kiro account: the button opens Settings > Kiro
 * account. It signs nothing in and picks nothing by itself, and the reader comes
 * back to Decisions on their own. A component of its own so its hooks run only when
 * one is drawn.
 */
function EntryAction({ label, disabled }: { label: string; disabled: boolean }) {
  const openSignIn = useOpenKiroSignIn()
  // The one action kind means "sign in to the Kiro account". A build that offers no
  // Kiro sign-in has no page for the button to open, so none is drawn there; nor
  // while the build's answer has not arrived. The entry's reason line still shows.
  // A read that failed is said in the button's place, so the reason does not point
  // at a button that is not there.
  const { offered, error } = useKiroSignInOfferedQuery()
  if (offered === undefined && error) {
    return (
      // No hand-off: an unsaved key may be typed in the hosted provider's entry, and
      // asking the agent unmounts this card with it.
      <ErrorNotice
        variant="inline"
        title={i18nT('components.kiroSignInNotice.config_unavailable')}
        message={i18nT('components.kiroSignInNotice.config_unavailable_detail')}
        report={reportForError(error)}
        messagePlacement="below"
        testId="decisions-entry-action-error"
      />
    )
  }
  if (offered !== true) return null
  return (
    <div>
      <Btn disabled={disabled} onClick={() => openSignIn()}>
        {label}
      </Btn>
    </div>
  )
}

/**
 * Which decision model answers: the hosted provider, a model on this machine, the
 * owner's own SageMaker endpoint, or a model an edition added.
 *
 * An edition's entry (`data.entries`) is drawn from the gateway's rows, with the
 * edition's own name, description and "what is sent where" line, above the built-in
 * models or after them as the entry asks. One that is not available now is drawn
 * with its reason and its one action and cannot be chosen; the gateway refuses the
 * write as well. One still saved while it is not available is marked as saved and
 * not available, with the button that clears it.
 *
 * Each local preset states, in the reader's terms, how close it comes to the
 * reference model, what memory it needs and how slow it is, and the card marks the
 * one this machine's memory suits. Choosing one writes a preset id -- never an address or a port --
 * through the owner-only provider route, which builds the loopback URL itself and
 * then downloads, installs and runs the model; the card follows that progress.
 * A SageMaker endpoint is written as its name, region and profile, from which the
 * same route builds the `sagemaker://` address.
 *
 * Every option the administrator's policy does not allow (`providerPermitted`: its
 * row, its host and its own entry in the `providers` allow list) is drawn, greyed,
 * with the administrator's wording, and cannot be chosen; "No model" never is. The
 * hosted provider's API key is part of that provider's own entry: choosing the entry
 * opens it (`DecisionsHostedKeyField`), and nothing outside the entry names it. A
 * settings-search hit on the key lands on that entry and highlights it; the reader
 * opens it by choosing it.
 */
export function DecisionsProviderPicker({
  frozen: frozenByCard,
  cardReadFailed = false,
  consentOn = true,
}: {
  frozen: boolean
  /** Whether consent stands for the configured endpoint: a model only answers while it does. */
  consentOn?: boolean
  /** The card already shows its own read-failure notice: one failure, one notice. */
  cardReadFailed?: boolean
}) {
  const qc = useQueryClient()
  const headingId = useId()
  const providerQ = useQuery<DecisionsProviderData>({
    queryKey: DECISIONS_PROVIDER_QUERY_KEY,
    queryFn: () => api.getDecisionsProvider(),
    retry: false,
    // An edition entry's row shows what its check said at the last read, and the read
    // is what runs the check. While an edition registers an entry (the read carries
    // `entries`), the picker therefore reads again each time it mounts, so an owner who
    // followed an entry's sign-in action and came back sees what the check says now.
    // An empty list counts too: an entry whose check failed or said "hidden" has no
    // row, and only a new read can bring it back. With no `entries` field (no edition
    // entry, or an older gateway) the cached read stands.
    refetchOnMount: query => (Array.isArray(query.state.data?.entries) ? 'always' : true),
  })
  // A read runs each entry's check, and an answer can set or lift the stop that the
  // consent read reports (`permits`, `withdrawn`). So when a read that carries
  // `entries` lands while the picker is mounted, the consent is read again: the card
  // would otherwise keep a withdrawal that the check just lifted, until a reload.
  const entriesReadAt = Array.isArray(providerQ.data?.entries) ? providerQ.dataUpdatedAt : 0
  const consentAskedAt = useRef(entriesReadAt)
  useEffect(() => {
    if (entriesReadAt === consentAskedAt.current) return
    consentAskedAt.current = entriesReadAt
    void qc.invalidateQueries({ queryKey: ['decisionsConsent'] })
  }, [entriesReadAt, qc])
  // Progress comes from the audit-free status route, every two seconds while the
  // gateway prepares a model and not at all once it settles. Armed by the provider
  // read, so nothing is polled on a gateway that is not preparing anything.
  const providerBusy = RUNTIME_BUSY.has(providerQ.data?.runtime?.state ?? '')
  const runtimeQ = useQuery<DecisionsLocalRuntimeData>({
    queryKey: DECISIONS_RUNTIME_QUERY_KEY,
    queryFn: () => api.getDecisionsLocalRuntime(),
    enabled: providerBusy,
    retry: false,
    // A malformed answer reads as settled, which stops the poll rather than throwing.
    // A failed poll keeps polling: retry is off, so stopping here would freeze the
    // progress until the card remounts.
    refetchInterval: q =>
      q.state.status === 'error' || RUNTIME_BUSY.has(q.state.data?.runtime?.state ?? '') ? RUNTIME_POLL_MS : false,
  })
  // A local preset that reaches running can turn the consent read's point rows
  // active, so ask again once for each busy-to-running transition.
  const polledRuntimeState = runtimeQ.data?.runtime?.state ?? ''
  const polledRuntimeKey =
    polledRuntimeState === 'running' ? `${runtimeQ.data?.runtime?.preset ?? ''}:${polledRuntimeState}` : null
  const consentAskedRunning = useRef(polledRuntimeKey)
  useEffect(() => {
    if (RUNTIME_BUSY.has(polledRuntimeState)) {
      consentAskedRunning.current = null
      return
    }
    if (polledRuntimeKey === null || polledRuntimeKey === consentAskedRunning.current) return
    consentAskedRunning.current = polledRuntimeKey
    void qc.invalidateQueries({ queryKey: ['decisionsConsent'] })
  }, [polledRuntimeKey, polledRuntimeState, qc])
  // Total memory only: a server holds its weights resident, so what the machine
  // HAS decides whether a model fits, not what happens to be free this minute.
  // `null`, not `undefined`, for "no figure": react-query refuses an undefined result.
  const memQ = useQuery<number | null>({
    queryKey: ['decisionsHostMemory'],
    queryFn: () => api.system().then(d => (typeof d.mem_total_gb === 'number' ? d.mem_total_gb : null)),
    staleTime: 5 * 60_000,
  })
  const [selected, setSelected] = useState<string | null>(null)
  // Whether the key field has been drawn: once it has, it stays MOUNTED (hidden while
  // another model is picked), so a typed, unsaved key survives a look at the others.
  const [hostedKeyMounted, setHostedKeyMounted] = useState(false)
  // The SageMaker fields as typed; null until edited, which shows the configured ones.
  const [smDraft, setSmDraft] = useState<DecisionsSageMakerTarget | null>(null)
  const saveMut = useMutation({
    mutationFn: (choice: { preset: string; sagemaker?: DecisionsSageMakerTarget }) =>
      choice.sagemaker ? api.saveDecisionsSageMaker(choice.sagemaker) : api.saveDecisionsProvider(choice.preset),
    onSuccess: () => {
      setSelected(null)
      setSmDraft(null)
    },
    // The endpoint moved, so the consent row's "sent to" line and the config read
    // both change with it.
    onSettled: () => refreshDecisionsReads(qc),
  })
  const removeMut = useMutation({
    mutationFn: (id: string) => api.removeDecisionsLocalModel(id),
    onSettled: () => qc.invalidateQueries({ queryKey: DECISIONS_PROVIDER_QUERY_KEY }),
  })

  const data = providerQ.data
  // An older gateway has no provider route: that 404 is an answer, not a failure,
  // and the card's own pointer already says where the address is set, so nothing
  // is drawn. Any other failed read says so, with the hand-off -- there is no draft
  // to lose before the list has loaded.
  // A failed RE-read keeps the last answer on screen (react-query keeps the data),
  // so nothing the reader typed is unmounted -- the hosted key field above all --
  // while every write is held until a read succeeds again.
  const providerStale = providerQ.isError && providerQ.data !== undefined
  const frozen = frozenByCard || providerStale
  if (providerQ.isError && !providerStale) {
    return isNotFoundError(providerQ.error) || cardReadFailed ? null : (
      <ErrorNotice
        variant="inline"
        askAgent
        message={i18nT('pages.developer.featurePreviewsTab.decisions_provider_unavailable')}
      />
    )
  }
  if (!data) return null

  // The administrator's policy decides which options may be chosen, per model; an
  // older gateway reports none of it, which is the permissive answer it always had.
  // A refused option is SHOWN, greyed and saying so, never hidden: a model that
  // silently vanished would read as one this build does not ship.
  const blockedId = (id: string) => !providerPermitted(data, id)
  // The models an edition added; none on a gateway without one, or an older gateway.
  const entries: DecisionsModelEntry[] = Array.isArray(data.entries) ? data.entries : []
  const entryOf = (id: string) => entries.find(e => e.id === id)
  // On a host whose glibc is older than the presets' torch needs, the gateway starts
  // no local model, so each preset is drawn not available, with that floor.
  const hostGlibc = data.host_glibc ?? null
  const hostRefused = (id: string) => hostGlibc !== null && data.presets.some(p => p.id === id)
  // An entry that is listed but not available now cannot be chosen either: the gateway
  // refuses the write, so its row is locked the way a refused model's is.
  const unavailableId = (id: string) => entryOf(id)?.available === false || hostRefused(id)
  const lockedId = (id: string) => blockedId(id) || unavailableId(id)
  // An older gateway reports no SageMaker fields and would refuse the body.
  const sageMakerOffered = typeof data.sagemaker_available === 'boolean'
  const hiddenId = (id: string) => id === PRESET_SAGEMAKER && !sageMakerOffered
  const sageMakerAvailable = data.sagemaker_available === true
  const smValue = smDraft ?? data.sagemaker ?? EMPTY_SAGEMAKER
  // The polled status is newer than the provider read while that read still shows
  // the model being prepared. Once a fresh provider read has settled, its own
  // runtime is current and the last poll -- kept by react-query -- is not.
  const polled = runtimeQ.data
  // A failed poll keeps react-query's last answer; that figure is no longer live.
  const pollFailed = providerBusy && runtimeQ.isError
  const live =
    providerBusy && !pollFailed && polled && typeof polled.runtime === 'object' && Array.isArray(polled.installed) ? polled : undefined
  const presets = live ? data.presets.map(p => ({ ...p, installed: live.installed.includes(p.id) })) : data.presets
  const totalGb = memQ.data
  const recommended = recommendedPreset(presets.filter(p => !lockedId(p.id)), totalGb)
  // A refused model still saved in the settings: the gateway reports `active: "none"`
  // for it, but "No model" is not what is saved, so no option is chosen; the saved one
  // is marked as saved and refused instead (`drawnChosen` for what is drawn).
  const refusedDefault = isRefusedHostedDefault(data)
  const savedRefusedId = refusedDefault
    ? (savedEntryNotAnswering(data) ?? (isRefusedSageMaker(data) ? PRESET_SAGEMAKER : PRESET_JEV))
    : null
  // The saved model is an edition's entry the policy allows: it is not available now,
  // which is not the administrator's doing, so it gets its own words.
  const savedUnavailable = savedRefusedId !== null && entryOf(savedRefusedId) !== undefined && !blockedId(savedRefusedId)
  const configuredChoice =
    data.active === 'custom' || hiddenId(data.active) || refusedDefault ? '' : data.active
  const chosen = selected ?? configuredChoice
  // Which option is DRAWN selected. An entry saved and not available now is still the
  // owner's own pick, so its option stays drawn selected until another is picked; an
  // empty list under a switch that reads on said nothing about what was picked. It is
  // drawing only: `chosen` stays empty, so nothing is offered to write. A model the
  // administrator refuses is not drawn so, as before.
  const drawnChosen = (id: string) =>
    chosen === id || (selected === null && savedUnavailable && id === savedRefusedId)
  // The hosted provider's key field: shown while that entry is chosen, and never for a
  // provider the policy refuses.
  const hostedKeyShown = chosen === PRESET_JEV && !blockedId(PRESET_JEV)
  if (hostedKeyShown && !hostedKeyMounted) setHostedKeyMounted(true)
  const chosenPreset = presets.find(p => p.id === chosen)
  const runtime = live?.runtime ?? data.runtime
  // The runtime's report applies only to the preset it is running.
  const chosenRuntime =
    runtime && chosenPreset && runtime.preset === chosenPreset.id && runtime.state !== 'idle' ? runtime : undefined
  const sageMakerChosen = chosen === PRESET_SAGEMAKER
  // Another endpoint while one is in use is a change too, not only another option.
  // A refused hosted default is reported as "No model" while the config still names
  // it, so choosing "No model" over it is a change that has to be written.
  const needsSave =
    chosen !== '' &&
    (chosen !== data.active ||
      (chosen === PRESET_NONE && refusedDefault) ||
      (sageMakerChosen && !sameSageMaker(smValue, data.sagemaker)))
  const sageMakerReady = !sageMakerChosen || (sageMakerAvailable && smValue.endpoint_name !== '' && smValue.region !== '')
  const canSave = needsSave && sageMakerReady && !frozen && !saveMut.isPending && !lockedId(chosen)
  const save = () => saveMut.mutate(sageMakerChosen ? { preset: chosen, sagemaker: smValue } : { preset: chosen })
  // Weights whose environment never built are removable too: nothing else frees them.
  const removable = presets.filter(
    p => (p.installed || p.downloaded === true) && p.id !== data.active && p.id !== runtime?.preset,
  )
  // Every option the picker offers is refused; "No model" is then the only choice.
  const allBlocked = allModelsRefused({ ...data, presets })
  // The button names the model it would switch to, so a pending pick under another
  // option's "In use" badge cannot be mistaken for the one in use.
  const useLabel =
    chosen === PRESET_NONE
      ? i18nT('pages.developer.featurePreviewsTab.decisions_provider_use_none')
      : i18nT('pages.developer.featurePreviewsTab.decisions_provider_use_named', {
          name:
            chosen === PRESET_JEV
              ? i18nT('pages.developer.featurePreviewsTab.decisions_provider_jev')
              : chosen === PRESET_SAGEMAKER
                ? i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker')
                : (entryOf(chosen)?.label ?? presets.find(p => p.id === chosen)?.name ?? chosen),
        })

  // A preset that just failed to start here is not one to recommend for this machine.
  const failedHere = (id: string) => runtime?.preset === id && runtime.state === 'error'
  // Memory decides only between local models; the hosted provider is the fallback, not a fit.
  const recommendedBadge = (id: string) =>
    id === recommended && id !== PRESET_JEV && typeof totalGb === 'number' && !failedHere(id) ? (
      <span className="rounded bg-accent/15 px-1.5 text-[11px] text-accent">
        {i18nT('pages.developer.featurePreviewsTab.decisions_provider_recommended', {
          memory: fmtUnit(totalGb, 'gigabyte', { maximumFractionDigits: 0 }),
        })}
      </span>
    ) : null
  // "In use" means answering: a local preset earns it only once its server runs,
  // and until then the status block below says what is happening instead.
  // A refused model still saved is marked as saved and refused rather than in use, and
  // "No model" is not what is in use there either: nothing is.
  // The refused model still saved, and nothing picked over it yet: inside that model's
  // entry, the sentence saying it is saved and refused and the button that clears it
  // (writes `none`), labelled for exactly that. A pick of another option takes over
  // with the usual button at the foot of the picker.
  const stillSending = stillSendingSentence(data)
  const clearSaved = (id: string, name: string) =>
    savedRefusedId === id ? (
      <div className="flex flex-col gap-1" data-testid="decisions-saved-refused">
        <p className="text-[12px] text-warn m-0">
          {i18nT(
            savedUnavailable
              ? 'pages.developer.featurePreviewsTab.decisions_entry_saved_unavailable'
              : 'pages.developer.featurePreviewsTab.decisions_hosted_refused',
            { name },
          )}
        </p>
        {stillSending && (
          <p className="text-[12px] text-warn m-0" data-testid="decisions-still-sending">
            {stillSending}
          </p>
        )}
        {selected === null && (
          <div>
            <Btn
              disabled={frozen || saveMut.isPending}
              onClick={() => saveMut.mutate({ preset: PRESET_NONE })}
            >
              {i18nT('pages.developer.featurePreviewsTab.decisions_provider_clear_saved')}
            </Btn>
          </div>
        )}
      </div>
    ) : null
  const answering = (id: string) =>
    (id === PRESET_NONE && !refusedDefault) ||
    (consentOn &&
      (id === PRESET_JEV ||
        id === PRESET_SAGEMAKER ||
        entryOf(id) !== undefined ||
        (runtime?.preset === id && runtime.state === 'running')))
  const activeBadge = (id: string) =>
    id === savedRefusedId ? (
      <span className="rounded bg-bg px-1.5 text-[11px] text-warn border border-border">
        {i18nT(
          savedUnavailable
            ? 'pages.developer.featurePreviewsTab.decisions_provider_saved_unavailable'
            : 'pages.developer.featurePreviewsTab.decisions_provider_saved_refused',
        )}
      </span>
    ) : id === data.active && answering(id) ? (
      <span className="rounded bg-bg px-1.5 text-[11px] text-muted border border-border">
        {i18nT('pages.developer.featurePreviewsTab.decisions_provider_active')}
      </span>
    ) : null

  const option = (id: string, name: string, details: ReactNode) => (
    <label
      key={id}
      data-provider-entry={id}
      data-provider-blocked={blockedId(id) ? 'true' : undefined}
      data-provider-unavailable={unavailableId(id) ? 'true' : undefined}
      className={`flex items-start gap-2 rounded-md border px-2.5 py-1.5 ${
        lockedId(id) ? 'cursor-not-allowed' : 'cursor-pointer'
      } ${drawnChosen(id) ? 'border-accent bg-bg' : 'border-border bg-bg'}`}
    >
      <input
        type="radio"
        name={headingId}
        aria-label={name}
        className="mt-1"
        checked={drawnChosen(id)}
        disabled={frozen || saveMut.isPending || (lockedId(id) && chosen !== id)}
        onChange={() => setSelected(id)}
      />
      <span className="flex flex-col gap-0.5 min-w-0">
        {/* A refused model's name and figures fade; the line saying why does not, so
            the reason keeps its full contrast. */}
        <span className={`flex flex-col gap-0.5 min-w-0 ${lockedId(id) ? 'opacity-60' : ''}`}>
          <span className="flex flex-wrap items-center gap-1.5 text-[12px] font-medium text-text">
            {name}
            {activeBadge(id)}
            {recommendedBadge(id)}
          </span>
          {details}
        </span>
        {blockedId(id) && (
          <span className="text-[12px] text-warn">
            {i18nT('pages.developer.featurePreviewsTab.decisions_provider_blocked')}
          </span>
        )}
        {/* An option that is not available now: the glibc floor for a preset, else an
            edition entry's own reason, as given. The administrator's line above wins
            when both hold. */}
        {!blockedId(id) && unavailableId(id) && (
          <span className="text-[12px] text-warn" data-testid="decisions-entry-reason">
            {hostGlibc !== null && hostRefused(id)
              ? i18nT('pages.developer.featurePreviewsTab.decisions_provider_glibc_too_old', {
                  required: hostGlibc.required,
                  found: hostGlibc.found,
                })
              : entryOf(id)?.reason || i18nT('pages.developer.featurePreviewsTab.decisions_entry_unavailable')}
          </span>
        )}
      </span>
    </label>
  )

  // One edition entry: its option, its one action while it is not available, and the
  // line and button that clear it when it is the saved model and nothing is sent to it.
  const entryOption = (e: DecisionsModelEntry) => (
    <div key={e.id} className="flex flex-col gap-1.5" data-testid={`decisions-provider-edition-entry-${e.id}`}>
      {option(
        e.id,
        e.label,
        <>
          <span className="text-[12px] text-muted">{e.description}</span>
          {/* What is sent and where, in the entry's words: body weight, like the egress
              note beside the switch, because it is what the reader agrees to. */}
          <span className="text-[12px] text-text">{e.consent_text}</span>
        </>,
      )}
      {!blockedId(e.id) && !e.available && e.action?.kind === 'login' && (
        <EntryAction label={e.action.label} disabled={frozen} />
      )}
      {clearSaved(e.id, e.label)}
    </div>
  )

  return (
    <div className="flex flex-col gap-1.5" role="radiogroup" aria-labelledby={headingId}>
      <p id={headingId} className="text-[12px] font-medium text-text m-0">
        {i18nT('pages.developer.featurePreviewsTab.decisions_provider_label')}
      </p>
      <p className="text-[12px] text-muted m-0">{i18nT('pages.developer.featurePreviewsTab.decisions_provider_desc')}</p>
      {/* No hand-off: an unsaved key may be typed in the hosted provider's entry, and
          asking the agent unmounts this card with it. */}
      {providerStale && !cardReadFailed && (
        <ErrorNotice
          variant="inline"
          message={i18nT('pages.developer.featurePreviewsTab.decisions_provider_unavailable')}
        />
      )}
      {/* Without the memory figure no preset can be marked recommended; say so
          rather than let the badge silently vanish. The picker itself still works. */}
      {memQ.isError && !cardReadFailed && (
        <ErrorNotice
          variant="inline"
          askAgent
          message={i18nT('pages.developer.featurePreviewsTab.decisions_provider_memory_unavailable')}
        />
      )}
      {/* Every option is refused: one plain sentence above them, so a list of greyed
          rows is never the only way to read it. */}
      {allBlocked && (
        <p className="text-[12px] text-warn m-0" role="status" data-testid="decisions-all-models-blocked">
          {i18nT('pages.developer.featurePreviewsTab.decisions_all_models_blocked')}
        </p>
      )}
      {entries.filter(e => e.position === 'first').map(entryOption)}
      {/* The hosted provider's ENTRY: its option, the line saying a configured hosted
          default is refused, and its API key. The only place its name is drawn, and
          the anchor a settings-search hit on the key lands on (`settingsManual.ts`):
          the reader opens the entry, and so the key, by choosing it. Flashed in the
          neutral style, so the highlight is not read as a selection. */}
      <div
        className="flex flex-col gap-1.5"
        data-testid="decisions-provider-hosted-entry"
        data-setting-id={HOSTED_ENTRY_SETTING_ID}
        data-setting-flash="neutral"
      >
        {option(
          PRESET_JEV,
          i18nT('pages.developer.featurePreviewsTab.decisions_provider_jev'),
          <span className="text-[12px] text-muted">
            {i18nT('pages.developer.featurePreviewsTab.decisions_provider_jev_detail')}
          </span>,
        )}
        {clearSaved(PRESET_JEV, i18nT('pages.developer.featurePreviewsTab.decisions_provider_jev'))}
        {/* Mounted once drawn and kept mounted (hidden) whatever the policy or the
            next read says, so a typed, unsaved key is never discarded by a refresh. */}
        {hostedKeyMounted && (
          <div hidden={!hostedKeyShown}>
            <DecisionsHostedKeyField disabled={frozen} saveDisabled={blockedId(PRESET_JEV)} />
          </div>
        )}
      </div>
      {presets.map(p =>
        option(
          p.id,
          p.name,
          <>
            <span className="text-[12px] text-text">
              {i18nT('pages.developer.featurePreviewsTab.decisions_provider_quality', {
                percent: fmtPercent(p.jev_relative_pct / 100, { maximumFractionDigits: 0 }),
                hard: fmtPercent(p.hard_relative_pct / 100, { maximumFractionDigits: 0 }),
              })}
            </span>
            <span className="text-[12px] text-muted">
              {i18nT('pages.developer.featurePreviewsTab.decisions_provider_memory', {
                peak: fmtUnit(p.peak_ram_gb, 'gigabyte', { maximumFractionDigits: 0 }),
                total: fmtUnit(p.recommended_total_ram_gb, 'gigabyte', { maximumFractionDigits: 0 }),
              })}
            </span>
            <span className="text-[12px] text-muted">
              {i18nT('pages.developer.featurePreviewsTab.decisions_provider_speed', {
                p50: fmtUnit(p.p50_secs, 'second', { maximumFractionDigits: 1 }),
                p95: fmtUnit(p.p95_secs, 'second', { maximumFractionDigits: 1 }),
              })}
            </span>
          </>,
        ),
      )}
      {sageMakerOffered &&
        option(
          PRESET_SAGEMAKER,
          i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker'),
          <span className="text-[12px] text-muted">
            {i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker_detail')}
          </span>,
        )}
      {clearSaved(PRESET_SAGEMAKER, i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker'))}
      {sageMakerOffered && sageMakerChosen && (
        <SageMakerFields
          value={smValue}
          onChange={setSmDraft}
          disabled={frozen || saveMut.isPending || blockedId(PRESET_SAGEMAKER)}
          available={sageMakerAvailable}
          // Only once saved, and only while the fields still show that saved
          // endpoint: an unsaved draft is not "this endpoint" yet. Not where the administrator
          // refuses it: the step the line gives, turning the switch on, is held there.
          notSending={!consentOn && !blockedId(PRESET_SAGEMAKER) && data.active === PRESET_SAGEMAKER && sameSageMaker(smValue, data.sagemaker)}
        />
      )}
      {entries.filter(e => e.position !== 'first').map(entryOption)}
      {option(
        PRESET_NONE,
        i18nT('pages.developer.featurePreviewsTab.decisions_provider_none'),
        <span className="text-[12px] text-muted">
          {i18nT('pages.developer.featurePreviewsTab.decisions_provider_none_detail')}
        </span>,
      )}
      {chosenPreset && (
        <div className="flex flex-col gap-1 rounded-md border border-border bg-bg-accent px-2.5 py-1.5">
          {pollFailed && (
            <ErrorNotice
              variant="inline"
              askAgent
              message={i18nT('pages.developer.featurePreviewsTab.decisions_runtime_poll_unavailable')}
            />
          )}
          {chosenRuntime ? (
            <RuntimeStatus
              status={chosenRuntime}
              onRetry={() => saveMut.mutate({ preset: chosenPreset.id })}
              retryDisabled={frozen || saveMut.isPending || lockedId(chosenPreset.id)}
              consentOn={consentOn}
              refused={blockedId(chosenPreset.id)}
            />
          ) : (
            <p className="text-[12px] text-muted m-0" data-testid="decisions-preset-note">
              {/* A refused model gets the administrator's answer and a preset this host
                  cannot install its glibc floor, not steps they cannot take; "press the
                  button below" only while that button is drawn. */}
              {blockedId(chosenPreset.id)
                ? i18nT('pages.developer.featurePreviewsTab.decisions_configured_blocked')
                : hostGlibc !== null && hostRefused(chosenPreset.id)
                  ? i18nT('pages.developer.featurePreviewsTab.decisions_provider_glibc_too_old', {
                      required: hostGlibc.required,
                      found: hostGlibc.found,
                    })
                  : !chosenPreset.installed
                    ? i18nT('pages.developer.featurePreviewsTab.decisions_provider_download_note', {
                        size: gigabytes(chosenPreset.download_bytes),
                      })
                    : needsSave
                      ? i18nT('pages.developer.featurePreviewsTab.decisions_provider_ready')
                      : i18nT('pages.developer.featurePreviewsTab.decisions_provider_downloaded')}
            </p>
          )}
          {/* What running it costs the rest of the machine, before and while it runs. */}
          <p className="text-[12px] text-text m-0">
            {i18nT('pages.developer.featurePreviewsTab.decisions_provider_memory_cost', {
              name: chosenPreset.name,
              peak: fmtUnit(chosenPreset.peak_ram_gb, 'gigabyte', { maximumFractionDigits: 0 }),
            })}
          </p>
        </div>
      )}
      <p className="text-[11px] text-muted m-0">{i18nT('pages.developer.featurePreviewsTab.decisions_provider_measured')}</p>
      {needsSave && (
        <div className="flex flex-col gap-1">
          {/* The picked option is not live yet; say what keeps answering meanwhile.
              Over a refused configured model nothing answers, so there is nothing to say. */}
          {!refusedDefault && (
            <p className="text-[12px] text-muted m-0">
              {i18nT('pages.developer.featurePreviewsTab.decisions_provider_pending')}
            </p>
          )}
          <div>
            <Btn disabled={!canSave} onClick={save}>
              {useLabel}
            </Btn>
          </div>
        </div>
      )}
      {/* No hand-off: a failed save leaves the reader's unsaved pick on the card, and
          asking the agent unmounts it. A refused SageMaker field says which one. */}
      {saveMut.isError && (
        <ErrorNotice
          variant="inline"
          message={
            sageMakerRefusal(saveMut.error) ??
            // The gateway asked an edition's entry again at the write and it is not
            // available now; the re-read that follows redraws the entry that way.
            (apiErrorCode(saveMut.error) === CODE_ENTRY_UNAVAILABLE
              ? i18nT('pages.developer.featurePreviewsTab.decisions_entry_unavailable')
              : i18nT('pages.developer.featurePreviewsTab.decisions_provider_save_failed'))
          }
        />
      )}
      {removable.map(p => (
        <div key={p.id}>
          <Btn disabled={frozen || removeMut.isPending} onClick={() => removeMut.mutate(p.id)}>
            {i18nT('pages.developer.featurePreviewsTab.decisions_provider_remove', {
              name: p.name,
              size: gigabytes(p.download_bytes),
            })}
          </Btn>
        </div>
      ))}
      {removeMut.isError && (
        <ErrorNotice
          variant="inline"
          askAgent
          message={i18nT('pages.developer.featurePreviewsTab.decisions_provider_remove_failed')}
        />
      )}
    </div>
  )
}
