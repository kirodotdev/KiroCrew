/**
 * The Graph tab's row of controls above the canvas: the search box with the
 * Memories list's words/meaning switch, and the kind pills (each with the shape
 * its memories are drawn as, so the pills are the key).
 */
import { imeKey } from './useGraphFullScreen'
import { i18nT } from '../../../i18n/t'
import { KindPills } from '../memoryPage/KindPills'
import { SearchModeSwitch } from '../memoryPage/MemoryListParts'
import type { KindTab, SearchMode } from '../memoryPage/memoryListView'
import { KIND_MARKS } from './GraphOverlay'

export function GraphControls({ phone, hidden = false, mode, onMode, search, onSearch, kind, counts, onKind }: {
  phone: boolean
  /** Held in place unseen (until the canvas's first frame of dots). */
  hidden?: boolean
  mode: SearchMode
  onMode: (mode: SearchMode) => void
  search: string
  onSearch: (value: string) => void
  kind: KindTab
  counts: Record<string, number>
  onKind: (kind: KindTab) => void
}) {
  return <fieldset className={`m-0 flex min-w-0 flex-wrap items-center gap-2 border-0 p-0 ${hidden ? 'invisible' : ''}`} data-testid="memory-graph-controls">
    {/* The Memories list's mode switch, in the same place: flush at the box's end, or on its own row on a phone. */}
    {/* 22rem, as the list keeps: room for the typed words beside the switch; the kind pills wrap below instead. */}
    <div className={`relative flex-1 ${phone ? 'min-w-0 basis-full' : 'min-w-[22rem]'}`}>
      {/* type=search: the browser's own clear button empties it, and Escape does here in every browser
          (Firefox does not), so the next Escape can leave full screen. The graph fades back. */}
      <input type="search" aria-label={i18nT('pages.overview.memoryGraphTab.search_memory_nodes')}
        className={`w-full bg-bg-elevated border border-border rounded-md px-3 py-1.5 text-text text-sm font-body outline-hidden transition-colors focus-ring ${phone ? '' : 'pr-[188px]'}`}
        placeholder={i18nT(mode === 'meaning' ? 'memoryPage.meaning_placeholder' : 'pages.overview.memoryGraphTab.search_nodes')} value={search} onChange={e => onSearch(e.target.value)}
        onKeyDown={e => { if (e.key === 'Escape' && search !== '' && !imeKey(e.nativeEvent)) { e.preventDefault(); onSearch('') } }} />
      {!phone && <div className="absolute right-1 top-1/2 -translate-y-1/2"><SearchModeSwitch mode={mode} onChange={onMode} /></div>}
    </div>
    {phone && <div className="basis-full"><SearchModeSwitch wide mode={mode} onChange={onMode} /></div>}
    <KindPills wrap={!phone} kind={kind} counts={counts} marks={KIND_MARKS} onChange={onKind} />
  </fieldset>
}
