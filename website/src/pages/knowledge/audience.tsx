/**
 * Who a knowledge source is for: Global (every bot), or one bot alone.
 *
 * The gateway stores the audience on each source and hides a bot's own sources
 * from every other bot and app. This page is the owner's, so it reads every
 * source; the picker only narrows what it shows, and the page adds new sources
 * for the audience it shows.
 */
import { useQuery } from '@tanstack/react-query'
import SimpleSelect from '../../components/SimpleSelect'
import { i18nT } from '../../i18n/t'
import { knowledgeApi } from './api'
import type { KnowledgeItem, Source } from './types'

/** A bot a source can be for: its config name, and the name the page shows. */
export interface AudienceBot {
  name: string
  label: string
}

/**
 * The picker's values: '' every source, GLOBAL_VIEW the Global ones, else a bot's name.
 * A bot name starts with a letter or digit, so no bot can be named GLOBAL_VIEW;
 * the gateway reads the same value (knowledge_access.GLOBAL_VIEW).
 */
export const GLOBAL_VIEW = ':global'

/** The URL parameter the Memory page links with, so it opens with that bot picked. */
export const AUDIENCE_PARAM = 'audience'

/** The bots the picker lists, and the read's error when it failed. */
export function useAudienceBots(): { bots: AudienceBot[]; error: unknown } {
  const { data, isError, error } = useQuery({
    queryKey: ['knowledge-config'],
    queryFn: () => knowledgeApi<{ audience_bots?: AudienceBot[] }>('/config'),
    staleTime: 60_000,
  })
  return {
    bots: Array.isArray(data?.audience_bots) ? data.audience_bots : [],
    error: isError ? error ?? true : null,
  }
}

/** Whether *source* is in the audience the picker shows. */
export function sourceInAudience(source: Pick<Source, 'audience' | 'audience_bot'>, audience: string): boolean {
  if (!audience) return true
  if (audience === GLOBAL_VIEW) return !source.audience
  return source.audience_bot === audience
}

/**
 * Whether *item* is in the audience the picker shows, by the gateway's rule
 * (knowledge/audience.py hidden_item_sql): it is hidden only when its owner is
 * a hidden source, or it has no known owner and holders, and every holder is a
 * hidden source. A holder that is not in *sources* is not hidden, as there. An
 * item with no owner and no holder is Global, so a one-bot view hides it.
 */
export function itemInAudience(
  item: Pick<KnowledgeItem, 'source_id' | 'source_locations'>,
  sources: Pick<Source, 'id' | 'audience' | 'audience_bot'>[],
  audience: string,
): boolean {
  if (!audience) return true
  const known = new Map(sources.map(s => [s.id, s]))
  const hidden = (id: string) => {
    const s = known.get(id)
    return !!s && !sourceInAudience(s, audience)
  }
  const holders = item.source_locations ?? []
  if (holders.some(l => !hidden(l.source_id))) return true
  const owner = item.source_id ? known.get(item.source_id) : undefined
  if (owner) return sourceInAudience(owner, audience)
  if (holders.length) return false
  // No holder at all: Global, which a one-bot view does not show.
  return audience === GLOBAL_VIEW
}

/** The bot name a new source is added for, or undefined for Global. */
export function addAudienceBot(audience: string): string | undefined {
  return audience && audience !== GLOBAL_VIEW ? audience : undefined
}

/** The Bot list's option rows: labels wrap anywhere, and the text may shrink to the row. */
export const AUDIENCE_LIST_WRAP = '[&_[role=option]]:[overflow-wrap:anywhere] [&_[role=option]>span]:min-w-0'

export function AudiencePicker({ value, onChange, bots }: {
  value: string
  onChange: (value: string) => void
  bots: AudienceBot[]
}) {
  return (
    <SimpleSelect
      style={{ minWidth: 'min(180px, 100%)' }}
      options={['', GLOBAL_VIEW, ...bots.map(b => b.name)]}
      optionLabels={[
        i18nT('pages.knowledge.audience.all_sources'),
        // "Global only", not the cards' "Global (every bot)": beside "All sources"
        // the picker must say it narrows to the shared sources.
        i18nT('pages.knowledge.audience.global_only'),
        ...bots.map(b => b.label),
      ]}
      // A bot name can be long and unbroken; on a phone the list is as narrow as
      // the trigger, so each label wraps, inside a word too, rather than being
      // cut off where two names may differ only at the end.
      contentClassName={AUDIENCE_LIST_WRAP}
      value={value}
      onChange={onChange}
      aria-label={i18nT('pages.knowledge.audience.show_documents_for')}
    />
  )
}

/** Who one source is for, as its card says it: "Global", or the bot's name. */
export function AudienceLabel({ source, bots }: { source: Pick<Source, 'audience' | 'audience_bot'>; bots: AudienceBot[] }) {
  const bot = source.audience
    ? bots.find(b => b.name === source.audience_bot)?.label ?? source.audience_bot ?? i18nT('pages.knowledge.audience.removed_bot')
    : null
  const text = bot ? i18nT('pages.knowledge.audience.for_bot', { name: bot }) : i18nT('pages.knowledge.audience.global')
  // Shrinks and ends in an ellipsis, like the uri beside it, so a long bot
  // name never pushes the card's other details out of view.
  return (
    <span className="truncate min-w-0 max-w-[50%] shrink text-muted" title={text} data-testid="knowledge-source-audience">
      {text}
    </span>
  )
}
