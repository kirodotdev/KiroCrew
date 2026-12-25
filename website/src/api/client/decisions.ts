/**
 * The decision seam (/api/decisions): the consent read, the scope-only and
 * history-budget writes, and per-decision verdict feedback.
 *
 * `saveDecisionsConsent` is defined in `api/client.ts`, which decisions.md
 * names as its home.
 */

import type { ClientTransport } from './transport'

/**
 * The field that GRANTS a scope whose switch's description came to name more, by the
 * scope's name (`consent.GRANT_FIELDS`). Written here and never read from the GET: it is
 * this page saying which description it shows. A page older than the gateway sends the
 * scope's name instead, and the gateway refuses that yes with a 409.
 */
const SCOPE_GRANT_FIELD: Record<string, string> = {
  memory_text: 'memory_text_with_site_notes',
  nudge_evidence: 'nudge_evidence_with_comments',
}

/** Decision-seam consent as returned by GET/PUT /api/decisions/consent.
 *  `enabled` is the keystone; `endpoint` is the address it was given for;
 *  `configured_endpoint` is where config.json points now; `permits` is whether a
 *  decision would actually be sent (both true and equal). */
export interface DecisionsConsentData {
  enabled: boolean
  endpoint: string
  configured_endpoint: string
  /** `configured_endpoint` is a literal loopback address. Absent on an older gateway. */
  loopback?: boolean
  /** The gate can ask the configured model now: false only for a local one that does not
   *  serve on that address. Absent on an older gateway. */
  serving?: boolean
  permits: boolean
  /** The administrator's policy refuses the configured model, which is why `permits`
   *  is false: not a moved address. Absent on an older gateway. */
  withdrawn?: boolean
  /**
   * Whether the owner consented to sending TOOL-CALL ARGUMENTS — the extra egress
   * category a sub-agent start's `model.route` question carries. Absent on a
   * gateway older than the scope, which reads as not consented; the keystone's own
   * absent value reads the same way, so a consent recorded before this existed
   * authorizes only what its owner reviewed.
   */
  tool_args?: boolean
  /**
   * Whether the owner consented to sending a WHOLE SLOT TRANSCRIPT — the conversation
   * text and every tool-call input in it — which is what `compaction.keep` scores.
   * Absent on a gateway older than the scope and reads as not consented, the same way
   * the keystone's own absent value does, so neither of the narrower yeses above is
   * ever read as this one.
   */
  compaction?: boolean
  /**
   * Whether the owner consented to sending THE TEXT OF RECALLED MEMORIES — the extra
   * egress category `memory.recall` needs. Absent reads as not consented, on the same
   * terms as `tool_args`: a recalled memory is text the agent wrote down in an earlier
   * conversation, so consent recorded against a message excerpt cannot stand for it.
   */
  memory_text?: boolean
  /**
   * Whether the owner consented to sending WAKE EVIDENCE — the transcript tail and
   * pull-request readings the `nudge.wake` judge screens a tick against. Absent reads
   * as not consented, on the same terms as the three above: this evidence comes from
   * sessions the loop WATCHES rather than the one the owner is talking in, so none of
   * the narrower yeses stands for it.
   */
  nudge_evidence?: boolean
  /**
   * Whether the owner consented to sending WHAT IS SAID NEAR THE DESKTOP AGENT -- an
   * utterance its hands-free session heard, the agent's last line and the name of the
   * app in front -- which `voice.addressed` judges. Absent reads as not consented: the
   * talk may be between people, so none of the yeses above stands for it.
   */
  desktop_text?: boolean
  /**
   * The two `browser.step` scopes, page outlines and screenshots. Both are reported
   * true when the keystone does not mention them -- on by default once consent
   * stands -- and false only for an explicit no.
   */
  browser?: boolean
  browser_images?: boolean
  /**
   * What the browser's steps send the configured address once consent stands for it:
   * now, or after Decisions is turned on. The gateway's own reading of the recorded
   * answers, the address and what the model takes. Absent on an older gateway.
   */
  browser_sends?: { outlines: boolean; screenshots: boolean }
  /** Scopes whose earlier grant lapsed: its description left out texts already sent. */
  lapsed_scopes?: string[]
  /**
   * One row per decision point this GATEWAY ships, projected from the seam's own
   * registry (`decisions/gate.py`). The card lists these rather than an array
   * written here, so a build that ships another point lights up a row with no
   * frontend edit — the same arrangement the Agent Harness tab uses for its
   * capability lines.
   *
   * Absent on a gateway older than the projection, which reads as no rows: the
   * overview then says the points cannot be listed rather than inventing a list.
   */
  points?: DecisionPointData[]
}

