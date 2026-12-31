import * as React from 'react'
import * as DropdownMenuPrimitive from '@radix-ui/react-dropdown-menu'
import { cn } from '../../lib/utils'
import { autoSiteRef } from '../../uiLocations/targetRegistry'
import { useCloseOnFileDrag } from '../../hooks/useCloseOnFileDrag'
import { useIsTouchDevice } from '../../hooks/useIsTouchDevice'
import { PhoneSubContentDiv, PhoneSubTriggerDiv, usePhoneSubState } from './phoneSubmenu'
import { MaybeGuideRevealScope } from '../../guide/GuideRevealScope'
import type { GuideRevealScopeId } from '../../uiLocations/guidePlans.gen'
import { createTriggerContext, heldGuard, ProbeHoldContext, useProbeHold, useProbeTarget, useTriggerRef } from '../../guide/probeRegistry'
import { useGuideTrustRootAttrs } from '../../guide/trustRoot'
import { MountAfterCommit, useCloseWhenCrewHidden, useOverlayRoot } from '../overlayRoot'
import { quietNextFocus } from '../../lib/quietFocusReturn'

type DropdownMenuProps = React.ComponentProps<typeof DropdownMenuPrimitive.Root> & {
  /**
   * The compiled reveal scope this menu is (`menu:<trigger location id>`), for
   * a menu whose trigger or items are registered UI locations. The menu then
   * reports open/closed to a running guide, which points at the trigger until
   * it reads open. Reporting only: nothing here ever opens the menu.
   */
  guideScope?: GuideRevealScopeId
  /**
   * Whether a guide's `ui.find` probe may open this menu to look inside
   * (`guide/probeRegistry.ts`). Left unset, it may exactly when nothing
   * outside the menu hears it open: uncontrolled, with no `onOpenChange`.
   * `true` declares that opening it has no effect of its own; `false` keeps
   * it closed to the probe whatever its wiring.
   */
  guideProbe?: boolean
}

const DropdownTriggerSink = createTriggerContext()
/** The menu's trigger element, read by the content when it hands focus back. */
const DropdownTriggerElement = React.createContext<(() => HTMLElement | null) | null>(null)
/** The menu's open state and setter, for the trigger's touch handling (see `DropdownMenuTrigger`). */
const DropdownOpenState = React.createContext<{ isOpen: () => boolean; setOpen: (open: boolean) => void } | null>(null)

/** A pointer that scrolls: its press is not a tap until the `click` says so. */
function isScrollingPointer(e: React.PointerEvent): boolean {
  return e.pointerType === 'touch' || e.pointerType === 'pen'
}

/**
 * Radix `DropdownMenu.Root`, plus two rules.
 *
 * Non-modal by default on touch devices. A modal Radix menu sets
 * `pointer-events: none` on `document.body` while open, so on a phone the
 * first tap outside the menu only closes it and the control under the finger
 * never gets the tap; the user has to tap again. Non-modal, Radix dismisses a
 * touch outside on the tap's own `click`, after the tapped control has handled
 * it, so one tap closes the menu and activates the control. Without the modal
 * scroll lock the page behind can scroll; the menu stays anchored to its
 * trigger while it does, the same as every Popover here. Mouse devices keep
 * the modal default, and an explicit `modal` prop wins on every device.
 *
 * An open modal menu closes the moment a file drag from outside the page
 * enters the window, so the chat composer's drop zone can receive the drop.
 * The mechanism is documented on `useCloseOnFileDrag`; `ContextMenu` applies
 * the same rule.
 *
 * `guideScope` makes the menu a guide reveal scope (see the prop).
 *
 * Controlled (`open`) and uncontrolled (`defaultOpen`) usage both work: the
 * close goes through the same path as a click-outside, so `onOpenChange(false)`
 * fires for callers that track the state themselves.
 */
