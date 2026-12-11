/**
 * The Hooks list on a phone (below `MOBILE_BREAKPOINT`, where the table's ~1,010px of
 * columns cannot fit): one compact block per hook, so nothing on the page scrolls
 * sideways. Every column of the desktop table is still on the block, rendered by the
 * SAME functions the table uses; the row actions sit in one menu per hook.
 *
 * The block has no left column: the name starts at the left edge with the switch and
 * the menu at the end of its line, and everything below uses the full width. The facts
 * the table gives a column each share one line of small text, and an empty one is left
 * out rather than shown as a dash.
 *
 * One small set of sizes, matched to the Memory page's phone list (`MemoryRowList`):
 * - every control is 44px tall (`h-11`, the touch target the phone pages share) with
 *   `rounded-md`, and its label is `text-sm`;
 * - type has one size per role: the name 15/22 (the Memory row title), the command
 *   12px mono, the meta line 12px, a chip 11px;
 * - every chip kind (event, mark, result) is the one `PHONE_CHIP` box;
 * - spacing is 4px between things on one line (chips, the trailing switch and menu),
 *   8px between the lines of a block and between the toolbar's controls, and 12px at
 *   a block's top and bottom.
 *
 * Delete keeps the table's press-then-confirm: choosing it in the menu arms it, and the
 * block then shows the same "Delete?" button the table does, which decays the same way
 * (`useArmedDelete`). A menu closes on select, so it cannot hold that state.
 */
import { useRef, useState, type ReactNode } from 'react'
import { ArrowDown, ArrowUp, Loader2, MoreHorizontal, Pencil, Play, Trash2 } from 'lucide-react'
import { Btn } from '../components/ui'
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem } from '../components/ui/dropdown-menu'
import SimpleSelect from '../components/SimpleSelect'
import type { SortState } from '../hooks/useSortableTable'
import { i18nT } from '../i18n/t'

export interface PhoneHook { id: string; name: string; command: string; matcher: string; run_count: number; last_run: number; enabled: boolean }

/** The one chip box on a phone block, shared by every chip kind. A chip without a
 *  border of its own keeps a transparent one, so all of them are the same size. */
export const PHONE_CHIP = 'inline-flex h-6 items-center gap-1 rounded-full border border-transparent px-2 font-mono text-[11px] font-semibold leading-none whitespace-nowrap'

/** The one control box on a phone: the toolbar, New Hook and Rescan all use it. */
export const PHONE_CONTROL = 'h-11 rounded-md text-sm'

/** The sort keys the table's headers offer, with the header word each one shows. */
export const PHONE_SORT_KEYS = ['name', 'event', 'runs', 'status', 'lastRun'] as const

const sortLabel = (key: string): string => ({
  name: i18nT('pages.hooksPage.name'),
  event: i18nT('pages.hooksPage.event'),
  runs: i18nT('pages.hooksPage.runs'),
  status: i18nT('pages.hooksPage.status'),
  lastRun: i18nT('pages.hooksPage.last_run'),
} as Record<string, string>)[key] ?? key

/** A labelled fact for the stacked provider list: the column's header word, then the value. */
export function PhoneFact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex min-w-0 items-baseline gap-2 text-[12px]">
      <span className="shrink-0 text-muted">{label}</span>
      <span className="min-w-0 [overflow-wrap:anywhere]">{children}</span>
    </div>
  )
}

/** The sort picker and the reverse button, beside the filter box on one line. */
export function HooksPhoneSort({ sort, onChange }: { sort: SortState; onChange: (next: SortState) => void }) {
  const key = sort.key ?? 'name'
  const dir = sort.dir ?? 'asc'
  return (
    <div className="flex shrink-0 items-center gap-2" data-testid="hooks-phone-sort">
      <SimpleSelect
        options={[...PHONE_SORT_KEYS]}
        optionLabels={PHONE_SORT_KEYS.map(sortLabel)}
        value={key}
        onChange={k => onChange({ key: k, dir: 'asc' })}
        aria-label={i18nT('pages.hooksPage.sort_by')}
        // Height only: the select keeps its own 16px text and shape, which stop iOS
        // zooming the page when it takes focus.
        className="h-11 w-auto"
        style={{ minWidth: 0 }}
      />
      <Btn
        className={`${PHONE_CONTROL} w-11 shrink-0 !px-0 justify-center`}
        aria-label={i18nT('pages.hooksPage.reverse_order')}
        aria-pressed={dir === 'desc'}
        onClick={() => onChange({ key, dir: dir === 'asc' ? 'desc' : 'asc' })}
      >
        {dir === 'asc' ? <ArrowUp size={14} aria-hidden="true" /> : <ArrowDown size={14} aria-hidden="true" />}
      </Btn>
    </div>
  )
}

