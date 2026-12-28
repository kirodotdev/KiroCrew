/**
 * The Crew log tab's presentation atoms: a labelled row, a stat tile and a
 * collapsible section. Shared by the crew-log folds (`CrewLogPanel`) and the
 * chat's spend section (`ChatSpendSection`), so the two read as one panel.
 */
import { ChevronDown, ChevronRight } from 'lucide-react'

export function Row({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <div className="flex gap-2 py-[3px] text-[11.5px]">
      {/* A hinted label carries its definition as the element's own title, so the
          word is explained where it is read rather than in a legend the reader
          has to find. Dotted underline because a tooltip nobody knows is there
          is the same as no tooltip. */}
      <span
        className={`text-muted min-w-[104px] shrink-0${hint ? ' underline decoration-dotted decoration-from-font cursor-help' : ''}`}
        title={hint}
      >
        {label}
      </span>
      <span className="text-text tabular-nums break-words min-w-0">{children}</span>
    </div>
  )
}

export function Stat({ value, label, hint }: { value: string; label: string; hint?: string }) {
  return (
    <div className="px-2.5 py-2 rounded-lg border border-border bg-[var(--bg-accent)]">
      <div className="text-[15px] font-semibold text-text-strong tabular-nums">{value}</div>
      {/* Same affordance the hinted rows carry: the definition sits on the thing it
          defines, and the dotted underline is what tells a reader it is there. */}
      <div
        className={`text-[10.5px] text-muted leading-snug${hint ? ' underline decoration-dotted decoration-from-font cursor-help' : ''}`}
        title={hint}
      >
        {label}
      </div>
    </div>
  )
}

export function Section({
  id, title, summary, open, onToggle, children,
}: {
  id: string
  title: string
  summary: string
  open: boolean
  onToggle: () => void
  children: React.ReactNode
}) {
  return (
    <div className="border-b border-border">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        aria-controls={`crew-log-${id}`}
        className="flex items-center gap-2 w-full px-3 py-2.5 bg-transparent border-0 text-left cursor-pointer text-text hover:bg-bg-hover transition-colors"
      >
        <span className="text-muted shrink-0">{open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}</span>
        <span className="text-[12px] font-semibold text-text-strong">{title}</span>
        {summary && (
          <span className="ml-auto text-[11px] text-muted tabular-nums truncate max-w-[55%]">{summary}</span>
        )}
      </button>
      {open && <div id={`crew-log-${id}`} className="px-3 pb-3">{children}</div>}
    </div>
  )
}
