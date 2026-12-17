import { SettingsToggle, SettingsSelect } from '../../components/settings'
import {
  DECISIONS_LANE_LLM,
  DECISIONS_MODEL_POINT,
  DECISIONS_MODEL_ROUTE_PATH,
  DECISIONS_MODEL_ROUTE_TIERS,
  DECISIONS_NUDGE_WAKE_POINT,
  DECISIONS_NUDGE_WAKE_PROVIDERS,
  POINT_ACTIVE,
  POINT_NEEDS_SCOPE,
  type DecisionPointRow,
} from './decisionsPreview'
import { i18nT } from '../../i18n/t'

/**
 * One decision point's own settings — the DETAIL half of the Decisions card.
 *
 * Split into its own module so the CARD can be mounted synchronously while this is
 * loaded on demand. Both halves of that matter and they pull in opposite directions:
 *
 *  - the card is synchronous, so a settings search deep link to
 *    `developer.decisions` finds its row as soon as the tab opens rather than
 *    once a chunk arrives.
 *  - this panel need not be, because nothing it draws is in the settings registry:
 *    every control here takes its label from a map keyed by the SERVER's id (the
 *    scope, the tier), which is what lets a gateway ship another point with no edit
 *    on this side — and is exactly why the extractor cannot index them.
 *
 * So the registry-indexed controls stay eager and the rest rides a boundary. There is
 * no state of its own here: the panel is a pure function of the row and the view, and
 * the card remounts it per point (`key={shown}`) so one point's draft or open
 * disclosure cannot decide the next one's.
 */
export interface DecisionsPointPanelProps {
  /** The point this panel is for, as the gateway projected it. */
  row: DecisionPointRow
  /** Its plain-words name, from the card's label map. */
  name: string
  /** One line of what it decides. */
  what: string
  /** Label and description for the scope it needs, keyed by the keystone's spelling. */
  scopeLabel: string | undefined
  scopeDescription: string | undefined
  /** Whether THIS point's scope is recorded. Never another point's. */
  scopeGranted: boolean
  /** Whether a scope control may be offered at all: consent stands for the address. */
  scopeOffered: boolean
  scopeDisabled: boolean
  onScopeChange: (value: boolean) => void
  /** `browser.step`'s second scope: screenshots of the agent's tab, on with the consent until turned off. */
  browserImages: boolean
  onBrowserImagesChange: (value: boolean) => void
  /** `model.route`'s tier map, the advertised models, and the labels for both. */
  modelRoute: Record<string, string>
  modelNames: string[]
  tierLabel: Record<string, string>
  inheritLabel: string
  tiersDisabled: boolean
  onTierChange: (tier: string, value: string) => void
  /** The judge point's provider and model, its option labels, and its writers. */
  judgeProvider: string
  judgeModel: string
  /**
   * INHERIT as the judge's picker must say it. Separate from `inheritLabel` above
   * because the two mean different models: a tier's empty value keeps the model the
   * SESSION would have used, while the judge's resolves the judge agent's own.
   */
  judgeInheritLabel: string
  judgeModelOptions: string[]
  providerLabel: Record<string, string>
  judgeDisabled: boolean
  onJudgeProviderChange: (value: string) => void
  onJudgeModelChange: (value: string) => void
  /**
   * The routing judge's provider and model (`decisions.model_route_judge`), its
   * own option labels, and its writers: the same two pickers the wake judge draws,
   * fed from `model.route`'s own section, because which oracle puts a turn in its
   * tier is a choice of its own.
   */
  routeJudgeProvider: string
  routeJudgeModel: string
  routeJudgeModelOptions: string[]
  /** INHERIT as the routing judge's model picker says it. */
  routeJudgeInheritLabel: string
  /** Option labels for the routing judge's provider picker, keyed as the wake judge's. */
  routeProviderLabel: Record<string, string>
  onRouteJudgeProviderChange: (value: string) => void
  onRouteJudgeModelChange: (value: string) => void
  /** A sentence per `config.json` path this card points at instead of controlling. */
}

/**
 * The line a two-lane point shows when the SMALL MODEL is the lane that runs.
 *
 * The card's frame speaks for the Jev endpoint -- its heading says "while this is
 * on" and its intro says nothing is sent while it is off -- and both are true of
 * every one-lane point. This lane is the exception, so the reader who has just seen
 * the row name the small model is told here which lane answers and where the state
 * goes. `model.route` passes `activeOnly`, so its note is drawn only while the row
 * is ACTIVE on that lane: a row pinned to `llm` under a keystone that is off names
 * its configured lane under an Off chip, and the note would describe a judge that is
 * not asked. The wake judge's note shows whenever its row names the `llm` lane.
 *
 * Only the note is shared between the two points. Their four `SettingsSelect`s stay
 * inline with a literal `label={i18nT('...')}` each, because that is what
 * `scripts/settingsExtract.ts` reads to index a control for settings search.
 */
