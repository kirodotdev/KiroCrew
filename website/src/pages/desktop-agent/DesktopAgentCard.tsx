import { useState, type ReactNode } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Check } from 'lucide-react'
import { SettingsSection, SettingsCard, SettingsToggle } from '../../components/settings'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { api } from '../../api/client'
import type { ComputerUseConfigSave, ComputerUsePermissions } from '../../api/client'
import type { DesktopAgentState } from '../../api/client/browserAndComputerUse'
import { useAppSelector } from '../../store'
import { DESKTOP_AGENT_SCREENSHOTS_HIGHLIGHT_ANCHOR } from '../../hooks/settingHighlightIds'
import { desktopAgentBridge, useDesktopAgentMicStatus, useDesktopAgentOffered, useDesktopAgentState } from '../../hooks/useDesktopAgent'
import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { openScreenRecordingWatch, sawScreenRecordingTurnOn, watchScreenRecording } from '../settings/computerUseSetup'
import { DesktopAgentShortcutRow } from './DesktopAgentShortcutRow'
import { useAskAppOpen } from './DesktopAgentAskAppOpen'
import DesktopAgentStartModeRow from './DesktopAgentStartModeRow'
import DuplexVoiceRow from './DuplexVoiceRow'
import PermissionsCard from './PermissionsCard'
import { i18nT } from '../../i18n/t'

export interface DesktopAgentCardProps {
  /** Computer Use is on (the keystone enable). */
  computerUseOn: boolean
  /** The gateway probe's grant readings, for the Screen Recording restart. */
  permissions: ComputerUsePermissions
  /** When the panel's config query last answered, for the Screen Recording restart. */
  configReadAt: number
  saving: boolean
  /** The panel's keystone write (`PUT /api/computer-use/config`), the one the
   *  Computer Use switch makes too. */
  onSave: (patch: Partial<ComputerUseConfigSave>) => void
  /** A policy holds Computer Use off, so its switch is greyed out. */
  computerUseLocked: boolean
  /** A System Settings pane opened or macOS asked: the panel restarts its grant poll. */
  onOpenSystemSettings: () => void
}

/** One setup step: its title (and a hint line under it), a check once done,
 *  and its buttons: *children* while it is not done, *undo* once it is. */
function Step({ title, hint, done, testId, undo, children }: { title: string; hint?: string; done: boolean; testId: string; undo?: ReactNode; children?: ReactNode }) {
  const actions = done ? undo : children
  return (
    <div className="flex items-center justify-between gap-2 py-1.5" data-testid={testId} data-done={done ? 'true' : 'false'}>
      <div className="flex min-w-0 items-center gap-1.5 text-[13px] text-text">
        {done && <Check size={14} className="shrink-0 text-ok-text" aria-hidden="true" />}
        <div className="min-w-0">
          <div>{title}</div>
          {hint && <div className="text-[12px] text-muted" data-testid={`${testId}-hint`}>{hint}</div>}
        </div>
        {done && <span className="sr-only">{i18nT('desktopAgent.card.done')}</span>}
      </div>
      {actions && <span className="flex shrink-0 items-center gap-2">{actions}</span>}
    </div>
  )
}

/** Short text for each way an Allow microphone click ends without the grant. */
const MIC_ERROR_KEY = {
  no_recent_input: 'desktopAgent.card.mic_click_again',
  unavailable: 'desktopAgent.card.mic_unavailable',
  denied: 'desktopAgent.card.mic_denied',
} as const

function MicStep() {
  const { status, refresh } = useDesktopAgentMicStatus()
  const [asking, setAsking] = useState(false)
  const [refusal, setRefusal] = useState<keyof typeof MIC_ERROR_KEY | ''>('')
  const granted = status === 'granted'
  // Only from the click: the app asks macOS only right after real input.
  const ask = () => {
    const bridge = desktopAgentBridge()
    if (!bridge) return
    setAsking(true)
    bridge.askMic().then(
      answer => setRefusal(answer.granted ? '' : answer.error || 'denied'),
      () => setRefusal('unavailable'),
    ).finally(() => {
      setAsking(false)
      void refresh()
    })
  }
  const line = refusal || (status === 'denied' || status === 'restricted' ? 'denied' : '')
  return (
    <>
      <Step title={i18nT('desktopAgent.card.step_mic')} done={granted} testId="desktop-agent-step-mic">
        <Btn onClick={ask} disabled={asking} busy={asking} data-testid="desktop-agent-ask-mic">{i18nT('desktopAgent.card.allow')}</Btn>
      </Step>
      {/* No hand-off: the limit fields under More on this page (`draftNodes` /
          `draftWidth` in ComputerUsePanel) hold drafts that commit on blur. */}
      {!granted && line && (
        <ErrorNotice variant="inline" message={i18nT(MIC_ERROR_KEY[line])} testId="desktop-agent-mic-error" className="pb-1" />
      )}
    </>
  )
}

/** Whether the gateway's probe saw Screen Recording turn on under the gateway
 *  that runs now, which macOS applies only once the app is quit and reopened:
 *  the setup dialog's restart rule (`watchScreenRecording`). */
function useScreenRecordingRestart(permissions: ComputerUsePermissions, configReadAt: number): boolean {
  const gatewayStart = useAppSelector(s => s.dashboard.status?.start_time)
  const [srWatch, setSrWatch] = useState(() => openScreenRecordingWatch(gatewayStart))
  const watched = watchScreenRecording(srWatch, gatewayStart, permissions, configReadAt)
  if (watched !== srWatch) setSrWatch(watched)
  return sawScreenRecordingTurnOn(watched, permissions)
}

