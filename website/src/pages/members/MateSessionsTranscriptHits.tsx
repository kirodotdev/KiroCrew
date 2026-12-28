/**
 * Under a Bot's Sessions search: the sessions whose title or messages hold the
 * query, ranked by the gateway's session search, with the excerpt that matched. The list above filters the rows it loaded by
 * title and summary line; this asks the gateway to read the transcripts of every
 * session in the Bot's tree, closed ones included, however far back
 * (`GET .../crew-workers/search`). Every hit is listed, one the filter above also
 * shows included, so the route's cap never hides a session behind rows already on
 * screen. A Bot whose tree holds more sessions than the search's scan window gets one
 * line saying the older ones were not searched. A click hands the session's key to
 * the host, which opens it.
 */
import { useTranslation } from 'react-i18next'
import { useQuery } from '@tanstack/react-query'
import { ChevronRight } from 'lucide-react'
import { api } from '../../api/client'
import { SEARCH_MIN_CHARS } from '../../api/client/sessions'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { Highlighted } from '../../components/commandPalette/Highlighted'
import { useDebouncedValue } from '../../hooks/useDebouncedValue'
import type { CrewWorkerSearchHit } from '../../types'
import { snippetIndices } from '../../utils/fuzzyMatch'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { fmtNumber } from '../../i18n/format'

/** How long after the last keystroke the session messages are searched. */
export const MATE_SESSIONS_SEARCH_DEBOUNCE_MS = 250

/** The reply's `scan` while it says older sessions were left unsearched, else null.
 *  Read here, not through the sidebar's owner modules: only the sidebar facade may
 *  import those. */
function cutShort(data: { scan?: { searched?: unknown; total?: unknown } } | undefined): { searched: number; total: number } | null {
  const searched = data?.scan?.searched
  const total = data?.scan?.total
  if (!Number.isSafeInteger(searched) || !Number.isSafeInteger(total)) return null
  return (searched as number) >= 0 && (searched as number) < (total as number) ? { searched: searched as number, total: total as number } : null
}

export const mateSessionsSearchQueryKey = (root: string, q: string) => ['crew-worker-search', root, q] as const

export interface MateSessionOpenHint {
  /** The title returned with a transcript hit, for a session outside the loaded list. */
  title?: string
  /** The exact transcript listing key returned by search, including stacked prefixes. */
  transcriptKey?: string
}

export default function MateSessionsTranscriptHits({ root, query, listMatches, titles, onOpen }: {
  root: string
  query: string
  /** How many rows the filter above shows for the query. */
  listMatches: number
  /** The loaded rows' titles by key, so a hit reads as its row does. */
  titles: ReadonlyMap<string, string>
  onOpen: (key: string, hint?: MateSessionOpenHint) => void
}) {
  const { t } = useTranslation()
  const q = useDebouncedValue(query.trim(), MATE_SESSIONS_SEARCH_DEBOUNCE_MS)
  // Characters as the gateway counts them (code points): one emoji is one, not two.
  const enabled = !!root && [...q].length >= SEARCH_MIN_CHARS
  const found = useQuery({
    queryKey: mateSessionsSearchQueryKey(root, q),
    queryFn: ({ signal }) => api.crewWorkerSearch(root, q, signal),
    enabled,
    // Asked again whenever the query is typed again: no push says a session's messages
    // changed, so a kept answer could miss a match written since.
    staleTime: 0,
  })
  // Still typing, or the answer for this query is not in yet.
  const pending = query.trim() !== q || (enabled && found.isPending)
  const hits: CrewWorkerSearchHit[] = found.data?.sessions ?? []
  // Too short for the gateway's search: saying nothing matched would be untrue.
  if (!enabled && !pending) {
    return <p role="status" className="m-0 text-[12px] text-muted" data-testid="mate-sessions-search-short">{t('pages.membersPage.sessions_search_short', { min: SEARCH_MIN_CHARS })}</p>
  }
  if (pending) {
    return <p role="status" className="m-0 text-[12px] text-muted" data-testid="mate-sessions-search-reading">{t('pages.membersPage.sessions_search_reading')}</p>
  }
  // No hand-off: the Members page holds unsaved Profile, schedule and
  // crew-editor drafts, and Ask the agent navigates away from them.
  if (found.isError) return <ErrorNotice variant="inline" message={t('pages.membersPage.sessions_search_failed')} />
  // The session search's own line, so both searches word a cut-short read alike.
  const cut = cutShort(found.data)
  const cutNote = cut && (
    <p className="m-0 text-[12px] text-muted" data-testid="mate-sessions-search-cut">
      {t('pages.chatSidebar.search_scan_cut_short', { searched: fmtNumber(cut.searched), total: fmtNumber(cut.total) })}
    </p>
  )
  if (hits.length === 0 && found.isFetching) {
    return <p role="status" className="m-0 text-[12px] text-muted" data-testid="mate-sessions-search-reading">{t('pages.membersPage.sessions_search_reading')}</p>
  }
  if (hits.length === 0) {
    return <>
      {listMatches === 0 && <p role="status" className="m-0 text-[12.5px] text-muted" data-testid="mate-sessions-search-empty">{t('pages.membersPage.sessions_search_empty', { query: q })}</p>}
      {cutNote}
    </>
  }
  const label = t('pages.membersPage.sessions_search_in_conversations')
  return (
    <section data-testid="mate-sessions-search-hits" aria-label={label}>
      <h3 className="m-0 mb-1.5 text-[11px] font-semibold uppercase tracking-[1px] text-muted">{`${label} · ${hits.length}`}</h3>
      <ul className="list-none m-0 p-0 rounded-2xl border border-border bg-bg overflow-hidden">
        {hits.map(hit => {
          const snippet = (hit.snippet || '').trim()
          // Found by meaning: the passage need not hold the query's words.
          const related = hit.match === 'meaning'
          return (
            <li key={hit.worker} className="border-t border-border first:border-t-0">
              <Btn type="button" onClick={() => onOpen(hit.worker, { title: hit.title || titles.get(hit.worker) || '', transcriptKey: hit.key })} data-testid="mate-sessions-search-hit"
                className="w-full min-w-0 flex items-center gap-3 px-3.5 py-3 rounded-none border-0 text-left hover:bg-bg-hover active:scale-100">
                <span className="flex-1 min-w-0 leading-tight">
                  <span className="block text-[13px] font-semibold truncate">{sessionDisplayTitle({ key: hit.worker, title: titles.get(hit.worker) || hit.title || '' })}</span>
                  {snippet && (
                    <span className="flex items-center gap-1.5 min-w-0 text-[11.5px] text-muted">
                      {related && (
                        <span className="shrink-0 inline-flex items-center rounded px-1 text-[10px] font-medium text-muted bg-bg-hover" title={t('pages.chatSidebar.search_related_hint')}>
                          {t('pages.chatSidebar.search_related')}
                        </span>
                      )}
                      {/* A meaning row's passage need not hold the query, so it is drawn plain. */}
                      <span className="truncate" data-testid="mate-sessions-search-snippet">
                        {related ? snippet : <Highlighted text={snippet} indices={snippetIndices(q, snippet, snippet === hit.snippet ? hit.marks : undefined)} />}
                      </span>
                    </span>
                  )}
                </span>
                <ChevronRight size={15} className="shrink-0 text-muted" aria-hidden="true" />
              </Btn>
            </li>
          )
        })}
      </ul>
      {cutNote && <div className="mt-1.5">{cutNote}</div>}
    </section>
  )
}
