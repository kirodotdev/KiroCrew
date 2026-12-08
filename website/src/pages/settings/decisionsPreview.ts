/**
 * The Decisions card's read model.
 *
 * Two sources, deliberately, because the two values live in two different
 * places on the gateway and the split IS the security design:
 *
 * - **Consent** — whether Jev may be asked at all — is the KEYSTONE
 *   `decisions_consent.json`, read and written through `/api/decisions/consent`.
 *   It is not a config path: `config.json` is writable by an auto-approved agent
 *   shell, so a switch there could be flipped by a prompt-injected agent and the
 *   live config watcher would start sending message text off the machine. The
 *   keystone is mounted read-only in every sandbox and its only writer is the
 *   owner-only dashboard handler behind this card.
 * - **The sampling share** — `decisions.bucket` — comes from `config.json` through
 *   the ordinary config GET. It grants nothing on its own (it can only narrow what
 *   consent allows), so it stays a config value.
 *
 * Nothing is inferred from a legacy `decisions.preview` / `points.*.arm` section:
 * that experiment sampled for COMPARISON and is retired; reading its values as
 * consent would turn on egress from a value nobody wrote for it.
 */

/** The point that chooses which skill a message loads. */
export const DECISIONS_LIVE_POINT = 'skills.select'

/**
 * The point that chooses whether a message sent into a RUNNING turn steers it or
 * queues for the next one.
 *
 * Named here, beside the skill point, because both are identifiers the gateway
 * owns: the strip reader dispatches on them and the Decisions card names them, so
 * a second spelling in either place would be a record nobody renders.
 */
export const DECISIONS_STEER_POINT = 'message.steer'

/** The point that chooses which model tier a chat turn runs on.
 *
 *  Every DECIDING point consumes its answer, and each is reached only through a
 *  choice the owner makes somewhere else: a non-zero `skills.max_triggered` for
 *  the skill point, the send button's `Auto (decision model)` entry for the steer point, and
 *  the chat model picker's `Auto (decision model)` entry for this one. The switch on this
 *  card is what lets any of them be asked at all, never what arms one.
 */
export const DECISIONS_MODEL_POINT = 'model.route'

/**
 * The point that scores, at every AUTOMATIC compaction, which of the session's tool
 * calls would be worth keeping.
 *
 * Named beside the others because it is the gateway's own identifier: the compaction
 * card's record dispatches on it and the Decisions card names it, so a second spelling
 * in either place would be a record nobody renders.
 *
 * The one SHADOW point in the list. The four above are asked so their answer can be
 * used; this one is asked so the answer can be measured, and the compaction runs
 * identically whatever it says -- which is why it needs no arming choice anywhere, only
 * its own consent scope.
 */
export const DECISIONS_COMPACTION_POINT = 'compaction.keep'

/**
 * The point that chooses which of the memories vector similarity recalled reach
 * the prompt.
 *
 * Named here beside the others for the same reason: the strip reader dispatches on
 * it, so a second spelling anywhere would be a record nobody renders.
 */
export const DECISIONS_MEMORY_POINT = 'memory.recall'

/**
 * The point that screens an auto-nudge tick before it wakes the session that armed
 * the loop.
 *
 * Named here beside the others because the cross-layer guard requires it: a point
 * is an egress path, so some surface has to be able to say what was sent for it.
 *
 * The one point with TWO providers. Its own `decisions.nudge_wake.provider` chooses
 * between Jev, which this card's consent switch covers, and a small text-only model
 * on the provider the machine already uses, which needs no extra key and no second
 * endpoint consent. Either way the judge only decides whether a turn is spent: every
 * failure, timeout and refused answer fires the tick exactly as the plain timer
 * would, so the setting can remove turns and never silence a loop.
 */
export const DECISIONS_NUDGE_WAKE_POINT = 'nudge.wake'

/**
 * The point that helps the browser tool pick its next step (`browser_harness/decide.py`).
 *
 * Named here for the same cross-layer reason: the Decisions card lists it, with what
 * it sends, so the person can see that a browser op may reach the decision model.
 */
export const DECISIONS_BROWSER_STEP_POINT = 'browser.step'

