import * as React from 'react'
import { useGuideTrustRootAttrs } from '../../guide/trustRoot'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { X } from 'lucide-react'
import { cn } from '../../lib/utils'
import { i18nT } from '../../i18n/t'
import { GlobalOverlayScope } from '../overlayRoot'

/**
 * shadcn/ui `dialog` over Radix Dialog, themed to this repo's tokens the way
 * ui/select.tsx and ui/dropdown-menu.tsx are rather than shadcn's stock zinc.
 *
 * Adopting the primitive means DELETING hand-rolled behaviour, not wrapping it:
 * Radix owns the focus trap, focus restore, Tab cycling, Escape, scroll lock,
 * `aria-modal`, and the nested-dialog focus stack. `components/Modal.tsx` still
 * hand-rolls its own and is left untouched for its 12 other callers.
 *
 * Two things a caller must know:
 *
 *   - Radix REQUIRES a `DialogTitle` inside `DialogContent` for the accessible
 *     name, and warns when `aria-describedby` points at nothing. `DialogContent`
 *     therefore defaults `aria-describedby` to `undefined`; pass a
 *     `DialogDescription` and wire it explicitly if a description is wanted.
 *   - Animations are `tw-animate-css`'s `animate-in` / `animate-out` pair, the
 *     same classes shadcn ships. `DialogContent` is centred with
 *     `-translate-x-1/2 -translate-y-1/2`, which Tailwind emits as the standalone
 *     `translate` property, while the enter/exit keyframe animates `transform`
 *     (a translate3d + scale3d composed from `--tw-enter-*` vars). The two
 *     properties compose instead of competing, so the zoom plays around the
 *     centred position with no extra slide utility. The same package backs
 *     `ui/select.tsx`, `ui/dropdown-menu.tsx`, `ui/popover.tsx` and
 *     `ui/context-menu.tsx`.
 */

const Dialog = DialogPrimitive.Root
const DialogTrigger = DialogPrimitive.Trigger
// Deliberately NOT in the local overlay root, and neither is anything opened
// inside it (GlobalOverlayScope): a modal dialog holds the whole window while
// open (pointer lock, the rest of the page aria-hidden), and that hold cannot be
// lifted without remounting its content, which would lose what the user
// entered. Hidden behind a remote Crew it would keep that hold invisibly, so it
// stays on screen across a Crew switch instead. See components/overlayRoot.
const DialogPortal = DialogPrimitive.Portal
const DialogClose = DialogPrimitive.Close

const DialogOverlay = React.forwardRef<
  React.ComponentRef<typeof DialogPrimitive.Overlay>,
  React.ComponentPropsWithoutRef<typeof DialogPrimitive.Overlay>
>(({ className, ...props }, ref) => (
  <DialogPrimitive.Overlay
    ref={ref}
    className={cn(
      'fixed inset-0 z-[100] bg-bg/60 backdrop-blur-md',
      'data-[state=open]:animate-in data-[state=closed]:animate-out',
      'data-[state=open]:fade-in-0 data-[state=closed]:fade-out-0',
      className,
    )}
    {...props}
  />
))
DialogOverlay.displayName = DialogPrimitive.Overlay.displayName

interface DialogContentProps
  extends React.ComponentPropsWithoutRef<typeof DialogPrimitive.Content> {
  /** Max width in px (default 640, matching the old centered Modal). */
  maxWidth?: number
  /** Hide the built-in close button when the caller renders its own. */
  hideClose?: boolean
  /** Raise one dialog's overlay above a lower modal without changing every caller. */
  overlayClassName?: string
  /** `sheet`: a phone's bottom sheet, full width on the bottom edge and scrolling inside,
   *  in place of the centred card. `p-safe` keeps its content clear of the home indicator
   *  and the side insets while its background reaches the edges, and `pt-0` drops its top
   *  inset (an installed app's notch), which a sheet on the bottom edge never reaches. The
   *  caller adds its gutter. */
  variant?: 'center' | 'sheet'
}

const DialogContent = React.forwardRef<
  React.ComponentRef<typeof DialogPrimitive.Content>,
  DialogContentProps
