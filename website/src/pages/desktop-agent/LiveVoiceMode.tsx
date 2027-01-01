import { useId } from 'react'
import { i18nT } from '../../i18n/t'

/** What the voice of the provider in use does: talk by itself, give work to agents and use the
 *  person's apps, the same without the apps, or take down what the person says for Kiro Crew's
 *  agent. Each is a short name, the one line that tells it from the others, and one press. What
 *  holds for the whole conversation stands once, above them (:func:`DuplexVoiceRow`), and the
 *  guide says the rest. */
export function LiveVoiceMode({ provider, converses, acts, pending, onPick }: { provider: string; converses: boolean; acts: boolean; pending: boolean; onPick: (converse: boolean, acts: boolean) => void }) {
  const group = useId()
  const lineId = useId()
  // The one that may do the most comes first.
  const options = [
    { key: 'works', converse: true, act: true, title: i18nT('desktopAgent.talk.works'), line: i18nT('desktopAgent.talk.works_line') },
    { key: 'talks', converse: true, act: false, title: i18nT('desktopAgent.talk.talks'), line: i18nT('desktopAgent.talk.talks_line') },
    { key: 'reads', converse: false, act: false, title: i18nT('desktopAgent.talk.reads'), line: i18nT('desktopAgent.talk.reads_line') },
  ]
  return (
    // no-config-key: keystone duplex_voice_choice.json, not a config path
    <div role="radiogroup" aria-label={i18nT('desktopAgent.talk.mode', { provider })} className="flex flex-col gap-1.5 py-1.5" data-testid="live-voice-mode">
      {options.map(({ key, converse, act, title, line }) => (
        <label key={key} className="flex cursor-pointer items-baseline gap-2 text-[13px] text-text">
          <input
            type="radio"
            name={group}
            checked={converse === converses && act === acts}
            disabled={pending}
            onChange={() => onPick(converse, act)}
            aria-label={title}
            aria-describedby={`${lineId}-${key}`}
            className="accent-[var(--accent)]"
            data-testid={`live-voice-${key}`}
          />
          <span>
            {title}
            <span id={`${lineId}-${key}`} className="block text-[12px] text-muted" data-testid="live-voice-line">{line}</span>
          </span>
        </label>
      ))}
    </div>
  )
}