function DropdownMenu({ open: openProp, defaultOpen, onOpenChange, modal: modalProp, guideScope, guideProbe, ...rest }: DropdownMenuProps) {
  const isTouch = useIsTouchDevice()
  const isControlled = openProp !== undefined
  const [uncontrolledOpen, setUncontrolledOpen] = React.useState(defaultOpen ?? false)
  const open = isControlled ? openProp : uncontrolledOpen
  const probeHold = useProbeHold(open)
  // A menu a probe opened is non-modal until it closes: a modal one would
  // hide the rest of the page from assistive tech and take its pointer.
  const modal = probeHold.heldOpen ? false : (modalProp ?? !isTouch)

  const handleOpenChange = React.useCallback((next: boolean) => {
    if (!isControlled) setUncontrolledOpen(next)
    onOpenChange?.(next)
  }, [isControlled, onOpenChange])
  const close = React.useCallback(() => handleOpenChange(false), [handleOpenChange])

  useCloseOnFileDrag(open && modal, close)
  useCloseWhenCrewHidden(open, close)

  // A probe opens the menu through this state and closes it the same way.
  const trigger = React.useRef<HTMLElement | null>(null)
  const openRef = React.useRef(open)
  openRef.current = open
  const setTrigger = React.useCallback((el: HTMLElement | null) => { trigger.current = el }, [])
  const getTrigger = React.useCallback(() => trigger.current, [])
  const openState = React.useMemo(() => ({ isOpen: () => openRef.current, setOpen: handleOpenChange }), [handleOpenChange])
  useProbeTarget(guideProbe ?? (!isControlled && !onOpenChange), {
    kind: 'popup',
    trigger: () => trigger.current,
    isOpen: () => openRef.current,
    open: () => {
      probeHold.hold()
      handleOpenChange(true)
      return () => { if (openRef.current) handleOpenChange(false) }
    },
  })

  // The scope owner sits outside the Root, so it reports "closed" while the
  // portalled content is unmounted; the content still reads it through context.
  return (
    <MaybeGuideRevealScope id={guideScope} open={open}>
      <DropdownTriggerSink.Provider value={setTrigger}>
        <DropdownTriggerElement.Provider value={getTrigger}>
          <DropdownOpenState.Provider value={openState}>
            <ProbeHoldContext.Provider value={probeHold.held}>
              <DropdownMenuPrimitive.Root open={open} onOpenChange={handleOpenChange} modal={modal} {...rest} />
            </ProbeHoldContext.Provider>
          </DropdownOpenState.Provider>
        </DropdownTriggerElement.Provider>
      </DropdownTriggerSink.Provider>
    </MaybeGuideRevealScope>
  )
}

/** A click this soon after a pointer event on the trigger belongs to that gesture. */
const CLICK_AFTER_POINTER_MS = 1000

/**
 * Radix `DropdownMenu.Trigger`; it also tells its menu which element it is (for a
 * guide's probe).
 *
 * A touch or pen press OPENS the menu on the tap's `click`, not on `pointerdown`.
 * Radix toggles on `pointerdown` for every pointer type, so on a phone the menu
 * opened the moment a finger landed on the trigger, before the browser could tell
 * a tap from a scroll, and a scroll that started on a row's ⋮ button opened its
 * menu. Cancelling the `pointerdown` here makes Radix skip its handler (it
 * composes ours first and checks `defaultPrevented`); it does not stop the scroll,
 * which only a `touchstart` cancel could. A scroll never produces a `click`, so
 * the menu stays closed; a tap does, and the click opens the menu through the
 * owning `DropdownMenu`'s state.
 *
 * A touch or pen press on the trigger of an OPEN menu closes it at once, as
 * Radix does. Closing on a scroll-start is harmless, and deferring the close to
 * the click would double-toggle: the menu's own outside-dismiss already closes
 * it when the press moves focus off the menu, and a click after that would
 * reopen it.
 *
 * Mouse presses keep toggling on `pointerdown`, the rule `usePressActivation`
 * applies to the composer chips. Keyboard opening is Radix's own `keydown`
 * handling and is unchanged.
 *
 * A `click` that belongs to no pointer gesture toggles the menu. A screen
 * reader's activation, Switch Control and a scripted `element.click()` send
 * only the click, and Radix listens for `pointerdown` and `keydown` alone. A
 * click belongs to a gesture when a pointer event fired on the trigger less
 * than `CLICK_AFTER_POINTER_MS` before it; the rules above already settled
 * that one. A press that ended in a scroll, or was released elsewhere, stops
 * counting after that long, so the next click-only activation still works.
 * Such a click does nothing on a trigger marked `aria-disabled="true"`: a
 * consumer that keeps its menu closed while busy cancels the press and the
 * key, and a bare click carries neither.
 */