/** One decision point as the gateway reports it. */
export interface DecisionPointData {
  /** The gateway's identifier, e.g. `skills.select`. Also the decision log's. */
  id: string
  /**
   * The keystone scope this point needs on top of consent itself (`compaction`), or
   * null when consent alone is enough. The point's own panel draws its switch from
   * this, so a new scope needs no per-point branch here.
   */
  needs_scope: string | null
  /**
   * The EFFECTIVE answer, not a switch position: `active`, `needs_scope` (consent
   * stands but this point's egress category was never granted), or `off` (nothing
   * is sent at all — no consent, a moved endpoint, or a governance pin). Computed
   * server-side so the row and the gate cannot disagree.
   */
  status: string
  /** The oracle lane a two-lane row would answer on; absent when the row names none. */
  lane?: string
  /** The small-model lane's background runtime backend, as a chat slot reports it. */
  backend?: string
}

/**
 * Which side of a logged decision a reader's verdict is about. `jev` and
 * `baseline` are the two arms of a compared decision; `llm` is the small-model
 * lane's answer on `model.route`, filed apart from Jev's because it rates a
 * different judge.
 */
export type DecisionFeedbackSide = 'jev' | 'baseline' | 'llm'

/** A reader's verdict on one side. `null` retracts an earlier one. */
export type DecisionVerdictValue = 'right' | 'wrong' | null

/** One local System One model the card offers (`decisions/local_models.py`). */
export interface DecisionsLocalModel {
  id: string
  name: string
  model: string
  default_port: number
  /** Correct answers matched, as a percentage of Jev's, over all public items. */
  jev_relative_pct: number
  /** The same ratio on the hard tier alone. */
  hard_relative_pct: number
  peak_ram_gb: number
  /** Total machine memory at or above which the card recommends this preset. */
  recommended_total_ram_gb: number
  p50_secs: number
  p95_secs: number
  timeout_ms: number
  /** Bytes of weights the gateway downloads the first time the preset is chosen. */
  download_bytes: number
  /** Weights and environment are already on this machine. Absent on an older gateway. */
  installed?: boolean
  /** Every weight file is verified on this machine, even when its environment never built. Absent on an older gateway. */
  downloaded?: boolean
}

/** What the gateway is doing with the local model it runs (`decisions/local_runtime.py`). */
export type DecisionsRuntimeState = 'idle' | 'downloading' | 'installing' | 'starting' | 'running' | 'error'

export interface DecisionsRuntimeStatus {
  /** The preset being run, or `""` when none is. */
  preset: string
  state: DecisionsRuntimeState
  port: number
  bytes_done: number
  bytes_total: number
  /** Why it stopped, with the tail of the server log; set while `state` is `error`. */
  error: string
}

export interface DecisionsLocalRuntimeData {
  runtime: DecisionsRuntimeStatus
  /** Ids of the presets whose weights and environment are on this machine. */
  installed: string[]
}