/** A command longer than two lines of a phone block, which then opens on a tap. */
const LONG_COMMAND = 70

/** The command, two lines at most until tapped; the whole text is always in the DOM,
 *  so it is read out and can be selected and copied once open. */
function PhoneCommand({ command }: { command: string }) {
  const [open, setOpen] = useState(false)
  const text = 'whitespace-pre-wrap font-mono text-[12px] leading-[18px] text-text/80 [overflow-wrap:anywhere]'
  if (command.length <= LONG_COMMAND && !command.includes('\n')) {
    return <div className={text} data-testid="hooks-phone-command">{command}</div>
  }
  return (
    <button
      type="button"
      aria-expanded={open}
      onClick={() => setOpen(o => !o)}
      className={`w-full text-left ${text} ${open ? 'block select-text' : 'line-clamp-2'}`}
      data-testid="hooks-phone-command"
    >{command}</button>
  )
}

export interface HooksPhoneListProps<H extends PhoneHook> {
  hooks: H[]
  toggleFor: (h: H) => ReactNode
  eventFor: (h: H) => ReactNode
  statusFor: (h: H) => ReactNode
  lastRunFor: (h: H) => ReactNode
  /** When the hook runs, in words where the matcher has some (a lane hook reads
   *  "Enters Done"); otherwise the matcher as written. */
  matcherFor: (h: H) => string
  /** The hook's opened last error, or nothing. */
  errorFor: (h: H) => ReactNode
  onTest: (id: string) => void
  testPending: boolean
  onEdit: (id: string) => void
  armedId: string | null
  isDeleting: (id: string) => boolean
  onArmDelete: (id: string) => void
  onConfirmDelete: (id: string) => void
  rowMuted: (h: H) => boolean
  /** Where the hook runs ("All chats", "{bot} and its tasks", ...), shown under its
   *  name and wrapped, never cut: the folder at its end is the part a person checks. */
  scopeFor?: (h: H) => ReactNode
  /** The scope line's element id, which the switch names as its description. */
  scopeId?: (h: H) => string
  /** A hook with no scope reads its "All chats" line in the muted colour. */
  scopeMuted?: (h: H) => boolean
}

