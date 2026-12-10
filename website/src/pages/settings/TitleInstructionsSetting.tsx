/**
 * Settings ▸ Chat ▸ Sessions ▸ Title Instructions (`dashboard.title_instructions`).
 *
 * The built-in instructions, both title prompts around them and the length cap come
 * from the gateway, so the browser holds no copy of the prompt. The titler reads
 * the setting on every call, so a save applies to the next title.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { TITLE_PROMPT_QUERY_KEY } from '../../api/client/chat'
import ErrorNotice from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'
import { type KirocrewConfigShape, TITLE_INSTRUCTIONS_PATH } from './chatPanelOptions'
import { PromptInstructionsEditor } from './PromptInstructionsEditor'
import { setConfigPathValue } from './useOptimisticConfigPaths'

/** Blank lines between the first-title prompt and the refresh prompt in the preview. */
const PROMPT_SEPARATOR = '\n\n\n'

export function TitleInstructionsSetting() {
  const qc = useQueryClient()
  const config = useQuery<KirocrewConfigShape>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  const prompt = useQuery({
    queryKey: TITLE_PROMPT_QUERY_KEY,
    queryFn: () => api.titlePrompt(),
    // Changes only with a gateway update or `dashboard.language`, whose config
    // refresh frame re-reads it in every open dashboard.
    staleTime: Infinity,
  })
  const save = useMutation({
    mutationFn: (value: string) => api.patchConfig(TITLE_INSTRUCTIONS_PATH, value) as Promise<KirocrewConfigShape>,
    onSuccess: reply => {
      // The PATCH reply is the config already in force, so its value is what is stored.
      qc.setQueryData<KirocrewConfigShape>(['kirocrewConfig'], cached =>
        cached && setConfigPathValue(cached, TITLE_INSTRUCTIONS_PATH, reply.dashboard?.title_instructions ?? ''))
      void qc.invalidateQueries({ queryKey: ['kirocrewConfig'] })
    },
  })

  // No hand-off on the load error: unsaved drafts stay on this page (the editor's
  // own, and ChatPanel's `localRoleOther` / `localBudget` / `localKeepChars` around
  // this row), and leaving it to ask the agent would discard them.
  const loadError = prompt.isError ? i18nT('pages.settings.chatPanel.failed_to_load_title_instructions') : null

  // Only a first load with nothing cached replaces the editor. A re-read keeps it
  // mounted with its draft: one after a language change swaps the prompts in place,
  // and a failed one keeps the previous answer on screen under the load error.
  if (!prompt.data) {
    return loadError ? <ErrorNotice variant="inline" message={loadError} /> : null
  }
  const { prompts, default_instructions: defaultInstructions, max_chars: maxChars } = prompt.data
  return (
    <>
      <div>
        <PromptInstructionsEditor
          label={i18nT('pages.settings.chatPanel.title_instructions')}
          hint={i18nT('pages.settings.chatPanel.title_instructions_hint')}
          value={config.data?.dashboard?.title_instructions ?? ''}
          defaultText={defaultInstructions}
          buildPreview={instructions => prompts.map(p => p.before + instructions + p.after).join(PROMPT_SEPARATOR)}
          onSave={value => save.mutateAsync(value)}
          maxLength={maxChars}
          disabled={!config.data}
          busy={save.isPending}
          configKey="dashboard.title_instructions"
        />
        <p className="text-[12px] text-muted">{i18nT('pages.settings.chatPanel.title_instructions_limits')}</p>
      </div>
      <ErrorNotice variant="inline" message={loadError} />
      {/* No hand-off: the edited text is an unsaved draft in the box, and
          leaving the page to ask the agent would discard it. */}
      <ErrorNotice
        variant="inline"
        message={save.isError ? i18nT('pages.settings.chatPanel.failed_to_save_title_instructions') : null}
      />
    </>
  )
}