/** Turns Computer Use on, or back off once it is on, with the same write its
 *  switch makes. */
function SetComputerUse({ on, saving, locked, onSave }: { on: boolean; saving: boolean; locked: boolean; onSave: DesktopAgentCardProps['onSave'] }) {
  const [asked, setAsked] = useState(false)
  return (
    <Btn
      onClick={() => { setAsked(true); onSave({ enabled: on }) }}
      disabled={saving || locked}
      busy={saving && asked}
      data-testid={on ? 'desktop-agent-turn-on-computer-use' : 'desktop-agent-turn-off-computer-use'}
    >
      {i18nT(on ? 'desktopAgent.turn_on' : 'pages.settings.remoteControlCard.turn_off')}
    </Btn>
  )
}

/**
 * Settings > Computer Use: the desktop agent's setup, as steps. Shown only in
 * the macOS desktop app that started this gateway (`desktopAgentAPI` with
 * `offered`). Settings search does not index it, since most windows never show
 * it.
 */
export default function DesktopAgentCard(props: DesktopAgentCardProps) {
  const offered = useDesktopAgentOffered()
  const { state, failed: stateFailed, refetch: refetchState } = useDesktopAgentState(offered)
  const screenRecordingRestart = useScreenRecordingRestart(props.permissions, props.configReadAt)
  const askApp = useAskAppOpen()
  const [rereading, setRereading] = useState(false)
  const queryClient = useQueryClient()
  const speak = useMutation({
    mutationFn: (value: boolean) => api.patchConfig('computer_use.desktop_agent.speak_replies', value),
    onMutate: value => {
      queryClient.setQueryData<DesktopAgentState>(DESKTOP_AGENT_STATE_QUERY_KEY, prev => (prev ? { ...prev, speak_replies: value } : prev))
    },
    onSettled: () => { void queryClient.invalidateQueries({ queryKey: DESKTOP_AGENT_STATE_QUERY_KEY }) },
  })
  if (!offered) return null
  const { computerUseOn, computerUseLocked, saving, onSave, onOpenSystemSettings } = props
  const screenshots = state?.screenshots === true
  const reread = () => {
    setRereading(true)
    void refetchState().finally(() => setRereading(false))
  }
  const setScreenshots = (value: boolean) => {
    queryClient.setQueryData<DesktopAgentState>(DESKTOP_AGENT_STATE_QUERY_KEY, prev => (prev ? { ...prev, screenshots: value } : prev))
    onSave({ desktop_agent_screenshots: value })
  }
  return (
    <SettingsSection title={i18nT('desktopAgent.ask')} action={askApp.button}>
      {askApp.error}
      <SettingsCard>
        <div data-testid="desktop-agent-card">
          <Step
            title={i18nT('desktopAgent.card.step_computer_use')}
            hint={i18nT('desktopAgent.card.step_computer_use_hint')}
            done={computerUseOn}
            testId="desktop-agent-step-computer-use"
            undo={<SetComputerUse on={false} saving={saving} locked={computerUseLocked} onSave={onSave} />}
          >
            <SetComputerUse on saving={saving} locked={computerUseLocked} onSave={onSave} />
          </Step>
          <div className="py-1.5">
            {/* No hand-off: the limit fields under More on this page hold drafts that commit on blur. */}
            <DesktopAgentShortcutRow label={i18nT('desktopAgent.card.step_shortcut')} step handoff={false} />
          </div>
          <MicStep />
          {/* No hand-off: the limit fields under More on this page (`draftNodes` /
              `draftWidth` in ComputerUsePanel) hold drafts that commit on blur. */}
          <PermissionsCard screenRecordingRestart={screenRecordingRestart} onAsked={onOpenSystemSettings} handoff={false} />
          {/* The two switches below read the State: a read that failed through its
              retries leaves them off and greyed out, so it says so here.
              No hand-off: the limit fields under More on this page hold drafts that commit on blur. */}
          {stateFailed && (
            <div className="flex flex-wrap items-center gap-2 py-1.5">
              <ErrorNotice variant="inline" message={i18nT('desktopAgent.card.state_failed')} testId="desktop-agent-state-error" className="min-w-0" />
              <Btn onClick={reread} disabled={rereading} busy={rereading} data-testid="desktop-agent-state-retry">
                {i18nT('pages.settings.computerUsePanel.retry')}
              </Btn>
            </div>
          )}
          <div data-setting-key={DESKTOP_AGENT_SCREENSHOTS_HIGHLIGHT_ANCHOR}>
            {/* no-config-key: keystone computer_use.json leaf, not a config path */}
            <SettingsToggle
              label={i18nT('desktopAgent.card.screenshots')}
              hint={i18nT('desktopAgent.card.screenshots_tip')}
              checked={screenshots}
              onChange={setScreenshots}
              disabled={saving || !state}
            />
          </div>
          <SettingsToggle
            label={i18nT('desktopAgent.card.speak_replies')}
            configKey="computer_use.desktop_agent.speak_replies"
            checked={state?.speak_replies === true}
            onChange={value => speak.mutate(value)}
            disabled={!state}
            busy={speak.isPending}
          />
          {/* No hand-off: the limit fields under More on this page hold drafts that commit on blur. */}
          <ErrorNotice variant="inline" message={speak.isError ? i18nT('desktopAgent.card.save_failed') : null} testId="desktop-agent-speak-error" className="pb-1" />
          <DesktopAgentStartModeRow />
          <DuplexVoiceRow />
        </div>
      </SettingsCard>
    </SettingsSection>
  )
}
