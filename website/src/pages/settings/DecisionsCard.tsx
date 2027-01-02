import { useOwnerOnlyAction } from '../../hooks/sharedCrew/useOwnerOnlyAction'
import { OwnerOnlyNotice } from '../../components/OwnerOnly'
import { useEffect, useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { Trans } from 'react-i18next'
import { resolveLegacyHighlightId } from '../../hooks/useSettingHighlight'
import { AlertTriangle, CircleDot, ShieldOff } from 'lucide-react'

import { api } from '../../api/client'
import { apiErrorCode, isNotFoundError } from '../../api/apiError'
import ErrorNotice from '../../components/ErrorNotice'
import { SettingsLink } from '../../components/SettingsLink'
import { Suspense, lazy } from 'react'
import { SettingsCard, SettingsToggle, SettingsInput } from '../../components/settings'
import { useAvailableModelsQuery } from '../../hooks/useAvailableModels'
import { SUB_AGENT_TASKS_SETTING_ID, WATCHING_LOOP_SETTING_ID } from '../../components/commandPalette/settingsSearchCore'
import {
  DECISIONS_BROWSER_STEP_POINT,
  DECISIONS_BUCKET_PATH,
  DECISIONS_COMPACTION_POINT,
  DECISIONS_LANE_LLM,
  DECISIONS_MEMORY_POINT,
  DECISIONS_MODEL_POINT,
  DECISIONS_MODEL_ROUTE_PATH,
  DECISIONS_NUDGE_WAKE_MODEL_PATH,
  DECISIONS_NUDGE_WAKE_POINT,
  DECISIONS_NUDGE_WAKE_PROVIDER_PATH,
  judgeLaneNote,
  POINT_ACTIVE,
  POINT_FAILURES,
  POINT_NEEDS_SCOPE,
  POINT_REFUSED,
  POINT_TOO_SLOW,
  addressWithoutSecrets,
  browserEgressLine,
  readDecisions,
  readModelRoute,
  readModelRouteDerive,
  readNudgeWake,
  type BrowserEgressLine,
  type DecisionPointRow,
} from './decisionsPreview'
import { fmtPercent } from '../../i18n/format'
import {
  DECISIONS_PROVIDER_QUERY_KEY,
  DECISIONS_RUNTIME_QUERY_KEY,
  PRESET_NONE,
  allModelsRefused,
  chosenModel,
  configuredModelRefused,
  currentRuntime,
  decisionsHold,
  isRefusedHostedDefault,
  notServing,
  refreshDecisionsReads,
  sentToEntryLabel,
  stillSendingSentence,
  type DecisionsHold,
} from './decisionsProviderQuery'
import { i18nT } from '../../i18n/t'
import { fetchDashboardConfig } from '../../api/dashboardConfigQuery'

/**
 * One point's own settings, on a lazy boundary.
 *
 * The CARD is mounted synchronously by `FeaturePreviewsSection`, so a settings
 * search deep link finds its rows as soon as the tab opens rather than once the
 * card's chunk arrives. Only this panel rides a boundary, and it can: nothing it
 * draws is in the settings registry, since every control in it takes its label
 * from a map keyed by the SERVER's id.
 *
 * The fallback reserves height rather than collapsing to nothing, so opening a row
 * does not make the list jump while the chunk arrives, and it is `aria-hidden`
 * because an empty box is not a thing to announce -- the panel's own heading is.
 */
const DecisionsPointPanel = lazy(async () => ({
  default: (await import('./DecisionsPointPanel')).DecisionsPointPanel,
}))

/**
 * The decision-model picker, on the same kind of boundary: none of its controls is
 * in the settings registry, so search never probes for it.
 */
const DecisionsProviderPicker = lazy(async () => ({
  default: (await import('./DecisionsProviderPicker')).DecisionsProviderPicker,
}))

/**
 * Decision models: Settings › Developer › Feature Previews.
 *
 * ## Why it is a list and a detail
 *
 * This card used to be one column of prose: a switch, four paragraphs about what
 * leaves the machine, a second switch, an address, and one read-only row naming the
 * single thing a decision model decided. Every point that shipped afterwards had to
 * land in the same column, so the card grew into a wall in which the reader's actual
 * question ("what does the decision model decide for me, and is that one on") was
 * the hardest thing to find.
 *
 * So it takes the shape `AgentBackendTab` already uses for the same problem: the
 * POINTS are a list, one row each, and the panel beside it belongs to whichever row
 * is highlighted. Exactly one panel is ever rendered. A row carries the plain-words
 * name, one line of what it decides, and a status chip; everything a reader might
 * change about that point lives in its own panel, so the card is scannable at the
 * top level and complete one level down.
 *
 * Highlighting a row changes the panel and nothing else — no row is a switch. That
 * separation is what lets a point that is NOT running still get a row, which is the
 * state a reader most needs to be able to read about.
 *
 * ## Where the list comes from, and why not from here
 *
 * `GET /api/decisions/consent` projects one row per point the GATEWAY ships, from
 * the seam's own registry (`decisions/gate.py`). This file holds a LABEL per id and
 * no array of ids, exactly as `AgentBackendTab` holds a label per capability: a
 * build that ships another point lights up a row with no edit here, and a point this
 * build has no label for renders under its own identifier rather than vanishing. An
 * array written here would be a second registry, and the two would diverge silently
 * — the failure that makes a card claim a decision the gate will never make.
 *
 * `status` is the SERVER's verdict for the same reason `permits` is. It is the
 * EFFECTIVE answer, never a switch position: `off` covers every reason nothing is
 * sent, and `needs_scope` is its own value because the fix for it is a switch on the
 * point's own panel, not the main switch the reader already turned on.
 *
 * NO NUMBER rides a row, and that is a gap rather than a decision about layout: this
 * gateway keeps a decision LOG (`decisions/log.py`) but ships no reader for it, so
 * there is no agree rate and no turn count to print. Counting rows here would mean
 * adding a log aggregator, which is a mechanism this card does not get to invent.
 * The row is designed with the space for it.
 *
 * ## The global block, and why its switch is not inside the disclosure
 *
 * Above the list sits what the whole seam shares: the main consent switch, where
 * decisions are sent, the sampling share and the prior-conversation budget. The last
 * two are behind a disclosure that is CLOSED by default, because a reader opening
 * this card is asking about points and not about a char budget. A credential is not
 * shared: the hosted provider's API key lives in that provider's own entry of the
 * picker (`DecisionsHostedKeyField.tsx`), the one model it is sent to.
 *
 * The SWITCH is not, and neither is the sentence saying what leaves the machine.
 * Consent to send conversation text off the machine is the one fact on this card a
 * reader must meet without looking for it, and `AgentBackendTab` states the rule this
 * follows: a fact behind a closed disclosure is a fact they do not see. So the
 * disclosure holds the settings and never the consent.
 *
 * ## What each value is written to, which is three different places
 *
 * - **Consent and its scopes** — the keystone `decisions_consent.json`, through
 *   `/api/decisions/consent`. Not a config path: `config.json` is writable by an
 *   auto-approved agent shell, so a switch there could be flipped by a
 *   prompt-injected agent (see `decisionsPreview.ts`).
 * - **The hosted provider's credential**: the dashboard SECRETS VAULT, written from
 *   that provider's entry in the picker (`DecisionsHostedKeyField.tsx`).
 * - **Everything else** — `config.json`, through the config PATCH the settings page
 *   already uses. Those values grant nothing on their own: they can only narrow what
 *   consent allows, or name a model the provider must already advertise.
 *
 * A per-point SCOPE switch omits `enabled` deliberately (`api.saveDecisionsScope`).
 * A scope is not a review of an address, so it must not restate consent to one; the
 * gateway preserves the recorded switch for an absent field and refuses the write
 * unless consent is already in force for the address config names.
 *
 * ## Governance: a plain notice, never a silently greyed switch
 *
 * `capabilities.decisions` is the administrator's ceiling, resolved server-side and
 * reported as `decisions_enabled` on `GET /api/dashboard/config`. A ceiling that
 * turns decision models off gets the card's name and one plain sentence saying the
 * administrator turned them off, and no control: a ceiling is not a state the user
 * can act on, but it is one they must be able to read. Only a definite `false`
 * draws it; an absent answer (an older gateway, a read still in flight) draws no
 * card, since neither is a basis for offering an egress switch. The per-model allow
 * list is the picker's to show: each model the administrator does not allow is
 * drawn greyed with that wording. A FAILED read is not a withdrawal and must not be
 * silent: the card fades and says the read failed, because nothing has been denied
 * and the reader can retry.
 */

/** DOM ids, so each control and panel can name what describes it. */
const GLOBAL_PANEL_ID = 'decisions-global-panel'
const POINT_PANEL_ID = 'decisions-point-panel'
const EGRESS_NOTE_ID = 'decisions-egress-note'
const MOVED_NOTE_ID = 'decisions-endpoint-moved-note'
const BACKEND_NOTE_ID = 'decisions-backend-note'
const BUCKET_INPUT_ID = 'decisions-bucket-slider'
/**
 * The registry entries that live INSIDE the shared block's disclosure.
 *
 * Settings search highlights a control and then strips the `highlight` param, so a
 * target behind a closed <details> is a link that reports success and shows nothing,
 * with no way to retry. These open it. Resolved through the same legacy-id rewrite
 * the highlight hook applies, so a bookmark saved against an older label still lands.
 */
const DISCLOSED_SETTING_IDS = new Set([
  'developer.earlier-conversation-one-decision-may-carry-in-characters',
])

/**
 * Controls drawn only in one point's panel, each to the point whose panel draws it,
 * keyed as links name them: the judge point's two selects by config key (Settings
 * search) and by search id (All settings), and the consent switches the settings
 * registry lists by search id. A link to any of them opens that point's panel.
 */
const SETTING_TARGET_POINT: ReadonlyMap<string, string> = new Map([
  [`key:${DECISIONS_NUDGE_WAKE_PROVIDER_PATH}`, DECISIONS_NUDGE_WAKE_POINT],
  [`key:${DECISIONS_NUDGE_WAKE_MODEL_PATH}`, DECISIONS_NUDGE_WAKE_POINT],
  ['developer.which-judge-answers', DECISIONS_NUDGE_WAKE_POINT],
  ['developer.model-for-the-small-model-judge', DECISIONS_NUDGE_WAKE_POINT],
  [SUB_AGENT_TASKS_SETTING_ID, DECISIONS_MODEL_POINT],
  [
    'developer.also-send-the-conversation-and-tool-call-inputs-so-jev-can-score-compaction',
    DECISIONS_COMPACTION_POINT,
  ],
  [
    'developer.also-send-snippets-of-recalled-memories-so-jev-can-drop-the-ones-that-do-not-help',
    DECISIONS_MEMORY_POINT,
  ],
  ['developer.also-send-screenshots-of-the-agent-s-browser-tab', DECISIONS_BROWSER_STEP_POINT],
  [WATCHING_LOOP_SETTING_ID, DECISIONS_NUDGE_WAKE_POINT],
])

/** The one notice any failed write on this card renders into. */
const SAVE_ERROR_TESTID = 'decisions-save-error'

/** A point id is dotted; a DOM id may not be, so one spelling of the swap. */
const domSafe = (id: string) => id.replace(/[^a-zA-Z0-9]+/g, '-')
const pointRowId = (id: string) => `decisions-point-row-${domSafe(id)}`
/** Statuses that ask something of the reader. */
const WARNS: readonly string[] = [POINT_NEEDS_SCOPE, POINT_TOO_SLOW, ...POINT_FAILURES]
const pointStatusId = (id: string) => `decisions-point-status-${domSafe(id)}`

export function DecisionsCard() {
  const qc = useQueryClient()
  // Whether settings search is pointing at a control inside the shared block. Read
  // here rather than in an effect: the disclosure has to be open on the FIRST paint,
  // because the highlight hook finds the row inside a closed one and rings it unseen.
  const [searchParams] = useSearchParams()
  const highlightTarget = searchParams.get('highlight')
  const disclosureTargeted =
    highlightTarget !== null &&
    DISCLOSED_SETTING_IDS.has(resolveLegacyHighlightId(highlightTarget))
  // `capabilities.decisions`, resolved server-side and reported by the endpoint the
  // dashboard already fetches. FAIL CLOSED on `=== true`: an absent field is an
  // older gateway or a read that has not landed, and neither is permission to offer
  // an egress switch.
  const dashCfgQ = useQuery<{ decisions_enabled?: boolean }>({
    queryKey: ['dashboardConfig'],
    queryFn: fetchDashboardConfig,
    staleTime: 30_000,
  })
  const governancePermits = dashCfgQ.data?.decisions_enabled === true
  // Whether the controls have been drawn once (see the withheld state below).
  const [controlsDrawn, setControlsDrawn] = useState(false)
  const configQ = useQuery({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig() })
  const consentQ = useQuery({
    queryKey: ['decisionsConsent'],
    queryFn: () => api.getDecisionsConsent(),
    // A 404 is the answer "this gateway predates the keystone", not a transient
    // failure worth retrying: the card renders it as the update notice.
    retry: false,
  })
  const view = readDecisions(consentQ.data, configQ.data)
  // Shared with the picker through the query key: the card reads it only to decide
  // whether the hand-edited-address pointer applies.
  const providerQ = useQuery({
    queryKey: DECISIONS_PROVIDER_QUERY_KEY,
    queryFn: () => api.getDecisionsProvider(),
    retry: false,
  })
  // Two reads can land one after the other when the address changes in another window. The
  // switch authorizes the consent answer's address, so what the provider answer says counts
  // here only while it is about that one.
  const provider =
    providerQ.data !== undefined && (providerQ.data.configured_endpoint ?? '').trim() === view.configuredEndpoint.trim()
      ? providerQ.data
      : undefined
  // The picker's poll, from cache: it runs only while a model is being prepared.
  const runtimeQ = useQuery({
    queryKey: DECISIONS_RUNTIME_QUERY_KEY, queryFn: () => api.getDecisionsLocalRuntime(), enabled: false,
  })
  const runtime = provider && currentRuntime(provider, runtimeQ.isError ? undefined : runtimeQ.data)
  const hold = decisionsHold(view, provider, runtime)
  const modelsQ = useAvailableModelsQuery()

  /* ── Which row the panel belongs to ──────────────────────────────────────── */
  // Not seeded from the rows: they arrive after first render, so a seed would pin
  // the highlight to a guess. `null` resolves to the first row below, and the
  // derived value cannot outlive a row the gateway stopped shipping.
  const [highlighted, setHighlighted] = useState<string | null>(null)
  const targetedPoint =
    highlightTarget !== null ? SETTING_TARGET_POINT.get(highlightTarget) : undefined
  useEffect(() => {
    if (targetedPoint) setHighlighted(targetedPoint)
  }, [targetedPoint])
  const rows = view.points
  const ids = rows.map(r => r.id)
  const shown = highlighted !== null && ids.includes(highlighted) ? highlighted : (ids[0] ?? '')
  const shownRow = rows.find(r => r.id === shown)

  /* ── Reads that feed the panels ──────────────────────────────────────────── */
  const modelRoute = readModelRoute(configQ.data)
  // Whether a sub-agent start is routed at all, which decides whether the switch that
  // consents to sending its task is drawn.
  const modelRouteDerive = readModelRouteDerive(configQ.data)
  // The judge point's own two values, read on the same terms as the tier map above.
  const nudgeWake = readNudgeWake(configQ.data)
  // INHERIT first, then every advertised id the judge pin's save takes: the backend
  // marks the others `judgePinnable: false`, ids the decision gate would scrub. Only a
  // live answer lists them: the list this browser saved, shown before the first answer
  // and after a failed one, may come from a build that did not mark it. `auto` is
  // dropped because the empty option already means inherit and two words for it would
  // read as two behaviours. A stored pin the list leaves out is kept so a reader can
  // switch off it.
  const judgeRows = modelsQ.isSuccess && !modelsQ.isDegraded ? modelsQ.data : []
  const judgeModelOptions = [
    '',
    ...judgeRows.filter(m => m.name !== 'auto' && m.judgePinnable !== false).map(m => m.name),
  ]
  if (nudgeWake.llmModel && !judgeModelOptions.includes(nudgeWake.llmModel)) {
    judgeModelOptions.splice(1, 0, nudgeWake.llmModel)
  }
  // The reviewed CEILING, off the keystone the switch writes. `config.json` carries
  // what the seam asks for and an agent may raise it; this is the number the gate
  // clamps to, so it is the one a reader may act on and the one the box edits.
  const historyBudget = view.historyBudget

  /* ── Drafts: the fields that commit on blur or a button, not on a keystroke ── */
  /** The typed ceiling, with the address shown when the typing began: it is granted for that one. */
  const [budgetDraft, setBudgetDraft] = useState<{ text: string; endpoint: string } | null>(null)
  // The slider's own position while a drag is in flight. Without it the thumb reads
  // the SAVED share on every tick, so it snaps back to where it started until each
  // refetch lands and the drag stutters -- and every tick in between is a config
  // write. The draft holds the position and one write goes out on release.
  const [bucketDraft, setBucketDraft] = useState<number | null>(null)

  /* ── Writes ──────────────────────────────────────────────────────────────── */
  // The address on screen travels with the click, in the variables: a write that waits, as
  // one does offline, runs the function of a later render. So consent binds to what the owner
  // reviewed; the gateway refuses (409) if config moved it meanwhile and the refetch
  // then shows the new address. No `tool_args`: the route preserves a recorded scope
  // for an absent field, so flipping this switch keeps whatever the owner chose about
  // tool arguments.
  const consentMut = useMutation({
    mutationFn: ({ value, endpoint }: { value: boolean; endpoint: string }) => api.saveDecisionsConsent(value, endpoint),
    // RETURNED, not just started: react-query holds a mutation pending only while
    // `onSettled` has an unresolved promise outstanding, and without the return the
    // switch re-enabled while `checked` still read the pre-flip value.
    onSettled: () => refreshDecisionsReads(qc),
  })
  // A point's own egress scope, with `enabled` OMITTED: see the file comment.
  const scopeMut = useMutation({
    mutationFn: ({ scope, value, endpoint }: { scope: string; value: boolean; endpoint: string }) =>
      api.saveDecisionsScope(scope, value, endpoint),
    onSettled: () => refreshDecisionsReads(qc),
  })
  const saveScope = (scope: string, value: boolean) => scopeMut.mutate({ scope, value, endpoint: view.configuredEndpoint })
  const configMut = useMutation({
    mutationFn: ({ path, value }: { path: string; value: unknown }) =>
      api.patchConfig(path, value),
    onSettled: () => refreshDecisionsReads(qc),
  })
  // The prior-conversation ceiling, on the keystone beside the switch. `enabled` is
  // omitted for the reason a scope omits it: raising a ceiling is not a review of an
  // address, so the gateway preserves the recorded switch and endpoint and refuses
  // the write unless consent already stands for the address config names.
  const budgetMut = useMutation({
    mutationFn: ({ chars, endpoint }: { chars: number; endpoint: string }) => api.saveDecisionsHistoryBudget(chars, endpoint),
    onSettled: () => refreshDecisionsReads(qc),
  })
  // One write per gesture, and none at all when the drag ended where it started.
  const commitBucket = () => {
    const next = bucketDraft
    setBucketDraft(null)
    if (next === null || next === bucket) return
    configMut.mutate({ path: DECISIONS_BUCKET_PATH, value: next })
  }

  /* ── States the card has to tell apart ───────────────────────────────────── */
  // "Old gateway" and "could not read the settings" are different facts and must not
  // share a sentence: the first is fixed by updating, the second by retrying.
  const backendMissing = consentQ.isError && isNotFoundError(consentQ.error)
  // The hosted provider's key field reads the vault index itself and says so when
  // that read fails, so the index is not one of this card's reads.
  // The reads the SWITCH ITSELF stands on: the keystone it writes, the address that
  // write is bound to, and the governance answer. A failure in one of these means the
  // card cannot say what is recorded, so it must not offer to write it.
  const consentReadFailed =
    configQ.isError || dashCfgQ.isError || (consentQ.isError && !backendMissing)
  // Every read the card draws from anywhere. The advertised model list is AUXILIARY:
  // it decides what the tier pickers may offer, and is not needed to turn the seam off.
  // A 404 on the consent route is a READ that did not answer too, so it joins this
  // rather than rendering a note of its own outside the notice: one predicate, one
  // notice. Its MESSAGE differs, because "could not read, reload" is not true of it.
  const readFailed = consentReadFailed || modelsQ.isError || backendMissing
  const loading = configQ.isLoading || consentQ.isLoading
  const frozen = loading || readFailed || !view.supported
  // What leaves the machine is the Crew owner's; the share, tiers and judge are not.
  const consentHeld = useOwnerOnlyAction('data_sharing.consent')
  // The main switch is held ONLY by the reads it needs. Holding it on an auxiliary
  // failure left a consented seam sending with no way for its owner to withdraw --
  // the vault being unreachable is not a reason to keep conversation leaving the
  // machine. Every dependent control still rides `frozen`.
  const switchFrozen = loading || consentReadFailed || !view.supported || consentHeld
  // With no decision model chosen there is nothing to consent to sending to; the
  // gateway refuses an enabling write, and the switch says so instead of offering one.
  const noModel = provider?.active === PRESET_NONE || view.configuredEndpoint === PRESET_NONE
  // The model the config names is one the administrator does not allow: the card states
  // the refusal under its address and offers no switch-on. A recorded consent stays
  // revocable. An address the owner wrote by hand is never one: the list does not govern it.
  const configuredRefused = provider !== undefined && configuredModelRefused(provider)
  // Consent stands for another address than the config names. The way out the warning gives,
  // off and on again, needs an address the switch can be turned on for: with no model, or
  // one that is refused, off would drop every saved agreement and on would be held. There
  // the card says why instead, and nothing about agreeing.
  const stuck = view.endpointMoved && (noModel || configuredRefused)
  const moved = view.endpointMoved && !stuck
  // Said on the switch's own row while it reads on and the decision model gets nothing from
  // this dashboard: the text below gives the reason, but a reader looks at the switch first.
  const HELD: Partial<Record<DecisionsHold, string>> = {
    refused: i18nT('pages.developer.featurePreviewsTab.decisions_state_not_allowed'),
    unavailable: i18nT('pages.developer.featurePreviewsTab.decisions_state_unavailable'),
    no_model: i18nT('pages.developer.featurePreviewsTab.decisions_state_no_model'),
    moved: i18nT('pages.developer.featurePreviewsTab.decisions_state_moved'),
    unsampled: i18nT('pages.developer.featurePreviewsTab.decisions_state_zero_share'),
    failed: i18nT('pages.developer.featurePreviewsTab.decisions_state_failed'),
    not_answering: i18nT('pages.developer.featurePreviewsTab.decisions_state_not_answering'),
    preparing: i18nT('pages.developer.featurePreviewsTab.decisions_state_preparing'),
  }
  const heldBy = view.enabled && !consentReadFailed ? HELD[hold] : undefined
  const describedBy = [backendMissing ? BACKEND_NOTE_ID : '', moved ? MOVED_NOTE_ID : '', EGRESS_NOTE_ID]
    .filter(Boolean)
    .join(' ')

  /* ── Labels, one per SERVER id, never one per authored sentence ───────────── */
  // Literal `i18nT('…')` calls in a flat record: `check-i18n-keys.mjs` resolves a
  // literal and cannot follow a key built at render time, which is also why these
  // are maps rather than a lookup into a nested catalog object.
  const POINT_NAME: Record<string, string> = {
    'skills.select': i18nT('pages.developer.featurePreviewsTab.decisions_point_skills_select'),
    'message.steer': i18nT('pages.developer.featurePreviewsTab.decisions_point_message_steer'),
    'model.route': i18nT('pages.developer.featurePreviewsTab.decisions_point_model_route'),
    'compaction.keep': i18nT(
      'pages.developer.featurePreviewsTab.decisions_point_compaction_keep',
    ),
    'memory.recall': i18nT('pages.developer.featurePreviewsTab.decisions_point_memory_recall'),
    'nudge.wake': i18nT('pages.developer.featurePreviewsTab.decisions_point_nudge_wake'),
    'browser.step': i18nT('pages.developer.featurePreviewsTab.decisions_point_browser_step'),
    'computer.task': i18nT('pages.developer.featurePreviewsTab.decisions_point_computer_task'),
    'work.size': i18nT('pages.developer.featurePreviewsTab.decisions_point_work_size'),
  }
  const POINT_WHAT: Record<string, string> = {
    'skills.select': i18nT('pages.developer.featurePreviewsTab.decisions_what_skills_select'),
    'message.steer': i18nT('pages.developer.featurePreviewsTab.decisions_what_message_steer'),
    'model.route': i18nT('pages.developer.featurePreviewsTab.decisions_what_model_route'),
    'compaction.keep': i18nT(
      'pages.developer.featurePreviewsTab.decisions_what_compaction_keep',
    ),
    'memory.recall': i18nT(
      'pages.developer.featurePreviewsTab.decisions_what_memory_recall',
    ),
    'nudge.wake': i18nT('pages.developer.featurePreviewsTab.decisions_what_nudge_wake'),
    'browser.step': i18nT('pages.developer.featurePreviewsTab.decisions_what_browser_step'),
    'computer.task': i18nT('pages.developer.featurePreviewsTab.decisions_what_computer_task'),
    'work.size': i18nT('pages.developer.featurePreviewsTab.decisions_what_work_size'),
  }
  const STATUS_WORD: Record<string, string> = {
    [POINT_ACTIVE]: i18nT('pages.developer.featurePreviewsTab.decisions_status_active'),
    [POINT_NEEDS_SCOPE]: i18nT('pages.developer.featurePreviewsTab.decisions_status_needs_scope'),
    [POINT_TOO_SLOW]: i18nT('pages.developer.featurePreviewsTab.decisions_status_too_slow'),
    [POINT_REFUSED]: i18nT('pages.developer.featurePreviewsTab.decisions_status_refused'),
    key_refused: i18nT('pages.developer.featurePreviewsTab.decisions_status_key_refused'),
    quota_used: i18nT('pages.developer.featurePreviewsTab.decisions_status_quota_used'),
    no_key: i18nT('pages.developer.featurePreviewsTab.decisions_status_no_key'),
  }
  const smallModelJudgeWord = i18nT(
    'pages.developer.featurePreviewsTab.decisions_status_judged_by_small_model',
  )
  const onThisMachine = (view.loopback ?? provider?.loopback) === true
  // The watching loop's switch names who gets the text and who then decides, and the judge
  // setting changes both: with the small model chosen, nothing goes to the decision model,
  // and the switch is about loops with no conditions of their own.
  const smallModelChosen = nudgeWake.provider === DECISIONS_LANE_LLM
  const judgeRow = rows.find(row => row.id === DECISIONS_NUDGE_WAKE_POINT)
  const ownLoopsSend = judgeRow !== undefined && judgeLaneNote(judgeRow, nudgeWake.provider, true) === 'chosen_on'
  // A label per SCOPE, so a point that needs a new one draws its switch with no
  // per-point branch here.
  const SCOPE_LABEL: Record<string, string> = {
    tool_args: i18nT('pages.developer.featurePreviewsTab.decisions_tool_args'),
    compaction: i18nT('pages.developer.featurePreviewsTab.decisions_compaction'),
    memory_text: i18nT('pages.developer.featurePreviewsTab.decisions_memory_text'),
    nudge_evidence: i18nT('pages.developer.featurePreviewsTab.decisions_nudge_evidence'),
    desktop_app_text: i18nT('pages.developer.featurePreviewsTab.decisions_desktop_app_text'),
    browser: i18nT('pages.developer.featurePreviewsTab.decisions_browser'),
  }
  // An older gateway may send a known key whole, so nothing is said of keys there.
  const textKeys = !view.olderGateway && (
    <span className="block mt-1.5">{i18nT('pages.developer.featurePreviewsTab.decisions_text_keys')}</span>
  )
  // A switch that sends free text says what is sent, what can still go and what happens to
  // a key, each in its own block. What more it sends has blocks of its own: the browser's
  // Fast mode.
  const inBlocks = (sent: string, limits: string, ...more: string[]) => (
    <>
      <span className="block">{sent}</span>
      {more.map(text => <span key={text} className="block mt-1.5">{text}</span>)}
      <span className="block mt-1.5">{limits}</span>
      {textKeys}
    </>
  )
  // "The decision model" is a role: a reader who is asked for the text of a window needs the
  // name of who gets it, and to know when that model is a local one.
  // An answer kept from before a failed read can name the model of before.
  const named = providerQ.isError ? undefined : provider
  const chosen = chosenModel(named, view.configuredEndpoint)
  // A read that failed, or an older gateway's: the address is known, and not whose model it is.
  const unread = named === undefined && !providerQ.isLoading
  const toModel = chosen && (
    unread
      ? i18nT('pages.developer.featurePreviewsTab.decisions_desktop_app_text_to_unread', { model: chosen.name })
      : chosen.local
        ? i18nT('pages.developer.featurePreviewsTab.decisions_desktop_app_text_to_local', { model: chosen.name })
        : onThisMachine && named?.active === 'custom'
          ? i18nT('pages.developer.featurePreviewsTab.decisions_desktop_app_text_to_server', { model: chosen.name })
          : i18nT('pages.developer.featurePreviewsTab.decisions_desktop_app_text_to', { model: chosen.name })
  )
  const textLimits = i18nT('pages.developer.featurePreviewsTab.decisions_text_limits')
  const SCOPE_DESC: Record<string, ReactNode> = {
    tool_args: i18nT('pages.developer.featurePreviewsTab.decisions_tool_args_desc'),
    compaction: inBlocks(i18nT('pages.developer.featurePreviewsTab.decisions_compaction_desc'), textLimits),
    memory_text: inBlocks(i18nT('pages.developer.featurePreviewsTab.decisions_memory_text_desc'), textLimits),
    // Two short paragraphs: who gets what, then what happens to a key. The stored yes
    // names no recipient and the judge can change later with no new question (config.json
    // is read live, an update can lock a model off), so the tip names the other one, and
    // holds what else a reader may want to know of these texts.
    nudge_evidence: (
      <>
        <span className="block">
          {smallModelChosen
            ? i18nT('pages.developer.featurePreviewsTab.decisions_nudge_evidence_desc_small')
            : i18nT('pages.developer.featurePreviewsTab.decisions_nudge_evidence_desc')}
          {/* Loops with conditions of their own send the same either way while the small model
              answers, and an "off" must not hide that; at a share of 0% they send nothing. */}
          {smallModelChosen && ownLoopsSend && <>{' '}{i18nT('pages.developer.featurePreviewsTab.decisions_nudge_evidence_own_small')}</>}
        </span>
        {textKeys}
      </>
    ),
    // In words of its own: they say to whom the text goes, where the shared lines leave it open.
    desktop_app_text: (
      <>
        <span className="block">{i18nT('pages.developer.featurePreviewsTab.decisions_desktop_app_text_desc')}</span>
        <span className="block mt-1.5">{i18nT('pages.developer.featurePreviewsTab.decisions_desktop_app_text_guard')}</span>
        <span className="block mt-1.5 [overflow-wrap:anywhere]">
          {toModel}{toModel && ' '}{i18nT('pages.developer.featurePreviewsTab.decisions_desktop_app_text_to_agent')}
        </span>
        {textKeys}
      </>
    ),
    browser: inBlocks(
      i18nT('pages.developer.featurePreviewsTab.decisions_browser_desc'),
      i18nT('pages.developer.featurePreviewsTab.decisions_browser_desc_limits'),
      i18nT('pages.developer.featurePreviewsTab.decisions_browser_desc_fast'),
    ),
  }
  const SCOPE_HINT: Record<string, string> = {
    nudge_evidence: [
      smallModelChosen
        ? i18nT('pages.developer.featurePreviewsTab.decisions_nudge_evidence_hint_small')
        : i18nT('pages.developer.featurePreviewsTab.decisions_nudge_evidence_hint'),
      i18nT('pages.developer.featurePreviewsTab.decisions_nudge_evidence_loop'),
      textLimits,
    ].join(' '),
    browser: i18nT('pages.developer.featurePreviewsTab.decisions_browser_hint'),
    desktop_app_text: [
      i18nT('pages.developer.featurePreviewsTab.decisions_desktop_app_text_hint'),
      i18nT('pages.developer.featurePreviewsTab.decisions_desktop_app_text_hint_more'),
      i18nT('pages.developer.featurePreviewsTab.decisions_desktop_app_text_hint_password'),
    ].join(' '),
  }
  const BROWSER_LINE: Record<BrowserEgressLine, string> = {
    start_both: i18nT('pages.developer.featurePreviewsTab.decisions_egress_start_both'),
    start_outlines: i18nT('pages.developer.featurePreviewsTab.decisions_egress_start_outlines'),
    start_none: i18nT('pages.developer.featurePreviewsTab.decisions_egress_start_none'),
    agree_both: i18nT('pages.developer.featurePreviewsTab.decisions_egress_agree_both'),
    agree_outlines: i18nT('pages.developer.featurePreviewsTab.decisions_egress_agree_outlines'),
    agree_none: i18nT('pages.developer.featurePreviewsTab.decisions_egress_agree_none'),
    off: i18nT('pages.developer.featurePreviewsTab.decisions_egress_browser_off'),
    on_both: i18nT('pages.developer.featurePreviewsTab.decisions_egress_on_both'),
    on_outlines: i18nT('pages.developer.featurePreviewsTab.decisions_egress_on_outlines'),
    on_no_images: i18nT('pages.developer.featurePreviewsTab.decisions_egress_on_no_images'),
  }
  const SCOPE_LAPSED: Record<string, string> = {
    memory_text: i18nT('pages.developer.featurePreviewsTab.decisions_scope_lapsed_memory_text'),
    nudge_evidence: i18nT('pages.developer.featurePreviewsTab.decisions_scope_lapsed_nudge_evidence'),
  }
  const TIER_LABEL: Record<string, string> = {
    simple: i18nT('pages.developer.featurePreviewsTab.decisions_tier_simple'),
    medium: i18nT('pages.developer.featurePreviewsTab.decisions_tier_medium'),
    complex: i18nT('pages.developer.featurePreviewsTab.decisions_tier_complex'),
  }
  // One label per provider word the judge accepts, keyed as the config spells it.
  const PROVIDER_LABEL: Record<string, string> = {
    auto: i18nT('pages.developer.featurePreviewsTab.decisions_judge_provider_auto'),
    jev: i18nT('pages.developer.featurePreviewsTab.decisions_judge_provider_jev'),
    llm: i18nT('pages.developer.featurePreviewsTab.decisions_judge_provider_llm'),
  }
  const inheritLabel = i18nT('pages.developer.featurePreviewsTab.decisions_tier_inherit')
  // The judge's own word for INHERIT. The tier label above says the SESSION's model,
  // which is what a tier's empty value keeps; the judge's empty value resolves the
  // judge agent's own model instead, so reusing that label would name the wrong one.
  const judgeInheritLabel = i18nT(
    'pages.developer.featurePreviewsTab.decisions_judge_model_inherit',
  )
  const offWord = i18nT('pages.developer.featurePreviewsTab.decisions_status_off')

  // The recorded answer PER SCOPE, keyed as the keystone spells it. A switch reading
  // a fixed field would show one point's consent on another point's panel, and on this
  // card the switch is the only state display for it. An unknown scope reads false, the
  // fail-closed direction: a build whose gateway names a scope this dashboard does not
  // know must not draw it as granted.
  const SCOPE_GRANTED: Record<string, boolean> = {
    compaction: view.compaction,
    memory_text: view.memoryText,
    nudge_evidence: view.nudgeEvidence,
    desktop_app_text: view.desktopAppText,
    browser: view.browser,
  }

  const nameOf = (id: string) => POINT_NAME[id] ?? id
  // An unknown status reads as OFF: the fail-closed direction, since the alternative
  // is claiming a point runs on a word this build cannot read. The judge row is the
  // one row whose ACTIVE has two meanings, and the generic word is a contradiction
  // under the list's own "while this is on" heading when the switch is off -- so it
  // names the lane instead, and only when that lane is the one that would run.
  //
  // WHICH lane comes off the row. This side cannot work it out: `auto` resolves
  // against the Jev lane being ARMED for this point, which needs that point's own
  // evidence scope, and this card holds no reader for a scope the build may not
  // register -- so deriving it from the switch would print the generic word over a
  // small-model judge for the default provider.
  const statusWord = (row: DecisionPointRow) => {
    if (
      row.id === DECISIONS_NUDGE_WAKE_POINT &&
      row.status === POINT_ACTIVE &&
      row.lane === DECISIONS_LANE_LLM
    ) {
      return smallModelJudgeWord
    }
    return STATUS_WORD[row.status] ?? offWord
  }

  // The terms the panel's own line is drawn on, so the row and its panel agree.
  const scopeLapsedOn = (row: DecisionPointRow) =>
    row.needsScope !== null &&
    view.enabled && !view.endpointMoved && !view.withdrawn &&
    row.needsScope in SCOPE_LAPSED && view.lapsedScopes.includes(row.needsScope) &&
    SCOPE_GRANTED[row.needsScope] !== true &&
    row.status !== POINT_REFUSED
  const lapsedWord = i18nT('pages.developer.featurePreviewsTab.decisions_point_ok_lapsed')

  /* ── Keyboard: the list is one tab stop and the arrows move within it ────── */
  const moveHighlight = (delta: number) => {
    if (!ids.length) return
    const at = Math.max(0, ids.indexOf(shown))
    const next = Math.min(ids.length - 1, Math.max(0, at + delta))
    setHighlighted(ids[next])
  }

  // Turned off by the administrator: the card's name and one plain sentence, no
  // control. Only a definite `false` from a read that SUCCEEDED draws it (see the file
  // comment): a failed refetch is not a current denial, so it falls through to
  // `readFailed`, which fades the card and renders the notice, rather than leaving the
  // last denial on screen as if it were still the answer.
  const adminDisabled = dashCfgQ.data?.decisions_enabled === false && !dashCfgQ.isError
  // Not yet answered, or an older gateway: no controls either. A failed read is not a
  // withdrawal (AUTOSDE `errors-use-error-notice`).
  const controlsWithheld = adminDisabled || (!governancePermits && !dashCfgQ.isError)
  if (!controlsWithheld && !controlsDrawn) setControlsDrawn(true)
  // Controls never drawn: nothing to keep, so the notice (or nothing) alone.
  if (controlsWithheld && !controlsDrawn) return adminDisabled ? <DecisionsAdminDisabledNotice /> : null

  const bucket = view.bucket ?? 100
  // The hosted default the ceiling refuses reads as "No model" too, but the owner chose
  // nothing: the picker names the refusal. That refusal is the dashboard surface's
  // answer; a surface the ceiling permits may still send under the RECORDED consent,
  // so the switch below shows that consent as it stands and keeps it revocable.
  const refusedDefault = provider !== undefined && isRefusedHostedDefault(provider)
  // One that is not available now is sent nothing from any surface.
  const recordedConsentLive = refusedDefault && view.enabled && hold !== 'unavailable'
  // Every model is refused, so "pick one below" would point at rows none can be picked.
  const allRefused = providerQ.data !== undefined && allModelsRefused(providerQ.data)
  // The refusal is the dashboard surface's; these are the surfaces that still send,
  // whichever rule refused it. The picker's saved-and-refused entry says it instead.
  const stillSending = provider && !refusedDefault ? stillSendingSentence(provider) : null
  // The configured model is refused and no consent stands for it, so nothing leaves the
  // machine for it. With a recorded consent the egress disclosure stays: the refusal is
  // the dashboard surface's answer, and a surface the ceiling permits still sends.
  // At a share of 0% no surface sends either, so nothing here may say that one does.
  const refusedNotSending = (configuredRefused && !view.enabled) || (view.withdrawn && view.bucket === 0) || hold === 'unavailable'
  // Nothing is sent under the recorded consent: it stands for another address, or the
  // administrator's policy refuses the model the config names. Only the first is told
  // to switch off and on again; under a refusal that advice cannot work.
  const consentInert = view.endpointMoved || view.withdrawn
  // Said wherever the egress sentence itself is said: some model answers.
  const egressSaid = view.supported && !refusedNotSending && (!noModel || recordedConsentLive)
  const egressLine = egressSaid && !stuck ? browserEgressLine(view) : null
  // At a share of 0% nothing goes yet, and what the owner agrees to stays in the note: raising
  // the share asks nothing more.
  const zeroShare = egressLine !== null && view.bucket === 0
  // After a move nothing is sent, so the line stands before the note.
  const browserLineDrawn = egressLine !== null && (
    <span className={moved && !zeroShare ? 'block' : 'block mt-1.5'} data-testid="decisions-browser-line">
      {BROWSER_LINE[egressLine]}
      {view.olderGateway && view.browserSends?.screenshots && <>{' '}{i18nT('pages.developer.featurePreviewsTab.decisions_egress_images_if_taken')}</>}
    </span>
  )
  const egressText =
    (refusedDefault && !recordedConsentLive) || (noModel && allRefused && !recordedConsentLive) || refusedNotSending || (stuck && !noModel)
      ? null
      : noModel && !recordedConsentLive
        // With an earlier agreement on record the switch reads on, so "turn this on" is no step.
        ? view.enabled
          ? i18nT('pages.developer.featurePreviewsTab.decisions_provider_none_detail')
          : i18nT('pages.developer.featurePreviewsTab.decisions_no_model_note')
        : onThisMachine
          ? i18nT('pages.developer.featurePreviewsTab.decisions_egress_local')
          : i18nT('pages.developer.featurePreviewsTab.decisions_egress')
  // What the lead sentence introduces: what goes, then what ends it. A list, because a
  // reader agrees to these items and a run-on sentence hid them.
  const egressListed = egressText !== null && (!noModel || recordedConsentLive)
  // A local model whose server does not answer is sent nothing, so the note is not true yet.
  const modelDown = view.enabled && egressSaid && notServing(view.serving, provider, runtime) !== null
  // The label of the edition entry the config names, for the "Sent to" line; `null`
  // for every other address.
  const sentToEntry = sentToEntryLabel(providerQ.data, view.configuredEndpoint)
  // Both addresses of the moved warning. Drawn only as a pair that reads as two: with no old
  // address recorded, or where only a part that is not shown differs, they explain nothing.
  const agreedAddress = sentToEntryLabel(providerQ.data, view.consentedEndpoint) ?? addressWithoutSecrets(view.consentedEndpoint)
  const currentAddress = sentToEntry ?? addressWithoutSecrets(view.configuredEndpoint)
  const movedAddresses = moved && agreedAddress !== null && currentAddress !== null && agreedAddress !== currentAddress

  // Controls once drawn stay MOUNTED, hidden, while governance withholds them, so what
  // the reader typed into them (the hosted API key, a SageMaker endpoint, a budget)
  // survives a live withdrawal and is there again when the policy lifts. The wrapper is
  // first so it keeps its place in the tree when the notice comes and goes.
  return (
    <>
    <div hidden={controlsWithheld}>
    {consentHeld && <OwnerOnlyNotice />}
    <SettingsCard>
      {/* ── GLOBAL: what the whole seam shares ──────────────────────────────── */}
      {/* The consent switch. Held while a read has not succeeded -- a keystone nobody
          could read is no basis for a write against the value it holds -- and while a
          SCOPE write is in flight, for any scope and any point's panel: both land on
          the same keystone, so a scope flip followed immediately by a revoke here is
          two concurrent writes, and the scope one landing second would put back a
          consent the owner just withdrew. The condition names the scope mutation
          rather than one scope, so a point that gains one is covered without touching
          it.

          The reasoning lives here and not among the props on purpose: the settings
          extractor walks an opening tag to find `label`, and gives up past a size
          ceiling -- a long comment BETWEEN the props drops this control out of
          settings search, which is the one entry `capabilities.decisions` governance
          is asserted against. `settingsCoverage.test.ts` fails when that happens. */}
      <SettingsToggle
        label={i18nT('pages.developer.featurePreviewsTab.decisions')}
        descriptionBadge={heldBy && <span className="font-medium text-warn" data-testid="decisions-held-by">{heldBy}</span>}
        checked={view.enabled}
        onChange={value => consentMut.mutate({ value, endpoint: view.configuredEndpoint })}
        // With no model the switch can still be turned OFF: a consent that stood
        // before the switch to No model must stay revocable.
        disabled={switchFrozen || ((noModel || configuredRefused) && !view.enabled) || consentMut.isPending || scopeMut.isPending}
        describedBy={describedBy}
      />
      {/* The configured model is refused: said FIRST, before anything about sending,
          so nothing above it reads as if the model were answering. With a consent
          recorded the sentence says what the switch still shows (the recorded
          agreement, revocable), so an "on" switch is not read as the model running. */}
      {view.supported && configuredRefused && (
        <p className="text-[12px] text-warn m-0" data-testid="decisions-configured-refused">
          {i18nT(
            view.enabled
              ? 'pages.developer.featurePreviewsTab.decisions_configured_blocked_consent'
              : 'pages.developer.featurePreviewsTab.decisions_configured_blocked',
          )}
        </p>
      )}
      {view.supported && stillSending && (
        <p className="text-[12px] text-warn m-0" data-testid="decisions-still-sending">
          {stillSending}
        </p>
      )}
      {/* The redirected-config state: consent stands for one address, config.json now
          names another, so nothing is sent. A WARNING, not a paragraph: it is the one
          state where the switch reads "on" and the truth is "off". Drawn right under the
          switch, because the step it names is that switch's. */}
      {moved && (
        <p id={MOVED_NOTE_ID} role="alert" data-testid="decisions-endpoint-moved" className="text-[12px] text-warn m-0 flex items-start gap-1.5">
          <AlertTriangle size={13} className="flex-none mt-0.5" aria-hidden="true" />
          <span className="min-w-0 [overflow-wrap:anywhere]">
            {i18nT('pages.developer.featurePreviewsTab.decisions_endpoint_moved')}
            {movedAddresses && (
              <>
                <span className="block mt-1" data-testid="decisions-agreed-address">
                  {i18nT('pages.developer.featurePreviewsTab.decisions_endpoint_moved_agreed', { address: agreedAddress })}
                </span>
                <span className="block" data-testid="decisions-current-address">
                  {i18nT('pages.developer.featurePreviewsTab.decisions_endpoint_moved_current', { address: currentAddress })}
                </span>
              </>
            )}
          </span>
        </p>
      )}
      {/* The egress fact carries body weight, not muted fine print: it is what a
          reader is actually consenting to, and it stays outside the disclosure so a
          closed one cannot hide it. It fades only on a gateway that cannot run this
          at all, where nothing can leave the machine. */}
      <div
        id={EGRESS_NOTE_ID}
        className={
          (refusedDefault && !recordedConsentLive) || (noModel && allRefused && !recordedConsentLive) || refusedNotSending
            ? 'hidden'
            : backendMissing
                ? 'text-[12px] text-muted opacity-40'
                : 'text-[12px] text-text'
        }
      >
        {/* After the address moved, or at a share of 0%, nothing is sent, so the sentence
            below is not true yet: what is missing comes first. After a move that is what
            agreeing allows and the condition the sentence stands on. The sentence is then a
            block of its own, or the two read as one message. */}
        {zeroShare && (
          <span className="block" data-testid="decisions-zero-share">
            {i18nT('pages.developer.featurePreviewsTab.decisions_egress_unsampled')}
          </span>
        )}
        {moved && browserLineDrawn}
        {moved && egressSaid && (
          <span className="block mt-1.5" data-testid="decisions-after-agreeing">
            {i18nT('pages.developer.featurePreviewsTab.decisions_egress_after_agreeing')}
          </span>
        )}
        {modelDown && (
          <span className={zeroShare || moved ? 'block mt-1.5' : 'block'} data-testid="decisions-model-down">
            {i18nT('pages.developer.featurePreviewsTab.decisions_egress_not_running')}
          </span>
        )}
        {/* Any address the gateway classifies as this machine -- a local preset or a
            hand-written loopback address -- makes the "over the internet" sentence
            false. The local wording names only the first hop ("the server at the
            address below, on this machine") and leaves where that server forwards it
            to the server, which holds for a hand-written tunnel too. */}
        {egressText !== null && (
          <span className={modelDown || zeroShare || moved ? 'block mt-1.5' : 'block'}>{egressText}</span>
        )}
        {egressListed && (
          <ul className="list-disc pl-5 my-1" data-testid="decisions-egress-list">
            <li>{i18nT('pages.developer.featurePreviewsTab.decisions_egress_own')}</li>
            <li>{i18nT('pages.developer.featurePreviewsTab.decisions_egress_others')}</li>
            <li>{i18nT('pages.developer.featurePreviewsTab.decisions_egress_skills')}</li>
          </ul>
        )}
        {/* Its own line: the two browser switches are drawn only while Decisions is on, so
            this is where a reader learns, before the click, that turning it on also starts
            them. */}
        {!moved && browserLineDrawn}
        {egressListed && (
          <span className="block mt-1.5" data-testid="decisions-egress-stop">
            {onThisMachine && <>{i18nT('pages.developer.featurePreviewsTab.decisions_egress_local_use')}{' '}</>}
            {i18nT('pages.developer.featurePreviewsTab.decisions_egress_stop')}
          </span>
        )}
        {/* A point the administrator refuses sends nothing whatever the switches read, so no
            sentence above is true of it. Its row and its panel say which one it is. */}
        {egressSaid && rows.some(row => row.status === POINT_REFUSED) && (
          <span className="block mt-1.5" data-testid="decisions-points-refused">
            {i18nT('pages.developer.featurePreviewsTab.decisions_points_refused')}
          </span>
        )}
      </div>
      {/* The sampling share, stated in BOTH switch states and OUTSIDE the disclosure.
        * The decisions module spec under docs/system-specs/modules pins it there: the
        * shipped default is 100, so "every session" is what a reader is agreeing to, and
        * they have to see it before they flip the switch. Behind a closed disclosure it
        * is a fact they do not see -- the same argument that keeps the egress note above
        * out. The SLIDER stays in the shared block; this is the fact, not the control. */}
      {view.supported && !noModel && !configuredRefused && (
        <p className="text-[12px] text-muted">
          {bucket === 100
            ? i18nT('pages.developer.featurePreviewsTab.decisions_bucket_all')
            : i18nT('pages.developer.featurePreviewsTab.decisions_bucket_hint', { percent: fmtPercent(bucket / 100) })}
        </p>
      )}
      {/* WHERE the messages go, as a fact beside the switch: consent is given for an
          address, and the gate holds the config to that address afterwards. Mono and
          untranslated — it is a URL a reader may compare against their provider.
          An edition entry's address (`edition://<id>`) is no URL and names no host, so
          the line names the entry by its label, as the list below does; the entry's
          own line there says where it sends. With no such entry listed (the read has
          not answered, or nothing registers that id) the stored address stands. */}
      {view.supported && view.configuredEndpoint && (!noModel || configuredRefused) && (
        <p className="text-[12px] text-muted" data-testid="decisions-sent-to">
          {i18nT('pages.developer.featurePreviewsTab.decisions_sent_to')}{' '}
          {sentToEntry !== null ? (
            <span className="break-words">{sentToEntry}</span>
          ) : (
            <span className="font-mono break-all">{view.configuredEndpoint}</span>
          )}
        </p>
      )}
      {/* Where an address set by hand is changed. `PATCH /api/config/kirocrew`
          excludes `decisions.provider.*`, so no generic field here can choose where
          the state a decision point collects is sent. The picker below switches
          between hosted Jev and a local preset through its own owner-only route,
          which takes a preset id and a port and builds the address itself; an
          address that is neither is the one case it cannot name, so only then does
          this pointer say where it lives. Shown too while the provider read has not
          answered, since that is the state in which the picker says nothing. */}
      {view.supported && view.configuredEndpoint && (providerQ.data === undefined || providerQ.data.active === 'custom') && (
        <p className="text-[12px] text-muted">
          {i18nT('pages.developer.featurePreviewsTab.decisions_endpoint_pointer')}
        </p>
      )}
      {/* A hand-written loopback address is sent no Jev key; a tunnel to hosted Jev
          would then fail with 401 and decisions would quietly stop, so say it here,
          where the owner is looking, not only in the gateway log. */}
      {view.supported && providerQ.data?.active === 'custom' && providerQ.data.loopback === true && (
        <p className="text-[12px] text-warn">
          {i18nT('pages.developer.featurePreviewsTab.decisions_custom_loopback_no_key')}
        </p>
      )}
      {view.supported && (
        <Suspense fallback={<div className="h-24" aria-hidden />}>
          <DecisionsProviderPicker
            frozen={frozen || consentHeld}
            cardReadFailed={readFailed}
            consentOn={view.enabled && !consentInert}
          />
        </Suspense>
      )}
      {/* A failed READ discards nothing: every control below is drawn from server
          state and there is no draft to lose, so the hand-off is on.

          A gateway with no consent route is the one read failure that gets its own
          words and NO hand-off: the copy already names the exact step (update, from
          Settings > About), an agent cannot shorten it, and "reload to try again"
          would send a reader round a loop that cannot succeed. It keeps the note id so
          the switch's aria-describedby resolves to whichever message is drawn. */}
      {readFailed && (
        <ErrorNotice
          variant="inline"
          className="mt-1"
          id={backendMissing ? BACKEND_NOTE_ID : undefined}
          askAgent={!backendMissing}
          message={i18nT(
            backendMissing
              ? 'pages.developer.featurePreviewsTab.decisions_backend_required'
              : 'pages.developer.featurePreviewsTab.decisions_config_unavailable',
          )}
        />
      )}
      {(consentMut.isError || scopeMut.isError || configMut.isError || budgetMut.isError) && (
        // No hand-off: the budget box may hold a typed draft, and asking the agent
        // unmounts this card. The notice states the failure and the reader retries.
        // A scope write names the switch it was about. "Could not save this setting"
        // over a card with several switches names none of them, and this notice renders
        // at the foot of the card rather than beside the control, so the label is the
        // only thing that says which write was refused.
        <ErrorNotice
          variant="inline"
          className="mt-1"
          testId={SAVE_ERROR_TESTID}
          message={
            [consentMut, scopeMut, budgetMut].some(m => m.isError && apiErrorCode(m.error) === 'decisions_consent_endpoint_changed')
              ? i18nT('pages.developer.featurePreviewsTab.decisions_address_changed')
              : scopeMut.isError && scopeMut.variables
              ? i18nT('pages.developer.featurePreviewsTab.decisions_scope_save_failed', {
                  switch: SCOPE_LABEL[scopeMut.variables.scope] ?? scopeMut.variables.scope,
                })
              : i18nT('pages.developer.featurePreviewsTab.decisions_save_failed')
          }
        />
      )}
      {view.supported && (
        <details
          className="mt-1 rounded-md border border-border bg-bg-accent px-2.5 py-1.5"
          open={disclosureTargeted || undefined}
        >
          <summary className="cursor-pointer text-[12px] font-medium text-text">
            {i18nT('pages.developer.featurePreviewsTab.decisions_global')}
          </summary>
          <div id={GLOBAL_PANEL_ID} className="mt-1.5 flex flex-col gap-1">
            {/* The sampling share. A slider because the value is a proportion a reader
                dials rather than a number they know, and it can only ever NARROW what
                consent already allows — which is why it is a config value at all.
                A range input cannot nest its label, so the two are paired by id. */}
            <div className="flex flex-col gap-1 py-1.5" data-setting-label={i18nT('pages.developer.featurePreviewsTab.decisions_bucket_label')}>
              <label htmlFor={BUCKET_INPUT_ID} className="text-[13px] font-semibold text-text">
                {i18nT('pages.developer.featurePreviewsTab.decisions_bucket_label')}
              </label>
              <input
                id={BUCKET_INPUT_ID}
                // The caption above is already this control's programmatic label
                // through `htmlFor`; the explicit name carries the SAME string, so
                // nothing announces twice, and it is what `control-has-associated-label`
                // reads — a range input cannot nest its own caption.
                aria-label={i18nT('pages.developer.featurePreviewsTab.decisions_bucket_label')}
                type="range"
                min={0}
                max={100}
                step={5}
                value={bucketDraft ?? bucket}
                disabled={frozen}
                // Dragging moves the thumb and nothing else; the write happens once,
                // when the reader lets go. `onChange` also fires for the keyboard's
                // arrow keys, which is why the commit is on release AND on blur --
                // a keyboard user never produces a pointer-up.
                onChange={e => setBucketDraft(Number(e.target.value))}
                onPointerUp={() => commitBucket()}
                onBlur={() => commitBucket()}
                onKeyUp={() => commitBucket()}
                className="w-full accent-[var(--accent)]"
              />
            </div>
            {/* How much PRIOR conversation one decision may carry. A number box and not
                a slider: the units are characters, so a reader who wants a budget has
                one in mind, and the shipped default of 0 — the message alone — is the
                value consent was recorded against.

                Writes the KEYSTONE ceiling, not the config value: what it bounds is
                how much of the conversation leaves the machine, so it is consent, and
                consent does not live in an agent-writable file. The pointer line
                below names the config path the seam asks with. */}
            <SettingsInput
              label={i18nT('pages.developer.featurePreviewsTab.decisions_history_label')}
              description={i18nT('pages.developer.featurePreviewsTab.decisions_history_desc_summary')} hint={i18nT('pages.developer.featurePreviewsTab.decisions_history_desc')}
              type="number"
              min={0}
              value={budgetDraft?.text ?? String(historyBudget)}
              onChange={text => setBudgetDraft(draft => ({ text, endpoint: draft?.endpoint ?? view.configuredEndpoint }))}
              onBlur={() => {
                const draft = budgetDraft
                setBudgetDraft(null)
                if (draft === null) return
                // Digits only, and the WHOLE string. `parseInt` reads a prefix, so
                // "6,000" would save 6 -- a number the reader never typed, on the
                // value that decides how much conversation leaves the machine. An
                // input this cannot read is left alone and the saved ceiling stays on
                // screen, which is the fail-closed direction: the smaller number is
                // the one already consented to.
                const digits = draft.text.trim()
                if (!/^[0-9]+$/.test(digits)) return
                const next = Number.parseInt(digits, 10)
                if (!Number.isSafeInteger(next) || next === historyBudget) return
                budgetMut.mutate({ chars: next, endpoint: draft.endpoint })
              }}
              disabled={frozen || consentHeld || !view.enabled || consentInert}
            />
            {/* Held while consent is OFF, and it SAYS so. The keystone writer stores
                this ceiling as 0 whenever the switch is off, so a write would answer
                200 and the typed number would be gone on the next read -- a field that
                takes a value and discards it. The line is what makes the disabled
                state readable instead of a dead control. */}
            {view.supported && !view.enabled && (
              <p className="text-[12px] text-muted">
                {i18nT('pages.developer.featurePreviewsTab.decisions_history_off')}
              </p>
            )}
            <p className="text-[12px] text-muted">
              {i18nT('pages.developer.featurePreviewsTab.decisions_history_pointer')}
            </p>
          </div>
        </details>
      )}

      {/* ── OVERVIEW + DETAIL ───────────────────────────────────────────────── */}
      {view.supported && rows.length === 0 && (
        <p className="text-[12px] text-muted">
          {/* The notice says where to update, so the place it names is a link to
              it. One catalog string carries the anchor, so a translation can put
              it wherever its grammar needs. */}
          <Trans
            i18nKey="pages.developer.featurePreviewsTab.decisions_points_unavailable"
            components={[<SettingsLink key="l" tab="about" />]}
          />
        </p>
      )}
      {view.supported && rows.length > 0 && (
        <div className="pt-1">
          <div className="text-[12px] text-muted mb-1">
            {i18nT('pages.developer.featurePreviewsTab.decisions_points')}
          </div>
          {/* List and detail. On a narrow viewport the grid collapses to one column
              and the list becomes a strip above the panel — the same elements and the
              same ARIA along the other axis, so there is no second implementation to
              keep honest. `min-w-0` on both tracks because a long config path in the
              panel would otherwise push the list off screen. */}
          {/* The list track takes what the longest point name needs before the panel
              takes the rest: a name that ellipsizes is a row a reader cannot scan, and
              the panel's own content wraps. */}
          <div className="grid grid-cols-1 gap-3 md:grid-cols-[minmax(13rem,20rem)_minmax(0,1fr)]">
            <div
              role="tablist"
              // Vertical is the wide layout's axis, and BOTH are handled below: the
              // orientation flips with a CSS breakpoint this component never reads, so
              // refusing one axis would break the keyboard in one of the two layouts.
              aria-orientation="vertical"
              aria-label={i18nT('pages.developer.featurePreviewsTab.decisions_points')}
              className="flex min-w-0 flex-row gap-0.5 overflow-x-auto rounded-lg border border-border bg-bg-accent p-[3px] md:flex-col md:overflow-x-visible"
            >
              {rows.map(row => (
                <button
                  key={row.id}
                  id={pointRowId(row.id)}
                  type="button"
                  role="tab"
                  // Which row you are LOOKING at. `aria-current` is which point is
                  // RUNNING. Two facts, two attributes — a row is never a switch.
                  aria-selected={row.id === shown}
                  aria-current={row.status === POINT_ACTIVE ? 'true' : undefined}
                  aria-controls={POINT_PANEL_ID}
                  aria-describedby={pointStatusId(row.id)}
                  // Roving tabindex: one stop for the whole list, arrows move within
                  // it. Every row being tabbable would put four stops between the
                  // panel's heading and its first control.
                  tabIndex={row.id === shown ? 0 : -1}
                  // `w-full` only from `md`, where the strip is a COLUMN. On narrow it
                  // is a horizontal scroller, and a full-width row there means one row
                  // on screen and three unreachable ones.
                  className={`flex max-w-[12rem] shrink-0 items-center gap-1.5 rounded-md border px-2 py-[5px] text-left text-[13px] cursor-pointer transition-colors md:max-w-none md:w-full ${
                    row.id === shown
                      ? 'border-border-strong bg-bg-elevated text-text-strong font-semibold shadow-sm'
                      : 'border-transparent bg-transparent text-muted font-medium hover:text-text-strong'
                  }`}
                  onClick={() => setHighlighted(row.id)}
                  onKeyDown={e => {
                    if (e.key === 'ArrowDown' || e.key === 'ArrowRight') {
                      e.preventDefault()
                      moveHighlight(1)
                    } else if (e.key === 'ArrowUp' || e.key === 'ArrowLeft') {
                      e.preventDefault()
                      moveHighlight(-1)
                    } else if (e.key === 'Home') {
                      e.preventDefault()
                      setHighlighted(ids[0] ?? shown)
                    } else if (e.key === 'End') {
                      e.preventDefault()
                      setHighlighted(ids[ids.length - 1] ?? shown)
                    } else if (e.key === 'Enter' || e.key === ' ') {
                      // Highlight, never select. The browser fires `click` for both on
                      // a <button> anyway; naming them is what makes "Enter does not
                      // change anything" a property of this file.
                      e.preventDefault()
                      setHighlighted(row.id)
                    }
                  }}
                >
                  {/* Leading, radio-style: which points are RUNNING. Its own reserved
                      column so the names keep one left edge. */}
                  <span className="flex w-3.5 shrink-0 items-center justify-center">
                    {row.status === POINT_ACTIVE && (
                      <span className="flex items-center" title={statusWord(row)}>
                        <CircleDot size={12} aria-hidden className="text-accent" />
                      </span>
                    )}
                  </span>
                  {/* `title` beside the truncation: the track caps at 20rem and the
                      longest point name does not fit, so the full name has to be
                      reachable on hover. A row whose name is cut off is a row a reader
                      cannot scan, and the widest consent this card governs is the one
                      with the longest name. */}
                  <span className="flex min-w-0 flex-1 flex-col">
                    <span className="flex min-w-0 items-center gap-1.5">
                      <span className="truncate" title={nameOf(row.id)}>
                        {nameOf(row.id)}
                      </span>
                      {/* Trailing: the status chip. The name yields before it does — the
                          state is what the row is scanned for. `aria-hidden` because the
                          row's description states it in full below. */}
                      <span
                        aria-hidden
                        className={`ml-auto shrink-0 rounded px-1 text-[10px] font-medium ${
                          row.status === POINT_ACTIVE
                            ? 'text-accent'
                            : WARNS.includes(row.status)
                              ? 'text-warn'
                              : 'text-muted'
                        }`}
                      >
                        {statusWord(row)}
                      </span>
                    </span>
                    {/* On a line of its own: the chip keeps saying what runs now, which for the
                        judge can be the small model. */}
                    {scopeLapsedOn(row) && (
                      <span aria-hidden className="flex items-start gap-1 text-[11px] font-medium text-warn" data-testid="decisions-row-lapsed">
                        <AlertTriangle size={11} className="mt-0.5 flex-none" aria-hidden="true" />
                        <span className="min-w-0">{lapsedWord}</span>
                      </span>
                    )}
                  </span>
                </button>
              ))}
            </div>

            {/* Every row's state as a SENTENCE, for a reader who gets no chip at all.
                One per row rather than one for the shown row: a reader arrowing down
                the list is told each point's state as they reach it, which is the only
                way the list is scannable without sight. Browse mode reads this block
                as text, so each row is its own paragraph, worded by one catalog
                message that joins the point's description to its status. */}
            <div className="sr-only">
              {rows.map(row => (
                <p key={row.id} id={pointStatusId(row.id)}>
                  {i18nT('pages.developer.featurePreviewsTab.decisions_point_status_sentence', {
                    what: POINT_WHAT[row.id] ?? row.id,
                    status: statusWord(row),
                  })}
                  {scopeLapsedOn(row) && <>{' '}{lapsedWord}</>}
                </p>
              ))}
            </div>

            <div
              role="tabpanel"
              id={POINT_PANEL_ID}
              aria-labelledby={shown ? pointRowId(shown) : undefined}
              // Keyed on the shown row so React remounts the panel per point: a draft
              // or an open disclosure on one point must not decide the next one's.
              key={shown}
              className="min-w-0 flex flex-col gap-1"
            >
              {shownRow && (
                <Suspense fallback={<div className="h-24" aria-hidden />}>
                  <DecisionsPointPanel
                    row={shownRow}
                    name={nameOf(shownRow.id)}
                    what={POINT_WHAT[shownRow.id] ?? shownRow.id}
                    keyless={onThisMachine}
                    scopeLabel={shownRow.needsScope ? SCOPE_LABEL[shownRow.needsScope] : undefined}
                    scopeDescription={
                      shownRow.needsScope ? SCOPE_DESC[shownRow.needsScope] : undefined
                    }
                    scopeHint={shownRow.needsScope ? SCOPE_HINT[shownRow.needsScope] : undefined}
                    scopeLapsed={
                      shownRow.needsScope && view.lapsedScopes.includes(shownRow.needsScope)
                        ? SCOPE_LAPSED[shownRow.needsScope]
                        : undefined
                    }
                    scopeGranted={
                      shownRow.needsScope ? SCOPE_GRANTED[shownRow.needsScope] === true : false
                    }
                    // Consent has to stand FOR THE ADDRESS IN FORCE before a wider
                    // category can be offered; the gateway refuses the write otherwise.
                    scopeOffered={view.enabled && !consentInert}
                    scopeDisabled={frozen || consentHeld || consentMut.isPending || scopeMut.isPending}
                    onScopeChange={v =>
                      saveScope(shownRow.needsScope as string, v)
                    }
                    browserImages={view.browserImages}
                    browserImagesNoEffect={egressLine === 'on_no_images'}
                    onBrowserImagesChange={v =>
                      saveScope('browser_images', v)
                    }
                    toolArgsLabel={SCOPE_LABEL.tool_args}
                    toolArgsDescription={SCOPE_DESC.tool_args}
                    toolArgs={view.toolArgs}
                    onToolArgsChange={v => saveScope('tool_args', v)}
                    modelRouteDerive={modelRouteDerive}
                    modelRoute={modelRoute}
                    modelNames={modelsQ.data.map(m => m.name)}
                    tierLabel={TIER_LABEL}
                    inheritLabel={inheritLabel}
                    tiersDisabled={frozen}
                    onTierChange={(tier, value) =>
                      configMut.mutate({ path: `${DECISIONS_MODEL_ROUTE_PATH}.${tier}`, value })
                    }
                    judgeProvider={nudgeWake.provider}
                    judgeModel={nudgeWake.llmModel}
                    judgeInheritLabel={judgeInheritLabel}
                    // A pinned model the backend no longer advertises stays selectable,
                    // for the same reason a tier's does: otherwise a reader could not
                    // switch back off it. `auto` is dropped because INHERIT already is
                    // the empty option, and offering both would be two words for it.
                    judgeModelOptions={judgeModelOptions}
                    providerLabel={PROVIDER_LABEL}
                    // NOT gated on consent, unlike the scope switch above: the small-model
                    // lane needs none, and an owner with no Jev key must be able to pick
                    // it while the switch is off.
                    judgeDisabled={frozen}
                    onJudgeProviderChange={value =>
                      configMut.mutate({ path: DECISIONS_NUDGE_WAKE_PROVIDER_PATH, value })
                    }
                    onJudgeModelChange={value =>
                      configMut.mutate({ path: DECISIONS_NUDGE_WAKE_MODEL_PATH, value })
                    }
                  />
                </Suspense>
              )}
            </div>
          </div>
        </div>
      )}
    </SettingsCard>
    </div>
    {adminDisabled && <DecisionsAdminDisabledNotice />}
    </>
  )
}

/**
 * What the card draws when the administrator turned decision models off: its name
 * and one plain sentence, no switch and no picker. `role="status"` because it is a
 * fact about this machine, announced once, not an error to act on.
 */
function DecisionsAdminDisabledNotice() {
  return (
    <SettingsCard>
      <div className="flex flex-col gap-1" role="status" data-testid="decisions-admin-disabled">
        <p className="m-0 text-[13px] font-semibold text-text">
          {i18nT('pages.developer.featurePreviewsTab.decisions')}
        </p>
        <p className="m-0 flex items-start gap-1.5 text-[12px] text-text">
          <ShieldOff size={13} className="mt-0.5 flex-none" aria-hidden="true" />
          <span>{i18nT('pages.developer.featurePreviewsTab.decisions_admin_disabled')}</span>
        </p>
      </div>
    </SettingsCard>
  )
}
