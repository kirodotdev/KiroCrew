/**
 * The memories a memory opened from the graph has a line to, strongest first.
 * A press on one opens it, as a click on its dot does, and moves the view to
 * it. A memory with no line shows nothing here. A long list scrolls inside
 * its own box, so the card's actions stay in reach.
 */
import { useTranslation } from 'react-i18next'
import { PanelSectionHeader } from '../../../components/ui'

export type ConnectedRow = { id: string; title: string }

export function ConnectedMemories({ rows, onPick }: { rows: readonly ConnectedRow[]; onPick: (id: string) => void }) {
  const { t } = useTranslation()
  if (!rows.length) return null
  return <section data-testid="memory-graph-connected">
    <PanelSectionHeader label={t('memoryPage.connected_memories')} />
    <ul className="m-0 mt-2 max-h-64 list-none space-y-1 overflow-y-auto overscroll-contain p-0">
      {rows.map(row => <li key={row.id}>
        <button type="button" onClick={() => onPick(row.id)}
          className="flex min-h-11 w-full items-center rounded-lg px-3 py-2 text-left text-[13px] leading-5 text-text hover:bg-bg-hover focus-ring">
          <span className="line-clamp-2 break-words [overflow-wrap:anywhere]">{row.title}</span>
        </button>
      </li>)}
    </ul>
  </section>
}
