// Render a markdown document's YAML frontmatter as a collapsible key/value
// metadata strip in the file preview. Every surface sets a background WITH its
// text color from theme tokens so it reads in both light and dark; no fixed
// palette.
import { useState } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import { i18nT } from '../../i18n/t'
import { Btn } from '../ui'
import type { FrontmatterEntry } from './frontmatter'

export function FrontmatterCard({ entries }: { entries: FrontmatterEntry[] }) {
  const [open, setOpen] = useState(true)
  if (entries.length === 0) return null
  return (
    <div className="mb-4 rounded-md border border-border bg-bg-elevated text-text overflow-hidden" data-testid="md-frontmatter">
      <Btn
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex items-center gap-1 w-full justify-start rounded-none text-left px-2.5 py-1.5 text-[12px] font-medium text-muted hover:text-text bg-transparent border-none active:scale-100"
        aria-expanded={open}
      >
        {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        <span>{i18nT('components.frontmatterCard.heading', { count: entries.length })}</span>
      </Btn>
      {/* Hidden, not unmounted: the rows stay in the text the comment offsets measure. */}
      <dl hidden={!open} className={`px-2.5 pb-2 pt-0.5 ${open ? 'grid' : 'hidden'} grid-cols-[fit-content(40%)_minmax(0,1fr)] gap-x-3 gap-y-1 text-[12.5px]`}>
        {entries.map((e) => (
          <div key={e.key} className="contents">
            <dt data-sourcepos={e.keySourcepos} className="font-mono text-accent break-all min-w-0">{e.key}</dt>
            {/* `data-sourcepos` lets a comment on the value (or on one list item) resolve to its exact source line. */}
            <dd data-sourcepos={e.sourcepos} className="font-mono text-text break-words whitespace-pre-wrap min-w-0">{e.items
              ? e.items.map((item, i) => <span key={i}>{i > 0 && ', '}<span data-sourcepos={item.sourcepos}>{item.text}</span></span>)
              : e.lines
                // A nested map: one row per source line, indentation kept, so any depth reads as a tree.
                ? e.lines.map((row, i) => <span key={i} data-sourcepos={row.sourcepos} data-testid="md-frontmatter-row" className="block whitespace-pre-wrap">{row.text}</span>)
                : e.value || <span className="text-muted">∅</span>}</dd>
          </div>
        ))}
      </dl>
    </div>
  )
}
