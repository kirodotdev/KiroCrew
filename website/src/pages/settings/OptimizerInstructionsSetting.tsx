/**
 * Settings ▸ Chat ▸ Composer ▸ Optimize Prompt Instructions
 * (`agent.optimizer_instructions`).
 *
 * The built-in instructions, the fixed framing around them and the length cap come
 * from the gateway, so the browser holds no copy of the prompt. The optimizer reads
 * the setting on every call, so a save applies to the next optimize.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'
import { reportForError } from '../../utils/errorReport'
import { type KirocrewConfigShape, OPTIMIZER_INSTRUCTIONS_PATH } from './chatPanelOptions'
import { PromptInstructionsEditor } from './PromptInstructionsEditor'
import { setConfigPathValue } from './useOptimisticConfigPaths'

export function OptimizerInstructionsSetting() {
  const qc = useQueryClient()
  const config = useQuery<KirocrewConfigShape>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  const prompt = useQuery({
    queryKey: ['optimizer-instructions'],
    queryFn: () => api.optimizerInstructions(),
    // Built into the gateway: it changes only with a gateway update.
    staleTime: Infinity,
  })
  const save = useMutation({
    mutationFn: (value: string) => api.patchConfig(OPTIMIZER_INSTRUCTIONS_PATH, value) as Promise<KirocrewConfigShape>,
    onSuccess: reply => {
      // The PATCH reply is the config already in force, so its value is what is
      // stored. Only this path is written, so a late reply cannot revert another
      // row. The re-read is not awaited: the box stays editable through its retries.
      qc.setQueryData<KirocrewConfigShape>(['kirocrewConfig'], cached =>
        cached && setConfigPathValue(cached, OPTIMIZER_INSTRUCTIONS_PATH, reply.agent?.optimizer_instructions ?? ''))
      void qc.invalidateQueries({ queryKey: ['kirocrewConfig'] })
    },
  })

  // Only a first load with nothing cached replaces the editor. A failed re-read
  // keeps it mounted with its draft: the framing, the built-in text and the cap
  // it shows do not change while the gateway runs, so the cached answer holds.
  if (!prompt.data) {
    // No hand-off: the Composer page around this row stays mounted with
    // ChatPanel's unsaved `localBudget` (soft-stop budget) draft, and leaving the
    // page to ask the agent would discard it.
    return prompt.isError ? (
      <ErrorNotice
        variant="inline"
        message={i18nT('pages.settings.chatPanel.failed_to_load_optimize_prompt_instructions')}
        report={reportForError(prompt.error)}
      />
    ) : null
  }
  const { framing, default_instructions: defaultInstructions, max_chars: maxChars } = prompt.data
  return (
    <>
      <PromptInstructionsEditor
        label={i18nT('pages.settings.chatPanel.optimize_prompt_instructions')}
        hint={i18nT('pages.settings.chatPanel.optimize_prompt_instructions_hint')}
        value={config.data?.agent?.optimizer_instructions ?? ''}
        defaultText={defaultInstructions}
        buildPreview={instructions => framing + instructions}
        onSave={value => save.mutateAsync(value)}
        maxLength={maxChars}
        disabled={!config.data}
        busy={save.isPending}
        configKey="agent.optimizer_instructions"
      />
      {/* No hand-off: the edited text is an unsaved draft in the box, and
          leaving the page to ask the agent would discard it. */}
      <ErrorNotice
        variant="inline"
        message={save.isError ? i18nT('pages.settings.chatPanel.failed_to_save_optimize_prompt_instructions') : null}
        report={reportForError(save.error)}
      />
    </>
  )
}
