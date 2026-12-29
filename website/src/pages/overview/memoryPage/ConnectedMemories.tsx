/**
 * The memories a memory opened from the graph has a line to, strongest first.
 * A press on one opens it, as a click on its dot does, and moves the view to
 * it. A memory with no line shows nothing here. A long list scrolls inside
 * its own box, so the card's actions stay in reach; the box cuts its last
 * visible row part way and fades while more rows sit below (MORE_BELOW_MASK),
 * so a person sees the list goes on.
 */
import { ChevronRight } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { MORE_BELOW_MASK } from '../../../components/ModelEffortDropdown'
import { Btn, PanelSectionHeader } from '../../../components/ui'
import { useScrollEdgesY } from '../../../hooks/useScrollEdges'

export type ConnectedRow = { id: string; title: string }

/** The list box's height: five and a half rows of 44 px with 4 px between them, so the
 *  sixth row shows cut in half and never ends flush with the box's edge. */
export const CONNECTED_LIST_PX = 5 * 48 + 22

/** `onSelectAll`: given only once every connected memory is listed; a press selects the opened
 *  memory and all of them on the graph. */
export function ConnectedMemories({ rows, onPick, onSelectAll }: { rows: readonly ConnectedRow[]; onPick: (id: string) => void; onSelectAll?: () => void }) {
  const { t } = useTranslation()
  const [attachList, edges] = useScrollEdgesY<HTMLUListElement>()
  if (!rows.length) return null
  return <section data-testid="memory-graph-connected">
    <PanelSectionHeader label={t('memoryPage.connected_memories')}
      trailing={onSelectAll && <Btn className="min-h-8 whitespace-nowrap" onClick={onSelectAll}>{t('components.multiSelect.select_all')}</Btn>} />
    <ul ref={attachList} data-testid="memory-graph-connected-list" style={{ maxHeight: CONNECTED_LIST_PX }}
      className={`m-0 mt-2 list-none space-y-1 overflow-y-auto p-0 ${edges.bottom ? MORE_BELOW_MASK : ''}`}>
      {rows.map(row => <li key={row.id}>
        <button type="button" onClick={() => onPick(row.id)}
          className="flex min-h-11 w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-[13px] leading-5 text-text hover:bg-bg-hover focus-ring">
          <span className="line-clamp-2 min-w-0 flex-1 break-words [overflow-wrap:anywhere]">{row.title}</span>
          <ChevronRight className="lucide-inline shrink-0 text-muted" aria-hidden="true" />
        </button>
      </li>)}
    </ul>
  </section>
}