const DropdownMenuTrigger = React.forwardRef<
  React.ComponentRef<typeof DropdownMenuPrimitive.Trigger>,
  React.ComponentPropsWithoutRef<typeof DropdownMenuPrimitive.Trigger>
>(function DropdownMenuTrigger({ onPointerDown, onPointerUp, onPointerCancel, onClick, ...props }, ref) {
  const setRef = useTriggerRef(DropdownTriggerSink, ref)
  const menu = React.useContext(DropdownOpenState)
  // True between a deferred press on a closed menu and its click. The browser
  // fires `pointercancel` when it takes the touch as a scroll, which clears it,
  // so only the click of a later press can spend it. A tap's synthesized click
  // may carry `detail` 0, so `detail` cannot tell it apart from a keyboard or
  // programmatic click.
  const tapPending = React.useRef(false)
  // When the last pointer event on the trigger fired; null once a click spent
  // it. A click that comes later than `CLICK_AFTER_POINTER_MS` after it, or
  // finds none, belongs to no pointer gesture.
  const lastPointerAt = React.useRef<number | null>(null)
  const handlePointerDown = React.useCallback((e: React.PointerEvent<HTMLButtonElement>) => {
    onPointerDown?.(e)
    tapPending.current = false
    lastPointerAt.current = e.timeStamp
    if (e.defaultPrevented || !menu || !isScrollingPointer(e)) return
    e.preventDefault()
    if (props.disabled) return
    if (menu.isOpen()) menu.setOpen(false)
    else tapPending.current = true
  }, [menu, onPointerDown, props.disabled])
  const handlePointerUp = React.useCallback((e: React.PointerEvent<HTMLButtonElement>) => {
    onPointerUp?.(e)
    lastPointerAt.current = e.timeStamp
  }, [onPointerUp])
  const handlePointerCancel = React.useCallback((e: React.PointerEvent<HTMLButtonElement>) => {
    onPointerCancel?.(e)
    tapPending.current = false
    lastPointerAt.current = e.timeStamp
  }, [onPointerCancel])
  const handleClick = React.useCallback((e: React.MouseEvent<HTMLButtonElement>) => {
    onClick?.(e)
    const pending = tapPending.current
    const last = lastPointerAt.current
    tapPending.current = false
    lastPointerAt.current = null
    if (!menu || e.defaultPrevented || props.disabled) return
    if (pending) menu.setOpen(true)
    else if (e.currentTarget.getAttribute('aria-disabled') === 'true') return
    // A consumer that keeps its menu closed some other way calls preventDefault on the click.
    else if (last === null || e.timeStamp - last >= CLICK_AFTER_POINTER_MS) menu.setOpen(!menu.isOpen())
  }, [menu, onClick, props.disabled])
  return (
    <DropdownMenuPrimitive.Trigger
      ref={setRef}
      onPointerDown={handlePointerDown}
      onPointerUp={handlePointerUp}
      onPointerCancel={handlePointerCancel}
      onClick={handleClick}
      {...props}
    />
  )
})
DropdownMenuTrigger.displayName = DropdownMenuPrimitive.Trigger.displayName
const DropdownMenuGroup = DropdownMenuPrimitive.Group
// Portals into the owning pane's overlay root, so content opened in the local
// dashboard hides with it behind a remote Crew (see components/overlayRoot).
function DropdownMenuPortal(props: React.ComponentProps<typeof DropdownMenuPrimitive.Portal>) {
  return (
    <MountAfterCommit>
      <DropdownMenuPrimitive.Portal container={useOverlayRoot()} {...props} />
    </MountAfterCommit>
  )
}
const DropdownMenuRadioGroup = DropdownMenuPrimitive.RadioGroup