export interface DecisionsProviderData {
  presets: DecisionsLocalModel[]
  /** This host's glibc and the one the presets' torch needs, when it is older; `null` otherwise. Absent on an older gateway. */
  host_glibc?: { found: string; required: string } | null
  /** `jev`, `none` (no decision model), a preset id, or `custom` for an address set by hand in config.json. */
  active: string
  configured_endpoint: string
  /** The configured address is a literal loopback one, so no TypeSafe API key is sent to it. */
  loopback?: boolean
  /** Policy allows the hosted provider: `capabilities.decisions`, the ceiling's endpoints list for its host and its `providers` entry. Absent on an older gateway. */
  hosted_permitted?: boolean
  /** Fleet policy allows a local preset (`capabilities.decisions_local`). Absent on an older gateway. */
  local_permitted?: boolean
  /** The gateway-run local server. Absent on an older gateway. */
  runtime?: DecisionsRuntimeStatus
  /** The parts of the configured `sagemaker://` address, when `active` is `sagemaker`. Absent on an older gateway. */
  sagemaker?: DecisionsSageMakerTarget | null
  /** `boto3` is installed, so a SageMaker endpoint can be used. Absent on an older gateway. */
  sagemaker_available?: boolean
  /** Policy permits a SageMaker runtime host in some region and the `providers` list allows SageMaker. Absent on an older gateway. */
  sagemaker_permitted?: boolean
  /** The configured SageMaker address is refused by the ceiling: its own regional host, or the `providers` list. */
  configured_refused?: boolean
  /**
   * Per decision model, by its allow-list id (`jev`, each preset id, `sagemaker`):
   * whether the administrator's policy allows it, every part of the ceiling that
   * governs it already combined. An address written by hand has no entry: the list
   * does not govern it. Absent on an older gateway.
   */
  provider_permitted?: Record<string, boolean>
  /**
   * When the dashboard surface refuses the configured model and a consent for it is
   * recorded: the surfaces with their own profile that still send to it, and whether
   * a surface with no profile of its own does. `null` otherwise. Absent on an older gateway.
   */
  still_sending?: { surfaces: string[]; unbound: boolean } | null
  /**
   * The decision models an edition added to the list, in its order. Only the ones the
   * gateway lists: an entry whose check says "hidden" is absent unless it is the saved
   * one. An entry the administrator's policy refuses is always listed, as not allowed
   * (`provider_permitted`), and its check is not run, so its row carries no reason and
   * no action. Absent on a gateway with no such entry, and on an older one.
   */
  entries?: DecisionsModelEntry[]
  /**
   * The id of the edition entry the config names. `active` is that id while the entry
   * can answer, and `none` while it is not available or the policy refuses it.
   */
  saved_entry?: string
}

/** One decision model an edition added (`kiro_crew/decision_models.py`). Its text is the edition's own. */
export interface DecisionsModelEntry {
  /** What the provider write takes as `preset`, and the entry's id in `provider_permitted`. */
  id: string
  label: string
  description: string
  /** What is sent and where. */
  consent_text: string
  /** `first`: above the built-in models. `last`: after them, before "No model". */
  position: string
  /** Its check says it is offered, so it can be picked. The gateway refuses a pick otherwise. */
  available: boolean
  /** Why it cannot be picked now; `''` when it can, or when the entry gave no reason. */
  reason: string
  /** One step the owner can take about it. Taking it never picks the entry. */
  action: { kind: string; label: string } | null
}

/** A SageMaker endpoint as the picker names it; the gateway builds the address. */
export interface DecisionsSageMakerTarget {
  endpoint_name: string
  region: string
  /** An AWS profile name from the local AWS config, or `""` for the default credentials. */
  profile: string
}

/** The answer to one connection test. `error` is a fixed word, `""` when `ok`. */
export interface DecisionsSageMakerTestResult {
  ok: boolean
  latency_ms: number
  error: string
  message: string
}

/** The provider body for a SageMaker endpoint: its parts, never an address. */
function sageMakerBody({ endpoint_name, region, profile }: DecisionsSageMakerTarget) {
  return profile ? { preset: 'sagemaker', endpoint_name, region, profile } : { preset: 'sagemaker', endpoint_name, region }
}