export default function HooksPhoneList<H extends PhoneHook>(p: HooksPhoneListProps<H>) {
  // The menu hands focus back to its trigger as it closes, so the hand-over happens
  // there: the press that chose Delete marks it, and the close moves focus on.
  const confirmRef = useRef<HTMLButtonElement | null>(null)
  const arming = useRef(false)
  return (
    <ul className="m-0 list-none divide-y divide-border p-0" data-testid="hooks-phone-list">
      {p.hooks.map(h => {
        // "Delete?" stays while the delete runs: the press that started it keeps focus
        // and the spinner shows (useArmedDelete disarms before the request).
        const armed = p.armedId === h.id || p.isDeleting(h.id)
        return (
          // Named by the hook: every row has the same switch and menu, and the name
          // is what tells the rows apart for a guide or a screen reader.
          <li key={h.id} className={`py-3 ${p.rowMuted(h) ? 'opacity-50' : ''}`} data-testid="hooks-phone-item" aria-labelledby={`hook-name-${h.id}`}>
            <div className="flex flex-col gap-2">
            {/* The name wraps in its own column and the switch and the menu sit beside
                its first line, so every line of the name ends at the same edge and
                nothing else uses the space under the switch. The group is 44px and the
                line 22px: the -11px margins centre it on that line and keep its hit area
                without making the line taller. While "Delete?" shows, the group keeps its
                full height below the line, so that bordered button never reaches the
                chips. The -14px right margin puts the menu's dots, not its empty hit area,
                on the content edge that the toolbar's last button ends on. */}
            <div className="flex items-start gap-1" data-testid="hooks-phone-head">
              <span className="min-w-0 flex-1 text-[15px] font-medium leading-[22px] text-text [overflow-wrap:anywhere]" data-testid="hooks-phone-name" id={`hook-name-${h.id}`}>{h.name}</span>
              <span className={`-mt-[11px] ${armed ? '' : '-mb-[11px]'} -mr-[14px] flex shrink-0 items-center gap-1`} data-testid="hooks-phone-trail">
              {armed && (
                <Btn
                  ref={confirmRef}
                  danger
                  aria-disabled={p.isDeleting(h.id) || undefined}
                  aria-busy={p.isDeleting(h.id) || undefined}
                  className={`relative ${PHONE_CONTROL} shrink-0 aria-disabled:cursor-progress`}
                  onClick={() => p.onConfirmDelete(h.id)}
                >{p.isDeleting(h.id) && <Loader2 aria-hidden className="absolute inset-0 m-auto lucide-inline motion-safe:animate-spin" />}<span className={p.isDeleting(h.id) ? 'opacity-0' : undefined}>{i18nT('pages.hooksPage.confirm_delete_hook')}</span></Btn>
              )}
              {/* A 44px hit area around the 36x20 switch. While "Delete?" shows it
                  takes the switch's place, so the row keeps two controls; the armed
                  state goes back to the switch on its own after a few seconds. */}
              {!armed && <span className="flex h-11 w-11 shrink-0 items-center justify-center">{p.toggleFor(h)}</span>}
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Btn
                    className={`${PHONE_CONTROL} w-11 shrink-0 !px-0 justify-center border-transparent`}
                    aria-label={i18nT('pages.hooksPage.more_actions')}
                    title={i18nT('pages.hooksPage.more_actions')}
                  >
                    <MoreHorizontal size={16} aria-hidden="true" />
                  </Btn>
                </DropdownMenuTrigger>
                <DropdownMenuContent
                  align="end"
                  className="min-w-[180px]"
                  onCloseAutoFocus={e => {
                    if (!arming.current) return
                    arming.current = false
                    e.preventDefault()
                    requestAnimationFrame(() => confirmRef.current?.focus())
                  }}
                >
                  <DropdownMenuItem className="min-h-11" disabled={p.testPending} onSelect={() => p.onTest(h.id)}>
                    <Play size={13} className="shrink-0 text-accent" />
                    <span>{i18nT('pages.hooksPage.test')}</span>
                  </DropdownMenuItem>
                  <DropdownMenuItem className="min-h-11" onSelect={() => p.onEdit(h.id)}>
                    <Pencil size={13} className="shrink-0 text-muted" />
                    <span>{i18nT('pages.hooksPage.edit')}</span>
                  </DropdownMenuItem>
                  <DropdownMenuItem className="min-h-11" disabled={p.isDeleting(h.id)} onSelect={() => { arming.current = true; p.onArmDelete(h.id) }}>
                    <Trash2 size={13} className="shrink-0 text-danger" />
                    <span className="text-danger">{i18nT('pages.hooksPage.delete')}</span>
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
              </span>
            </div>
              {p.scopeFor && (
                <div
                  id={p.scopeId?.(h)}
                  className={`text-[12px] leading-4 [overflow-wrap:anywhere] ${p.scopeMuted?.(h) ? 'text-muted' : 'text-text/80'}`}
                  data-testid="hook-scope-narrow"
                >{p.scopeFor(h)}</div>
              )}
              <div className="flex flex-wrap items-center gap-1" data-testid="hooks-phone-chips">{p.eventFor(h)}{p.statusFor(h)}</div>
              {h.command && <PhoneCommand command={h.command} />}
              {/* One line of facts joined by dots, as the Memory list writes it; an
                  empty fact drops out. */}
              <p className="m-0 text-[12px] leading-4 text-muted [overflow-wrap:anywhere]" data-testid="hooks-phone-meta">
                {[
                  p.matcherFor(h) || null,
                  <span key="runs">{i18nT('pages.hooksPage.runs')} <span className="font-mono">{h.run_count}</span></span>,
                  h.last_run > 0 ? <span key="last">{p.lastRunFor(h)}</span> : null,
                ].filter(Boolean).flatMap((item, i) => i ? [<span key={`dot${i}`} aria-hidden="true"> · </span>, item] : [item])}
              </p>
              {p.errorFor(h)}
            </div>
          </li>
        )
      })}
    </ul>
  )
}