type SubPhoneContextValue = { isPhone: boolean; expanded: boolean; toggle: () => void }
const DropdownSubPhoneContext = React.createContext<SubPhoneContextValue | null>(null)

const DropdownMenuSub = React.forwardRef<
  HTMLDivElement,
  React.ComponentPropsWithoutRef<typeof DropdownMenuPrimitive.Sub> & {
    /** Render inline beneath the trigger, as on a touch device, even with a
     *  fine pointer: for a caller whose flyout cannot fit beside the menu in
     *  a narrow window. Off by default; a touch device is always inline. */
    inline?: boolean
  }
>(function DropdownMenuSub({ children, open, defaultOpen, onOpenChange, inline, ...rest }, ref) {
  const isTouch = useIsTouchDevice()
  const isPhone = isTouch || inline === true
  const { expanded, toggle } = usePhoneSubState(open, defaultOpen, onOpenChange)
  if (isPhone) {
    return (
      <DropdownSubPhoneContext.Provider value={{ isPhone: true, expanded, toggle }}>
        <div ref={ref} className="w-full" {...(rest as React.HTMLAttributes<HTMLDivElement>)}>
          {children}
        </div>
      </DropdownSubPhoneContext.Provider>
    )
  }
  return (
    <DropdownMenuPrimitive.Sub open={open} defaultOpen={defaultOpen} onOpenChange={onOpenChange} {...rest}>{children}</DropdownMenuPrimitive.Sub>
  )
})

const DropdownMenuContent = React.forwardRef<
  React.ComponentRef<typeof DropdownMenuPrimitive.Content>,
  React.ComponentPropsWithoutRef<typeof DropdownMenuPrimitive.Content>
>(({ className, sideOffset = 4, collisionPadding = 8, onCloseAutoFocus, onFocusOutside, onInteractOutside, ...props }, ref) => {
  const held = React.useContext(ProbeHoldContext)
  const getTrigger = React.useContext(DropdownTriggerElement)
  const trustRoot = useGuideTrustRootAttrs()
  // `onOpenAutoFocus` is not in Content's public props, but Radix reads it from them.
  const probeFocus = { onOpenAutoFocus: heldGuard<Event>(held, undefined) }
  // Radix returns focus to the trigger right after this handler. After a
  // pointer pick that return must not paint the keyboard ring (lib/quietFocusReturn).
  // Armed before the caller's handler, so a caller that prevents the default
  // and focuses the trigger itself gets the same quiet return; one that sends
  // focus elsewhere never calls the trigger's focus() and is unaffected.
  const closeAutoFocus = (e: Event) => {
    quietNextFocus(getTrigger?.())
    onCloseAutoFocus?.(e)
  }
  return (
  <DropdownMenuPortal>
    <DropdownMenuPrimitive.Content
      ref={ref}
      sideOffset={sideOffset}
      // 8px from the screen edge, so a menu shifted by a collision never sits
      // flush against it (a page scaled by Zoom Level is as narrow as 195px).
      collisionPadding={collisionPadding}
      {...probeFocus}
      onCloseAutoFocus={heldGuard(held, closeAutoFocus)}
      onFocusOutside={heldGuard(held, onFocusOutside)}
      onInteractOutside={heldGuard(held, onInteractOutside)}
      {...trustRoot}
      className={cn(
        // Cap the height to the space Radix measured between the trigger and the
        // viewport edge (its own collision var) and scroll the overflow, so a
        // menu taller than the room below the trigger stays fully reachable on a
        // short viewport (mobile) instead of clipping its bottom items off-screen
        // with `overflow-hidden`. Radix already flips the menu above the trigger
        // when that side has more room; this handles the case where neither side
        // is tall enough.
        'z-[9999] min-w-[8rem] max-h-[var(--radix-dropdown-menu-content-available-height)] overflow-y-auto overscroll-contain rounded-lg border border-border bg-bg-elevated p-1 text-text shadow-lg',
        // Entry animation only. Radix suspends unmount until an exit animation
        // finishes, and the still-mounted dismissable layer consumes the next
        // pointer-down — so an exit animation makes a re-click on the trigger a
        // no-op for the animation's whole duration.
        'data-[state=open]:animate-in data-[state=open]:fade-in-0 data-[state=open]:zoom-in-95',
        'data-[side=bottom]:slide-in-from-top-2 data-[side=left]:slide-in-from-right-2 data-[side=right]:slide-in-from-left-2 data-[side=top]:slide-in-from-bottom-2',
        className
      )}
      {...props}
    />
  </DropdownMenuPortal>
  )
})
DropdownMenuContent.displayName = DropdownMenuPrimitive.Content.displayName

