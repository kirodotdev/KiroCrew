import { useId } from 'react'
import { i18nT } from '../../i18n/t'
import { NOVA_SONIC } from './NovaSonicSetup'

/** What the voice of the provider in use does: talk by itself and give work to agents, or take
 *  down what the person says for Kiro Crew's agent. Each is a short name and one press. The one
 *  that lets a spoken yes answer a card says who can give one, before it is picked too. That it sends
 *  more than the voice and listens while its tasks work is a line each while it is picked; the guide
 *  says the rest. */
export function LiveVoiceMode({ provider, name, converses, pending, onPick }: { provider: string; name: string; converses: boolean; pending: boolean; onPick: (converse: boolean) => void }) {
  const group = useId()
  const lineId = useId()
  const noteId = useId()
  // The one that may do the most comes first.
  const options: { key: string; converse: boolean; title: string; note?: string; lines?: string[] }[] = [
    {
      key: 'talks',
      converse: true,
      title: i18nT('desktopAgent.talk.talks'),
      note: i18nT('desktopAgent.talk.talks_anyone'),
      lines: [
        name === NOVA_SONIC ? i18nT('desktopAgent.talk.talks_sends') : i18nT('desktopAgent.talk.talks_sends_to', { provider }),
        i18nT('desktopAgent.talk.talks_listens'),
      ],
    },
    { key: 'reads', converse: false, title: i18nT('desktopAgent.talk.reads') },
  ]
  const lines = options.find(o => o.converse === converses)?.lines
  return (
    // no-config-key: keystone duplex_voice_choice.json, not a config path
    <div role="radiogroup" aria-label={i18nT('desktopAgent.talk.mode', { provider })} className="flex flex-wrap gap-x-4 gap-y-1.5 py-1.5" data-testid="live-voice-mode">
      {options.map(({ key, converse, title, note, lines: own }) => (
        <label key={key} className="flex cursor-pointer items-baseline gap-2 text-[13px] text-text">
          <input
            type="radio"
            name={group}
            checked={converses === converse}
            disabled={pending}
            onChange={() => onPick(converse)}
            aria-label={title}
            aria-describedby={[note && noteId, own && converses === converse && lineId].filter(Boolean).join(' ') || undefined}
            className="accent-[var(--accent)]"
            data-testid={`live-voice-${key}`}
          />
          <span>
            {title}
            {note && <span id={noteId} className="block text-[12px] text-muted" data-testid="live-voice-anyone">{note}</span>}
          </span>
        </label>
      ))}
      {lines && (
        <div id={lineId} className="basis-full text-[12px] text-muted" data-testid="live-voice-line">
          {lines.map(line => <p key={line} className="m-0">{line}</p>)}
        </div>
      )}
    </div>
  )
}
