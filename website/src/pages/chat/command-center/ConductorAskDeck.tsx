/** A conductor mode chat's open asks, pinned in its message box band.
 *
 *  The conductor puts a question to the person in a reply, and its patrol keeps
 *  writing replies after it, so the question with its reasons and options soon
 *  scrolls away while later replies only say "still waiting on you". This deck
 *  keeps every ask that waits on the person on screen above the message box until
 *  it is answered: the same rows, from the same board read and the same
 *  `awaits_person` test, as the Board's Needs your input, so the two never
 *  disagree. A button only drafts the answer in the message box; the person sends it.
 *
 *  It reads the board only while the chat's own row counts an ask
 *  (`crew_work.person`), so a chat with nothing waiting costs no read. The person
 *  can fold the deck to one line; it opens again when an ask newer than the fold
 *  arrives, so folding never hides a new question. */
import { useCallback, useEffect, useId, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ChevronDown, ChevronRight, MessageSquare } from 'lucide-react'
import { api } from '../../../api/client'
import { crewBoardQueryKey, CREW_BOARD_GC_MS, CREW_BOARD_POLL_MS, type WorkBoardItem, type WorkBoardResponse } from '../../../api/crewBoard'
import { crewApprovalRequests } from '../../../components/crew/CrewApprovalCards'
import { MORE_BELOW_MASK } from '../../../components/ModelEffortDropdown'
import { useScrollEdgesY } from '../../../hooks/useScrollEdges'
import { fmtList } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'
import { timedPoll, usePollRule } from '../../../lib/pollRule'
import { useAppSelector } from '../../../store'
import { safeGetItem, safeSetItem } from '../../../utils/safeStorage'
import { useCrewWorkerSummary } from './CrewWorkerList'
import PersonAskRow, { personAsks } from './PersonAskRow'

/** Where a folded deck is kept: `{ root: newest ask stamp at the fold }`, per browser. */
export const CONDUCTOR_ASKS_FOLDED_KEY = 'mc-conductor-asks-folded'
/** Roots kept in that record, newest fold first, so it stays small. */
const FOLDED_MAX_ROOTS = 50

/** A ledger stamp as epoch ms; an empty or unparseable one reads as 0. Parsed,
 *  because the ledger writes each stamp in the writing host's own offset, and two
 *  offsets order wrongly as text (10:00+02:00 is before 09:30+00:00). */
function stampMs(stamp: string | null | undefined): number {
  const t = stamp ? Date.parse(stamp) : NaN
  return Number.isFinite(t) ? t : 0
}

/** The stored folds, or none when the value is unusable. Exported for tests. */
export function readFoldedAsks(): Record<string, string> {
  try {
    const raw = safeGetItem(CONDUCTOR_ASKS_FOLDED_KEY)
    if (!raw) return {}
    const parsed: unknown = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
    return Object.fromEntries(Object.entries(parsed).filter(([k, v]) => k !== '' && typeof v === 'string' && v !== ''))
  } catch {
    return {}
  }
}

/** *folds* with *root* folded at *at* (or unfolded when *at* is null), pruned. */
function nextFolds(folds: Record<string, string>, root: string, at: string | null): Record<string, string> {
  const { [root]: _old, ...rest } = folds
  const merged = at ? { ...rest, [root]: at } : rest
  return Object.fromEntries(Object.entries(merged).sort((a, b) => stampMs(b[1]) - stampMs(a[1])).slice(0, FOLDED_MAX_ROOTS))
}

/** The mark a fold over *asks* stores: the newest `written_at` among them by
 *  instant, the ledger's own stamp, so a browser clock that runs ahead of the
 *  gateway's can never keep a later ask folded. The browser's time only when no
 *  ask carries a stamp that parses (an older gateway). Exported for tests. */
export function foldMark(asks: readonly WorkBoardItem[]): string {
  let newest = ''
  let newestMs = 0
  for (const item of asks) {
    const at = item.ask?.written_at || ''
    const ms = stampMs(at)
    if (ms > newestMs) {
      newest = at
      newestMs = ms
    }
  }
  return newest || new Date().toISOString()
}

/** Whether a deck folded at *foldedAt* stays folded over *asks*: every ask was
 *  written at or before the fold, compared as instants. An ask whose stamp is
 *  missing or does not parse counts as new, so it shows; so does every ask under
 *  a stored mark that does not parse. Exported for tests. */
export function deckFolded(foldedAt: string | undefined, asks: readonly WorkBoardItem[]): boolean {
  const fold = stampMs(foldedAt)
  if (!fold) return false
  return asks.every(item => {
    const at = stampMs(item.ask?.written_at)
    return at > 0 && at <= fold
  })
}

