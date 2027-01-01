import { useCallback, useId, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ExternalLink } from 'lucide-react'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { SettingsSelect, SettingsToggle } from '../../components/settings'
import SpeechProviderNotice from '../../components/SpeechProviderNotice'
import { api } from '../../api/client'
import { isNotFoundError } from '../../api/apiError'
import { DUPLEX_VOICE_CHOICE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { registerModuleStateReset } from '../../lib/moduleStateReset'
import { parseSpeechProviders, speechProviderNotice, type SpeechProviderEntry } from '../../lib/speechProviders'
import { i18nT } from '../../i18n/t'
import NovaSonicSetup, { NOVA_SONIC, useNovaConsent } from './NovaSonicSetup'
import { LiveVoiceMode } from './LiveVoiceMode'

/** How many choices were pressed in this window, and what the last one was made over: the provider
 *  in use and the gateway's count of presses, those of other windows too. Outside the row, which goes
 *  away with its tab while a confirmation is on its way. */
let choices = 0
let pressedOver: { chosen: string; presses?: number } = { chosen: '' }
/** This window's last write, and the gateway's count at the last one that landed. */
let writing: Promise<unknown> = Promise.resolve()
let wrote = 0
registerModuleStateReset(() => { choices = 0; pressedOver = { chosen: '' }; writing = Promise.resolve(); wrote = 0 })
interface Write { name: string; converse?: boolean; acts?: boolean; press: number; /** It waited for AWS. */ late?: boolean }

/** Write a press. One that goes out at once is the newest. One that waited for AWS writes nothing over
 *  a newer choice: this window drops its own, and the gateway refuses it over another window's. */
async function write({ name, converse = false, acts = false, press, late }: Write): Promise<void> {
  let over: number | undefined
  if (late) {
    // An earlier press of this window is none that came meanwhile.
    await writing
    if (choices !== press) return
    if (pressedOver.presses !== undefined) over = Math.max(pressedOver.presses, wrote)
  }
  const how: [boolean?, number?, boolean?] = acts ? [true, over, true] : over !== undefined ? [converse, over] : converse ? [true] : []
  const sent = api.setDuplexVoiceChoice(name, ...how)
    .then(answer => { wrote = Math.max(wrote, answer.presses ?? 0) })
  writing = sent.catch(() => {})
  await sent
}

/** Live conversation: one switch, one line of what it uses and costs, and under it only what the
 *  person picks or has to do. What it does in detail is in the guide. The row holds no choice of its
 *  own: what it shows is the record, and each press writes it. */
export default function DuplexVoiceRow() {
  const queryClient = useQueryClient()
  const { data, error, refetch, isFetching } = useQuery({ queryKey: DUPLEX_VOICE_CHOICE_QUERY_KEY, queryFn: () => api.getDuplexVoiceChoice() })
  const save = useMutation({
    mutationFn: write,
    // Read again, not taken from the answer: another window may have pressed since.
    onSettled: () => queryClient.invalidateQueries({ queryKey: DUPLEX_VOICE_CHOICE_QUERY_KEY }),
  })
  /** A provider the person turned on whose account is still to be confirmed. */
  const [asking, setAsking] = useState('')
  /** The click count of the press on the switch: the second click of a double click is not a press. */
  const clicks = useRef(0)
  const uncount = useRef(() => {})
  /** A label's click comes first and the switch's own after it with no count, so only a count is
   *  kept. The link in the line under the name is no press on the switch. */
  const countClicks = useCallback((row: HTMLDivElement | null) => {
    uncount.current()
    const count = (e: MouseEvent) => { if (e.detail) clicks.current = (e.target as Element).closest('a') ? 0 : e.detail }
    row?.addEventListener('click', count, true)
    uncount.current = () => row?.removeEventListener('click', count, true)
  }, [])
  const hears = useId()
  // Read also while this computer lacks what it needs: a confirmation can be withdrawn then too.
  const nova = useNovaConsent(!!parseSpeechProviders(data?.providers)?.some(p => p.name === NOVA_SONIC))
  // A gateway without the route has no provider either. What was read before a failed read may
  // be another window's old choice, so no switch stands on it.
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
  const chosen = data.chosen ?? ''
  const granted = nova.data?.granted === true
  const usable = (p: SpeechProviderEntry) => p.available && (p.name !== NOVA_SONIC || granted)
  // A press shows at once. When it could not be saved, the record stands again.
  const saving = save.isPending ? save.variables.name : null
  const setUp = providers.some(p => p.name === asking && !usable(p)) ? asking : ''
  // The one in use hears until another one is set up and saved: the row stays with it until then.
  const shown = (saving && chosen) || (saving ?? (chosen || setUp))
  // The one the switch is about: the one just pressed, in use or being set up, or else the first.
  const current = providers.find(p => p.name === shown) ?? (missing && !shown ? undefined : providers[0])
  const own = current?.name === NOVA_SONIC
  // The one whose setup and status stand under it.
  const asked = saving === null && setUp ? providers.find(p => p.name === setUp) : current
  const novaAsked = asked?.name === NOVA_SONIC
  const on = saving === null ? !!shown || !!missing : !!saving
  // Picked, and its confirmation withdrawn elsewhere: nothing listens, so it does not work.
  const works = !!current && chosen === current.name && !(own && nova.data?.granted === false)
  const notice = on && asked ? speechProviderNotice(providers, asked.name) : null
  const pressed = () => {
    pressedOver = { chosen: saving ?? chosen, presses: data.presses }
    return (choices += 1)
  }
  /** Write *press*, which may have waited for AWS (*late*): anything pressed since stands. */
  const choose = (name: string, press: number | undefined, late: boolean) => {
    if (choices !== press) return
    setAsking('')
    // Confirmed again: the choice stands, with its way to talk.
    if (pressedOver.chosen === name) void queryClient.invalidateQueries({ queryKey: DUPLEX_VOICE_CHOICE_QUERY_KEY })
    else save.mutate({ name, press, late })
  }
  const pick = async (name: string) => {
    const press = pressed()
    const p = providers.find(entry => entry.name === name)
    if (p && usable(p)) return choose(name, press, false)
    setAsking(name)
    if (!p?.available || nova.data) return
    // AWS has not said yet whose account it is. A confirmed one goes on with this press, unless
    // the person pressed something else since; for any other the form asks.
    const { data: status } = await nova.refetch({ cancelRefetch: false })
    if (status?.granted) choose(name, press, true)
  }
  const toggle = (value: boolean) => {
    const twice = clicks.current >= 2
    clicks.current = 0
    if (twice) return
    if (value) {
      if (current) void pick(current.name)
      return
    }
    const press = pressed()
    setAsking('')
    // Always written, also with nothing on yet: the gateway counts it, so a turning on that still
    // waits for AWS, here or in another window, changes nothing any more.
    save.mutate({ name: '', press })
  }
  // The page's own link at its foot leads to the guide, which covers core's provider.
  const learnMore = own ? undefined : current?.learnMoreUrl
  const line = missing && !current
    ? i18nT('desktopAgent.card.live_voice_returns', { provider: missing })
    : own ? i18nT('desktopAgent.card.live_voice_cost') : current?.description
  return (
    // no-config-key: keystone duplex_voice_choice.json, not a config path
    <div role="group" aria-label={i18nT('desktopAgent.card.live_voice')} className="py-1.5 [overflow-wrap:anywhere]" data-testid="desktop-agent-live-voice">
      <div ref={countClicks}>
        {/* no-config-key: keystone duplex_voice_choice.json, not a config path */}
        <SettingsToggle
          label={i18nT('desktopAgent.card.live_voice')}
          description={(line || learnMore) && (
            <>
              {/* An edition's provider has its own words, as plain text. */}
              {line}{line && learnMore ? ' ' : ''}
              {learnMore && (
                <a href={learnMore} target="_blank" rel="noopener noreferrer" aria-label={i18nT('desktopAgent.card.live_voice_learn_more', { provider: current?.label || current?.name || '' })} className="inline-flex items-center gap-1 text-accent hover:underline">
                  {i18nT('components.redaction.coach_learn_more')} <ExternalLink size={12} aria-hidden="true" />
                </a>
              )}
            </>
          )}
          checked={on}
          describedBy={on && current ? hears : undefined}
          // Never busy: a pick that still asks its provider must not hold a Turn off back.
          onChange={toggle}
        />
      </div>
      {on && current && (
        <p id={hears} className="m-0 pb-1 text-[12px] text-muted" data-testid="desktop-agent-live-voice-hears">
          {/* With a voice that talks, a spoken yes answers a card, whoever says it. */}
          {works && current.converses ? i18nT('desktopAgent.talk.talks_anyone') : i18nT('desktopAgent.card.live_voice_hears')}
          {works && current.converses && !own && <> {i18nT('desktopAgent.talk.sends_to', { provider: current.label || current.name })}</>}
        </p>
      )}
      {on && providers.length > 1 && (
        <SettingsSelect
          label={i18nT('desktopAgent.card.live_voice_service')}
          value={current?.name ?? ''}
          options={providers.map(p => p.name)}
          optionLabels={providers.map(p => p.label || p.name)}
          onChange={name => { void pick(name) }}
          busy={save.isPending}
        />
      )}
      {current && works && current.converses && (
        <LiveVoiceMode provider={current.label || current.name} converses={data.converse === true} acts={data.converse === true && data.acts === true} pending={save.isPending} onPick={(converse, acts) => save.mutate({ name: current.name, converse, acts, press: pressed() })} />
      )}
      {notice && <SpeechProviderNotice entry={notice} testId="desktop-agent-live-voice-status" askAgent={false} />}
      {asked && novaAsked && nova.data && (asked.available || granted) && (on || granted) && (
        <NovaSonicSetup status={nova.data} on={on} onConfirm={pressed} onConfirmed={press => choose(NOVA_SONIC, press, true)} />
      )}
      {novaAsked && nova.isError && <ErrorNotice variant="inline" message={i18nT('components.awsConsentGate.status_failed')} testId="nova-sonic-unread" className="pb-1" />}
      <ErrorNotice variant="inline" message={save.isError ? i18nT('desktopAgent.card.save_failed') : null} testId="desktop-agent-live-voice-error" className="pb-1" />
    </div>
  )
}
