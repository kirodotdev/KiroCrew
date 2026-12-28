/**
 * Settings ▸ Chat ▸ Model ▸ Task kinds: a model and a reasoning effort for each kind
 * of work a `spawn_run` call can name (`task_kind`, the backend's closed
 * `config.sections.TASK_KINDS`). Each pair writes the owner's
 * `agent.role_models.subagent_<kind>` / `agent.role_efforts.subagent_<kind>` pins
 * through the same optimistic config PATCH, write-time entitlement check and
 * effort gate as the Subagent Model and Effort rows above it.
 *
 * Unset is not Auto here: a kind with no pin defers to the next tier, the plain
 * subagent role (`model_choice._kind_role_pins` falls through to it), so its unset
 * value reads "Same as Subagent" and is written as `auto` / `''`, which the
 * backend reads as unset.
 *
 * The rows are written out one by one rather than mapped from a list:
 * `scripts/settingsExtract.ts` reads each row's label from its JSX and skips a
 * label it cannot resolve statically, so a mapped row would be missing from
 * Settings search and the guide's find_ui index.
 */
import { useMutation } from '@tanstack/react-query'
import { SettingsCard, SettingsGroupHeader, SettingsSelect } from '../../components/settings'
import { EFFORT_LEVELS, effortLabel, modelSupportsEffort } from '../../lib/effort'
import { i18nT } from '../../i18n/t'
import type { useOptimisticConfigPaths } from './useOptimisticConfigPaths'
import type { ChatPanelConfigOpts } from './useChatPanelModels'
import type { KirocrewConfigShape, TaskKind } from './chatPanelOptions'

type OptimisticOverlay = ReturnType<typeof useOptimisticConfigPaths>

type RowContext = {
  overlay: OptimisticOverlay
  optimisticConfigOpts: ChatPanelConfigOpts
  mcCfg: KirocrewConfigShape | undefined
  roleModelOptions: (shown: string, server: string) => string[]
  /** The model an unset kind's effort is judged against: the Subagent row's. */
  subagentEffortModel: string
}

/** One kind's model and effort pair: its shown values, options and writes. */
function useTaskKindRow(kind: TaskKind, ctx: RowContext) {
  const modelPath = `agent.role_models.subagent_${kind}`
  const effortPath = `agent.role_efforts.subagent_${kind}`
  const model = ctx.mcCfg?.agent?.role_models?.[`subagent_${kind}`] || 'auto'
  const shownModel = ctx.overlay.shown(modelPath, model)
  const modelOpts = ctx.roleModelOptions(shownModel, model)
  const modelMut = useMutation(
    ctx.optimisticConfigOpts(modelPath, () => i18nT('pages.settings.chatPanel.failed_to_save_role_model'))
  )
  const shownEffort = ctx.overlay.shown(effortPath, ctx.mcCfg?.agent?.role_efforts?.[`subagent_${kind}`] ?? '')
  // Same gate as the Subagent Effort row, one tier further down: the kind's own
  // model, else whatever the Subagent row would run it on.
  const effortSupported = modelSupportsEffort(shownModel !== 'auto' ? shownModel : ctx.subagentEffortModel)
  const effortMut = useMutation(
    ctx.optimisticConfigOpts(effortPath, () => i18nT('pages.settings.chatPanel.failed_to_save_role_effort'))
  )
  return { shownModel, modelOpts, modelMut, shownEffort, effortSupported, effortMut }
}