/**
 * The point that tells whether an utterance the desktop agent's hands-free session
 * heard was meant for it (`computer_use/desktop_agent/addressed.py`).
 *
 * Named here for the same cross-layer reason: the Decisions card lists it, so the
 * person can see that what is said near the agent may reach the decision model.
 */
export const DECISIONS_VOICE_ADDRESSED_POINT = 'voice.addressed'

/**
 * Config path of the sampling share. One of the six `decisions.*` values the config
 * PATCH accepts, beside the three `model_route` tiers and the two `nudge_wake` keys;
 * the address and the credential are deliberately not among them.
 */
export const DECISIONS_BUCKET_PATH = 'decisions.bucket'

/**
 * Config path of the prior-conversation budget the seam ASKS for, in characters.
 *
 * Not what the card writes: the number that decides how much conversation may leave
 * is the CEILING on the keystone (`historyBudget` on the view,
 * `api.saveDecisionsHistoryBudget`), and `PATCH /api/config/kirocrew` does not
 * accept this path. Named here for the pointer line that tells a reader where the
 * asked-for value lives.
 */
export const DECISIONS_HISTORY_BUDGET_PATH = 'decisions.history_budget_chars'

/**
 * Config path of the address decisions are sent to.
 *
 * READ-ONLY from the dashboard, deliberately: `PATCH /api/config/kirocrew` excludes
 * `decisions.provider.*` so a dashboard caller cannot choose where the state a
 * decision point collects is sent, and `api_key` beside it is schema-sensitive, so
 * the masked read hands back a sentinel a write would clobber. The card shows the
 * address and names this path; an operator moves it in the file.
 */
export const DECISIONS_ENDPOINT_PATH = 'decisions.provider.endpoint'

/** Config path prefix of the tier-to-model map `model.route` reads. */
export const DECISIONS_MODEL_ROUTE_PATH = 'decisions.model_route'

/**
 * The three tiers `model.route` may answer with, in the order the panel draws
 * them. The point's CLOSED answer domain (`DECISION_MODEL_ROUTE_TIERS` in
 * `config/sections.py`), restated here because the panel needs one row per tier and
 * a tier the question never offers could never be answered.
 */
export const DECISIONS_MODEL_ROUTE_TIERS = ['simple', 'medium', 'complex'] as const

/** Config path of the judge's provider choice: which oracle answers `nudge.wake`. */
export const DECISIONS_NUDGE_WAKE_PROVIDER_PATH = 'decisions.nudge_wake.provider'

/** Config path of the model the judge's small-model lane runs on. */
export const DECISIONS_NUDGE_WAKE_MODEL_PATH = 'decisions.nudge_wake.llm_model'

/**
 * Config path of the routing judge's provider choice: which oracle puts a chat turn
 * in its tier at `model.route`. A SIBLING of the tier map rather than a key inside
 * it, because that map is `{tier: model_id}` and every reader walks it as one.
 */
export const DECISIONS_MODEL_ROUTE_JUDGE_PROVIDER_PATH = 'decisions.model_route_judge.provider'

/**
 * The judge's CLOSED provider domain, in the order the panel draws it
 * (`JUDGE_PROVIDERS` in `config/sections.py`). `auto` first because it is the
 * shipped default and the one choice that needs no knowledge of either provider:
 * Jev when this card's consent stands for it, the small model otherwise.
 */
export const DECISIONS_NUDGE_WAKE_PROVIDERS = ['auto', 'jev', 'llm'] as const

/**
 * The routing judge's picker options. `auto` is `jev` at this point, so it is shown
 * as the default, not offered: two entries with one behaviour would be a false choice.
 * The config still accepts `auto` (the shipped default).
 */
export const DECISIONS_MODEL_ROUTE_JUDGE_PROVIDERS = ['jev', 'llm'] as const

/**
 * The lane value the judge row carries when the SMALL MODEL is the one that would
 * answer (`gate.LANE_LLM`). A provider is what an owner picked; a lane is what the
 * gate resolved that pick to, and `auto` makes those different strings.
 */
export const DECISIONS_LANE_LLM = 'llm'

/** Which note says what the small model judges and what is sent to it. */
export type JudgeLaneNote = 'no_switch' | 'every_loop' | 'chosen_on' | 'automatic_on'

