/**
 * The current row still fires `onSelect` so the owner can re-reveal its chip.
 * The menu sets its own `scrollTop` because `scrollIntoView` could move the page.
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { ReactElement, ReactNode } from 'react'
import { Check, ChevronDown, X } from 'lucide-react'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from './ui/dropdown-menu'
import { IconButton } from './ui'
import { hearConfirms } from './ConfirmDialog'
import { keepRowInMenuView } from '../lib/menuRowReveal'
import { useMenuOpensDialog } from '../hooks/useMenuOpensDialog'
import { offlineMenuRow } from '../utils/offline'
import type { GuideRevealScopeId } from '../uiLocations/guidePlans.gen'

export interface AllTabsRow {
  id: string
  glyph?: ReactNode
  /** First line. A node, so a live title component (a terminal's) can be passed. */
  title: ReactNode
  secondary?: string
  badge?: ReactNode
  /** Native tooltip with the full text, for a title or path the row truncates. Plain text only. */
  tooltip?: string
  /** Shows a close control on hover and focus, and lets Delete close the row. Needs the menu's `onCloseRow`. */
  closable?: boolean
}

export interface AllTabsGroup {
  id: string
  rows: AllTabsRow[]
}

/** Without `onCloseRow` no row shows a close control. */
export type AllTabsCloseProps =
  | { onCloseRow?: undefined; closeLabel?: undefined }
  /** Closes a `closable` row's tab. The menu stays open and focus moves to the next row, unless the close asks the person something: the menu then closes so the dialog holds focus. */
  | { onCloseRow: (id: string) => void; closeLabel: string }

export type AllTabsMenuProps = AllTabsCloseProps & {
  /** Empty groups are dropped, and separators sit only between surviving groups. */
  groups: AllTabsGroup[]
  currentId: string | null
  /** Called for every selection, including the current row. */
  onSelect: (id: string) => void
  label: string
  /** Set while the gateway is unreachable, to what a pick would do. Refused picks keep the menu open: closing it would read as though they ran. */
  offlineVerb?: string
  /** One action below the rows (e.g. close every tab), after a separator. It
   *  may open a dialog (a confirm), so it runs after the menu has closed and
   *  focus returns to the trigger once its promise settles. */
  footer?: { label: string; icon?: ReactNode; onSelect: () => void | Promise<unknown>; testId?: string }
  /** A trigger button to use instead of the chevron, for a strip whose tab
   *  list shares a menu with its other actions. It carries its own label. */
  trigger?: ReactElement
  /** The strip's other actions, below the rows and above the footer. */
  children?: ReactNode
  guideScope?: GuideRevealScopeId
  /** Let a guide's name search open this menu to look inside it. Its open
   *  state is local, so opening it has no other effect. */
  guideProbe?: boolean
  /** Runs when no footer action is handing focus to the dialog it opened. */
  onCloseAutoFocus?: (e: Event) => void
}

export const ALL_TABS_SECONDARY_CLASS = 'truncate text-[11px] leading-4 text-muted'
export const ALL_TABS_MARK_SLOT_CLASS = 'flex w-[13px] shrink-0 items-center justify-center'
export const ALL_TABS_CURRENT_TITLE_CLASS = 'text-accent'