/**
 * `offline` dims a row whose action needs a live gateway.
 *
 * It is NOT Radix's `disabled`: that sets `data-[disabled]` (the weight above),
 * takes the row out of the focus order and drops the tooltip with
 * `pointer-events-none`, so a screen-reader user never learns the row exists or
 * why it is inert. An offline row stays focusable and `aria-disabled`, keeps its
 * offline tooltip and name (see `offlineProps`), and only reads as unavailable.
 * The weight lives here rather than at each call site so one dim serves them
 * all — the ratchet in `scripts/check-restyle-ratchet.mjs` asks for exactly that.
 *
 * It is composed AFTER `className`, which is the opposite of the usual order and
 * load-bearing: `cn` is tailwind-merge, so the last class in a conflicting group
 * wins. With `className` last, a caller that sets its own text colour — the
 * `text-danger` delete rows — kept full-saturation red at 40% opacity while
 * every sibling gated row went muted, i.e. the dim was silently half-applied on
 * exactly the row where "unavailable" matters most. Dimming is the primitive's
 * call to make once, so it outranks the call site here.
 */
const DropdownMenuItem = React.forwardRef<
  React.ComponentRef<typeof DropdownMenuPrimitive.Item>,
  React.ComponentPropsWithoutRef<typeof DropdownMenuPrimitive.Item> & { inset?: boolean; offline?: boolean; /** An item that removes or ends something. */ danger?: boolean }
>(({ className, inset, offline, danger, ...props }, ref) => (
  <DropdownMenuPrimitive.Item
    ref={autoSiteRef((props as Record<string, unknown>)['data-ui-auto'], ref)}
    className={cn(
      'relative flex cursor-pointer select-none items-center gap-2 rounded-md px-3 py-1.5 text-[13px] outline-hidden transition-colors',
      'focus:bg-bg-hover data-[disabled]:pointer-events-none data-[disabled]:opacity-50',
      inset && 'pl-8',
      danger && 'text-danger',
      className,
      offline && 'text-muted opacity-40'
    )}
    {...props}
  />
))
DropdownMenuItem.displayName = DropdownMenuPrimitive.Item.displayName

