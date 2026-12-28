import type { ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, ExternalLink } from 'lucide-react'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import InfoTip from '../../components/InfoTip'
import SpeechProviderNotice from '../../components/SpeechProviderNotice'
import { api } from '../../api/client'
import { isNotFoundError } from '../../api/apiError'
import { DUPLEX_VOICE_CHOICE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { parseSpeechProviders, speechProviderNotice } from '../../lib/speechProviders'
import { i18nT } from '../../i18n/t'

/** Which one service listens and speaks in the panel's voice session: its name, what it hears
 *  and a button for each, and nothing when this edition has none and none is recorded. The row holds no choice
 *  of its own: what it shows is the record, and each press writes it. */
export default function DuplexVoiceRow() {
  const queryClient = useQueryClient()
  const { data, error, refetch, isFetching } = useQuery({ queryKey: DUPLEX_VOICE_CHOICE_QUERY_KEY, queryFn: () => api.getDuplexVoiceChoice() })
  const save = useMutation({
    mutationFn: (name: string) => api.setDuplexVoiceChoice(name),
    // Read again, not taken from the answer: another window may have pressed since.
    onSettled: () => queryClient.invalidateQueries({ queryKey: DUPLEX_VOICE_CHOICE_QUERY_KEY }),
  })
  // A gateway without the route has no provider either. What was read before a failed read may
  // be another window's old choice, so no button stands on it.
  if (error) {
    return isNotFoundError(error) ? null : (
      // No hand-off on any notice: the limit fields under More on this page hold drafts that commit on blur.
      <div className="flex flex-wrap items-center gap-2 py-1.5">
        <ErrorNotice variant="inline" message={i18nT('desktopAgent.card.live_voice_unread')} testId="desktop-agent-live-voice-unread" className="min-w-0" />
        <Btn onClick={() => { void refetch() }} disabled={isFetching} busy={isFetching} data-testid="desktop-agent-live-voice-retry">
          {i18nT('pages.settings.computerUsePanel.retry')}
        </Btn>
      </div>
    )
  }
  const providers = parseSpeechProviders(data?.providers) ?? []
  const missing = data?.missing ?? ''
  if (!data || (!providers.length && !missing)) return null
  const button = (name: string, label: string, spoken?: string) => (
    // The next button takes this one's place, so the second click of a double click is not a press.
    // Turn off waits for no pick: that one may still be asking its provider.
    <Btn onClick={e => { if (e.detail < 2) save.mutate(name) }} disabled={save.isPending && save.variables !== name && name !== ''} busy={save.isPending && save.variables === name} aria-label={spoken} className="max-w-full text-start">{label}</Btn>
  )
  // The card has another Turn off, so this one is read with the service's name.
  const turnOff = (provider: string) => button('', i18nT('pages.settings.remoteControlCard.turn_off'), i18nT('desktopAgent.card.live_voice_turn_off', { provider }))
  const row = (key: string, title: ReactNode, text: ReactNode, action: ReactNode, on = false) => (
    // Too narrow for both, the button goes under the text; a long name wraps in either.
    <div key={key} className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 py-1.5 [overflow-wrap:anywhere]" data-testid={`desktop-agent-live-voice-${key}`}>
      <div className="flex min-w-0 flex-1 basis-60 items-start gap-1.5">
        {on && <Check size={14} className="mt-0.5 shrink-0 text-ok-text" aria-hidden="true" />}
        <div className="min-w-0">
          <div className="text-[13px] text-text">{title}</div>
          <div className="text-[12px] text-muted">{text}</div>
        </div>
      </div>
      <span className="max-w-full">{action}</span>
    </div>
  )
  return (
    // no-config-key: keystone duplex_voice_choice.json, not a config path
    <div role="group" aria-label={i18nT('desktopAgent.card.live_voice')} className="py-1.5" data-testid="desktop-agent-live-voice">
      <div className="flex items-center gap-1.5 text-[13px] font-semibold text-text">
        {i18nT('desktopAgent.card.live_voice')}
        <InfoTip text={i18nT('desktopAgent.card.live_voice_tip', { speak: i18nT('desktopAgent.card.speak_replies') })} placement="top" />
      </div>
      {providers.map(p => {
        const provider = p.label || p.name
        const on = p.name === data.chosen
        const notice = speechProviderNotice(providers, p.name)
        return (
          <div key={p.name}>
            {row(p.name, on ? i18nT('desktopAgent.card.live_voice_on', { provider }) : provider, <>
              {i18nT('desktopAgent.card.live_voice_hears', { stop: i18nT('desktopAgent.panel.stop_listening'), speak: i18nT('desktopAgent.card.speak_replies') })}
              {/* The provider's own words, as plain text. */}
              {p.description && <span className="mt-0.5 block text-text">{p.description}</span>}
              {p.learnMoreUrl && (
                <a href={p.learnMoreUrl} target="_blank" rel="noopener noreferrer" aria-label={i18nT('desktopAgent.card.live_voice_learn_more', { provider })} className="mt-0.5 inline-flex items-center gap-1 text-accent hover:underline">
                  {i18nT('components.redaction.coach_learn_more')} <ExternalLink size={12} aria-hidden="true" />
                </a>
              )}
            </>, on ? turnOff(provider) : button(p.name, i18nT('desktopAgent.card.live_voice_use', { provider })), on)}
            {notice && <SpeechProviderNotice entry={notice} testId="desktop-agent-live-voice-status" askAgent={false} />}
          </div>
        )
      })}
      {missing && row('missing', <>
        {missing} <span className="text-[12px] text-muted">{i18nT('desktopAgent.card.live_voice_missing')}</span>
      </>, i18nT('desktopAgent.card.live_voice_returns', { provider: missing }), button('', i18nT('desktopAgent.card.live_voice_turn_off', { provider: missing })))}
      <ErrorNotice variant="inline" message={save.isError ? i18nT('desktopAgent.card.save_failed') : null} testId="desktop-agent-live-voice-error" className="pb-1" />
    </div>
  )
}