export function AllTabsMenu({ groups, currentId, onSelect, label, onCloseRow, closeLabel, offlineVerb, footer, trigger, children, guideScope, guideProbe, onCloseAutoFocus }: AllTabsMenuProps): JSX.Element {
  const [open, setOpen] = useState(false)
  const triggerRef = useRef<HTMLButtonElement | null>(null)
  // In state, not a ref: the portalled content mounts after `open` flips, and its arrival must re-run the scroll effect.
  const [contentEl, setContentEl] = useState<HTMLDivElement | null>(null)
  const rowEls = useRef(new Map<string, HTMLElement>())
  const focusedIdRef = useRef<string | null>(null)
  const layer = useMenuOpensDialog()

  const surviving = groups.filter(g => g.rows.length > 0)

  // A close moves focus to the next row; the row the tab switch makes current must not pull the menu back to itself. Each opening starts without the hold.
  const holdRevealRef = useRef(false)

  const handleOpenChange = useCallback((next: boolean) => {
    holdRevealRef.current = false
    if (!next) focusedIdRef.current = null
    setOpen(next)
  }, [])

  // A close that asks the person something (unsaved edits, a live shell) raises a confirm. A modal menu's focus trap would pull focus back off that dialog, so the menu closes first and focus returns to the trigger once the person has answered, if it fell to the page.
  const { armSkipRestore } = layer
  useEffect(() => {
    if (!open || !onCloseRow) return
    return hearConfirms((answered) => {
      armSkipRestore()
      focusedIdRef.current = null
      setOpen(false)
      void answered.finally(() => {
        // The dialog hands focus back on unmount, to the row that is gone, so wait for it to leave.
        let tries = 0
        const timer = setInterval(() => {
          const active = document.activeElement
          if (active == null || active === document.body) { triggerRef.current?.focus({ preventScroll: true }); clearInterval(timer) }
          else if (++tries > 20) clearInterval(timer)
        }, 100)
      })
    })
  }, [open, onCloseRow, armSkipRestore])

  const closeRow = useCallback((id: string) => {
    const els = Array.from(contentEl?.querySelectorAll<HTMLElement>('[role="menuitemradio"]') ?? [])
    els[els.indexOf(rowEls.current.get(id) as HTMLElement) + 1]?.focus()
    holdRevealRef.current = true
    setTimeout(() => { holdRevealRef.current = false }, 500)
    onCloseRow?.(id)
  }, [contentEl, onCloseRow])

  // The focused row's tab is gone: close and return focus to the trigger.
  useEffect(() => {
    const focusedId = focusedIdRef.current
    if (!open || focusedId == null) return
    const present = groups.some(g => g.rows.some(r => r.id === focusedId))
    if (present) return
    focusedIdRef.current = null
    setOpen(false)
    triggerRef.current?.focus()
    // Reacts to rows disappearing, so it is keyed on `groups` only.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [groups])

  // Keep the current row in view while the menu settles its height after it opens.
  useLayoutEffect(() => {
    if (!open || !contentEl || currentId == null || holdRevealRef.current) return
    return keepRowInMenuView(contentEl, () => rowEls.current.get(currentId))
  }, [open, currentId, contentEl])

  return (
    <DropdownMenu open={open} onOpenChange={handleOpenChange} guideScope={guideScope} guideProbe={guideProbe}>
      <DropdownMenuTrigger asChild ref={triggerRef} onPointerDown={layer.rememberOpener} onKeyDown={layer.rememberOpener} onClick={layer.rememberOpener}>
        {trigger ?? (
        <IconButton
          // mc-touch-hit-y gives a 44px coarse-pointer height without overlapping the adjacent +.
          className="mc-touch-hit-y flex items-center justify-center w-7 h-7 shrink-0 self-center rounded-md p-0 data-[state=open]:bg-bg-hover data-[state=open]:text-text transition-colors"
          aria-label={label}
          title={label}
          data-testid="all-tabs-trigger"
        >
          <ChevronDown size={15} aria-hidden="true" />
        </IconButton>
        )}
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="end"
        sideOffset={6}
        className="min-w-[240px] max-w-[min(360px,calc(100vw-16px))]"
        ref={setContentEl}
        onCloseAutoFocus={(e) => { if (!layer.onCloseAutoFocus(e)) onCloseAutoFocus?.(e) }}
      >
        <DropdownMenuRadioGroup value={currentId ?? ''}>
          {surviving.map((group, i) => (
            <GroupRows
              key={group.id}
              group={group}
              separatorBefore={i > 0}
              currentId={currentId}
              onSelect={onSelect}
              closeRow={onCloseRow ? closeRow : undefined}
              closeLabel={closeLabel}
              offlineVerb={offlineVerb}
              rowEls={rowEls.current}
              focusedIdRef={focusedIdRef}
              contentEl={contentEl}
            />
          ))}
        </DropdownMenuRadioGroup>
        {children != null && (
          <>
            {surviving.length > 0 && <DropdownMenuSeparator />}
            {children}
          </>
        )}
        {footer && (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              onSelect={() => layer.openLayer(() => { void Promise.resolve(footer.onSelect()).finally(layer.returnFocus) })}
              data-testid={footer.testId}
            >
              {footer.icon != null && <span className="text-muted shrink-0">{footer.icon}</span>}
              {footer.label}
            </DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

function GroupRows({ group, separatorBefore, currentId, onSelect, closeRow, closeLabel, offlineVerb, rowEls, focusedIdRef, contentEl }: {
  group: AllTabsGroup
  separatorBefore: boolean
  currentId: string | null
  onSelect: (id: string) => void
  closeRow?: (id: string) => void
  closeLabel?: string
  offlineVerb?: string
  rowEls: Map<string, HTMLElement>
  focusedIdRef: { current: string | null }
  contentEl: HTMLDivElement | null
}): JSX.Element {
  return (
    <>
      {separatorBefore && <DropdownMenuSeparator />}
      {group.rows.map(row => {
        const current = row.id === currentId
        const refused = offlineVerb != null && !current
        const closable = row.closable === true && closeRow != null
        return (
          <DropdownMenuRadioItem
            key={row.id}
            value={row.id}
            data-row-id={row.id}
            title={row.tooltip}
            {...offlineMenuRow(!refused, offlineVerb ?? '', row.tooltip ?? '', () => onSelect(row.id))}
            ref={(el: HTMLDivElement | null) => {
              if (el) rowEls.set(row.id, el)
              else rowEls.delete(row.id)
            }}
            className={closable ? 'group' : undefined}
            aria-keyshortcuts={closable ? 'Delete' : undefined}
            onKeyDown={closable ? (e) => { if (e.key === 'Delete') { e.preventDefault(); if (!e.repeat) closeRow?.(row.id) } } : undefined}
            onFocus={() => { focusedIdRef.current = row.id }}
            onBlur={(e) => {
              // A removed row's blur has no target, and the focus rule above depends on that id surviving.
              const next = e.relatedTarget
              if (next instanceof Node && (next === contentEl || !contentEl?.contains(next))) {
                if (focusedIdRef.current === row.id) focusedIdRef.current = null
              }
            }}
          >
            {row.glyph != null && <span className="text-muted shrink-0">{row.glyph}</span>}
            <span className="min-w-0 flex-1 flex flex-col">
              <span className={'truncate' + (current ? ' ' + ALL_TABS_CURRENT_TITLE_CLASS : '')}>{row.title}</span>
              {row.secondary && <span className={ALL_TABS_SECONDARY_CLASS}>{row.secondary}</span>}
            </span>
            {row.badge}
            {closable && (
              <IconButton
                tabIndex={-1}
                data-testid="all-tabs-close-row"
                aria-label={closeLabel ?? ''}
                title={closeLabel}
                onClick={(e) => { e.stopPropagation(); closeRow?.(row.id) }}
                className="shrink-0 flex items-center justify-center w-6 h-6 rounded-full p-0 text-muted hover:text-text hover:bg-bg-hover opacity-0 group-hover:opacity-70 group-focus:opacity-70 focus-visible:opacity-70 [@media(hover:none)]:opacity-70 [@media(any-pointer:coarse)]:opacity-70"
              >
                <X size={12} aria-hidden="true" />
              </IconButton>
            )}
            <span className={ALL_TABS_MARK_SLOT_CLASS}>
              {current ? <Check size={13} className="text-accent" aria-hidden="true" /> : null}
            </span>
          </DropdownMenuRadioItem>
        )
      })}
    </>
  )
}
