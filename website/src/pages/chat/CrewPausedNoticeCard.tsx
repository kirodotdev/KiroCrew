import { memo } from 'react'
import { CircleStop, Pause } from 'lucide-react'

import { useCrewMode } from '../../hooks/usePreviewFlag'
import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'

/** One dropped piece (`src/kiro_crew/dashboard/remote_ended.py`), masked and cut there. */
type DroppedItem = { kind: string; text: string }
/** How many of them show before "Show more". */
const SHOWN = 5

function endedLine(name: string, why: unknown): string {
  if (why === 'revoked') return i18nT('components.crewMode.bot_credential_revoked', { name })
  if (why === 'paused') return i18nT('components.crewMode.bot_credential_paused', { name })
  if (why === 'expired') return i18nT('components.crewMode.bot_credential_expired', { name })
  return i18nT('components.crewMode.bot_credential_ended', { name })
}

/** What the piece was: the Bot's own stopped turns are the ones its chat marks as stopped. */
function kindLabel(kind: string): string {
  if (kind === 'turn') return i18nT('components.crewMode.bot_dropped_turn')
  if (kind === 'worker') return i18nT('components.crewMode.bot_dropped_worker_turn')
  if (kind === 'report') return i18nT('components.crewMode.bot_dropped_report')
  return i18nT('components.crewMode.bot_dropped_message')
}

function DroppedList({ items }: { items: DroppedItem[] }) {
  if (!items.length) return null
  return (
    <ul className="m-0 pl-4 list-disc">
      {items.map(({ kind, text }, i) => (
        <li key={i}>
          {kindLabel(kind)}
          {text && <span className="ml-2 text-text">{text}</span>}
        </li>
      ))}
    </ul>
  )
}

/**
 * The main chat's "You paused the crew" row (`meta.kind === 'crew_paused_notice'`,
 * written by `src/kiro_crew/dashboard/handlers/crew_pause.py` when the person
 * presses Pause all). `meta.stopped` is how many crew members the pause stopped.
 * On a Bot's thread (`meta.bot`, its Profile card's Pause) the row says the bot
 * was paused and is resumed from its profile; a Bot needs no conductor mode.
 * With `meta.credential_ended` the end of a remote credential paused it, not a person:
 * `meta.credential` names it and `meta.why` says how it ended. With `meta.dropped` the row
 * says how much of its unfinished work went with that end, or with its Resume
 * (`meta.at_resume`), and `meta.items` names the pieces, each by what it was.
 * The Bot's own chat draws no notice rows (`isCrewmateChatRow`, decision
 * 2026-10-09), so these strings show wherever else that thread's rows are drawn. The
 * `dropped` one is a `card` row, which that chat draws: the person lost work there.
 * The row's English `content` is only a fallback for channel mirrors and SSE
 * readers; here the copy comes from the catalog. Same visual grammar as
 * `CrewDispatchNoticeCard`, and like it, nothing at all in a build without
 * conductor mode (LTS).
 */
export default memo(function CrewPausedNoticeCard({ meta }: { meta?: Record<string, unknown> }) {
  const crewMode = useCrewMode()
  useLanguageGeneration()
  const bot = meta?.bot === true
  if (!crewMode && !bot) return null
  const stopped = Number(meta?.stopped) || 0
  const dropped = (bot && Number(meta?.dropped)) || 0
  const items = dropped && Array.isArray(meta?.items) ? (meta.items as DroppedItem[]) : []
  const Icon = dropped ? CircleStop : Pause
  const text = dropped
    ? meta?.at_resume === true
      ? i18nT('components.crewMode.bot_dropped_at_resume_notice', { n: dropped })
      : i18nT('components.crewMode.bot_credential_dropped_notice', { n: dropped })
    : bot && meta?.credential_ended === true
      ? i18nT('components.crewMode.bot_credential_ended_notice', { count: stopped })
      : bot
        ? i18nT('components.crewMode.bot_paused_notice', { count: stopped })
        : i18nT('components.crewMode.conductor_mode_paused_notice', { count: stopped })
  return (
    <div
      className="self-center w-full max-w-full min-w-0 rounded-md ring-1 ring-inset forced-colors:border ring-border bg-card text-muted animate-scale-in"
      data-testid="crew-paused-notice-card"
    >
      <div className="flex items-start gap-2 px-3 py-2 min-w-0 text-[13px] leading-5">
        <Icon size={13} className="lucide-inline shrink-0 mt-[calc((1.25rem-1em)/2)] crew-tone-paused" aria-hidden="true" />
        <div className="min-w-0 break-words" data-testid="crew-paused-notice-text">
          {typeof meta?.credential === 'string' && <p className="m-0">{endedLine(meta.credential, meta.why)}</p>}
          <p className="m-0">{text}</p>
          <DroppedList items={items.slice(0, SHOWN)} />
          {items.length > SHOWN && (
            <details>
              <summary className="cursor-pointer select-none w-fit">{i18nT('components.crewMode.bot_dropped_more', { n: items.length - SHOWN })}</summary>
              <DroppedList items={items.slice(SHOWN)} />
            </details>
          )}
          {dropped > items.length && <p className="m-0">{i18nT('components.crewMode.bot_dropped_unlisted', { n: dropped - items.length })}</p>}
        </div>
      </div>
    </div>
  )
})
