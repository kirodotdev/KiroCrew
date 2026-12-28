import { useState } from 'react'
import { Tag, Copy, ChevronDown, ChevronRight, FileText } from 'lucide-react'
import { Btn, Badge } from '../../components/ui'
import Clickable from '../../components/Clickable'
import { typeBadgeVariant, formatDate, useCopy, itemTypeLabel, itemTags } from './helpers'
import { fmtList } from '../../i18n/format'
import type { KnowledgeItem } from './types'
import { i18nT } from '../../i18n/t'
import { pathBasename } from '../../utils/pathBasename'

export function ItemCard({ item, onClick, selected, onSelect, showAddedDate = false }: {
  item: KnowledgeItem
  onClick: () => void
  selected: boolean
  onSelect: (checked: boolean) => void
  /** Show the day the item was added instead of its last update, for a list ordered by that day. */
  showAddedDate?: boolean
}) {
  const { copied, copy } = useCopy()
  const tags = itemTags(item.tags)
  return (
    <div className="flex items-start gap-2 animate-rise">
      <input type="checkbox" aria-label={i18nT('pages.knowledge.itemCard.select_item', { title: item.title || i18nT('pages.knowledge.itemCard.untitled') })} checked={selected} onChange={e => onSelect(e.target.checked)}
        className="mt-3.5 shrink-0 accent-accent" onClick={e => e.stopPropagation()} />
      {/* min-w-0: without it the card is at least as wide as its title's one
          line, so a long title pushes the type badge and Copy off the screen. */}
      <Clickable onClick={onClick} className="flex-1 min-w-0 border border-border rounded-lg p-3.5 hover:border-border-strong hover:bg-bg-hover cursor-pointer transition-all">
        {/* The title wraps; the badge moves under it when the row has no room. */}
        <div className="flex flex-wrap items-start justify-between gap-x-2 gap-y-1">
          <div className="min-w-0 flex-[1_1_12rem] text-sm font-medium text-text-strong break-words">{item.title || i18nT('pages.knowledge.itemCard.untitled')}</div>
          <Badge variant={typeBadgeVariant(item.item_type)}>{itemTypeLabel(item.item_type)}</Badge>
        </div>
        {item.summary && <div className="text-[13px] text-muted mt-1 line-clamp-2 break-words">{item.summary}</div>}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 mt-2 text-[11px] text-muted">
          <span>{formatDate(showAddedDate ? item.created_at : item.updated_at)}</span>
          {item.namespace && item.namespace !== 'default' && <span className="bg-accent/10 text-accent px-1.5 py-0.5 rounded text-[10px] break-all">{item.namespace}</span>}
          {tags.length > 0 && <span className="flex min-w-0 items-center gap-0.5" data-testid="knowledge-item-tags"><Tag size={10} className="shrink-0" /><span className="truncate">{fmtList(tags, { type: 'unit', style: 'short' })}</span></span>}
          {item._score !== undefined && <span className="text-[10px] text-accent/70">{item._match_type}</span>}
          <Btn className="ml-auto !px-1.5 !py-0.5 !text-[11px]" onClick={e => { e.stopPropagation(); copy(item.summary || item.title) }}><Copy size={10} /> {copied ? i18nT('pages.knowledge.itemCard.copied') : i18nT('pages.knowledge.itemCard.copy')}</Btn>
        </div>
      </Clickable>
    </div>
  )
}

export function FileSubGroup({ filePath, items, onItemClick, selectedItems, onSelect }: {
  filePath: string
  items: KnowledgeItem[]
  onItemClick: (id: string) => void
  selectedItems: Set<string>
  onSelect: (id: string, checked: boolean) => void
}) {
  const [open, setOpen] = useState(true)
  const fileName = filePath === '__ungrouped__' ? i18nT('pages.knowledge.itemCard.other') : pathBasename(filePath) || filePath

  return (
    <div className="ml-2 border-l-2 border-border pl-2">
      <button onClick={() => setOpen(!open)} aria-expanded={open}
        className="flex items-center gap-1.5 py-1 text-left bg-transparent border-none cursor-pointer w-full">
        {open ? <ChevronDown size={12} className="text-muted" aria-hidden="true" /> : <ChevronRight size={12} className="text-muted" aria-hidden="true" />}
        <FileText size={12} className="text-muted" aria-hidden="true" />
        <span className="text-[12px] text-text truncate">{fileName}</span>
        <span className="text-[10px] text-muted">({items.length})</span>
      </button>
      {open && (
        <div className="space-y-1 mt-0.5">
          {items.map(item => (
            <ItemCard key={item.id} item={item} onClick={() => onItemClick(item.id)}
              selected={selectedItems.has(item.id)}
              onSelect={(checked) => onSelect(item.id, checked)}
            />
          ))}
        </div>
      )}
    </div>
  )
}
