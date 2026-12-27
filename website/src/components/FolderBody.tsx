import { useEffect, useState } from 'react'

/**
 * Animated collapsible for unknown-height content (folder bodies).
 *
 * Uses the CSS grid `1fr`/`0fr` trick so the body can animate to its intrinsic
 * height without measuring it, and keeps its children MOUNTED while closed:
 * `sessionRowNav.ts` walks the rows of a collapsed folder to carry keyboard
 * navigation past it, so unmounting them (or `display: none`) is not available.
 *
 * Two properties are needed for the closed state, and they cannot both apply at
 * the same moment:
 *
 *   - `visibility: hidden` plus `opacity: 0` stop the closed rows PAINTING.
 *     Both flip with `open`, so the shrinking track reads as empty space
 *     closing rather than rows sliding away. `visibility` alone is not enough:
 *     it is inherited, and a row control that transitions `all` carries the
 *     inherited value through its own transition, so the rows would paint for
 *     the whole close. `opacity` is not inherited, so it hides them at once;
 *     `visibility` stays for hit testing and the accessibility tree.
 *   - `content-visibility: hidden` stops them occupying LAYOUT. Without it the
 *     clipped rows still contribute scrollable overflow to the nearest scroll
 *     container, which is what let a collapsed folder leave ~3000px of dead
 *     scroll height under the sidebar's session list.
 *
 * `content-visibility` is therefore DEFERRED to the end of the collapse: applied
 * at once it would zero the subtree's height before the track could animate away
 * from `1fr`, and the folder would snap shut instead of closing. Opening is the
 * mirror image — layout is restored first, so the track has something to animate
 * toward. A folder that mounts already closed suppresses immediately, so a
 * freshly rendered list neither animates nor reserves height.
 *
 * `instantClose` closes with no transition, the same path
 * `prefers-reduced-motion` takes. The list view sets it when the collapse
 * starts from a PINNED header (see `stickyCollapse.ts`): the lane scrolls so
 * the header holds still, and an animated close would then slide the folder's
 * rows up past the header for the whole close, and with the rows hidden at
 * once (above) the lane under the header would read as empty until the next
 * folder rose into it. Closing in the same frame brings the next folder up
 * under the header at once. Opening always animates.
 *
 * This lives in one place deliberately: it used to be copied per call site, and
 * the copy kept the layout defect after the original was fixed.
 */

/** Collapse duration. Shared by the CSS transition and the deferral timer so
 *  the two cannot drift — a timer shorter than the transition would snap. */
export const FOLDER_BODY_COLLAPSE_MS = 150

export function FolderBody({
  open,
  padding = '2px',
  instantClose = false,
  children,
}: {
  open: boolean
  /** Close with no transition (see the module note). Ignored while open. */
  instantClose?: boolean
  /** Applied while open; the closed state always collapses padding to 0. */
  padding?: string
  children?: React.ReactNode
}) {
  // Mount state, not an effect result: a body that starts closed must already be
  // suppressed on its first paint rather than reserving height for one frame.
  const [layoutSuppressed, setLayoutSuppressed] = useState(!open)

  useEffect(() => {
    if (open) {
      // Restore layout before the track animates open, otherwise `1fr` resolves
      // against a zero-height subtree and the expand snaps too.
      setLayoutSuppressed(false)
      return
    }
    const timer = setTimeout(() => setLayoutSuppressed(true), FOLDER_BODY_COLLAPSE_MS)
    return () => clearTimeout(timer)
  }, [open])

  return (
    <div
      aria-hidden={!open}
      // @ts-expect-error inert is a valid HTML attribute but TS types may lag
      inert={!open ? '' : undefined}
      style={{
        display: 'grid',
        gridTemplateRows: open ? '1fr' : '0fr',
        transition: !open && instantClose ? 'none' : `grid-template-rows ${FOLDER_BODY_COLLAPSE_MS}ms ease-out`,
      }}
    >
      <div style={{
        // `clip`, not `hidden`: `hidden` makes this div a scroll container, and a
        // `position: sticky` descendant sticks to its NEAREST scroll container.
        // That pinned a nested folder header to this non-scrolling box, so it
        // scrolled away with the list instead of sticking to the sidebar lane.
        // `clip` clips identically without becoming a scroll container.
        overflow: 'clip',
        // `clip` also means this grid item is no longer a scroll container, so
        // its automatic minimum size is its content size again, on BOTH axes.
        // Height: the `0fr` track would stop collapsing. Width: the rows'
        // single-line titles would set this box's min-content width, so every
        // row in the folder grew to the longest title and pushed its timestamp
        // and hide button past the sidebar's edge. Explicit zeros restore both.
        minHeight: 0,
        minWidth: 0,
        visibility: open ? 'visible' : 'hidden',
        opacity: open ? 1 : 0,
        // Read with `open` so the opening render already lays the rows out:
        // the effect's restore lands a render later, after a parent's effect
        // may have focused a field inside (which `content-visibility: hidden`
        // refuses).
        contentVisibility: layoutSuppressed && !open ? 'hidden' : 'visible',
        padding: open ? padding : 0,
      }}>{children}</div>
    </div>
  )
}

export default FolderBody
