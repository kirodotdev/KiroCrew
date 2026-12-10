import { useState, useEffect, useRef } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Check } from 'lucide-react'
import { api } from '../../api/client'
import { Card, CardTitle, Btn } from '../../components/ui'
import InfoTip from '../../components/InfoTip'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { useProvider } from '../../providers'
import { useSidePanelLeaveGuard } from '../../components/SidePanelLayout'
import { useConfirm } from '../../components/ConfirmDialog'

import { i18nT } from '../../i18n/t'
import { saveFailureText } from '../../api/apiError'
export default function AgentCfgTab() {
  const provider = useProvider()
  const queryClient = useQueryClient()
  const { data: loadedCfg = '' } = useQuery({
    queryKey: ['agent-config'],
    queryFn: () => api.agentConfig().then(d => JSON.stringify(d, null, 2)),
  })
  const [cfg, setCfg] = useState('')
  // The text the file holds as far as this editor knows: the first loaded text,
  // then the text of each successful save. Null until the first load lands.
  const [savedCfg, setSavedCfg] = useState<string | null>(null)
  const [saveError, setSaveError] = useState('')
  const [validationNotice, setValidationNotice] = useState('')
  const initializedRef = useRef(false)
  // A refetch must preserve the user's draft, including an empty editor. The
  // saved copy is recorded even when a draft typed before the load is kept.
  useEffect(() => {
    if (!loadedCfg) return
    setSavedCfg(prev => prev ?? loadedCfg)
    if (!initializedRef.current) {
      initializedRef.current = true
      setCfg(loadedCfg)
    }
  }, [loadedCfg])

  // A Settings rail click unmounts this editor and its text. The shell needs a
  // synchronous answer, so an edited draft refuses the leave and asks. Discard
  // puts the saved text back and finishes the leave when the layout can replay
  // it; otherwise the person repeats it.
  const { confirm, confirmDialog } = useConfirm()
  const dirty = cfg !== (savedCfg ?? '')
  // A reload or a tab close destroys the same edit; beforeunload is all the platform offers.
  useEffect(() => {
    if (!dirty) return
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])
  // Read after the dialog closes: the first load may land while it is open.
  const savedRef = useRef(savedCfg)
  savedRef.current = savedCfg
  const configFileLabel = i18nT('pages.overview.agentCfgTab.agent_config_file', { file: provider.labels.configFile })
  useSidePanelLeaveGuard(proceed => {
    if (!dirty) return true
    void confirm({
      title: i18nT('pages.overview.promptsTab.discard_unsaved_changes'),
      body: configFileLabel,
      confirmLabel: i18nT('pages.overview.mcpTab.discard'),
    }).then(ok => {
      if (!ok) return
      setCfg(savedRef.current ?? '')
      proceed?.()
    })
    return false
  }, dirty)

  const saveMut = useMutation({
    mutationFn: (config: object) => api.saveAgentConfig(config),
    onSuccess: () => { queryClient.invalidateQueries({ queryKey: ['agent-config'] }) },
    onError: (err: unknown) => { setSaveError(saveFailureText(err, i18nT('pages.overview.agentCfgTab.save_failed'))) },
  })

  return (
    <Card>{confirmDialog}<CardTitle>{configFileLabel} <InfoTip text={i18nT('pages.overview.agentCfgTab.agent_config_tip', { process: provider.labels.sessionProcess })} /> <Btn onClick={() => {
      setSaveError('')
      setValidationNotice('')
      try { const config = JSON.parse(cfg); saveMut.mutate(config, { onSuccess: () => setSavedCfg(cfg) }) } catch { saveMut.reset(); setValidationNotice(i18nT('pages.overview.agentCfgTab.invalid_json')) }
    }}>{saveMut.isSuccess ? <><Check className="lucide-inline" /> {i18nT('pages.overview.agentCfgTab.saved')}</> : i18nT('pages.overview.agentCfgTab.save')}</Btn></CardTitle>
      <StatusNotice message={validationNotice} onDismiss={() => setValidationNotice('')} className="mb-2" testId="agent-config-validation-notice" />
      {/* No hand-off: the editor below holds unsaved config JSON. */}
      <ErrorNotice message={saveError} onDismiss={() => setSaveError('')} className="mb-2" testId="agent-config-save-error" />
      <textarea aria-label={i18nT('pages.overview.agentCfgTab.agent_config_json')} className="w-full bg-bg-elevated border border-border rounded-md p-3 text-text font-mono text-[13px] outline-hidden resize-y leading-normal transition-colors focus-ring" rows={16} value={cfg} onChange={e => { initializedRef.current = true; setCfg(e.target.value) }} placeholder={i18nT('pages.overview.agentCfgTab.loading')} />
    </Card>
  )
}