/**
 * A menu row that reports WHICH option is currently in effect. Screen readers
 * announce a `menuitemradio` as checked/unchecked, which a plain item cannot
 * convey — so a menu that stands in for a set of mutually exclusive
 * destinations (a switcher) must use this rather than styling alone.
 *
 * `tile` makes the row one cell of an option grid (the crew icon picker): its
 * content centred with no row padding, and the checked cell filled in the accent
 * tint, because a cell has no room for a check mark. The caller sizes the cell.
 *
 * `segment` draws the row as one segment of a `DropdownMenuRadioSegments`
 * track: a compact, single-line choice that fills when it is the one in
 * effect. The look lives here so a caller states the shape and restyles
 * nothing.
 */
const DropdownMenuRadioItem = React.forwardRef<
  React.ComponentRef<typeof DropdownMenuPrimitive.RadioItem>,
  React.ComponentPropsWithoutRef<typeof DropdownMenuPrimitive.RadioItem> & { offline?: boolean; tile?: boolean; segment?: boolean; filled?: boolean }
>(({ className, offline, tile, segment, filled, ...props }, ref) => (
  <DropdownMenuPrimitive.RadioItem
    ref={ref}
    className={cn(
      'relative flex cursor-pointer select-none items-center gap-2 rounded-md px-3 py-1.5 text-[13px] outline-hidden transition-colors',
      'focus:bg-bg-hover data-[disabled]:pointer-events-none data-[disabled]:opacity-50',
      tile && 'justify-center px-0 py-0 data-[state=checked]:bg-accent-subtle data-[state=checked]:text-accent',
      segment && 'gap-1 px-2 py-1 text-[12px] whitespace-nowrap data-[state=checked]:bg-accent-subtle data-[state=checked]:font-medium data-[state=checked]:text-accent',
      // The checked row as SimpleSelect draws it, for a menu beside such selects.
      filled && 'data-[state=checked]:bg-accent-subtle data-[state=checked]:font-semibold data-[state=checked]:text-accent',
      className,
      offline && 'text-muted opacity-40'
    )}
    {...props}
  />
))
DropdownMenuRadioItem.displayName = DropdownMenuPrimitive.RadioItem.displayName

/**
 * A radio group laid out as one segmented track inside a menu, for a setting
 * the rows below it depend on (how long a grant lasts). Its children are
 * `DropdownMenuRadioItem segment` rows: still `menuitemradio`s in the menu's
 * own arrow-key order, which a row of plain buttons would not be, since a Radix
 * menu takes Tab for itself.
 */
function DropdownMenuRadioSegments({ className, ...props }: React.ComponentPropsWithoutRef<typeof DropdownMenuPrimitive.RadioGroup>) {
  return (
    <DropdownMenuPrimitive.RadioGroup
      // One line: a segment that drops to a second row reads as a second
      // setting. Labels are short, and a caller puts anything longer (an end
      // time) in a caption beside the track. Where one line does not fit (a
      // narrow screen, a long language), the caller sets `data-stacked` and the
      // choices become full-width rows, all of them, never a ragged wrap.
      className={cn('inline-flex flex-nowrap gap-0.5 rounded-lg border border-border bg-bg p-0.5 data-[stacked]:flex-col data-[stacked]:w-full data-[stacked]:[&>*]:w-full data-[stacked]:[&>*]:whitespace-normal', className)}
      {...props}
    />
  )
}

const DropdownMenuSeparator = React.forwardRef<
  React.ComponentRef<typeof DropdownMenuPrimitive.Separator>,
  React.ComponentPropsWithoutRef<typeof DropdownMenuPrimitive.Separator>
>(({ className, ...props }, ref) => (
  <DropdownMenuPrimitive.Separator
    ref={ref}
    className={cn('mx-1 my-1 h-px bg-border', className)}
    {...props}
  />
))
DropdownMenuSeparator.displayName = DropdownMenuPrimitive.Separator.displayName

const DropdownMenuLabel = React.forwardRef<
  React.ComponentRef<typeof DropdownMenuPrimitive.Label>,
  React.ComponentPropsWithoutRef<typeof DropdownMenuPrimitive.Label> & { inset?: boolean }