export default function ConductorAskDeck({ root, onAct }: { root: string; onAct: (text: string) => void }) {
  const listId = useId()
  // The chat's own row says how many asks wait on the person (the ledger's
  // `awaits_person`, `crew_work.person`): no ask, no board read and no deck.
  const person = useAppSelector(s => s.dashboard.slots.find(x => x.key === root)?.crew_work?.person ?? 0)
  const live = !!root && person > 0
  // The Board's own read, same key and cadence, so one cache serves both.
  const boardInterval = usePollRule(`crew-board:${root}`, CREW_BOARD_POLL_MS, live, crewBoardQueryKey(root))
  const board = useQuery({
    queryKey: crewBoardQueryKey(root),
    queryFn: () => timedPoll(`crew-board:${root}`, () => api.crewBoard(root)) as Promise<WorkBoardResponse>,
    enabled: live,
    refetchInterval: boardInterval,
    gcTime: CREW_BOARD_GC_MS,
    retry: false,
  })
  // An item whose worker's tool approval has its own card below is left to that
  // card, as on the Board: the same join through the crew list's `ledger_item`.
  const slots = useAppSelector(s => s.dashboard.slots)
  const { lastWorkers } = useCrewWorkerSummary(root)
  const covered = useMemo(() => {
    const out = new Set<string>()
    for (const a of crewApprovalRequests(slots, root, new Map())) {
      const item = lastWorkers?.find(w => w.key === a.worker)?.ledger_item
      if (item) out.add(item)
    }
    return out
  }, [slots, root, lastWorkers])
  // The Board's own order (the instant each task was created, as
  // `milestonesByDispatch`), so a row keeps its place when the conductor records
  // its ask again.
  const asks = useMemo(() => {
    if (!live) return []
    const items = [...(board.data?.items ?? [])].sort((a, b) => stampMs(a.created_at) - stampMs(b.created_at))
    return personAsks(items, covered)
  }, [live, board.data, covered])
  const [folds, setFolds] = useState(readFoldedAsks)
  const folded = deckFolded(folds[root], asks)
  const toggle = useCallback(() => {
    const at = folded ? null : foldMark(asks)
    // From what is stored now, so another tab's folds are kept.
    const next = nextFolds(readFoldedAsks(), root, at)
    setFolds(safeSetItem(CONDUCTOR_ASKS_FOLDED_KEY, JSON.stringify(next)) ? next : prev => nextFolds(prev, root, at))
  }, [folded, root, asks])
  // A long deck scrolls in its own box; a fade says more sits below the fold.
  const [attachList, listEdges, remeasureList] = useScrollEdgesY<HTMLDivElement>()
  useEffect(() => { remeasureList() }, [asks, folded, remeasureList])
  if (asks.length === 0) return null
  const heading = `${i18nT('components.crewMode.conductor_mode_needs_input')} · ${asks.length}`
  const toggleLabel = i18nT(folded ? 'components.crewMode.conductor_mode_asks_show' : 'components.crewMode.conductor_mode_asks_hide')
  return (
    <div className="px-4 pb-2 mx-auto w-full" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
      <section aria-label={heading} className="rounded-lg border border-border bg-bg-elevated text-text" data-testid="conductor-ask-deck" data-folded={folded ? 'true' : undefined}>
        {/* The accordion pattern: the toggle is the heading's button, and each
            row below keeps its own h4, as under the Board's h3. */}
        <h3 className="text-[12px] font-semibold">
          <button type="button" onClick={toggle} aria-expanded={!folded} aria-controls={listId} data-testid="conductor-ask-deck-toggle"
            className="w-full flex items-center gap-2 min-w-0 px-2.5 py-1.5 text-left rounded-lg hover:bg-bg-hover">
            <MessageSquare size={14} aria-hidden="true" className="shrink-0 text-warn" />
            <span className="shrink-0">{heading}</span>
            {/* Folded, the line still names what waits, so the deck reads at a glance. */}
            {folded && <span className="flex-1 min-w-0 truncate font-normal text-muted" data-testid="conductor-ask-deck-titles">{fmtList(asks.map(a => a.title))}</span>}
            <span className={`${folded ? '' : 'ml-auto '}shrink-0 inline-flex items-center gap-1 font-normal text-muted`}>
              {toggleLabel}
              {folded ? <ChevronRight size={12} aria-hidden="true" /> : <ChevronDown size={12} aria-hidden="true" />}
            </span>
          </button>
        </h3>
        {/* Its own scroll, so a long deck never pushes the message box off screen.
            Folded, it stays in the tree, hidden, so the toggle's aria-controls holds. */}
        <div ref={attachList} id={listId} hidden={folded} className={`px-2 pb-2 space-y-1.5 max-h-[35svh] overflow-y-auto ${listEdges.bottom ? MORE_BELOW_MASK : ''}`} data-testid="conductor-ask-deck-list" data-more-below={listEdges.bottom ? 'true' : undefined}>
          {asks.map(item => <PersonAskRow key={item.item_id} root={root} item={item} options={board.data?.asks?.[item.item_id] ?? []} onAct={onAct} />)}
        </div>
      </section>
    </div>
  )
}
