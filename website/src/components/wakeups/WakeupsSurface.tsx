/**
 * Where the nudge popover's views draw: the popover beside the chip on a wide screen, and a
 * modal bottom sheet on a phone (`useIsMobile`). The list, the goal editor and the watch
 * view each draw through `WakeupsSurface`, so a phone keeps one sheet whatever view it shows.
 *
 * The sheet is `ui/dialog` (Radix Dialog) set at the bottom edge: it dims and blocks the page, takes focus in,
 * traps Tab, and stacks with the "..." row menu and the Stop and remove confirmation, which
 * are Radix layers too, so Escape closes the innermost one first. It opens and closes with
 * the popover's own state, so a close the editor refuses (an unsaved edit) keeps it open.
 */
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ComponentProps, type ComponentPropsWithoutRef, type HTMLAttributes, type RefObject } from 'react'
import { Dialog, DialogContent, DialogTitle } from '../ui/dialog'
import { DropdownMenu } from '../ui/dropdown-menu'
import { PopoverContent } from '../ui/popover'
import { useIsMobile } from '../../hooks/useIsMobile'
import { cn } from '../../lib/utils'

interface SheetState {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** The chip, which takes focus back when the sheet closes. */
  triggerRef: RefObject<HTMLElement | null>
}

const WakeupsSheetState = createContext<SheetState | null>(null)
export const WakeupsSheetProvider = WakeupsSheetState.Provider
/** Inside the sheet: where the open "..." menu leaves its close, so the sheet can close
 *  that menu instead of itself. Null outside the sheet. */
const InSheet = createContext<{ current: (() => void) | null } | null>(null)

/** A view's title row. In the sheet it stays in sight while the rest scrolls; in the
 *  popover it is the plain row it always was. */
export function SheetHeader({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  const inSheet = !!useContext(InSheet)
  return <div className={cn(className, inSheet && 'sticky top-0 z-10 bg-bg-elevated py-2')} {...props} />
}

/** A menu opened from a view. In the sheet it is modal (the sheet's focus trap would take
 *  focus back from a non-modal one and close it the moment it opened), and while open it
 *  leaves the sheet its close: Radix menu and dialog each bundle their own dismissable
 *  layer, so the sheet cannot see the menu above it and would take its Escape. */
export function WakeupsMenu(props: ComponentProps<typeof DropdownMenu>) {
  const sheetMenu = useContext(InSheet)
  const [open, setOpen] = useState(false)
  const close = useCallback(() => setOpen(false), [])
  useEffect(() => {
    if (!sheetMenu || !open) return
    sheetMenu.current = close
    return () => { if (sheetMenu.current === close) sheetMenu.current = null }
  }, [sheetMenu, open, close])
  if (!sheetMenu) return <DropdownMenu {...props} />
  return <DropdownMenu {...props} modal open={open} onOpenChange={setOpen} />
}

const onLayer = (target: EventTarget | null) =>
  target instanceof Element && !!target.closest('[role="menu"], [data-radix-popper-content-wrapper]')

type Props = ComponentPropsWithoutRef<typeof PopoverContent> & {
  /** The sheet's accessible name: the view's title. */
  sheetLabel: string
  /** For a view that pads its own parts and scrolls its own form above a fixed action
   *  row: the sheet then adds no side padding and the view's own form scrolls. */
  flush?: boolean
  'data-testid'?: string
}

export default function WakeupsSurface({ sheetLabel, flush = false, children, 'data-testid': testId, ...popover }: Props) {
  const phone = useIsMobile()
  const state = useContext(WakeupsSheetState)
  const openMenu = useRef<(() => void) | null>(null)
  if (!phone || !state) return <PopoverContent data-testid={testId} {...popover}>{children}</PopoverContent>
  return (
    <Dialog open={state.open} onOpenChange={state.onOpenChange}>
      <DialogContent
        variant="sheet"
        hideClose
        data-testid={testId}
        data-wakeups-sheet=""
        /* While a "..." menu is open, Escape closes that menu and the sheet stays; a tap on
           the menu, or one that closes it, is the menu's too (see WakeupsMenu). */
        onEscapeKeyDown={event => {
          if (!openMenu.current) return
          event.preventDefault()
          openMenu.current()
        }}
        onInteractOutside={event => { if (openMenu.current || onLayer(event.target)) event.preventDefault() }}
        onCloseAutoFocus={event => {
          event.preventDefault()
          state.triggerRef.current?.focus({ preventScroll: true })
        }}
      >
        <DialogTitle className="sr-only">{sheetLabel}</DialogTitle>
        <div aria-hidden="true" className="mx-auto my-2 h-1 w-10 shrink-0 rounded-full bg-border-strong" />
        {/* A flush view pads its own parts and scrolls its own form above its action row. */}
        <div className={flush ? 'flex min-h-0 flex-1 flex-col pb-4' : 'px-4 pb-4 text-[12px]'}>
          <InSheet.Provider value={openMenu}>{children}</InSheet.Provider>
        </div>
      </DialogContent>
    </Dialog>
  )
}