>(({ className, children, maxWidth = 640, hideClose = false, overlayClassName, variant = 'center', style, onKeyDown, ...props }, ref) => {
  const trustRoot = useGuideTrustRootAttrs()
  return (
  <DialogPortal>
    <DialogOverlay className={overlayClassName} />
    <DialogPrimitive.Content
      ref={ref}
      {...trustRoot}
      // Radix warns when this points at an id that does not exist. Callers that
      // want a description render a DialogDescription and set it themselves.
      aria-describedby={undefined}
      // The page's own global shortcuts must not fire while the user is typing
      // in here. `useKeyboardShortcuts` binds `document.addEventListener
      // ('keydown', ...)` in the BUBBLE phase, so without this a Cmd+, inside a
      // half-filled form reaches it, navigates to Settings, and unmounts the
      // dialog along with the unsaved input. `SideSheet` has carried the same
      // guard; a centered dialog needs it just as much.
      //
      // It does NOT cost us Escape: Radix's DismissableLayer listens with
      // `{ capture: true }`, and a capture-phase listener runs BEFORE the event
      // reaches this element, so stopping bubble propagation here cannot hide it.
      // (Driven in a real browser by scripts/verify-crews-dialog-select.mjs, on
      // demand only: no CI lane runs it.)
      onKeyDown={e => {
        onKeyDown?.(e)
        e.stopPropagation()
      }}
      style={variant === 'sheet' ? { maxHeight: '90dvh', ...style } : { maxWidth, maxHeight: '90vh', ...style }}
      className={cn(
        // The sheet has no centring translate, so its slide-in from below is safe.
        variant === 'sheet' ? 'fixed inset-x-0 bottom-0 z-[101] flex w-full flex-col overflow-y-auto overscroll-contain rounded-t-2xl border-t border-border-strong bg-bg-elevated p-safe pt-0 text-text shadow-2xl outline-hidden duration-200 data-[state=open]:animate-in data-[state=open]:fade-in-0 data-[state=open]:slide-in-from-bottom-4' : [
        'fixed left-1/2 top-1/2 z-[101] flex w-[calc(100%-max(4rem,var(--safe-area-x)+var(--safe-area-x)))] -translate-x-1/2 -translate-y-1/2',
        'flex-col overflow-hidden rounded-[var(--container-radius)] border border-border bg-card shadow-2xl outline-hidden',
        // The centering is the `translate` property (from `-translate-x-1/2
        // -translate-y-1/2` above) and the enter/exit keyframe animates
        // `transform`, so the zoom plays around the centred position. Do NOT add
        // a `slide-in-from-*` re-centring pair here: with `translate` already
        // holding the -50%/-50%, a slide utility would ADD another half-width
        // offset and the dialog would fly in from off-screen.
        //
        // These classes must stay on THIS element (the one the forwarded `ref`
        // and role="dialog" land on), not on a wrapper: SketchDialog's placement
        // gate calls `getAnimations()` on the ref'd element and holds its
        // measurement-dependent pad back until the enter animation has finished.
        // Moving the animation up a level makes that call return `[]`, the gate
        // waves the pad through mid-flight, and the ~7px pointer offset returns
        // with no CI signal beyond src/test/DialogEnterAnimation.test.tsx.
        'duration-200 data-[state=open]:animate-in data-[state=closed]:animate-out',
        'data-[state=open]:fade-in-0 data-[state=closed]:fade-out-0',
        'data-[state=open]:zoom-in-95 data-[state=closed]:zoom-out-95',
        ],
        className,
      )}
      {...props}
      // AFTER the spread, and conditional: `aria-labelledby` OUTRANKS
      // `aria-label` in the accname spec, and Radix always points it at the
      // DialogTitle. A caller passing `aria-label` for a fuller name ("Edit crew
      // oncall", over a title that only shows "oncall") would otherwise be
      // silently ignored. When no `aria-label` is given, leave Radix's wiring
      // alone so the visible Title still names the dialog.
      {...(props['aria-label'] ? { 'aria-labelledby': undefined } : {})}
    >
      <GlobalOverlayScope>{children}</GlobalOverlayScope>
      {!hideClose && (
        <DialogPrimitive.Close
          aria-label={i18nT('components.dialog.close')}
          className="absolute right-4 top-3 rounded-md p-1.5 text-muted transition-colors hover:bg-bg-hover hover:text-text focus-ring"
        >
          <X size={16} />
        </DialogPrimitive.Close>
      )}
    </DialogPrimitive.Content>
  </DialogPortal>
  )
})
DialogContent.displayName = DialogPrimitive.Content.displayName

/** Fixed-height header strip. `pr-12` keeps content clear of the close button. */
const DialogHeader = React.forwardRef<
  HTMLDivElement,
  React.HTMLAttributes<HTMLDivElement>
>(function DialogHeader({ className, ...props }, ref) {
  return (
    <div
      ref={ref}
      className={cn(
        'flex shrink-0 items-center gap-3 border-b border-border px-5 py-3 pr-12',
        className,
      )}
      {...props}
    />
  )
})

/** Scrollable body. The dialog is capped at 90vh, so this is what gives. */
const DialogBody = React.forwardRef<
  HTMLDivElement,
  React.HTMLAttributes<HTMLDivElement>
>(function DialogBody({ className, ...props }, ref) {
  return (
    <div
      ref={ref}
      className={cn('min-h-0 flex-1 overflow-y-auto overflow-x-hidden px-5 py-4', className)}
      {...props}
    />
  )
})

const DialogFooter = React.forwardRef<
  HTMLDivElement,
  React.HTMLAttributes<HTMLDivElement>
>(function DialogFooter({ className, ...props }, ref) {
  return (
    <div
      ref={ref}
      className={cn(
        'flex shrink-0 items-center justify-end gap-2 border-t border-border bg-bg-accent px-5 py-3',
        className,
      )}
      {...props}
    />
  )
})

const DialogTitle = React.forwardRef<
  React.ComponentRef<typeof DialogPrimitive.Title>,
  React.ComponentPropsWithoutRef<typeof DialogPrimitive.Title>
>(({ className, ...props }, ref) => (
  <DialogPrimitive.Title
    ref={ref}
    className={cn('min-w-0 truncate text-[15px] font-semibold text-text-strong', className)}
    {...props}
  />
))
DialogTitle.displayName = DialogPrimitive.Title.displayName

const DialogDescription = React.forwardRef<
  React.ComponentRef<typeof DialogPrimitive.Description>,
  React.ComponentPropsWithoutRef<typeof DialogPrimitive.Description>
>(({ className, ...props }, ref) => (
  <DialogPrimitive.Description
    ref={ref}
    className={cn('text-[12px] leading-relaxed text-muted', className)}
    {...props}
  />
))
DialogDescription.displayName = DialogPrimitive.Description.displayName

export {
  Dialog,
  DialogTrigger,
  DialogPortal,
  DialogClose,
  DialogOverlay,
  DialogContent,
  DialogHeader,
  DialogBody,
  DialogFooter,
  DialogTitle,
  DialogDescription,
}