function LaneNote({
  lane,
  status,
  activeOnly = false,
  note,
}: {
  lane: string | null
  status: string
  activeOnly?: boolean
  note: string
}) {
  if (lane !== DECISIONS_LANE_LLM || (activeOnly && status !== POINT_ACTIVE)) return null
  return <p className="text-[12px] text-muted m-0">{note}</p>
}

/** Option labels for a provider picker, keyed as the config spells the three words. */
function providerOptionLabels(labels: Record<string, string>): string[] {
  return DECISIONS_NUDGE_WAKE_PROVIDERS.map(p => labels[p] ?? p)
}

export function DecisionsPointPanel({
  row,
  name,
  what,
  scopeLabel,
  scopeDescription,
  scopeGranted,
  scopeOffered,
  scopeDisabled,
  onScopeChange,
  browserImages,
  onBrowserImagesChange,
  modelRoute,
  modelNames,
  tierLabel,
  inheritLabel,
  tiersDisabled,
  onTierChange,
  judgeProvider,
  judgeModel,
  judgeInheritLabel,
  judgeModelOptions,
  providerLabel,
  judgeDisabled,
  onJudgeProviderChange,
  onJudgeModelChange,
  routeJudgeProvider,
  routeJudgeModel,
  routeJudgeModelOptions,
  routeJudgeInheritLabel,
  routeProviderLabel,
  onRouteJudgeProviderChange,
  onRouteJudgeModelChange,
}: DecisionsPointPanelProps) {
  return (
    <>
      <div className="flex items-baseline justify-between gap-3 text-[13px]">
        {/* `title` as well as the text: the list track caps at 20rem and the longest
            point name is cut off there, so the full name has to be reachable on hover
            and to assistive tech from the heading too — a reader who cannot finish
            reading the name of the widest consent cannot decide about it. */}
        <span className="font-semibold text-text-strong" title={name}>
          {name}
        </span>
        {/* The identifier stays mono and untranslated — it is the string a reader greps
            the decision log for, and the muted prefix says so, since the token alone
            reads as a second, unexplained name. */}
        <span className="text-[11px] text-muted">
          {i18nT('pages.developer.featurePreviewsTab.decisions_point_logged_as')}{' '}
          <span className="font-mono" title={row.id}>
            {row.id}
          </span>
        </span>
      </div>
      <p className="text-[12px] text-text m-0">{what}</p>
      {/* Which control the overview's "needs your OK" chip meant. The chip is on the
          row and the switch is one level down, so without this line a reader is left to
          guess that opening the row was the way to give it — and that guess is the
          whole repair path for every point carrying a scope. */}
      {row.needsScope && scopeOffered && row.status === POINT_NEEDS_SCOPE && (
        <p className="text-[12px] text-text m-0">
          {i18nT('pages.developer.featurePreviewsTab.decisions_scope_is_the_ok')}
        </p>
      )}
      {/* The point's own egress SCOPE, where it has one. Drawn only while consent
          stands: with nothing being sent at all, a second egress control would describe
          a state that cannot happen, and the write would be refused anyway. */}
      {row.needsScope && scopeOffered && (
        <SettingsToggle
          label={scopeLabel ?? row.needsScope}
          description={scopeDescription}
          checked={scopeGranted}
          onChange={onScopeChange}
          disabled={scopeDisabled}
        />
      )}
      {/* `browser.step` carries a second, narrower egress switch of its own: images
          cannot be scrubbed the way the outline is, so screenshots need their own yes.
          Drawn on the terms the first switch is (consent stands, outlines on). */}
      {row.id === 'browser.step' && scopeOffered && scopeGranted && (
        <SettingsToggle
          label={i18nT('pages.developer.featurePreviewsTab.decisions_browser_images')}
          description={i18nT('pages.developer.featurePreviewsTab.decisions_browser_images_desc_summary')} hint={i18nT('pages.developer.featurePreviewsTab.decisions_browser_images_desc')}
          checked={browserImages}
          onChange={onBrowserImagesChange}
          disabled={scopeDisabled}
        />
      )}
      {/* `model.route` answers a TIER, and the tier-to-model map is what turns that
          answer into a model. Three pickers fed by the same advertised-model list every
          other picker reads, so an id that cannot run cannot be chosen — and INHERIT is
          the default, because a model id written into a build fails on the first prompt
          for every account not entitled to it. */}
      {row.id === DECISIONS_MODEL_POINT &&
        DECISIONS_MODEL_ROUTE_TIERS.map(tier => {
          const server = modelRoute[tier] ?? ''
          // A pinned model the backend does not advertise must stay selectable, or a
          // reader could not switch back to it.
          const opts = ['', ...modelNames.filter(m => m !== 'auto')]
          if (server && !opts.includes(server)) opts.splice(1, 0, server)
          return (
            <SettingsSelect
              key={tier}
              label={tierLabel[tier] ?? tier}
              configKey={`${DECISIONS_MODEL_ROUTE_PATH}.${tier}`}
              value={server}
              options={opts}
              // One array for both props: SettingsSelect pairs a label to a value by
              // INDEX, so they must read the same list.
              optionLabels={opts.map(m => (m === '' ? inheritLabel : m))}
              onChange={v => onTierChange(tier, v)}
              disabled={tiersDisabled}
            />
          )
        })}
      {/* Which oracle puts a turn in its tier, under the three pickers that say what
          each tier runs on. The two settings are independent: the judge only ever
          picks a tier, and the tier map above is the only thing a turn can be routed
          TO, so a small-model judge widens WHO answers and never WHAT. */}
      {row.id === DECISIONS_MODEL_POINT && (
        <>
          <LaneNote
            lane={row.lane}
            status={row.status}
            activeOnly
            note={i18nT('pages.developer.featurePreviewsTab.decisions_route_judge_lane_note')}
          />
          <SettingsSelect
            label={i18nT('pages.developer.featurePreviewsTab.decisions_route_judge_provider')}
            hint={i18nT(
              'pages.developer.featurePreviewsTab.decisions_route_judge_provider_desc',
            )}
            // A literal: the settings registry reads only literal props.
            configKey="decisions.model_route_judge.provider"
            value={routeJudgeProvider}
            options={[...DECISIONS_NUDGE_WAKE_PROVIDERS]}
            optionLabels={providerOptionLabels(routeProviderLabel)}
            onChange={onRouteJudgeProviderChange}
            disabled={judgeDisabled}
          />
          <SettingsSelect
            label={i18nT('pages.developer.featurePreviewsTab.decisions_route_judge_model')}
            hint={i18nT('pages.developer.featurePreviewsTab.decisions_route_judge_model_desc')}
            // A literal: the settings registry reads only literal props.
            configKey="decisions.model_route_judge.llm_model"
            value={routeJudgeModel}
            options={routeJudgeModelOptions}
            optionLabels={routeJudgeModelOptions.map(m => (m === '' ? routeJudgeInheritLabel : m))}
            onChange={onRouteJudgeModelChange}
            disabled={judgeDisabled}
          />
        </>
      )}
      {/* The wake judge's own two settings, drawn on the same terms as the routing
          judge's and NOT gated on consent: the `llm` lane sends to the model provider
          this machine already uses, so an owner with no Jev key has to be able to
          reach these while the consent switch is off. */}
      {row.id === DECISIONS_NUDGE_WAKE_POINT && (
        <>
          <LaneNote
            lane={row.lane}
            status={row.status}
            note={i18nT('pages.developer.featurePreviewsTab.decisions_judge_lane_note')}
          />
          <SettingsSelect
            label={i18nT('pages.developer.featurePreviewsTab.decisions_judge_provider')}
            hint={i18nT(
              'pages.developer.featurePreviewsTab.decisions_judge_provider_desc',
            )}
            // A literal: the settings registry reads only literal props.
            configKey="decisions.nudge_wake.provider"
            value={judgeProvider}
            options={[...DECISIONS_NUDGE_WAKE_PROVIDERS]}
            optionLabels={providerOptionLabels(providerLabel)}
            onChange={onJudgeProviderChange}
            disabled={judgeDisabled}
          />
          <SettingsSelect
            label={i18nT('pages.developer.featurePreviewsTab.decisions_judge_model')}
            hint={i18nT('pages.developer.featurePreviewsTab.decisions_judge_model_desc')}
            // A literal: the settings registry reads only literal props.
            configKey="decisions.nudge_wake.llm_model"
            value={judgeModel}
            options={judgeModelOptions}
            optionLabels={judgeModelOptions.map(m => (m === '' ? judgeInheritLabel : m))}
            onChange={onJudgeModelChange}
            disabled={judgeDisabled}
          />
        </>
      )}
      {/* The one setting this card does NOT offer a control for, on the one point that
          has one. A reader must not have to assume the card is the whole story, and the
          sentence names the `config.json` path they would grep for.

          A literal on this point rather than a per-row registry: one entry threaded
          through the payload, the reader and a props map to print one line is machinery
          the single case does not pay for. A second point needing one is when a map
          earns its place. */}
      {row.id === 'skills.select' && (
        <p className="text-[12px] text-muted m-0">
          {i18nT('pages.developer.featurePreviewsTab.decisions_pointer_skills_max_triggered')}
        </p>
      )}
    </>
  )
}
