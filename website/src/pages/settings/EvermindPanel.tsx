import { useId, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Brain, Download, Upload } from 'lucide-react'

import { SettingsSection, SettingsCard, SettingsField } from '../../components/settings'
import SimpleSelect from '../../components/SimpleSelect'
import { Btn, Checkbox, ContentSkeleton, Toggle } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { useConfirm } from '../../components/ConfirmDialog'
import { api } from '../../api/client'
import { pickSessionFile } from '../../components/ImportSessionItem'
import { EVERMIND_QUERY_KEY, EVERMIND_VIEW_QUERY_KEY, useEvermindInfo } from '../../hooks/useEvermind'
import { useAppDispatch } from '../../store'
import { fetchSlots } from '../../store/dashboardSlice'
import { fmtNumber, fmtUnit } from '../../i18n/format'
import { downloadBlob } from '../../utils/download'
import { errMessage } from '../../utils/thunkError'
import { i18nT } from '../../i18n/t'
import { EvermindMemoryBrowser } from './EvermindMemoryBrowser'
import { EVERMIND_SUMMARY_MODEL_PATH, useEvermindSummaryModel } from './useEvermindSummaryModel'

/** How often the stats and the memory view re-read while this page is shown.
 *  React Query pauses the poll while the browser tab is hidden. */
const REFRESH_MS = 10_000

/** Which action's failure the shared notice reports (its title names the action). */
type FailedAction = 'toggle' | 'export' | 'import' | 'clear' | 'remove'

/**
 * Settings > Evermind: the switch, the memory tree's size, a browser over the
 * memory view, export, and the destructive pair (clear the memory, remove the
 * session). Its tab is listed while the `mc-preview-evermind` Feature Previews
 * flag is on (SettingsPage.tsx), the same ingress gate the Webhooks tab uses.
 *
 * Every write is a backend action, not a config path: enabling creates and pins
 * the `evermind` slot SERVER-side, disabling keeps the chat and its memory. So
 * the switch is a bare `Toggle` in a row rather than a `SettingsToggle` (there is
 * no `configKey` to name), and this file is waived from the settings search index
 * in settingsCoverage.test.ts; the Feature Previews card is the indexed entry.
 */
