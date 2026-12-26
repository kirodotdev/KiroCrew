/**
 * The current row still fires `onSelect` so the owner can re-reveal its chip.
 * The menu sets its own `scrollTop` because `scrollIntoView` could move the page.
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { ReactElement, ReactNode } from 'react'
import { Check, ChevronDown } from 'lucide-react'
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
}

export interface AllTabsGroup {
  id: string
  rows: AllTabsRow[]
}

export interface AllTabsMenuProps {
  /** Empty groups are dropped, and separators sit only between surviving groups. */
  groups: AllTabsGroup[]
  currentId: string | null
  /** Called for every selection, including the current row. */
  onSelect: (id: string) => void
  label: string
  /** Set while the gateway is unreachable, to what a pick would do. Refused picks keep the menu open: closing it would read as though they ran. */
  offlineVerb?: string
  /** `useGatewayConnecting()`: refused rows say the page is still connecting. */
  connecting?: boolean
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

export function AllTabsMenu({ groups, currentId, onSelect, label, offlineVerb, connecting, footer, trigger, children, guideScope, guideProbe, onCloseAutoFocus }: AllTabsMenuProps): JSX.Element {
  const [open, setOpen] = useState(false)
  const triggerRef = useRef<HTMLButtonElement | null>(null)
  // In state, not a ref: the portalled content mounts after `open` flips, and its arrival must re-run the scroll effect.
  const [contentEl, setContentEl] = useState<HTMLDivElement | null>(null)
  const rowEls = useRef(new Map<string, HTMLElement>())
  const focusedIdRef = useRef<string | null>(null)
  const layer = useMenuOpensDialog()

  const surviving = groups.filter(g => g.rows.length > 0)

  const handleOpenChange = useCallback((next: boolean) => {
    if (!next) focusedIdRef.current = null
    setOpen(next)
  }, [])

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
    if (!open || !contentEl || currentId == null) return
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
              offlineVerb={offlineVerb}
              connecting={connecting}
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

function GroupRows({ group, separatorBefore, currentId, onSelect, offlineVerb, connecting, rowEls, focusedIdRef, contentEl }: {
  group: AllTabsGroup
  separatorBefore: boolean
  currentId: string | null
  onSelect: (id: string) => void
  offlineVerb?: string
  connecting?: boolean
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
        return (
          <DropdownMenuRadioItem
            key={row.id}
            value={row.id}
            data-row-id={row.id}
            title={row.tooltip}
            {...offlineMenuRow(!refused, offlineVerb ?? '', row.tooltip ?? '', () => onSelect(row.id), connecting)}
            ref={(el: HTMLDivElement | null) => {
              if (el) rowEls.set(row.id, el)
              else rowEls.delete(row.id)
            }}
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
            <span className={ALL_TABS_MARK_SLOT_CLASS}>
              {current ? <Check size={13} className="text-accent" aria-hidden="true" /> : null}
            </span>
          </DropdownMenuRadioItem>
        )
      })}
    </>
  )
}