/**
 * The note for a row on which the small model judges, or `null` while the decision model
 * does or nobody does: a row that is not active (a share of 0%, no model to call, a
 * policy) has nobody answering, whichever lane it names.
 *
 * The row's `lane` is `gate.judge_lane`'s own answer. It names the small model for two
 * reasons: the owner chose it, or the judge is on Automatic and the decision model is not
 * armed. Either way a loop with conditions of its own is judged, and its text sent,
 * whatever the switches read (`judge_tick._judge_tick_is_quiet`), so every note says so,
 * `chosen_on` together with the block it brings into the switch's description.
 * *switchDrawn* is whether this panel draws its switch, which the note then speaks of: not
 * with Decisions off, after the address moved, or while the model is refused. Nor of one
 * that reads on (*switchOn*) while the gate judges no loop without conditions
 * (`everyLoop`): a local model that is still starting.
 */
export function judgeLaneNote(
  row: Pick<DecisionPointRow, 'lane' | 'status' | 'everyLoop'>,
  provider: string,
  switchDrawn: boolean,
  switchOn = false,
): JudgeLaneNote | null {
  if (row.lane !== DECISIONS_LANE_LLM || row.status !== POINT_ACTIVE) return null
  if (!switchDrawn) return row.everyLoop ? 'every_loop' : 'no_switch'
  if (switchOn && !row.everyLoop) return 'no_switch'
  return provider === DECISIONS_LANE_LLM ? 'chosen_on' : 'automatic_on'
}

/**
 * The one vault entry the provider credential may come from. `provider.api_key`
 * honours exactly `secret://TYPESAFE_API_KEY` and nothing else, because
 * `config.json` is agent-writable — so the card writes this NAME into the secrets
 * vault and never a value into config.
 */
export const DECISIONS_API_KEY_SECRET = 'TYPESAFE_API_KEY'

/**
 * Status a point row carries, as the gateway spells it. The EFFECTIVE answer, never
 * a switch position: `off` is every reason nothing would be sent.
 */
export const POINT_ACTIVE = 'active'
/** Consent stands, but this point's own egress category was never granted. */
export const POINT_NEEDS_SCOPE = 'needs_scope'
/** Everything is granted, but the selected model answers slower than this point waits. */
export const POINT_TOO_SLOW = 'too_slow'
/** Nothing is sent: no consent, a moved endpoint, or a governance pin. */
export const POINT_OFF = 'off'
/** The administrator's policy refuses every request of this point, whatever is granted. */
export const POINT_REFUSED = 'refused'

/** One decision point, as the overview list and its detail panel read it. */
export interface DecisionPointRow {
  /** The gateway's identifier, also the string a reader greps the decision log for. */
  id: string
  /** The keystone scope this point needs beyond consent itself, or `null`. */
  needsScope: string | null
  /** One of the four statuses above. An id this build does not know reads as `off`. */
  status: string
  /**
   * Which lane would answer, on the one point that has two. `null` on every other
   * point and on a gateway that does not send it.
   *
   * Read rather than derived because this side cannot derive it: `auto` resolves
   * against the Jev lane being ARMED for this point, which needs that point's own
   * evidence scope, and the card holds no reader for a scope the build may not
   * register. Deriving it from the switch names the Jev lane for a judge the gate
   * sends to the small model.
   */
  lane: string | null
  /**
   * Whether the small model also judges loops that name no condition, on the same point.
   * Read for the same reason: a build that locks the decision model off goes on under a
   * yes that stands, a policy that refuses it does not, and nothing else here tells the two
   * apart. Set only for an exact `true`.
   */
  everyLoop?: boolean
}

/**
 * The point rows out of a `GET /api/decisions/consent` body.
 *
 * Empty for a body that carries no `points` — an older gateway — and the card then
 * says the points cannot be listed rather than drawing a list written here. That is
 * the whole reason the rows come from the server: a build that ships another point
 * must light up a row with no edit on this side, so any array here would be a
 * second, quietly diverging registry.
 *
 * A row missing its `id` is dropped: there is nothing to label, nothing to grep the
 * log for, and no panel to open. An unknown `status` is kept as-is and renders as
 * `off` by the chip's own fallback — the fail-closed direction, since the alternative
 * is claiming a point is running on a word this build cannot read.
 */