>(({ className, inset, ...props }, ref) => (
  <DropdownMenuPrimitive.Label
    ref={ref}
    className={cn('px-3 py-1.5 text-[12px] font-semibold text-muted', inset && 'pl-8', className)}
    {...props}
  />
))
DropdownMenuLabel.displayName = DropdownMenuPrimitive.Label.displayName

const DropdownMenuSubTrigger = React.forwardRef<
  React.ComponentRef<typeof DropdownMenuPrimitive.SubTrigger>,
  React.ComponentPropsWithoutRef<typeof DropdownMenuPrimitive.SubTrigger> & { inset?: boolean }
>(({ className, inset, children, onClick, onKeyDown, ...props }, ref) => {
  const ctx = React.useContext(DropdownSubPhoneContext)
  if (ctx?.isPhone) {
    return (
      <PhoneSubTriggerDiv
        ref={ref as React.Ref<HTMLDivElement>}
        inset={inset}
        expanded={ctx.expanded}
        onToggle={ctx.toggle}
        className={className}
        onClick={onClick as unknown as React.MouseEventHandler<HTMLDivElement> | undefined}
        onKeyDown={onKeyDown as unknown as React.KeyboardEventHandler<HTMLDivElement> | undefined}
        {...(props as React.HTMLAttributes<HTMLDivElement>)}
      >
        {children}
      </PhoneSubTriggerDiv>
    )
  }
  return (
    <DropdownMenuPrimitive.SubTrigger
      ref={ref}
      className={cn(
        'relative flex cursor-pointer select-none items-center gap-2 rounded-md px-3 py-1.5 text-[13px] outline-hidden transition-colors',
        'focus:bg-bg-hover data-[state=open]:bg-bg-hover',
        inset && 'pl-8',
        className
      )}
      onClick={onClick as unknown as React.MouseEventHandler<HTMLDivElement> | undefined}
      onKeyDown={onKeyDown as unknown as React.KeyboardEventHandler<HTMLDivElement> | undefined}
      {...props}
    >
      {children}
    </DropdownMenuPrimitive.SubTrigger>
  )
})
DropdownMenuSubTrigger.displayName = DropdownMenuPrimitive.SubTrigger.displayName

const DropdownMenuSubContent = React.forwardRef<
  React.ComponentRef<typeof DropdownMenuPrimitive.SubContent>,
  React.ComponentPropsWithoutRef<typeof DropdownMenuPrimitive.SubContent>
>(({ className, children, ...props }, ref) => {
  const ctx = React.useContext(DropdownSubPhoneContext)
  const trustRoot = useGuideTrustRootAttrs()
  if (ctx?.isPhone) {
    if (!ctx.expanded) return null
    return (
      <PhoneSubContentDiv
        ref={ref as React.Ref<HTMLDivElement>}
        className={className}
        {...(props as React.HTMLAttributes<HTMLDivElement>)}
      >
        {children}
      </PhoneSubContentDiv>
    )
  }
  return (
    <DropdownMenuPortal>
      <DropdownMenuPrimitive.SubContent
        ref={ref}
        {...trustRoot}
        className={cn(
          'z-[9999] min-w-[8rem] max-h-[var(--radix-dropdown-menu-content-available-height)] overflow-y-auto overscroll-contain rounded-lg border border-border bg-bg-elevated p-1 text-text shadow-lg',
          'data-[state=open]:animate-in data-[state=open]:fade-in-0 data-[state=open]:zoom-in-95',
          className
        )}
        {...props}
      >
        {children}
      </DropdownMenuPrimitive.SubContent>
    </DropdownMenuPortal>
  )
})
DropdownMenuSubContent.displayName = DropdownMenuPrimitive.SubContent.displayName

export {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuLabel,
  DropdownMenuGroup,
  DropdownMenuPortal,
  DropdownMenuSub,
  DropdownMenuSubTrigger,
  DropdownMenuSubContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuRadioSegments,
}