export function TaskKindModelRows({ index, ready, ...ctx }: RowContext & { index: number; ready: boolean }) {
  const coding = useTaskKindRow('coding', ctx)
  const research = useTaskKindRow('research', ctx)
  const writing = useTaskKindRow('writing', ctx)
  const review = useTaskKindRow('review', ctx)
  const same = i18nT('pages.settings.chatPanel.same_as_subagent')
  // SettingsSelect pairs a label to a value by INDEX, so each row's labels are
  // built from that row's own options.
  const modelLabels = (opts: string[]) => opts.map(m => (m === 'auto' ? same : m))
  const effortLabels = EFFORT_LEVELS.map(l => (l === '' ? same : effortLabel(l)))
  return (
    <>
      <SettingsGroupHeader title={i18nT('pages.settings.chatPanel.task_kinds')} size="sm" />
      <SettingsCard index={index}>
        <SettingsSelect
          label={i18nT('pages.settings.chatPanel.coding_model')}
          hint={i18nT('pages.settings.chatPanel.task_kind_coding_hint')}
          value={coding.shownModel}
          options={coding.modelOpts}
          optionLabels={modelLabels(coding.modelOpts)}
          onChange={v => coding.modelMut.mutate(v)}
          disabled={!ready}
          configKey="agent.role_models.subagent_coding"
        />
        <SettingsSelect
          label={i18nT('pages.settings.chatPanel.coding_effort')}
          hint={i18nT('pages.settings.chatPanel.task_kind_coding_hint')}
          value={coding.shownEffort}
          options={[...EFFORT_LEVELS]}
          optionLabels={effortLabels}
          onChange={v => coding.effortMut.mutate(v)}
          disabled={!ready || !coding.effortSupported}
          configKey="agent.role_efforts.subagent_coding"
        />
        <SettingsSelect
          label={i18nT('pages.settings.chatPanel.research_model')}
          hint={i18nT('pages.settings.chatPanel.task_kind_research_hint')}
          value={research.shownModel}
          options={research.modelOpts}
          optionLabels={modelLabels(research.modelOpts)}
          onChange={v => research.modelMut.mutate(v)}
          disabled={!ready}
          configKey="agent.role_models.subagent_research"
        />
        <SettingsSelect
          label={i18nT('pages.settings.chatPanel.research_effort')}
          hint={i18nT('pages.settings.chatPanel.task_kind_research_hint')}
          value={research.shownEffort}
          options={[...EFFORT_LEVELS]}
          optionLabels={effortLabels}
          onChange={v => research.effortMut.mutate(v)}
          disabled={!ready || !research.effortSupported}
          configKey="agent.role_efforts.subagent_research"
        />
        <SettingsSelect
          label={i18nT('pages.settings.chatPanel.writing_model')}
          hint={i18nT('pages.settings.chatPanel.task_kind_writing_hint')}
          value={writing.shownModel}
          options={writing.modelOpts}
          optionLabels={modelLabels(writing.modelOpts)}
          onChange={v => writing.modelMut.mutate(v)}
          disabled={!ready}
          configKey="agent.role_models.subagent_writing"
        />
        <SettingsSelect
          label={i18nT('pages.settings.chatPanel.writing_effort')}
          hint={i18nT('pages.settings.chatPanel.task_kind_writing_hint')}
          value={writing.shownEffort}
          options={[...EFFORT_LEVELS]}
          optionLabels={effortLabels}
          onChange={v => writing.effortMut.mutate(v)}
          disabled={!ready || !writing.effortSupported}
          configKey="agent.role_efforts.subagent_writing"
        />
        <SettingsSelect
          label={i18nT('pages.settings.chatPanel.review_model')}
          hint={i18nT('pages.settings.chatPanel.task_kind_review_hint')}
          value={review.shownModel}
          options={review.modelOpts}
          optionLabels={modelLabels(review.modelOpts)}
          onChange={v => review.modelMut.mutate(v)}
          disabled={!ready}
          configKey="agent.role_models.subagent_review"
        />
        <SettingsSelect
          label={i18nT('pages.settings.chatPanel.review_effort')}
          hint={i18nT('pages.settings.chatPanel.task_kind_review_hint')}
          value={review.shownEffort}
          options={[...EFFORT_LEVELS]}
          optionLabels={effortLabels}
          onChange={v => review.effortMut.mutate(v)}
          disabled={!ready || !review.effortSupported}
          configKey="agent.role_efforts.subagent_review"
        />
      </SettingsCard>
    </>
  )
}