export function readPoints(body: unknown): DecisionPointRow[] {
  const root = asRecord(body)
  const raw = root?.points
  if (!Array.isArray(raw)) return []
  const rows: DecisionPointRow[] = []
  for (const entry of raw) {
    const row = asRecord(entry)
    const id = typeof row?.id === 'string' ? row.id : ''
    if (!id) continue
    rows.push({
      id,
      needsScope: typeof row?.needs_scope === 'string' && row.needs_scope ? row.needs_scope : null,
      status: typeof row?.status === 'string' ? row.status : POINT_OFF,
      lane: typeof row?.lane === 'string' && row.lane ? row.lane : null,
      everyLoop: row?.every_loop === true || undefined,
    })
  }
  return rows
}

/** Bounds the backend clamps the sampling bucket to, restated for the reader. */
const BUCKET_MIN = 0
const BUCKET_MAX = 100

export interface DecisionsView {
  /**
   * Whether this gateway has the consent endpoint at all. An older gateway
   * (404 on the consent GET, or a config carrying only the retired `preview`
   * section) renders the switch disabled with the update notice.
   */
  supported: boolean
  /** The keystone's answer. Only an exact `true` reads as on. */
  enabled: boolean
  /**
   * Where a decision would be sent: the endpoint `config.json` names now. Shown
   * so the reader consents to an ADDRESS, not just to "sending".
   */
  configuredEndpoint: string
  /** Whether that address is on this machine, from the same answer; `null` on an older gateway. */
  loopback: boolean | null
  /** The gate's own answer to whether that model can be asked now; `null` on an older gateway. */
  serving: boolean | null
  /**
   * Consent was given, but for a different address than the config names now
   * (`provider.endpoint` was edited afterwards). Nothing is sent in this state;
   * the card says so and asks the owner to consent again.
   */
  endpointMoved: boolean
  /**
   * The administrator's policy refuses the model the config names, so nothing is
   * sent under the recorded consent. Told apart from `endpointMoved`: switching off
   * and on again cannot help here, since the gateway refuses the enabling write.
   */
  withdrawn: boolean
  /**
   * Sampling percentage worth PRINTING, or `null` when there is nothing to say.
   *
   * `null` covers the configs that mean "do not print a rate": the section or
   * field is absent (an older or hand-trimmed config), or it is not a whole
   * number in 0–100 (so the backend's own clamp decides, and this reader must not
   * guess which way). 100 IS printed: it is the shipped default, and "every
   * session" is the one share a reader deciding whether to consent most needs to
   * see.
   */
  bucket: number | null
  /**
   * Whether the owner consented to sending TOOL-CALL ARGUMENTS — the extra egress
   * category a sub-agent start's `model.route` question carries, and the only
   * thing that lets that question be asked.
   *
   * Read from the keystone's own answer rather than inferred from `enabled`: a
   * consent recorded before this scope existed reads `false` here, which is
   * exactly the state its owner agreed to, and the second switch must draw that
   * rather than a value it guessed.
   */
  toolArgs: boolean
  /**
   * Whether the owner consented to sending a WHOLE SLOT TRANSCRIPT — the conversation
   * text and every tool-call input in it — the category `compaction.keep` needs and
   * the only thing that lets it run.
   *
   * Read from the keystone's own answer and never inferred from `toolArgs`: that scope
   * was reviewed as the arguments of the one call about to run, so reading it as
   * permission for everything the session has run would widen egress with no new
   * choice.
   */
  compaction: boolean
  /**
   * Whether the owner consented to sending the text of recalled memories — the
   * `memory.recall` scope. Read on the same fail-closed terms as `toolArgs`: only a
   * literal `true` counts, so an older gateway and a keystone written before this
   * scope existed both read false, and the card draws the switch off for them.
   */
  memoryText: boolean
  /**
   * Whether the owner granted the wake judge's own scope: rows from the SESSIONS A
   * LOOP WATCHES, which is a different category from the three above -- those cover
   * the owner's own turn, and this one covers other sessions' transcripts. An exact
   * literal `true` again, so a keystone written before this scope existed reads
   * false and the card draws the switch off.
   */
  nudgeEvidence: boolean
  /**
   * Whether the owner granted `voice.addressed` its scope: what is said near the
   * desktop agent. An exact literal `true` again, so a keystone written before this
   * scope existed reads false and the card draws the switch off.
   */
  desktopText: boolean
  /**
   * The two `browser.step` scopes: the page OUTLINE of the agent's tab, and
   * SCREENSHOTS of it. Read as the server reports them: both are reported true when
   * the keystone does not mention them (on by default once consent stands), so the
   * card draws what the gate will do.
   */
  browser: boolean
  browserImages: boolean
  /**
   * The answer has no `browser_sends`, so it comes from an older gateway. The card then
   * promises nothing this version's gateway does, such as key screening.
   */
  olderGateway: boolean
  /**
   * What the browser's steps send this address once consent stands for it. An older
   * gateway's screenshot answer is about the address its consent stands for, so with none
   * for this one screenshots count as sent; its no to outlines holds for every address.
   * `null` for a gateway with no browser scopes. See `browserEgressLine`.
   */
  browserSends: { outlines: boolean; screenshots: boolean } | null
  /**
   * Scopes the owner turned on under an earlier description that named less, so the
   * card can say why the switch reads off. Empty for an owner who never did.
   */
  lapsedScopes: readonly string[]
  /**
   * The prior-conversation CEILING the owner reviewed, in characters.
   *
   * From the KEYSTONE, not from `config.json`. The two differ exactly when an agent
   * has raised the config value, and the keystone is the number that decides how
   * much conversation may leave: config says what the seam asks for, this says what
   * it is clamped to. Showing the config value would tell a reader a budget was in
   * force that the gate refuses to honour.
   *
   * 0 is the shipped default and means the message alone, so it is a real answer
   * rather than "nothing to say"; an absent or unusable field reads as 0, the
   * fail-closed direction.
   */
  historyBudget: number
  /**
   * The points this gateway ships, in its own order. Empty on a gateway that does
   * not project them, which the overview reports rather than papering over.
   */
  points: DecisionPointRow[]
}