export function EvermindPanel() {
  const queryClient = useQueryClient()
  const dispatch = useAppDispatch()
  const { confirm, confirmDialog } = useConfirm()
  const enabledDescId = useId()
  const summaryModelId = useId()
  const summaryModel = useEvermindSummaryModel()
  const [failure, setFailure] = useState<{ action: FailedAction; message: string } | null>(null)

  const info = useEvermindInfo({ refreshMs: REFRESH_MS })
  const view = useQuery({
    queryKey: EVERMIND_VIEW_QUERY_KEY,
    queryFn: () => api.evermindView(),
    refetchInterval: REFRESH_MS,
    staleTime: REFRESH_MS / 2,
  })

  /** After a write: re-read the status, the view and every zoom (one prefix), and
   *  the slots, since enable/remove create or delete the session server-side. */
  const refreshAll = () => {
    void queryClient.invalidateQueries({ queryKey: EVERMIND_QUERY_KEY })
    void dispatch(fetchSlots())
  }
  const failWith = (action: FailedAction) => (err: unknown) =>
    setFailure({ action, message: errMessage(err) || i18nT('pages.settings.evermindPanel.action_failed') })

  const toggle = useMutation({
    mutationFn: (enabled: boolean) => api.setEvermindEnabled(enabled),
    onMutate: () => setFailure(null),
    onSuccess: refreshAll,
    onError: failWith('toggle'),
  })
  const exportMemory = useMutation({
    mutationFn: () => api.evermindExport(),
    onMutate: () => setFailure(null),
    onSuccess: ({ blob, filename }) => downloadBlob(blob, filename || 'evermind-memory.json'),
    onError: failWith('export'),
  })
  // Import a chat exported from Kiro Crew: a dry run first, so the confirm says
  // exactly how many lines the memory gains, then the same file for real.
  const importChat = useMutation({
    mutationFn: async (file: File) => {
      const plan = await api.importToEvermind(file, true)
      if (plan.duplicate) throw new Error(i18nT('pages.settings.evermindPanel.import_duplicate'))
      const before = info.data?.messages ?? 0
      const ok = await confirm({
        title: i18nT('pages.settings.evermindPanel.import_confirm_title'),
        body: (
          <div className="flex flex-col gap-2">
            <p className="m-0">
              {i18nT('pages.settings.evermindPanel.import_confirm_body', { title: plan.title, number: fmtNumber(before + plan.adds) })}
            </p>
            <p className="m-0" data-testid="evermind-import-cost">
              {i18nT('pages.settings.evermindPanel.import_confirm_cost', { number: fmtNumber(plan.summary_calls ?? 0) })}
            </p>
          </div>
        ),
        confirmLabel: i18nT('pages.settings.evermindPanel.import_confirm'),
      })
      return ok ? api.importToEvermind(file, false) : null
    },
    onMutate: () => setFailure(null),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: EVERMIND_QUERY_KEY })
    },
    onError: failWith('import'),
  })

  const clear = useMutation({
    mutationFn: () => api.clearEvermind(),
    onMutate: () => setFailure(null),
    onSuccess: refreshAll,
    onError: failWith('clear'),
  })
  const remove = useMutation({
    mutationFn: (forget: boolean) => api.removeEvermind(forget),
    onMutate: () => setFailure(null),
    onSuccess: refreshAll,
    onError: failWith('remove'),
  })

  const askClear = async () => {
    const ok = await confirm({
      title: i18nT('pages.settings.evermindPanel.clear_confirm_title'),
      body: i18nT('pages.settings.evermindPanel.clear_confirm_body'),
      confirmLabel: i18nT('pages.settings.evermindPanel.clear'),
    })
    if (ok) clear.mutate()
  }
  // The checkbox lives in the dialog body, which `confirm` captures once, so its
  // value is read back through a ref after the answer arrives.
  const forgetRef = useRef(false)
  const askRemove = async () => {
    forgetRef.current = false
    const ok = await confirm({
      title: i18nT('pages.settings.evermindPanel.remove_confirm_title'),
      body: (
        <div className="flex flex-col gap-3">
          <p className="m-0">{i18nT('pages.settings.evermindPanel.remove_confirm_body')}</p>
          <label className="flex items-center gap-2 cursor-pointer">
            <Checkbox data-testid="evermind-remove-forget" defaultChecked={false}
              onChange={e => { forgetRef.current = e.currentTarget.checked }} />
            <span>{i18nT('pages.settings.evermindPanel.remove_forget')}</span>
          </label>
        </div>
      ),
      confirmLabel: i18nT('pages.settings.evermindPanel.remove'),
    })
    if (ok) remove.mutate(forgetRef.current)
  }

  const data = info.data
  const enabled = data?.enabled === true
  const failureTitle = failure && {
    toggle: i18nT('pages.settings.evermindPanel.toggle_failed'),
    export: i18nT('pages.settings.evermindPanel.export_failed'),
    import: i18nT('pages.settings.evermindPanel.import_failed'),
    clear: i18nT('pages.settings.evermindPanel.clear_failed'),
    remove: i18nT('pages.settings.evermindPanel.remove_failed'),
  }[failure.action]

  return (
    <SettingsSection title={i18nT('settings.tabs.evermind.label')}>
      {confirmDialog}
      <SettingsCard>
        <div className="flex items-start gap-2">
          <Brain size={16} className="text-accent shrink-0 mt-0.5" aria-hidden="true" />
          <p className="text-[13px] text-muted m-0">{i18nT('pages.settings.evermindPanel.intro')}</p>
        </div>
        <div className="flex items-center justify-between gap-4 pt-3">
          <div className="min-w-0">
            <div className="text-[13px] font-semibold text-text">{i18nT('pages.settings.evermindPanel.enabled')}</div>
            <div id={enabledDescId} className="text-[12px] text-muted mt-0.5">{i18nT('pages.settings.evermindPanel.enabled_desc')}</div>
          </div>
          <Toggle
            checked={enabled}
            disabled={!data || toggle.isPending}
            label={i18nT('pages.settings.evermindPanel.enabled')}
            describedBy={enabledDescId}
            onChange={v => toggle.mutate(v)}
          />
        </div>
        {/* The summaries' own model, apart from the chat's: the same options, labels
            and optimistic save as the Chat panel's per-role model rows. A bare
            SimpleSelect in a SettingsField (not SettingsSelect) because this tab is
            preview-gated and kept out of the settings search index. */}
        <div className="pt-3">
          <SettingsField label={i18nT('pages.settings.evermindPanel.summary_model')}
            description={i18nT('pages.settings.evermindPanel.summary_model_desc')}
            hint={i18nT('pages.settings.chatPanel.role_model_auto_hint')}
            configKey={EVERMIND_SUMMARY_MODEL_PATH} controlId={summaryModelId}>
            <SimpleSelect
              id={summaryModelId}
              options={summaryModel.options}
              optionLabels={summaryModel.labels}
              value={summaryModel.shown}
              onChange={v => summaryModel.set(v)}
              disabled={!summaryModel.ready}
              aria-label={i18nT('pages.settings.evermindPanel.summary_model')}
              triggerFallback={summaryModel.labelOf(summaryModel.shown)}
            />
          </SettingsField>
          <ErrorNotice
            title={i18nT('pages.settings.evermindPanel.summary_model_failed')}
            message={summaryModel.error || null}
            askAgent
            onDismiss={summaryModel.dismissError}
            testId="evermind-summary-model-error"
            className="mt-1"
          />
        </div>
      </SettingsCard>

      <ErrorNotice
        title={failureTitle ?? undefined}
        message={failure?.message ?? null}
        askAgent
        onDismiss={() => setFailure(null)}
        testId="evermind-action-error"
        className="mb-2"
      />

      <SettingsCard>
        <div className="text-[13px] font-semibold text-text mb-2">{i18nT('pages.settings.evermindPanel.stats_title')}</div>
        {info.isPending ? <ContentSkeleton rows={2} /> : info.error ? (
          <ErrorNotice variant="inline" title={i18nT('pages.settings.evermindPanel.stats_failed')}
            message={errMessage(info.error)} askAgent testId="evermind-stats-error" />
        ) : (
          <dl className="grid grid-cols-2 sm:grid-cols-4 gap-3 m-0" data-testid="evermind-stats">
            <Stat label={i18nT('pages.settings.evermindPanel.stat_messages')} value={fmtNumber(data?.messages ?? 0)} />
            <Stat label={i18nT('pages.settings.evermindPanel.stat_view_size')}
              value={fmtUnit((data?.view_bytes ?? 0) / 1000, 'kilobyte', { maximumFractionDigits: 1 })} />
            <Stat label={i18nT('pages.settings.evermindPanel.stat_lines')} value={fmtNumber(data?.view_lines ?? 0)} />
            <Stat label={i18nT('pages.settings.evermindPanel.stat_pending')} value={fmtNumber(data?.pending_summaries ?? 0)} />
          </dl>
        )}
      </SettingsCard>

      <SettingsCard>
        <div className="flex items-center justify-between gap-3 mb-1">
          <div className="text-[13px] font-semibold text-text">{i18nT('pages.settings.evermindPanel.browser_title')}</div>
          <div className="flex items-center gap-2">
            <Btn onClick={() => pickSessionFile(file => importChat.mutate(file))}
              disabled={!enabled || importChat.isPending} data-testid="evermind-import"
              title={i18nT('pages.settings.evermindPanel.import_hint')}>
              <Upload size={13} className="lucide-inline" aria-hidden="true" /> {i18nT('pages.settings.evermindPanel.import')}
            </Btn>
            <Btn onClick={() => exportMemory.mutate()} disabled={exportMemory.isPending} data-testid="evermind-export">
              <Download size={13} className="lucide-inline" aria-hidden="true" /> {i18nT('pages.settings.evermindPanel.export')}
            </Btn>
          </div>
        </div>
        <p className="text-[12px] text-muted mt-0 mb-2">{i18nT('pages.settings.evermindPanel.browser_hint')}</p>
        {view.isPending ? <ContentSkeleton rows={3} /> : view.error ? (
          <ErrorNotice variant="inline" title={i18nT('pages.settings.evermindPanel.browse_failed')}
            message={errMessage(view.error)} askAgent testId="evermind-view-error" />
        ) : (
          <div className="max-h-[420px] overflow-y-auto">
            <EvermindMemoryBrowser lines={view.data?.lines ?? []} />
          </div>
        )}
      </SettingsCard>

      <SettingsCard>
        <div className="text-[13px] font-semibold text-danger mb-2">{i18nT('pages.settings.evermindPanel.danger_title')}</div>
        <div className="flex items-center justify-between gap-4 py-1.5">
          <div className="min-w-0">
            <div className="text-[13px] font-semibold text-text">{i18nT('pages.settings.evermindPanel.clear')}</div>
            <div className="text-[12px] text-muted mt-0.5">{i18nT('pages.settings.evermindPanel.clear_desc')}</div>
          </div>
          <Btn danger onClick={() => { void askClear() }} disabled={clear.isPending} data-testid="evermind-clear">
            {i18nT('pages.settings.evermindPanel.clear')}
          </Btn>
        </div>
        <div className="flex items-center justify-between gap-4 py-1.5">
          <div className="min-w-0">
            <div className="text-[13px] font-semibold text-text">{i18nT('pages.settings.evermindPanel.remove')}</div>
            <div className="text-[12px] text-muted mt-0.5">{i18nT('pages.settings.evermindPanel.remove_desc')}</div>
          </div>
          <Btn danger onClick={() => { void askRemove() }} disabled={remove.isPending || (!!data && !data.enabled && !data.slot_exists)}
            data-testid="evermind-remove">
            {i18nT('pages.settings.evermindPanel.remove')}
          </Btn>
        </div>
      </SettingsCard>
    </SettingsSection>
  )
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0">
      <dt className="text-[11px] text-muted">{label}</dt>
      <dd className="m-0 text-[15px] font-semibold text-text-strong tabular-nums">{value}</dd>
    </div>
  )
}