export function createDecisionsEndpoints({ get, post, put, del, j }: ClientTransport) {
  const consentRead = {
    // Decision-seam consent (Settings > Developer > Feature Previews). The switch
    // is a KEYSTONE, not a config path: see decisionsPreview.ts. The PUT returns
    // the state written so the card re-renders from server truth.
    getDecisionsConsent: () => get('/api/decisions/consent').then(j) as Promise<DecisionsConsentData>,
    // Which System One server the seam asks, and the local presets on offer.
    getDecisionsProvider: () => get('/api/decisions/provider').then(j) as Promise<DecisionsProviderData>,
    // What the gateway is doing with its local model. Polled while a model is being
    // prepared: unlike the provider read it writes no audit row and asks no governance.
    getDecisionsLocalRuntime: () =>
      get('/api/decisions/local-models/status').then(j) as Promise<DecisionsLocalRuntimeData>,
  }

  const scopesAndFeedback = {
    // A SCOPE on its own, with `enabled` deliberately OMITTED.
    // A per-point scope switch is not a review of an address, so it must not restate
    // consent to one; the gateway preserves the recorded switch and endpoint for an
    // absent `enabled`, and refuses the write outright (409, or 403 under a
    // governance pin) unless consent is already in force for the address config
    // names. So the omission can only ever move a scope under a consent that
    // already stands.
    // A yes goes in the field that names the description this page shows
    // (`SCOPE_GRANT_FIELD`); a no goes under the scope's name, which every gateway takes.
    // A yes also names the address its switch was shown for, which the gateway holds the
    // configured and the recorded one to (409). A no needs none and is always taken.
    saveDecisionsScope: (scope: string, value: boolean, endpoint: string) =>
      put('/api/decisions/consent', value ? { [SCOPE_GRANT_FIELD[scope] ?? scope]: true, endpoint } : { [scope]: false }).then(j) as Promise<DecisionsConsentData>,
    // The prior-conversation CEILING, on the keystone beside the switch it belongs to
    // and NOT through the config route. What it bounds is how much of the conversation
    // leaves the machine, so it is consent, and consent does not live in an
    // agent-writable file: config.json carries what the seam ASKS for and this number
    // is the ceiling that request is clamped to. `enabled` is omitted for the reason a
    // scope omits it -- raising a ceiling is not a review of an address -- so the
    // gateway preserves the recorded switch and endpoint and refuses the write unless
    // consent already stands for the address config names.
    saveDecisionsHistoryBudget: (chars: number, endpoint: string) =>
      put('/api/decisions/consent', { history_budget_chars: chars, ...(chars > 0 ? { endpoint } : {}) }).then(j) as Promise<DecisionsConsentData>,
    // One reader's verdict on one side of one decision, from the transcript's
    // decision strip. `verdict: null` takes an answer back, which is why the field
    // is nullable rather than absent — the server records the retraction.
    sendDecisionsFeedback: (turnId: string, verdict: DecisionVerdictValue, side: DecisionFeedbackSide) =>
      post('/api/decisions/feedback', { turn_id: turnId, verdict, side }).then(j) as Promise<unknown>,
    // Switch the provider to hosted Jev or a local preset. A preset id only, never a
    // URL or a port: the gateway picks the port and builds the address itself, which
    // is what keeps the dashboard from choosing an arbitrary destination for decision
    // state. A local preset is then downloaded, installed and started by the gateway.
    saveDecisionsProvider: (preset: string) =>
      put('/api/decisions/provider', { preset }).then(j) as Promise<DecisionsProviderData>,
    // A SageMaker endpoint by its parts; the gateway checks each and builds the
    // `sagemaker://` address itself. An empty profile is left out of the body.
    saveDecisionsSageMaker: (target: DecisionsSageMakerTarget) =>
      put('/api/decisions/provider', sageMakerBody(target)).then(j) as Promise<DecisionsProviderData>,
    // One fixed question to the endpoint those parts name; writes nothing.
    testDecisionsSageMaker: (target: DecisionsSageMakerTarget) =>
      post('/api/decisions/provider/sagemaker-test', sageMakerBody(target)).then(j) as Promise<DecisionsSageMakerTestResult>,
    // Delete a downloaded preset that is not in use, to give its disk space back.
    removeDecisionsLocalModel: (id: string) =>
      del(`/api/decisions/local-models/${encodeURIComponent(id)}`).then(j) as Promise<DecisionsProviderData>,
  }

  return { consentRead, scopesAndFeedback }
}