const UNSUPPORTED: DecisionsView = {
  supported: false,
  enabled: false,
  configuredEndpoint: '',
  loopback: null,
  serving: null,
  endpointMoved: false,
  withdrawn: false,
  bucket: null,
  toolArgs: false,
  compaction: false,
  memoryText: false,
  nudgeEvidence: false,
  desktopText: false,
  browser: false,
  browserImages: false,
  olderGateway: false,
  browserSends: null,
  lapsedScopes: [],
  historyBudget: 0,
  points: [],
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

/**
 * The sampling rate out of a `GET /api/config/kirocrew` body, or `null` when the
 * config gives nothing printable.
 *
 * A percentage of 0 IS printable and is kept: "on, and sampling nobody" is a
 * state an operator can otherwise only discover by waiting for a log line that
 * never comes.
 */
export function readBucket(config: unknown): number | null {
  const root = asRecord(config)
  const decisions = root ? asRecord(root.decisions) : null
  const raw = decisions?.bucket
  if (typeof raw !== 'number' || !Number.isInteger(raw)) return null
  if (raw < BUCKET_MIN || raw > BUCKET_MAX) return null
  return raw
}

/**
 * Read consent out of a `GET /api/decisions/consent` body.
 *
 * `undefined` — the query has not resolved, or it failed (a 404 on an older
 * gateway included) — reads as unsupported, which is also how the card renders
 * it: a switch offered against a keystone the dashboard has not read yet would
 * be guessing at its own current state.
 *
 * Only an exact `true` turns the preview on. The backend writes nothing else,
 * and a hand-edited `"true"` or `1` in the keystone is refused there too; this
 * reader mirrors that so the card never shows "on" for a value the gate reads
 * as off.
 */
export function readConsent(body: unknown): Omit<DecisionsView, 'bucket' | 'points'> {
  const root = asRecord(body)
  if (!root || !('enabled' in root)) {
    return {
      supported: false,
      enabled: false,
      configuredEndpoint: '',
      loopback: null,
      serving: null,
      endpointMoved: false,
      withdrawn: false,
      toolArgs: false,
      compaction: false,
      memoryText: false,
      nudgeEvidence: false,
      desktopText: false,
      browser: false,
      browserImages: false,
      olderGateway: false,
      browserSends: null,
      lapsedScopes: [],
      historyBudget: 0,
    }
  }
  const enabled = root.enabled === true
  const configuredEndpoint = typeof root.configured_endpoint === 'string' ? root.configured_endpoint : ''
  // `permits` is the server's own verdict (enabled AND same address AND not refused
  // by policy). Read it rather than re-deriving equality here, so the card and the
  // gate cannot disagree about whether anything is being sent. `withdrawn` says the
  // refusal is the reason, which is not a moved address.
  const withdrawn = root.withdrawn === true
  const endpointMoved = enabled && root.permits !== true && !withdrawn
  // An exact `true`, like `enabled` above: this field decides whether a new
  // category of conversation content leaves the machine, so a truthy stand-in is
  // not a deliberate yes. An older gateway omits it entirely and reads as off.
  const toolArgs = root.tool_args === true
  // An exact `true` on the same terms, and read separately from `toolArgs`: this is
  // the widest of the three categories, so a truthy stand-in and a narrower yes are
  // both "no".
  const compaction = root.compaction === true
  // An exact `true` on the same terms again: a recalled memory is text the agent wrote
  // down in an earlier conversation, so neither scope beside this one stands for it.
  const memoryText = root.memory_text === true
  // An exact `true` on the same terms as the three above. Read separately from
  // `compaction` on purpose: that yes covered the owner's OWN transcript at their own
  // agent's compaction, and this one covers rows from sessions the loop watches.
  const nudgeEvidence = root.nudge_evidence === true
  // An exact `true` on the same terms: what is said near the desktop agent may be
  // talk between people, which no other yes covers.
  const desktopText = root.desktop_text === true
  // Exact `true`s as well; an older gateway omits both and they read as off.
  const browser = root.browser === true
  const browserImages = root.browser_images === true
  const sends = asRecord(root.browser_sends)
  const olderGateway = sends === null
  const browserSends = sends
    ? { outlines: sends.outlines === true, screenshots: sends.screenshots === true }
    : typeof root.browser === 'boolean'
      ? { outlines: browser, screenshots: browser && (browserImages || root.permits !== true) }
      : null
  const lapsedScopes = Array.isArray(root.lapsed_scopes)
    ? root.lapsed_scopes.filter((s): s is string => typeof s === 'string')
    : []
  // A whole non-negative number or nothing: an older gateway omits the field, and a
  // value nobody can read back as a budget is not one. 0 either way, which is the
  // shipped default and the least that can leave.
  const rawBudget = root.history_budget_chars
  const historyBudget =
    typeof rawBudget === 'number' && Number.isInteger(rawBudget) && rawBudget >= 0 ? rawBudget : 0
  return {
    supported: true,
    enabled,
    configuredEndpoint,
    loopback: typeof root.loopback === 'boolean' ? root.loopback : null,
    serving: typeof root.serving === 'boolean' ? root.serving : null,
    endpointMoved,
    withdrawn,
    toolArgs,
    compaction,
    memoryText,
    nudgeEvidence,
    desktopText,
    browser,
    browserImages,
    olderGateway,
    browserSends,
    lapsedScopes,
    historyBudget,
  }
}

/** Which sentence about the browser's two switches stands beside the main switch. */
export type BrowserEgressLine =
  | 'start_both'
  | 'start_outlines'
  | 'start_none'
  | 'agree_both'
  | 'agree_outlines'
  | 'agree_none'
  | 'off'
  | 'on_both'
  | 'on_outlines'
  | 'on_no_images'

/**
 * The line that says what the browser's switches do to the main one, from the answers
 * the gateway holds. While consent stands it names what is on; until then it names what
 * turning Decisions on also allows, because both switches are drawn only after that.
 * It is what the owner agrees to, so it does not depend on the share of sessions: at 0%
 * nothing goes yet, and raising the share asks nothing. `null` when the administrator
 * refuses the model, since turning the switch on starts nothing, and for a gateway with
 * no browser scopes. `decisionsGateTable.json` holds
 * the gate's own answer for each state, and a test holds this line to it.
 */
export function browserEgressLine(
  view: Pick<DecisionsView, 'enabled' | 'endpointMoved' | 'withdrawn' | 'browserImages' | 'browserSends'>,
): BrowserEgressLine | null {
  if (view.withdrawn) return null
  const sends = view.browserSends
  if (!sends) return null
  if (view.endpointMoved) {
    // The switch reads on, but for the address left behind: what starts something here is
    // agreeing to the new one.
    if (!sends.outlines) return 'agree_none'
    return sends.screenshots ? 'agree_both' : 'agree_outlines'
  }
  if (!view.enabled) {
    if (!sends.outlines) return 'start_none'
    return sends.screenshots ? 'start_both' : 'start_outlines'
  }
  if (!sends.outlines) return 'off'
  if (sends.screenshots) return 'on_both'
  return view.browserImages ? 'on_no_images' : 'on_outlines'
}

/** Combine the two reads into the card's one view. */
export function readDecisions(consentBody: unknown, config: unknown): DecisionsView {
  const consent = readConsent(consentBody)
  if (!consent.supported) return UNSUPPORTED
  return { ...consent, bucket: readBucket(config), points: readPoints(consentBody) }
}

/**
 * The tier-to-model map out of a `GET /api/config/kirocrew` body.
 *
 * Every tier is present in the result, and a tier the config does not name reads as
 * `''` — INHERIT, the turn keeps the model its session is already on. That is the
 * shipped default and the only default this file may carry: a concrete model id
 * would fail on the first prompt for every account not entitled to it, which is why
 * `code-review.yml` gates on one appearing in code at all.
 */
export function readModelRoute(config: unknown): Record<string, string> {
  const root = asRecord(config)
  const decisions = root ? asRecord(root.decisions) : null
  const route = decisions ? asRecord(decisions.model_route) : null
  const out: Record<string, string> = {}
  for (const tier of DECISIONS_MODEL_ROUTE_TIERS) {
    const raw = route?.[tier]
    out[tier] = typeof raw === 'string' ? raw : ''
  }
  return out
}

/**
 * Whether `decisions.model_route_derive` is on, out of a `GET /api/config/kirocrew`
 * body. Config-only and off by default.
 *
 * It is what routes a sub-agent start at all (`routed_spawn_model` returns before
 * asking anything while it is off), so the `tool_args` switch that consents to that
 * request is drawn only while this reads `true`. Only a literal `true` counts,
 * because `gate.model_route_derive` accepts nothing else: a hand-edited `"true"` or
 * `1` leaves every start unrouted, and a switch drawn for it would gate nothing.
 */
export function readModelRouteDerive(config: unknown): boolean {
  const root = asRecord(config)
  const decisions = root ? asRecord(root.decisions) : null
  return decisions?.model_route_derive === true
}

/**
 * The wake judge's two settings out of a `GET /api/config/kirocrew` body.
 *
 * `provider` falls back to the shipped `auto`, and an unknown word reads as `auto`
 * too, because that is what the backend's own normalizer does with it. `llmModel`
 * reads as `''` for INHERIT, on the same terms as a `model_route` tier.
 */
export function readNudgeWake(config: unknown): { provider: string; llmModel: string } {
  const lane = readLaneSection(config, 'nudge_wake')
  const rawModel = lane?.llm_model
  return {
    provider: readLaneProvider(lane),
    llmModel: typeof rawModel === 'string' ? rawModel : '',
  }
}

/** The routing judge's provider setting out of `decisions.model_route_judge`. */
export function readModelRouteJudge(config: unknown): { provider: string } {
  return { provider: readLaneProvider(readLaneSection(config, 'model_route_judge')) }
}

function readLaneSection(
  config: unknown,
  section: 'nudge_wake' | 'model_route_judge',
): Record<string, unknown> | null {
  const root = asRecord(config)
  const decisions = root ? asRecord(root.decisions) : null
  return decisions ? asRecord(decisions[section]) : null
}

function readLaneProvider(lane: Record<string, unknown> | null): string {
  // Normalized as the backend normalizes the word, so ` LLM ` reads as the lane it runs.
  const rawProvider = lane?.provider
  const word = typeof rawProvider === 'string' ? rawProvider.trim().toLowerCase() : ''
  return (DECISIONS_NUDGE_WAKE_PROVIDERS as readonly string[]).includes(word) ? word : 'auto'
}
