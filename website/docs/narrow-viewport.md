# Narrow-viewport recommendations

The measurement record behind Kiro Crew's narrow-viewport behaviour. Everything
here is a recommendation, not a gate — each one earned its place by breaking on a
real screen, and each carries the measurement that settled it, so reach for the
measurement before arguing with the rule.

The page skeleton, the inset budget and the "Do NOT" list a page author needs
first are in [page-layout.md](page-layout.md); this doc is the appendix it points
at.

## Keyboard lift follows layout changes

`useKeyboardLift` measures the focused dock's bottom against
`visualViewport.offsetTop + visualViewport.height`. A browser can report the
keyboard-reduced visual viewport first and shrink the layout later. Keep the
padding in sync with both: listen for window resize and observe the focused
box's ancestor chain. Viewport and window events share one read per animation
frame. Layout observations correct changed padding synchronously before paint;
waiting for another frame leaves stale padding during the keyboard animation.
The correction also replaces any pending lift update, and skips synchronous
commits when both the rendered and requested lift already match.
Observing only the dock's own size misses a bottom-anchored dock whose
bottom moves while its height stays unchanged. Observations stop on blur and
disconnect when the hook is disabled or unmounted.

When the layout clears the keyboard, the extra padding becomes zero while the
field remains focused. When only the visual viewport shrinks, the necessary lift
stays; native viewport pan is still subtracted and pinch-zoom still adds no lift.
The composer and bottom terminal share this behavior. No browser detection or
fixed keyboard height is needed. `useKeyboardLift.layoutResize.test.tsx` covers
the delayed layout sequence, including a final layout change after the last
window resize, every step of the recorded opening animation, pending-update
replacement, and the fallback when `ResizeObserver` is unavailable.

## Discrete keyboard transitions

The main chat, split pane and crew window use `KeyboardChatViewport` on touch
devices. Its outer slot follows native shell geometry; its inner height is the
single keyboard boundary for BOTH transcript and composer.

**The inner box has a height of its own only while a field in it has focus or it
is moving.** At rest the stylesheet sizes it, so a lost or late viewport event
cannot leave a gap below the composer. While it is held above a keyboard, one
250 ms check reads the viewport again, because iOS can close the keyboard with
the field still focused and send no last event.

**One layout per keyboard move.** A keyboard change of at least 80 CSS px lays the
pane out once, at the taller of the two heights, and slides one box with
`translate`: `[data-keyboard-slide]` (`KeyboardSlide`), which holds both
`[data-keyboard-messages]` and `[data-keyboard-dock]`. Two boxes moved in one frame can
reach the screen a frame apart. The two move on their own only where the messages do not
go all of the way: a reader above the tail, or a chat too short to scroll. The message
box of an opening chat, `[data-keyboard-cover]`, lies over that box and makes the
composer's move.
When they arrive, the final height, the scroll offset and the end of the slide
land in the same task. The curve is the iOS keyboard's own spring, and a change
halfway carries on from the current position and speed. The outer box of
`KeyboardSlide` stands still and clips the slide, so messages pass under the header
and never over it; a new host must put it below its header. Small native
animation steps continue directly; reduced motion and width changes apply the
new height immediately.

The slide follows what the scroller itself would do: a transcript at the bottom
stays on the composer, a reader above the tail keeps their row still, and a chat
too short to scroll moves only by what no longer fits. The hook writes
`scrollTop` only where the height changes, to the offset the browser or the
virtualizer would reach anyway.

**A tap on the composer must not pan the page.** iOS scrolls the page up to show a
focused field before it reports the keyboard. `utils/focusWithoutPan.ts` focuses
the field while it is placed above the screen, inside the tap. It does so for the
chat composer only. If the field does not take focus, the same tap goes on to the
phone. If no keyboard follows, the next tap does. Either way the phone handles
every later tap itself until the page is loaded again.

**The slide is handed to the phone at the tap, and sets off when the keyboard does.** The
keyboard starts about 0.1 s after the tap. The height of the last keyboard at this width
and the time it took to start are remembered (`mc-keyboard-size`), so the slide is ready
before the page hears of the keyboard. On a phone with no record yet, the keyboard is taken
to be a little lower than any that was measured, and the rest of the way is added once the
page is laid out for it. A tablet gets no such guess, and neither does a phone where a tap
brought no keyboard: there the slide starts when the page is laid out.

The remembered time is only a start: the real one differs from tap to tap. iOS gives the
page no frame from the tap until the keyboard is about to move, so the first frame after
that pause sets the clock (`utils/keyboardStart.ts`). The page being laid out short a few
frames later puts it right once more. A slide already in sight goes over to the new time
bit by bit (`turnedOver`), never in one step and never back. After its first 60 ms the
way up runs up to 10 ms behind the keyboard (`easing`), because on a phone it was seen
ahead of it there.

**iOS lays the page out short as the keyboard sets off.** With
`interactive-widget=resizes-content` a recent WebKit gives the page its final height at
once and sends the event later. Left alone, the `100dvh` app frame would cut the
composer and the messages off above a keyboard that is still on its way. The hook holds
`[data-testid="app-frame"]` at its resting height from the tap until the keyboard has
gone, and reads the page's own height from a hidden `100dvh` probe. The frame's height
must come from a class: the hook clears the inline one when it lets go. If no keyboard
comes the frame is let go within a second.

**The message list reaches down behind the keyboard.** So no bare page shows where the
keyboard has yet to come or has already left. `utils/keyboardCover.ts` lets the list go
that much further down and leaves the same room empty at its end, so its scroll offset
and its distance from the end stay what they were. `KeyboardGround`, the first thing in
the dock, carries the page's colour on from the composer's end, so no message shows between
the composer and the keyboard. It is always there and hangs on no state: with no keyboard
it is past the end of the chat, which cuts it off. Code that needs the part people can
see must read `visibleHeight(scroller)`, not `clientHeight`.

**Pictures and videos in the messages keep their size.** With a keyboard up iOS counts
every `vh`, `svh`, `lvh` and `dvh` by the page it leaves. Their greatest height goes by
`--rest-vh`, 1% of the page with no keyboard, which the hook sets. It is taken away when the
page's width changes, until the new height is measured. A new height limit in a message uses
`calc(60*var(--rest-vh,1vh))`, not `60vh`.

**On the way down the composer is drawn frame by frame** (`Descent` in
`utils/keyboardSpring.ts`). As its keyboard leaves, iOS shows none of the page's frames
until the page has its full height back, and it may or may not run the page meanwhile. An
animation on the page's clock would come back a long way down, in one jump. So the box
waits where it is until then, for 100 ms at most, and goes after the keyboard on one short
curve of about seven frames: most of the way at once, then less in each frame, never below
the keyboard. The curve counts the frames drawn, not the time. A longer gap between two
frames later on is made up for in the same way.

**What follows the viewport must not draw while the box slides.** The side drawers read it
only while they are there: `useVisualViewport(watch)`.

iOS draws the caret itself and moves it only after a layout or a finished animation, so
the caret is transparent while its field slides. The pinned message waits for the end
of the slide (`markSlideSettling`).

`useKeyboardViewportReset` must never undo a scroll at once
while a field has focus: iOS adds that jump to its own running animation and the
whole page drops, then slides back.

A page that is laid out above its keyboard has nothing to scroll to. So once the keyboard
is up, `useKeyboardChatViewport` puts back a page the phone has moved, and goes on looking
after the page is turned, when the app frame is no longer held.

iOS leaves as much room over its keys as under them. So with a keyboard up, the last
thing the composer shows stands at the very end of the visible page, and the empty room
below it (`utils/composerFoot.ts`) goes on behind the keyboard. At rest nothing changes.
It is the same after a turn, when the frame is not held: a page much shorter than the
screen tells of the keyboard then (`isShort`), and the frame goes on below
the page by that much (`reachDown`) until the keyboard is away.
The keyboard first travels past the browser's bottom bar, so the composer sets off when
the keyboard reaches it (`below`). Track viewport width changes separately from pane width changes,
since rotation events can arrive in different frames. After blur, follow the page
height and refresh the resting viewport height; an old landscape visual viewport
must not keep a closed portrait chat half-height.

The context disables extra composer padding inside this viewport. A later shell
resize cannot double-lift it or change the list's height independently. Pinch zoom
releases the height override, and returning to normal scale restores keyboard
sizing. `useKeyboardChatViewport.test.tsx` covers these transitions.
Standalone composers retain `useKeyboardLift` as their fallback, including the
terminal's existing lift path.

## Layout and sizing

**A collapsed side rail becomes a horizontal bar across the TOP, never a thin vertical
strip.** Horizontal is the one axis a phone cannot spare; vertical it can. A 44px strip
overflows nothing, so it looks fixed while the reading column still pays for it.

**Hiding is not collapsing.** A control removed below `md` needs an entry point at that
width — an overflow menu, a drawer, a disclosure. A pane that hides the only host of the
phase-advance controls leaves the phone user unable to advance the phase at all.

**Gate on the constraint, not the viewport.** When a pane can be narrow at any viewport
(a split, a resizable rail, an embedded panel), measure the PANE with a `ResizeObserver`
rather than calling `useIsMobile()`. A 1280px window can hold a 200px pane.

**A tabbed shell's pane has exactly one owner of its top gap.** On a phone
(`useIsMobile`) `SidePanelLayout` uses iOS-style two-level navigation: a root list of
every tab, and, drilled in, a sticky `NavBackBar` over the tab's own
`mobile-detail-header` (whose `pb-2` owns most of the gap) and the pane, which carries
`px-4 pt-1` to top it up. On desktop the header block's `pb-3` spaces the content and
the pane has no top inset, or the two would stack.
`src/test/SidePanelLayout.narrowPaneTopInset.test.tsx` pins both branches.

That inset is shared by all three pages built on the shell (Customize,
Developer, Settings), which makes the second half of the rule as load-bearing as the
first: **a tab must not add a top margin to its own first element.** Doing so stacks on
the pane and lands that tab lower than its siblings — the inconsistency reads as
sloppiness precisely because the tabs are one keystroke apart. Two shapes, and
the difference is whether the heading can ever have a sibling above it:

- **A heading at the tab's root** (`SkillsTab`, `SteeringTab`) drops the margin outright.
  Do NOT reach for `first:mt-0` here: `SkillsTab` renders `PendingSkillsPanel` above the
  heading, and that panel returns `null` when nothing is pending — so the heading moves in
  and out of `:first-child` with the pending count, and a positional rule would make the
  gap depend on it. (A conditionally rendered `Modal` does NOT have this effect: it
  portals to the body-level overlay root and never occupies a sibling slot.)
- **A heading that repeats within one tab** (`SettingsSection`, used many times per
  Settings tab; `LocalStorageDebug`'s section headings) keeps `mt-6`, because the gap
  between two sections is real, and pairs it with `first:mt-0`. The fragment adds no DOM
  node, so every section header is a sibling in one parent and only the leading one
  matches — and when a tab renders something of its own above the first section, the
  header stops being first and correctly keeps the margin.

Where the first *pixel* lands can still differ between tabs by a control's own internal
padding — a sub-tab's or a segmented button's tap target — which is not stacked page
padding, and tightening it would shrink a touch target.

**An unbounded action cluster leaves the text row; it does not shrink it.** A row of
actions whose count depends on state (enabled, updatable, uninstallable) and that carries
`shrink-0` takes its natural width, and the text column gets the remainder — measured at
34px on a 390px screen, and 0px at 320px. Move the cluster to its own row below the text.

**A per-character-breaking script collapses instead of overflowing, so overflow metrics
cannot see it.** CJK text reaches `scrollWidth == clientWidth` while wrapping to one or
two characters per line. Judge a reading column by its WIDTH, not by whether anything
overflowed.

**Two coupled numbers must be pinned by a test.** A negative margin that cancels an inset
(`-mx-2 md:mx-0` against `Card`'s own `px-2`), or a pull-back sized to a tile's width plus a
gap, is ONE number written twice. Changing one alone misaligns silently — nothing
overflows, so only a test that asserts the pair catches it.

**An icon alone cannot carry a state-changing action.** `aria-label` fixes the screen
reader, not the sighted user, who is left guessing what a bare glyph does. Icon-only is
for neutral, recoverable affordances (refresh, expand), not for a write.

**Verify at 320px, not only 390px.** 320 is the floor every major design system bottoms
out at, and it is where a layout that merely looks tight at 390 actually breaks — the
Apps card measured a 34px text column at 390px and 0px at 320px.

**Build touch targets to 44px; grade them in two tiers.** 44px is the number every system
recommends. WCAG 2.2 SC 2.5.8's floor is 24x24, but it carries a **spacing** exception: an
undersized target still conforms if a 24px circle centred on it does not intersect a
neighbour's. So under 24x24 *and* crowded is a conformance failure; under 44x44 alone is a
convention miss. Reporting every sub-44 control as a violation over-reports by roughly 3x.

**In a row of adjacent icon actions, width carries the margin; height may be 32.** The two
axes face different misses. Sideways, a finger that lands off-centre hits the *next*
action, so the glyph pitch (cell width, cells flush) is the safety distance. Vertically the
row has no neighbour — message text above, whitespace below — and touch browsers already
snap a near-miss onto the only tappable element nearby, so extra height buys nothing and
every completed turn pays for it. The message footers (`ICON_ACTION_ROW_CLS` in
`touchActions.ts`) are 36 wide x 32 high on touch for that reason, the same shape ChatGPT's
response-actions row uses (40 x 32); 32 clears the 24px floor. Width is also what keeps a
row on one line: six actions plus an en-US timestamp fit 390px at 36, and wrapped at 40.
The rule is for rows of icon-only actions; a hover-revealed lone button, or one carrying a
text label, keeps `HOVER_NONE_ACTION_BTN_CLS` / `HOVER_NONE_ACTIONS_ROW_CLS` and their 40px
square, and an always-visible icon control takes `mc-touch-hit` (next entry).

**An always-visible icon control gets its 44px from `mc-touch-hit`, not from padding.** The
`mc-touch-hit` / `mc-touch-hit-y` / `mc-touch-hit-end` classes (`src/styles/scrollbars-and-touch-hit.css`) add an invisible `::after` that extends only the hit
area to 44px on each axis where the control is smaller, so drawn size and layout do not
change; use them on header, top-bar and row kebabs, toggles and split-button segments (`-y`
for a segment with neighbours on both sides, `-end` for the last segment, which grows away
from its neighbour). `HOVER_NONE_*` stays the tool for hover-revealed action clusters, which
must first be forced visible under `hover: none` and then grow their real padding to 40px.
The predicate is `pointer: coarse` rather than `hover: none` because the hit area is about
pointer precision, and hover capability is a separate question. The `::after` cannot reach
past the nearest `overflow: hidden` ancestor, since a clipped part of a box is not
hit-testable, so a host inside such a wrapper must lift the clip under the same query.

**An in-flow drag handle beside tappable content needs a pressed style.** That snapping also
takes a touch landing ON a handle that has only `hover:` styles (they do not apply on touch);
give its bar a `group-active/<name>:` style, as `ResizeHandle` does.

**`overflow: hidden` on ANY ancestor kills `position: sticky` — use `overflow: clip`.**
Same family: a `transform` on an ancestor re-anchors `position: fixed` children, and
`align-self: start` is the most common silent sticky failure in flex and grid. A sticky
element also cannot escape its own parent's box, so a bar that must outlive a scrolling
sibling has to be that sibling's SIBLING, not its child.

**`100vh` resolves against the LARGE viewport.** A `100vh` panel overflows while the URL
bar is showing and its bottom controls fall off screen. Use `svh` for app shells, since it
does not reflow as the bar animates, and `dvh` only for surfaces that must track the exact
visible area (a chat container, a modal). Safe area is **padding, not size**:
`padding-bottom: var(--safe-area-bottom)`, which resolves to 0 without
`viewport-fit=cover`. Read the bottom inset through `--safe-area-bottom`, never bare
`env(safe-area-inset-bottom)`: the token is zeroed for the AEA Android WebView, which
reports a false bottom inset (`src/test/safeArea.guard.test.ts` enforces it).

**Inset all four edges, not only top and bottom.** Side insets are real: the notch sits
on one side in iOS landscape, and a foldable's outer display can move the system
controls to the side. A `fixed inset-0` container that lays out a dialog or a sheet
uses `p-safe` (it had no padding) or `p-safe-or-<n>` (it had `p-<n>`: the same gutter,
widened only where an inset is wider). A dim backdrop with nothing laid out inside it
bleeds to every edge and needs neither. A fixed surface whose width is the viewport minus
a gutter (`w-[calc(100%-4rem)]`) subtracts twice the wider side inset as well,
`w-[calc(100%-max(4rem,var(--safe-area-x)+var(--safe-area-x)))]`, because a centred box
keeps the same gutter on both sides. Write the doubling as a sum, not `2*`. Every one of these is 0 where the platform reports no inset, so
nothing moves on a desktop. `src/test/safeArea.guard.test.ts` enforces both rules and
lists the surfaces that inset their content themselves.

**In a portrait-shaped viewport a one-sided side inset is a rail: bars clear it,
content runs under it.** The iPhone Duo outer display (and each of two windows side
by side on its inner display) puts the status bar (camera, clock, Wi-Fi) in a rail on
one side and reports it as that side's inset. On the 382 × 580 Duo outer display,
the rail is about 69px wide, but its controls occupy only the top 122px or so.
Reserving the whole edge costs the page about a sixth of its width. In portrait,
the in-flow shell clears only the side inset both edges share (`p-safe-shell`,
`--safe-area-shell-left` / `-right`), and content runs under the rest. The shell
header and each page's first rows within that top band clear the rail with
`pl-rail-offset-<n>` / `pr-rail-offset-<n>` in place of `pl-<n>` / `pr-<n>`.
A drawer pinned at `left-safe` already clears the left inset, so it sets
`--safe-area-rail-left` to 0 for its contents. In landscape the right side splits on
iOS only (`html[data-side-inset-rail]`, set by `lib/sideInsetRail.ts`): the Duo inner
display held sideways puts the rail on the right, while an iPhone held sideways reports
the same inset on both sides. The left side stays whole there, because the wide
layout's nav rail is controls from top to bottom. Elsewhere there is no rail split in landscape: an
Android phone held sideways reports its camera cutout as one side's inset, halfway
down the edge, and the shell clears it whole as `p-safe` does.

The phone side-panel overlay covers the shell's content area (`inset-x-safe-shell`).
The panel background and tab strip extend under the rail, but the strip's controls
clear it. The panel body reserves the rail with side margins and resets both rail
variables for its children. No tab body adds its own offsets, including history
search when it hides the tab strip on a phone. Docked at the right in the wide
layout, the panel sets `--safe-area-rail-left` to 0 since it never touches the
left edge. Docked at the bottom, it sets both to 0. Every panel width,
the phone fill width, the desktop fill width and the resize ceiling, subtracts the
side insets the shell clears (`lib/safeAreaSideX.ts`), since the row never has them. Dialogs and sheets keep `p-safe`: their controls can sit anywhere.

**A fold resizes the viewport live.** A book-style foldable reports widths from about
380px (the outer display, and each of two side-by-side windows on the inner one) to
about 950px (the inner display in landscape), so folding or unfolding with the dashboard
open crosses the `md` breakpoint in both directions. The shell switches its grid in
place and the route element underneath is never unmounted, which is what keeps the open
chat and its draft. Do not key a shell or a page on `useIsMobile()`, and do not branch a
route element's component type on it. `src/test/App.foldResize.test.tsx` walks those
widths.

**`useIsMobile()` is the one form signal.** During an animated form switch the hook
reports the form being drawn, which can trail the live media query by a frame or two. A
component that decides phone versus desktop layout reads the hook, not its own
`matchMedia('(max-width: 767px)')` or a raw width; `md:` classes stay for spacing and
grids, which may flip a frame early without harm. `md:` and the wider breakpoint variants
are keyed on the form too (`tailwind-theme.css`): they apply only while `<html>` is not
marked `data-layout-form="phone"`, which `useIsMobile.ts` writes, so a phone drawn past
768px keeps its `md:hidden` controls. Hand-written CSS that must follow the form keys on a
form-only marker (`.topbar-phone`, `.mobile-sessions-overlay`), not a 767px media block.

**A touch-first device takes the form its browser asks for.** Where the primary pointer
is coarse and cannot hover (`(pointer: coarse)` and `(hover: none)`), `useIsMobile()`
ignores the width and reads the browser's own mode (`lib/touchLayoutForm.ts`):
`navigator.userAgentData.mobile` where the browser has User-Agent Client Hints, else the
`Mobile` token in the UA string. A browser in mobile mode gets the phone form at any
width (an unfolded foldable in landscape is about 951px wide). A browser in desktop mode
(iPad Safari, a phone's "Request desktop site") falls back to the width rule, so it gets
the desktop form from 768px and keeps the phone form below it: the desktop top bar's
collapse ladder (`.tb-measured`) only has rungs from 768px, so an iPad Split View or
Slide Over window must not get the desktop form. Every other device, touch laptops
included, keeps the 768px breakpoint. A home-screen web app or an in-app browser has no
desktop-site toggle, so Settings > General > Controls > Touch screen layout
(`TouchLayoutSetting.tsx`) overrides the browser's mode on a touch-first device:
Automatic (the default) is the rule above, Phone layout is the phone form at any width,
and Desktop layout on wide screens is the desktop-mode result (desktop form from 768px,
phone form below). The choice is saved on this browser only (`kc-touch-layout`), is read
only after the touch-first test so a mouse device never sees it, and takes effect at
once because `useIsMobile` re-reads the form on its change event.

**The shell is an application, not a zoomable document — page zoom is off on touch.**
Pinching magnifies a `position: fixed` / `h-dvh` layout whose scrollers are all
*inner*, so there is no axis left to reach what the magnification pushed outside the
visual viewport: topbar, composer and drawer leave at once and only a second pinch
brings them back. Three mechanisms enforce it because no single one covers every
engine — `maximum-scale=1, user-scalable=no` in `index.html` (Blink, Gecko), a root
`html { touch-action: pan-x pan-y }` under `@media (pointer: coarse)` in `src/styles/highlights-and-page-zoom.css`
(Blink's pinch and double-tap paths), and cancelling Safari's `gesturestart` in
`utils/pageZoom.ts` (WebKit has ignored the viewport zoom keys for user gestures
since iOS 10). Pointer-fine devices are untouched: ctrl+wheel and the trackpad pinch
are a desktop convention this has no business changing.

The corollary is the part to get right. **A surface that must magnify owns its own
zoom — it does not ask for `pinch-zoom` back.** `touch-action` is intersected from
the hit-test target up to the root, so a descendant cannot re-grant a behaviour the
root withheld; declaring `touch-pinch-zoom` there buys a dead gesture, not a working
one.

**Count the surfaces this rule binds before believing it holds.** There are **three**
full-viewport magnify overlays — the image viewer (`Lightbox` in
`components/markdown/Lightbox.tsx`, exported through `MarkdownRenderer.tsx`), the
diagram viewer (`DiagramLightbox.tsx`), and the
screenshot viewer in `pages/AppDetailPageArt.tsx`. Each one needs its own gesture: a
diagram viewer without one is unmagnifiable by any gesture, because its content is
fit-scaled vector whose labels are smallest at exactly the state it opens in. Checking the
documented example is not enough — count the instances, because a rule reads as satisfied
when its example obeys it. All three viewers share `hooks/usePinchZoom.ts`
(contact tracking, focal anchoring, pan clamping), so a further such surface gets the
gesture by using the hook rather than by re-deriving the math. `touch-none` on the
transform target is what opts it out of the root's `pan-x pan-y`.

**Zoom Level on a touch browser scales the page through the viewport meta.** With
pinch off and no native zoom a page can drive, the person still needs a way to make the
whole shell bigger. On a touch-first device with no desktop zoom bridge
(`isTouchFirst()`, no `window.zoomAPI`, and the top-level window: a framed page, such
as a remote Crew pane or a framed `/embed` page, keeps the hint, because browsers
ignore an iframe's viewport meta), Settings > Display > Zoom Level (100% to
200%) rewrites the viewport meta (`utils/viewportScale.ts`): `initial-scale`,
`minimum-scale` and `maximum-scale` all set to the factor, `width=device-width`
dropped, every other key kept. The browser then lays the page out on a viewport
`1 / factor` as large and draws it `factor` times bigger, so `100dvh` and
`innerHeight` read the smaller viewport with no compensation. The pinch stays off
(`minimum-scale` equals `maximum-scale`, `user-scalable=no` kept).
`scripts/capture-viewport-scale.mjs` measures it in mobile-emulated Chromium at
390x844: at 150% and 200% a `100dvh` shell frame, the message box and an
`innerHeight`-sized panel end at the screen bottom, nothing overflows sideways, and a
two-finger spread leaves the scale where it was. The same run has two controls that
must fail: keeping `width=device-width` leaves the layout at the device size, so the
shell ends 844px down on a 563px visible screen; and CSS `zoom` on `#root` scales
`100dvh` and `innerHeight` panels with it (a 1266px shell on an 844px screen). CSS
`zoom` was the page-side `mc-zoom` path that #225 removed. Not measured: WebKit (the
iOS engine) and focus zoom on small fields, both left to a check by hand on an iPhone.

**Code that asks "did the person pinch?" divides the page scale out.**
`visualViewport.scale` reads the Zoom Level factor when nobody pinched, so
`pinchZoomed()` (`hooks/useVisualViewport.ts`), the keyboard lift
(`hooks/useKeyboardLift.ts`) and the chat keyboard viewport
(`hooks/useKeyboardChatViewport.ts`) read `userPinchScale()` from
`utils/viewportScale.ts`, never the raw scale against 1. A new reader of the scale does the same.
The desktop app keeps native zoom and never takes this path, so the two never stack.

**A trackpad is a third input class, not a touchscreen.** A trackpad pinch emits no
pointer events at all, so it reaches none of the contact-tracking code: Blink
reports it as a `wheel` carrying `ctrlKey`, WebKit as
`gesturestart`/`gesturechange` carrying a **cumulative** `scale`. The hook claims
both, which is what gives a laptop — and `ctrl`+scroll on a mouse — the same
magnification a touchscreen gets from two fingers. Four constraints are
load-bearing and each is easy to get wrong:

- **`gesture*` binds only under `(pointer: fine)`.** The converse of "a trackpad
  pinch emits no pointer events" does not hold: a gesture event does not imply a
  trackpad. **iOS Safari fires `gesturestart`/`gesturechange` for a two-finger
  TOUCH pinch too**, and those fingers are already driving the contact-tracking
  path — so binding both on a touch device puts two independent formulas on one
  pinch and zooms twice. The media query keeps this an *additional* input path for
  pointing devices rather than a second one for touch. `wheel` is deliberately
  **not** gated: a coarse-pointer device can still carry a mouse. Absent
  `matchMedia` counts as coarse, because failing closed costs only a trackpad path
  on a platform that has none, while failing open restores the double zoom.

- **The listeners cannot be React props.** React attaches `wheel` at the root
  *passively*, so `preventDefault()` inside an `onWheel` prop is ignored and the
  browser page-zooms anyway. They are manual `addEventListener` calls with
  `{ passive: false }`.
- **They sit on `window` and gate on containment**, not on the element. A viewer's
  element ref is null until it opens, so an effect reading the element at mount
  would bind nothing. Containment is the **overlay**, not the transform target: the
  letterbox around a small image is visually the viewer, and letting a pinch there
  fall through page-zooms the whole app behind a viewer that looks unchanged.
- **Binding is gated on the consumer being in a zoomable state**, which carries two
  distinct costs. A non-passive listener makes the compositor wait on main-thread
  dispatch for *every* wheel event, so an always-mounted consumer would tax
  scrolling app-wide while its viewer is shut. And claiming a gesture the consumer
  ignores would suppress page zoom — which, on content that is **not** fit-scaled,
  genuinely does magnify. So a no-viewBox diagram binds nothing and keeps that
  fallback.
- **Only `ctrl`+wheel is claimed.** A plain wheel belongs to whatever scroller owns
  it, which is what a no-viewBox diagram depends on to reach its edges.

And note why page zoom is not a substitute for any of this: a fit-to-viewport
surface is *invariant* under page zoom. At 200% the viewport's CSS-pixel width
halves, the `fixed inset-0` box halves with it, and the content re-fits to the
smaller box while each CSS pixel covers two device pixels — the two cancel, and the
labels come out the same apparent size.

The guard that enforces this sweeps **both** `components/**` and `pages/**`, because
a magnify overlay can live in either and a population scoped to one directory counts
instances of a set it has itself narrowed. All three viewers now satisfy the hook
requirement directly. `AppDetailPage.screenshotLightbox.zoom.test.tsx` separately pins
the screenshot viewer's reconciliation with arrow-key navigation, paging, and
click-to-dismiss — the prev/next seam the other two do not have.

Code blocks (`CodeBlock.tsx`) and markdown tables (the scroll wrapper in
`components/markdown/MarkdownTable.tsx`) take the other legitimate route and
scroll horizontally instead. And note what is *not* lost — the OS Display Zoom setting sits
outside the viewport contract and still magnifies anything. A browser tab's own
text-size control does too, but it is **not** a fallback in the installed app: a
standalone PWA has no Safari toolbar to reach it from, so on a home-screen install
Display Zoom is the only route. State it with that qualification everywhere the
claim is restated (`docs/guides/remote-and-mobile.md`; `website/index.html` only
points back here) — an unqualified version points a low-vision user at a control
that is not there.

**Focus zoom is off, so no field needs a 16px floor.** WebKit zooms the viewport when
a field below 16px takes focus, by `clampTo(16 / fontSize, minimumScale, maximumScale)`
from the FIELD's computed size. The authored `maximum-scale=1` clamps that scale to 1:
on an iPhone a 14px field (the Settings search) takes focus without zooming. Fields
therefore keep their authored size on touch, and the composer uses the message font
setting on every device. One size for the composer's typed text and its placeholder
is also what keeps an empty composer one line tall: its auto-size measures the
placeholder at the field's font size, so a field held at 16px over a 14px hint
measured the hint a line too tall on a 375px phone.

**There is deliberately no app-wide 16px field rule either**, because CSS cannot
express a floor at all: it can only SET a size, so the two available shapes are wrong
in opposite directions. A rule broad enough to reach every field SHRINKS the ones that
are deliberately larger — measured, not hypothetical: `input:not([type=…]):not([type=…])`
is (0,2,1) and beat the artifact rename field's `text-2xl`, snapping a 24px title to
16px on a phone. A narrower selector list misses fields instead, because a size can
arrive as a named utility, an arbitrary value (`text-[13px]`), an `!important`
modifier or an inline style, and no list contains the next one. A guard test rescues
neither shape: ~120 of this app's fields are routed through the `<Input>` primitive or
the `useAutoGrowTextarea` hook rather than a native tag, so a source sweep for
`<input>` cannot see them and reports green. If focus zoom ever comes back (the
viewport key dropped, or an engine that stops honouring it), the fix belongs in the
field components, where a real `max(16px, authored)` is expressible, and the
composer's placeholder has to move with its field.

**The `meta-viewport` axe rule is left ENABLED, deliberately.** `@axe-core/react` scans
every render, so `user-scalable=no` reports a critical WCAG 1.4.4 finding on every scan.
Do not add a waiver for it. The argument for waiving is that a permanent finding nobody
can action trains contributors to ignore the console —
but the finding *is* actionable, because it is a decision, and a decision does not stop
being owed because a scanner keeps asking for it. That recurring report is the
automated reminder that suppressing page zoom is an accessibility trade. A touch browser
now has an in-app control in its place: Settings > Display > Zoom Level scales the
whole page through the viewport meta (see "Zoom Level on a touch browser" above). The
decision is asked for on issue #49712. Revisit the waiver only once a maintainer has
accepted it there, and then record the decision rather than the silence.

**Use the line-length cap in reverse to tell "ugly" from "broken".** WCAG 1.4.8 caps a
reading measure at 80 characters, 40 for CJK. Run it backwards and a squeezed pane stops
being a matter of taste: a 50px column at 13px holds three CJK glyphs, which is a defect
you can state as a number.

**Reach for a `Card` less often on a phone.** A card buys grouping with a drawn border
plus its own inset — on a 390px screen that is 16px of width and a line the screen edge
already implies. Where a section is the only thing on the page, or where the grouping is
already obvious from a heading, prefer a heading plus content and let the page gutter do
the work. Cards earn their keep when several peer groups must be told apart on one
screen; they cost the most when they are nested, since each level charges its inset
again.

**An overflowing action row belongs in an overflow menu — not wrapped, not silently
scrolled.** This is the one place the design systems are unanimous (Primer's `ActionBar`,
Carbon's five-action cap, Apple's "define which items move to the overflow menu"), and it
is what `AUTOSDE.yaml`'s `max-two-buttons-per-row` encodes. Wrapping such a row below `md`
keeps the controls reachable, but it is an interim, not the answer.

## The phone chat page has ONE top bar

Below `md` the chat route has one bar, the shell's, and the chat page fills it.
Stacking the shell's bar (logo -> nav drawer, search square, readout capsule, bell)
over a page title row (sessions toggle, title, pop-out, activity panel) would cost
84px of an 844px screen for chrome and offer a phone user two drawers for one
gesture:

| cell | who renders it | what is in it |
|---|---|---|
| leading (`auto`) | `shell/topbar/shellHeader.tsx` | the crew switcher (when a remote crew exists) and downstream widgets (while they exist); usually empty. Not the update pill: beside a remote crew's chip + dropdown it was a third action, so on this page a pending update is the first item of the overflow menu (`UpdatePill variant="menu-item"`, same lifecycle label) |
| centre (`minmax(0,1fr)`) | `pages/chat/page/SessionsSidebarChrome.tsx` through `pages/chat/page/MobileTopBar.tsx`, by `createPortal` into `#mobile-topbar-slot` | sessions toggle, then ONE control that is the menu chevron with the session title after it, the same order as the desktop header (`ChatHeaderMenu` `triggerLabel`); Rename and Regenerate title are items of that menu (`SessionActionsMenu` `onRename` / `onAutoTitle`), and it leads with "New chat in {folder}" (`ChatHeaderMenu` `newSessionHere`), which opens a sibling session in the on-screen session's folder with that folder's agent and project, and Rename swaps in the shared title editor. Its Reveal in sidebar is offered only for a session that is a row of the Sessions list (`personSlots`): a Bot's session that list leaves out, or a crew member under its listed conductor, has no row to land on, and the wide header gives those a breadcrumb and no session menu. That menu leaves out its pop-out / focus-popped-out rows here (`omitPopout`): the trailing ⋯ menu is the phone's window menu and carries them, and the same row in two adjacent menus read as two different actions. Nothing else: the inline row's `InboundLinkChip` would be a third control, so a two-way link's actions are read from the session menu's Linked surfaces section |
| trailing (`auto`, `.tb-trail`) | `shell/topbar/shellHeader.tsx`, plus the same `MobileTopBar`'s portal into `#mobile-topbar-trail-slot` | exactly two: the bell, then the page's overflow menu (update when pending, pop out or focus the popped-out window, activity panel, split view). The update row reads `<status> — Open update settings`: a menu row is read as an action, and the row only navigates to Settings › About, so it names that outcome instead of implying a download or restart. The update row is a lazy chunk inside its own `ErrorBoundary`, so a chunk that fails to load costs the row, not the page (a rejection would otherwise reach the route boundary); the fallback is an inline `ErrorNotice` plus its `ErrorNoticeMenuItem` hand-off (`errors-use-error-notice`), never `null`, because this menu is the update's only phone home and a silent gap would hide the failure |

That is the `topbar-single` header variant (`src/styles/shell-chrome.css`), applied only while
`isMobile && isChat`. **Its side cells are plain flex divs, not `.tb-left` /
`.tb-right`.** Those two are inline-size containers for the collapse ladders, and
a size container in an `auto` track has no content size to give, so it collapses
to its padding and clips its contents -- the measurement is recorded in
`src/test/topbarMenuButtonNarrow.test.ts`, and `src/test/topbarSingleVariant.test.ts`
pins that no container class reaches the variant's side cells. The single bar
has no ladder to run (the readout capsule is not rendered on it), so it needs no
containers. `.tb-trail` keeps `.tb-right`'s padding/negative-margin pair for the
bell badge's 4px overhang.

The hand-off is the same shape as the desktop activity panel's `#activity-bar-slot`:
the page resolves the slot element with `useShellSlot` (lazy initialiser plus a
MutationObserver for the breakpoint-crossing case), and derives "the row is in the
bar" from the ELEMENT, never from `isMobile` -- the two can disagree for a render on
a crossing, and the inline row, the fixed corner sessions button, the transcript's
64px header spacer and the split view's inline toggle all key off that one flag so
the row is in exactly one place. Where the shell renders no slot (the popout
window, an embedded host, a desktop width) the page keeps its inline row: a missing
target degrades to yesterday's layout, never to no title.

**What left the bar, and where it went.** The readout capsule (connection glyph,
metrics, credits) is not rendered on the phone at all: a phone user does not act on
a resource readout, and the bar's right side holds two controls (bell + overflow
menu) by the max-two-buttons-per-row rule. The capsule's one generic job -- the
connection glyph switching to an unplugged plug (the capsule also tinting danger) on a transport drop -- is taken by `mobile-offline-strip`: a 24px
`Gateway offline -- reconnecting` strip, an announced inline `ErrorNotice`, hanging off the bar (absolute, so the
header's three-child invariant holds), rendered while `isMobile && !connected &&
!gatewayConnecting && !authRequired`, `pointer-events-none` because it hangs over the top 24px of whatever
`<main>` paints. `gatewayConnecting` (`useGatewayConnecting`) is the page's first socket
still opening: nothing has failed yet, so neither the strip nor the desktop capsule reports
an outage then. Auth expiry keeps its own banner from `api/client.ts`, so the strip
stays quiet then rather than pointing at the transport when pasting a token is the
fix -- visibly: the banner has no live region and the capsule's sr-only carrier is not
rendered on the phone, so an sr-only `role="status"` span (`mobile-offline-sr`) announces
the auth-specific cause. `App.mobileSingleTopbar.test.tsx` pins both states. The search square moved off the bar into the two phone drawers, same
label, same command palette: the chat drawer's rail pins it at the foot (below), and
the nav drawer carries it as a row in its bottom group, so every non-chat phone page
still reaches it. The capsule's credits segment is also the desktop's door to the
account modal (balance, sign-in state, `KiroAccountModal`). The phone has no such
door and no account row: its Settings row, captioned **Account & Settings** and
drawn as the account's initials (`AccountAvatar`; an empty person circle with no
reading; a Shared Crew teammate's own initials, see
[shared-crew](../../docs/system-specs/modules/shared-crew.md)), leads to
**Settings -> Kiro account**, whose **Credits** section (`KiroCreditsCard`) renders
the modal's body. On a Kiro harness (kiro-cli or KAS)
that section is always there (its Refresh fills an empty reading); on any other
harness only for a reading the desktop segment would show --
`kiroAccountEntry = kiroCreditSurface || (kiroUsageState !== null && !pillHidden)`, the
segment's own derivation minus the warming `null`. While the build offers Kiro
sign-in, the section shows once Kiro Crew is signed in (and not lapsed), or
whenever there is a real reading: sessions on kiro-cli's own login still have a
balance, and this is the phone's only view of it. Signed out or lapsed with no
reading, the tab shows only the sign-in column. The tab
itself shows while the build offers Kiro sign-in or that section has something to
show.
Off the chat route the phone header keeps the logo -> nav drawer
and the bell, and renders an empty centre spacer so the header still has three
in-flow children -- with two, the actions group would be auto-placed into the `auto`
centre track and collapse.

**The chat page's ONE drawer carries the main navigation.** Its sessions
`OverlayDrawer` (unchanged width, slide, scrim, keyboard inset and Back handling)
now holds a 72px icon rail on the left -- the shell's, rendered by `App.tsx` and
handed down through `MobileNavRailContext` -- beside the sessions pane. The rail is
built from the same registry as the desktop rail (`advertisedNavItems`,
`sortedAppGroup`, both from `shell/nav/appRail.tsx`, and the Bottom group) through
the same `NavItem`, with `touch` for a
64x56 `rounded-xl` tile carrying a 10px caption under the glyph (a finger cannot summon
the desktop rail's hover tip), a full-opacity muted glyph (the desktop rail's 70% dimming
measured 3.4:1 on these flat tiles) and the desktop rail's selected paint, on a
`bg-bg-accent` surface that reads apart from the `bg-bg-elevated` pane. The brand mark on
top is the "home" control (chat root; a cold reader tapped it expecting that), named `Home`
(`nav.home`) for what it does rather than for the brand it shows; Search is pinned at
its foot, captioned `Search all` (`nav.search_short`) because it sits one pane away from the
sessions pane's "Search sessions..." field and a reader could not tell the two apart. Because the drawer minted a duplicate history entry on open
(`pushDrawerEntry`), rows behave in two ways: the row for the page the user is on
only closes the drawer, and a row that leaves the page navigates with `replace`
so Back returns to the chat rather than to a second copy of it. The shell's nav
drawer has no trigger on this route and its header swipe is gated off
(`useDrawerSwipe(shellRef, { enabled: isMobile && !isChat })`); the chat
container already claims its own swipe via `data-owns-swipe`.

The rail carries everything the nav drawer does except Connect-your-phone, which is
moot on the phone itself: the Main rows and Library on top, the apps, then
Terminal (which toggles the docked panel and closes
the drawer so the panel is not left behind it) and Capabilities, with
Account & Settings and Search pinned at the foot. `shell/nav/adaptiveMobileRail.tsx` lays it
out like the desktop rail: everything above Account & Settings and Search is ONE scroll
region (the top rows, the apps, then the secondary group behind a separator),
with a bottom-edge fade while tiles sit below the fold; only the foot is pinned
(#34398).

**The Bots page hosts the same drawer.** On a phone `/members` lands on a
Bot exactly as a wide window does, and its roster is a left drawer over the
open chat: the same rail (App provides `MobileNavRailContext` on this route too)
beside the roster aside, which is portaled into the drawer while a chat or team
is open. A rightward drag or the header's back control reveals it, a leftward
drag reveals the side panel (a full-width overlay that slides on `sidePanelX`),
and each gesture is off while the other's panel is open. The drawer mints the
same duplicate history entry, and a roster pick spends it FIRST, then opens the
Bot on the entry below (`consumeRosterDrawerEntry`), so Back never reopens
the Bot just left. With nothing open the roster is the page, the page
binds nothing and claims no side, and the shell's nav-drawer swipe works there.
With a Bot or team open, or about to open, the page also shares the chat page's single top bar: `mobileSingle` covers it, so the shell drops its logo row and the page portals its thread header (drawer toggle, identity pill, panel toggle) into `#mobile-topbar-slot`, beside the bell. The page says which bar it needs through `MobileRosterBarContext`: `open` once a Bot or team is on screen; `pending` while one is still being read (the landing, or a `?team=` link before the teams read answers); `roster` for the bare roster with no one to open (an empty roster, a failed read, a `?team=` link whose team does not resolve), which has no drawer and needs the bar's logo to reach the navigation, and on unmount. Every phone `/members` visit starts on the single bar and keeps it while the page is `pending`, because the page opens its Bot from an effect and a bar keyed on the URL alone flashed the logo row for the frames before `?member=` landed. The bar does not change under a slow read: until the page reports `open` the shell's nav-drawer swipe stays on and the shell puts a nav-drawer toggle (the logo row's `Menu` glyph) in the slot, so the navigation is one swipe or one tap away and the bar is never empty. The page looks up the bar slot only once it reports `open`. In the bar the drawer toggle and the panel toggle are bare icons, as on the Sessions bar, and the identity pill drops its vertical padding so it stays as tall as the 32px controls beside it; over the pane they stay Glass chips. With no overflow menu to carry it, the update pill sits in the trailing cell before the bell, with its text shown in a pill capped at 88px that truncates, and asks the page before it leaves for Settings › About. The rail's Home control navigates with `replace` without closing the drawer
when its host is not the chat page, since that close would pop the entry after
the replace.

**Haptics.** `lib/haptic.ts` makes one best-effort tap: `navigator.vibrate` on
Android, the hidden switch-checkbox click on iOS where the `switch` attribute exists
(iOS 17.4+), and a silent no-op everywhere else; it never throws. Call it for a
committed change, not for a gesture that changed nothing — a drawer swipe taps only
when it changes the drawer's state, not when it snaps back.

## A horizontal drag on mobile belongs to the nav drawer unless a page claims it

The mobile nav drawer is bound app-wide: **one** `useDrawerSwipe` on the shell
(`[data-testid="dashboard-shell"]`), so a rightward drag opens it and a leftward one
closes it on every routed page, including surfaces that know nothing about it. The
root is the SHELL, not `<main>` — the drawer's panel and scrim are `fixed`
**siblings** of `<main>`, so an instance rooted there can open the drawer but never
receives the touch that should close it: the finger lands on the scrim, and the
listener is on an element the scrim is not inside.

**A page with its own horizontal drawer must claim the sides it owns**, or two
instances arm on one touch and fight for the same direction. Put
`data-owns-swipe` on the element the page binds its OWN gesture to, listing the
sides — `"left"`, `"right"`, or both space-separated:

```tsx
<div ref={chatContainerRef} data-owns-swipe="left right">
```

`side` here is the edge a panel is ANCHORED to, matching `useDrawerSwipe`'s own
option: a left-anchored drawer opens on a rightward drag.

The hook walks from the touch target up to but **not including** its own root, which
is what lets one attribute serve both instances — the claim is strictly below the
shell (so the app-wide instance stands down) and IS the page instance's own root (so
the page proceeds). Put the attribute anywhere else and one of the two breaks
silently: on a descendant, the page suppresses its own drawer; on an ancestor, the
app-wide instance never sees it.

**The mechanism fails OPEN.** No attribute means the app-wide gesture works, so a page
that forgets to declare gets a visible conflict. The inverse default would let one
missing attribute kill the gesture dashboard-wide with nothing to see.

**Which is why the claim must track what is actually BOUND, not the page.** A claim
that outlives its ownership defeats that default from the one place that declares.
The chat page binds nothing when `embedded` — and an embedded chat renders *inside*
the shell at full width on mobile (the artifact companion, an app SDK panel), so
an unconditional claim there suppressed the nav swipe
while serving nothing: a dead gesture across the whole screen, on the chat-shaped
surface where a user is most likely to try it. Gate the attribute on the same
condition as the bindings:

```tsx
data-owns-swipe={embedded ? undefined : 'left right'}
```

Two kinds of surface need no attribute, and it is worth knowing why rather than
copying:

- **Anything portaled to the body level** (`document.body` or the overlay root
  under it, `src/components/overlayRoot.tsx`) is outside the shell entirely, so the
  gesture cannot reach it. That covers `Modal`, the notification sheet, and the
  collapsed-rail tooltips. A static read of the JSX suggests otherwise — the sheet is
  written inside the topbar — so check for `createPortal` before concluding a surface
  is inside the shell.
- **Content that scrolls horizontally** already claims the gesture by being
  scrollable: the hook defers to the nearest horizontally-scrollable ancestor
  **outright**, whatever its scroll position. Wide code blocks, markdown tables
  (`components/markdown/MarkdownTable.tsx`) and diagram strips (the Mermaid host in
  `components/markdown/MermaidBlock.tsx`) need nothing declared. The deference is deliberately not the
  nested-scroll handoff you would give a scrollable PARENT — deferring only while
  the inner scroller still had somewhere to go meant a freshly rendered code block,
  which sits at `scrollLeft: 0`, handed the very first rightward drag to the drawer
  instead of scrolling the code. An element with nothing to scroll (content that
  fits) owns no axis, so the drawer is still reachable over it.

  **The search crosses shadow boundaries, via `composedPath()`.** `e.target` read
  from a listener outside a shadow root is retargeted to the HOST, so walking
  `parentElement` from it never sees a scroller inside the root — and that is not a
  corner case: a *finished* chat code block renders through `@pierre/diffs`, whose
  `diffs-container` is a web component carrying the `overflow` on an element in its
  shadow root. Read from the outside, such a block looks scroller-less and the drawer
  took every drag over it. Testing this needs a fixture that dispatches on the host
  with a real `composedPath()`; dispatching straight at the inner node leaves
  `e.target` inside the root, where a plain parent walk also finds the scroller, and
  the test cannot fail.

**A locked gesture takes the page's own handling away, and only then.** The four touch
listeners are `passive: true`, which is what keeps a touch that never becomes a gesture
on the browser's scroll fast path; the price is that a passive listener may not
`preventDefault()`, so the page kept scrolling vertically under the moving drawer and
fired a click on release. Both are suppressed from the moment the gesture LOCKS — a
non-passive `touchmove` added then governs the rest of the gesture, plus a one-shot
capture-phase `click` swallower for the release, both on `window` and both released when
the gesture ends. The click swallower is not redundant with `preventDefault`: a touch
that BEGAN on a button and then moved still fires its click. A suppression that has ENDED
is a different thing wearing the same slot — parked only to eat the release's click, with
its touchmove listener already removed — so a new gesture must release it and install a
fresh one rather than inheriting it. That window is ~350ms, which is exactly the
"swipe shut, swipe straight back open" beat, so inheriting it left the second of two
quick drags with no scroll suppression at all. It is also released as soon as a NEW touch
begins, because a fresh finger means any pending click belongs to that touch — without
which the swallower eats a genuine tap in the COMMON case rather than a rare one: a drag
over non-interactive content has its synthetic click suppressed by `preventDefault()`
already, so nothing arrives to disarm the swallower, it stays armed for the full window,
and the next real tap is the one it swallows — right on this feature's core beat, swipe
the drawer open and immediately tap something in it.

**Ownership is declined, never contested: the browser decides first.** It commits a
touch to a scroller earlier than this hook's axis lock does and by its own rule, and
once it has, nothing takes the touch back — `preventDefault()` is ignored. A diagonal
drag is where the two rules disagreed: a dy just under dx passed the "is this vertical?"
test while dy alone had already started a scroll, so the drawer arrived to find the page
moving under it. So a gesture whose vertical drift reaches `PLATFORM_SCROLL_SLOP` (8px,
deliberately below the 10px axis lock) is abandoned rather than fought for. Reading the
platform's own answer instead — an engine marks a touchmove non-cancelable once it owns
the touch — is **not** safe to act on: `cancelable` is false by default on a synthetic
event and is not guaranteed true for an ordinary touchmove delivered to a passive
listener, and a false reading abandons every gesture. A displacement threshold is
engine-independent and fails toward keeping the gesture.

**The gesture reads the state the panel is COMMITTED to, not the `open` prop.** The
consumer learns a new state from `onSettle`, which runs in the settle animation's
completion callback, so for the whole ~200-300ms of a closing slide the prop still says
open. A gesture starting in that window judged its direction against a panel that was
already leaving — a re-opening drag read as an opening drag on an open panel and was
declined — so swiping the drawer shut and immediately swiping it back open failed for as
long as the settle ran, intermittently and with the direction perfectly clean. A settle
therefore commits its own target the moment it starts, and the prop is adopted when it
CHANGES, which is the authority for a panel opened by tap rather than by gesture. Both
halves are load-bearing: without the first, re-opening is declined; without the second, a
hamburger-opened drawer cannot be dragged shut.

**A settle a takeover ended never reports its arrival, even one whose time was up.** On
the main-thread path, framer's `stop()` COMPLETES an animation whose duration has already
passed, and `animate()` delivers that `onComplete` a microtask later, after the new
gesture has committed. A busy main thread is exactly when that happens, and the stale
arrival slid the side panel back open over a closing drag. Both main-thread
settles, `animateDrawer`'s and the trackpad's `settleTrackpadDrag`, therefore note
framer's `onStop` (it runs inside `stop()`, before that late `onComplete`) and drop an
arrival that comes after it.

**A MODAL LAYER owns every touch inside it, read from its `role`.** A dialog is not
necessarily portaled out of the shell: an App-root dialog such as the shortcuts dialog is
plain `fixed inset-0` JSX inside it (the shell element is the `shellRef` root `App.tsx`
renders), so a horizontal drag across one pulled the nav drawer out BEHIND the dialog.
The hook therefore stands down for any `role="dialog"` / `role="alertdialog"` in the
chain. Read as a rule rather than a list of overlays, because `src/` declares dozens of
dialogs and a list means the next one silently fights the drawer — the same reasoning as
the `touch-action` rule below. Only those two roles count: treating any `role` as
ownership would hand away most of the page.

**A drag WIDGET needs no attribute either, because `touch-action: none` already says
so.** Sliders, resize handles, column splitters and pinch-zoom canvases are not
horizontally scrollable, so the scroller deference does not cover them — and they run
on POINTER events, whose `preventDefault` does NOT stop the touch stream from reaching
a listener on an ancestor. The hook therefore also yields to any element in the chain
whose computed `touch-action` is `none`, which is the platform's own declaration that
the element took touch handling from the browser. Only a full `none` counts: the root
sets `pan-x pan-y` under a coarse pointer to switch page zoom off, and treating that as
ownership would kill the gesture everywhere.

Reading the property is what keeps this from being a list that goes stale. There are
around a dozen such widget families in `src/` today (`ResizeHandle`,
`BottomTerminalPanel`, `SessionGridLayout`, `DiagramLightbox`, the `Slider` in
`components/ui.tsx`, …); asking each to remember an attribute means the next one
silently fights the nav drawer instead.

**Count the panels before believing the rule holds.** Six are driven by
`registerDrawerTargets` today: the nav drawer (`shell/appShell.tsx`), the chat page's
sessions drawer and side panel (`pages/chat/page/sessionsDrawer.ts`), the Bots page's
roster drawer and side panel (`pages/members/useMembersPageDrawers.ts`), all five with
gestures, and the notification sheet (no gesture, portaled). The two pages that bind
their own gesture inside the shell declare a claim (`ChatPageFrame.tsx`, and
`MembersPage.tsx` while its roster drawer or side-panel swipe is available), and so does
the session tab strip (`SessionTabStrip.tsx`), whose long-press reorder needs the touch
before the shell drawer sees it.

**Two sibling instances exclude each other on INTENT, not on arrival.** The chat page
binds `useDrawerSwipe` twice on one element — sessions drawer on the left, side panel on
the right. While both are closed, DIRECTION separates them: each rejects the drag that
would open the other. Once one is open it cannot, because that panel's closing drag is
the other's opening drag, so each instance is `enabled` only while its sibling is not
open.

Spell that gate as `phase !== 'open'`, never `phase === 'closed'`, and give the consumer
the release decision through `onCommit` rather than `onSettle`. `onSettle` deliberately
waits for the settle animation so a consumer cannot unmount a panel mid-slide, which
makes it the wrong signal for a gate: keyed on arrival, the exclusion stayed shut for the
whole ~300ms slide, so a swipe that dismissed one panel could not be followed straight
away by a swipe revealing the other — the user had to wait out an animation they had
already finished driving. The hazard lasts exactly as long as the sibling is OPEN.

A committed close therefore parks the phase at `'closing'`, not `'closed'`: the panel is
still on screen and its mount predicate keys on `!== 'closed'`, so writing `'closed'`
here would cut the slide short. That also matches what a tap-driven close already did,
which is why the chrome derived from the phase does not change timing.

### The desktop counterpart: a trackpad swipe on the Bots page

Off the phone the Bots page plays a two-finger trackpad swipe as the same side-panel
DRAG (`useMembersPageTrackpadSwipe` over `hooks/useTrackpadSwipe`), but only while
Settings → Chat → Side panel → **Swipe to Open and Close Side Panel** is on
(`useSidePanelSwipe`, chat config `sidePanelSwipe`, on by default): to the left the
panel follows the fingers in and settles open on its Dashboard tab, to the right it
follows them out. A trackpad sends `wheel` events, not touches, so the reader cuts the
stream into runs and reports the fingers' summed `deltaX`; the page drives `sidePanelX`
from it directly (no touch events are synthesized) and on lift-off applies the phone's
release rule from `useDrawerSwipe`'s exported constants (`COMMIT_DRAG_SHARE` 20%,
`COMMIT_VELOCITY` 0.4 px/ms, the speed read over the fingers' last 60ms) and the phone's
`animateDrawer` settle. An opening swipe while a Profile schedule draft is at stake does
not drag: it goes to `togglePanel`, whose guard asks before anything is committed. While
the drag runs the panel is a sheet on the right edge driven by `sidePanelX`, and a spacer in the
page row as wide as the sheet's visible part (`deskSpacerW`) moves the chat's right edge
with it, so the chat narrows and widens with the fingers. On desktop the settle runs on
the main thread (same curve and timing) so the spacer can read every frame; the phone
keeps its compositor settle. Once it settles, the resting state is published through
`togglePanel` / the strip's focus (only for a run that revealed the panel) / the strip's
close, and the placement takes it back with no width transition, since the spacer
already stands at the column's width. A run's owner is fixed by its first event: a vertical
start, a pinch (`ctrlKey`), a run over content that can still scroll that way, a run
over a region marked `data-owns-scroll-x` (the follow-up options row, arrows included,
and the session, embed and terminal tab strips; a run there with no room left that way
is cancelled so the browser's history swipe does not start), and a
direction with nothing to do are all left alone; a new run during a settle grabs the
panel where it is presenting it and follows from there, as a phone's drag can; anything else is cancelled event by event, with
`overscroll-behavior-x: contain` on the document root while it runs, so macOS's
back/forward swipe does not start under it. A leftward run from rest (the host's
`reveals`: a closed panel, or the panel on another tab) is read like a drag but moves
nothing until the fingers' own travel, its tail never counted, reaches
`SWIPE_THRESHOLD_PX` (80px), the distance a reduced-motion swipe needs; the drag starts
there and follows from that point, and a lift-off or a recognised tail before it ends the
run unstarted. The fingers' moves before the start are kept for the release speed, so a
flick that just passes 80px still opens the panel. Under reduced motion it is not asked: nothing moves there, and a clear swipe
already needs the same 80px. The start distance is there for a mouse's thumb wheel, which turns a little
when the mouse is held or moved and sends runs of 1-2px steps that sum to a few dozen px:
a run that short never moves a closed panel, and neither does a flick that short. A waiting reveal is
also the one run whose owner can change after its first event: once its summed vertical travel
reaches the furthest it has gone sideways its way (a turn back does not count against it), it is a
scroll that started with a little sideways drift, not a swipe, and the rest of the run is handed
back to the browser uncancelled (a new run for the reader, so its hold and quiet timer go), so the
content under the fingers keeps scrolling and neither the panel nor the Dashboard tab moves. The drag is released only on a real
lift-off: a 100ms gap (read from the events' own timestamps, so a slow frame is not a
lift), or the momentum tail's signature, three steps in a row each smaller than the last
by a near-constant ratio, or a creeping tail: three steps in a row of 4px or less after
a step of 16px or more. The floor is absolute: a slow drag's own steps are a few px and
uneven, and a rule against the run's own peak read a slow drag as its tail. At the release the
distance rule reads the projected landing, not only the position: the fingers' last speed
(before the tail, which never moved the panel) carried `TRACKPAD_PROJECTION_MS` (120ms)
further, so a light flick that would coast past the 20% share commits at once and one that
would not falls back, both on the fast trackpad settle. A finger that slows down or pauses
for 60ms wobbles instead and
keeps following 1:1, so a slow partial drag holds where it is and, on lift-off, falls
back. Steps that may be the tail are held back and dropped once it is recognised, so the
panel stops where the fingers left it; the rest of the run never drags again. A
horizontal scroller is found through the event's composed path, so one inside a shadow
root keeps its own scroll.
Under reduced motion there is no live drag: a clear swipe switches once at the run's
end. The Dashboard frame on this page relays its unowned horizontal runs (`relayWheel`,
the wheel sibling of `relayTouches`, opt-in per host so the chat page's preview and the
Command Center keep their back swipe); the frame relays only while armed, which the host
does in answer to the frame's hello while its swipe listens and undoes when it stops (a
phone-width window, a creation surface), so a run nobody acts on is never cancelled; a
relayed run may only start the close, and only from a frame in the tab on screen (an artifact tab relays the same way). A static Dashboard page (sandbox without
`allow-scripts`) runs no relay, so a swipe that starts over one is the frame's.

In the macOS desktop app the release can be exact. The shell reads Chromium's
`gestureScrollBegin` / `gestureScrollEnd` off the dashboard's WebContents `input-event`
(`electron/scroll-touch.js`) and sends each change as `begin` or `end` through the preload's
`onScrollTouch`; `lib/scrollTouch` subscribes. Once a phase has been heard, `end` releases the
drag (`onDragEnd('lift', at)`, with `at` the lift-off, so the 60ms speed is the fingers' own),
and a pause with the fingers still down no longer ends it, up to `FINGER_HOLD_MAX_MS`
(1s, so a lost `end` cannot hold the panel). The gap and the momentum signature stay armed
as the fallback, and a page that never hears a phase (a browser, Windows, Linux) behaves
exactly as above. A remote crew's pane is a cross-origin iframe of InstancesViewport with no
preload: its own document reads the wheels over it, and it asks its host for the phases
(`mc-scroll-touch-watch`). The host accepts the request only from that pane's own iframe at
its tunnel origin, holds one bridge subscription while any pane listens, and forwards each
phase only to the pane on screen, addressed to its exact origin; the pane accepts a phase
only from `window.parent` at the origin it asked, for its own watch id.

### The same swipe on the chat page's side panel

The chat page plays the same drag on its right side panel off the phone
(`useChatPanelTrackpadSwipe` in `pages/chat/page/chatTrackpadSwipe.ts`), behind the
same switch (it listens only while the switch is on; with it off every run is left
to the browser, as with a bottom-docked panel, so its own back/forward swipe may
answer it), over
the same reader and the same drag and release (`hooks/trackpadPanelDrag`, which
the Bots page uses too). The panel lives in the shell's `actbar` column, an
`auto` grid track, so the drag does not need a spacer in a page row: while it
runs, the column becomes a window onto the panel as wide as its visible part
(`deskSpacerW`), with the panel pinned at its left edge and clipped, so the
panel's edge and the chat's right edge both follow the fingers. A close starts
from the column's own docked width, measured before the swap, and the panel is
the same element throughout (its terminals and frames live on). The settle runs
on the main thread so the column reads every frame. The swipe is bound on the
shell grid, which holds both the chat and the column, so a run keeps going when
the panel arrives under the pointer. It is off for a bottom-docked panel and in
embed frames. The exact lift-off from the desktop app reaches it
through the same reader, and so does the start distance: a closed panel moves only once a
leftward run has travelled 80px. An artifact frame in the panel (`ArtifactBodyIframe`
with `relayWheel`, set only for the side panel) relays the runs its own content
cannot scroll, on both pages: a frame with sideways scroll room left keeps its
scroll, and one with none hands a rightward run to the page, which drags the
panel shut. The host takes a relayed run only from a frame inside the open
panel, in the tab on screen (`shownWithin`), and only for the close. A frame
that runs no script (a static artifact, a URL artifact, an MCP app, the web
preview) cannot relay, so a swipe that starts over one is the frame's.

On both pages a trackpad drag commits by rule C (`hooks/trackpadPanelDrag`):
SPEED commits mid-drag (past `COMMIT_VELOCITY` over the last 60ms, held over at
least two steps and without its largest step, so one spiky event cannot), and
the rest of that run is ignored; DISTANCE waits for the release, so a slow drag
past 20% stays under the fingers and can come back. The settle is the
trackpad's own (`settleTrackpadDrag`), not the phone's: 80-150ms, never under
4 px/ms on average, a front-loaded ease-out that opens no slower than the
fingers and covers most of the way in the first frames. A committed or ended
run is held against its momentum, but only while its events still look like
momentum: a turn back, or two steps in a row each 1.3x the last, starts a new
run at once, so there is no cooldown after a commit. A run that starts inside a
modal layer is the layer's. While a panel slides it carries
`data-native-overlay`, so a native Browser view hides until it docks, and a
sideways wheel the swipe cancelled does not count as the transcript reader's
input (`attachUserScrollIntent`), so the chat stays pinned to its last message.
The transcript keeps its place through the slide itself (`useSlideAnchor` in
`TranscriptScrollShell`): at the bottom it stays pinned there, otherwise the line
the reader is on keeps its offset. The correction runs in a ResizeObserver
(after layout, before paint) and synchronously when the slide ends, in the same
commit that lands the panel and publishes the held width, so no frame paints the
rewrapped transcript unpinned. The pinned prompt at the top (`usePinnedPrompt`) holds
its card until that place has settled (`slideSettling`): read mid-reflow, its prompt
measured taller for one frame, failed the tall-prompt gate and the card blinked out.

## A panel that gains a gesture must be bound LIVE to its offset

A panel moved only by a tap may serialize its offset at render time —
`style={{ transform: \`translate3d(${x.get()}px, 0, 0)\` }}` — because `animateDrawer`
writes the arrival into the element's own inline style. The notification sheet still
does this, correctly.

**The moment that panel gains a drag, that form is wrong**, and the failure looks
like a feel problem rather than a bug: a MotionValue deliberately does not re-render
React, so the drag writes the value every frame while the DOM moves only on whatever
re-render happens to occur — the panel comes out a little, freezes, and completes on
release when the settle takes over. Bind it instead, as every gesture-driven
panels do:

```tsx
<motion.nav style={{ x: mobileNavX }}>
```

Framer and the compositor settle coexist on one element, because `takeOverDrawer`
adopts and cancels whatever is running before either writes. A scrim has the same
requirement in its other half: derive its opacity from the offset (over the drawer's
OWN travel, so the dim reaches 0 exactly as the panel clears the edge) rather than
holding a literal, or it cannot dim with the finger.

While the finger drives a registered panel (`registerDrawerTargets`), `useDrawerSwipe`
sets `will-change: transform` on the panel and `will-change: opacity` on its scrim, and
the settle's arrival clears both. The drag writes those two properties from the main
thread on every touchmove; without a layer of its own the panel is painted into the
page's layer, so each write repaints the panel and the chat under it (about three paints
and 1.5M CSS px per frame in Chromium), and a phone rasterizes that on the main thread.
The settle needs no help: a WAAPI transform animation gets its layer from the browser.
The layer is dropped at rest because the shell's nav drawer stays mounted.

Nothing the drag does may re-render the page under it. `useDrawerSwipe` reports the
drag through a ref (`dragging.current`), read where it matters (the scrim's click
guard), not through state: as state, the lock and the release each re-rendered the
whole chat page. The opening lock still renders once, because it mounts the panel. On
the phone the chat page also builds the drawer's kept session list at the first idle
moment after it mounts (`SessionsSidebarChrome`), so the first pull adopts a list that
already exists rather than building it inside the gesture.

## Container narrowing

`C` is the work container's width: the window minus the rail, the gaps and the docked list.
Rules in `src/pages/chat/workLayout.ts`; the table of container types is in
[page-layout](page-layout.md#container-types).

1. The side panel defaults to 40% of `C` (320 to 560). A person can drag it up to 75% of `C`;
   dragging under 160 closes it, and opening it again restores the last width.
2. The chat keeps at least 480; the panel gives way first, down to 320.
3. The sessions list folds to its rail button and flyout when `C` is under 800 with the panel
   open, or under 480 with it closed (`useListAutoFold`).
4. Under `C` 720 the work container shows one view, the chat by default. The Chat | Side panel |
   Sessions switch (`WorkViewSwitch`) shows the panel or the list in its place. Nothing overlays the
   chat. Narrowing the window never switches to the panel; only a person opening the panel while
   already in one view does (`viewAfterPanelEdge`).
5. A fine pointer (mouse, trackpad) keeps the desktop layout down to 480px; touch-first devices
   and anything under 480px use the phone layout (`widthIsPhone` in `useIsMobile.ts`). Tailwind's
   `md:` starts at 480px for that form (`data-fine-pointer-desktop` on `<html>`).

## Horizontal insets below the breakpoint

Padding stacks, and the eye reads the SUM. On a wide viewport a page gutter plus a card
inset plus a row inset is comfortable; at 390px it is not. The skill-budget row measured
16px (page) + 20px (`Card`) + 16px (row) = **52px** before its text, against 16px for the
same text in chat.

The page container keeps the `px-4 md:px-6 pb-8` the page skeleton recommends, and it is
not the layer to change. `AUTOSDE.yaml`'s `page-layout-pattern` requires the STRUCTURE --
`overflow-y-auto flex-1 min-h-0` plus some horizontal gutter -- and states that the narrow
gutter shown there is a recommendation, so a page holding one gutter value at every width
is conformant. The third layer is the one to drop:

**Below `md`, prefer no horizontal padding on a row that is a DIRECT child of a `Card`.**
The page gutter and the card's own inset already supply it:

```tsx
<div className="… py-2 md:px-4">   {/* row: the card supplies the inset while narrow */}
```

Gate **every** row in that card the same way -- section header, group header, data row,
footnote. Gating only some of them leaves the data rows sitting to the left of the headers
that label them, which reads as rows escaping their own section.

**The direct-child part is the precondition, not a detail.** The rule works because the
card is what supplies the inset the row gives up. Put an unpadded bordered pane between
them and that stops being true:

```tsx
<Card>                                                   {/* 20px */}
  <div className="… border border-border rounded-md">    {/* 0px, draws a visible edge */}
    <div className="… px-4 py-2.5 border-b">             {/* row: px-4 is its ONLY gutter */}
```

Here the row's `px-4` is load-bearing -- gating it puts the text flush against the border.
The excess inset belongs to the card, but the card is NOT what yields: halve the card's inset
below `md` and pull the pane out by exactly that amount, on the shell the pane and its
loading skeleton share so the layout does not jump when data arrives. The two numbers
are ONE number -- changing the inset without the margin pushes the pane past the border:

```tsx
const PANE_SHELL_CLASS = 'flex gap-3 -mx-2 md:mx-0 …'  /* cancels `Card`'s own px-2 */
```

From the boxes at 390px on the Skills tab: the pane goes from left 25 / width 340 to
left 17 / width 356, so a row inside it starts at ~34px instead of ~42px, against 16px
for the same text in chat. (The pattern was first measured on a page that ran a 16px
gutter and a 20px card inset, where the same pull-back moved the pane from left 37 /
width 316 to left 17 / width 356.)

**Do not flush the card itself** (a `px-0` override). Its padding is also the only gutter the
toolbar above the pane has, and removing it puts the search field's rounded border
directly against the card's border -- measured as a 0px gap, and the first thing a reader
calls ugly. `Card`'s own narrow inset (`px-2`, 8px) keeps the field off the border
while giving the row back most of the width. An inset toolbar above a full-bleed list is the ordinary phone pattern; the
two do not need to share a left edge.

This does not touch the page container's `px-4 md:px-6 pb-8`, which is what `AUTOSDE.yaml`'s
`page-layout-pattern` names and is not the layer to change. For a pane that must reach the
SCREEN edge, past the page gutter, cancel the gutter itself inside the pane (`-mx-3` while
narrow) -- the same one-number-written-twice pairing, so pin it with a test.

**This is a direction, not a description of the repo.** `SkillContextBudget`
(direct-child rows) and the `SkillsTab` / `SteeringTab` split panes (card flush) carry the
shape. A scan for `className="…px-4…py-2"` under `website/src/pages` matches ~27 rows
across 15 files, but a hit is not a work item: most are toolbars, banners, sticky bars and
buttons that own the only gutter their content has, and rows inside a bordered pane must
keep theirs. There is no lint gate for this, so read the structure around a hit before
gating it.


### A tab that draws its own header

A `SidePanelTab` with `ownHeader` (Settings > Kiro account, whose centered column
opens on the account's own header) gets no title row: the layout leaves out its
`label`, `description` and a `header`-docked `headerRight`, and keeps the label as
a visually hidden `h2` so a screen reader still meets the tab's title first. Unlike
`paneOwnsHeader`, the phone keeps its back bar to the root list, because the pane
has no back action of its own.

### Member memory view

A named member's Memory view is Settings → Memory with its store in the URL
(`/settings/memory?store=<named-store>`). Settings draws its back row and the
Memory title as it does for any other tab: `SettingsPage` sets
`SidePanelLayout.paneOwnsHeader` only for the Usage tab's Usage and WakaTime drill-ins.
The picker updates router search parameters, so the view follows selection and
reload. The member workspace uses separate Memories, Profile and Recovery
sections; profile drafts remain mounted while hidden. `MemoryTab` publishes
unsaved state through `useSidePanelLeaveGuard` and `beforeunload`, and its
links out of the page use `useGuardedLeave`.


Member memory identity uses the same `CrewAvatar` as the member roster, including
pinned ghost traits and uploaded pictures. `SimpleSelect.optionIcons` decorates
desktop choices while keeping their accessible labels and text typeahead. On
touch devices the selected avatar sits beside the native select; native options
remain text so long lists retain reliable platform scrolling.

The shared V1/V2 `MemoryRecordsEditor` renders one server page of 50 records.
Text search and memory-type filters cover the entire store; individual selections retain
record revisions across pages, while an all-matching selection freezes its query
and records explicit exclusions. Search controls lock only for all-matching
selection, making the batch scope visible on mobile. The toolbar wraps, card
previews clamp to three lines, and details show full text and revision proposals.
Preview dialogs stack before/after columns on narrow screens and keep application
behind a separate explicit action. A stale preview preserves typed input and
refreshes selected identities; an uncertain apply retries the same signed token.
Selection and draft state participate in the store, shell and browser leave guard.
Refreshing all-matching selections asks the server to count the frozen query with
its exclusions again; removed or nonmatching exclusions never reduce the count
twice. An empty refreshed scope can still be cleared. A missing single record
keeps its correction draft and retry action until that identity becomes available
again, at which point preview uses its new revision.

Pending revision proposals offer both adoption and keeping the current value.
Keeping the current value prepares a versioned review preview directly; its
resolution notice explains why identical before/after content still requires an
explicit apply. Historical proposals whose base revision no longer matches the
server's current revision remain readable without pending-action buttons.
History loads in pages of 25 inside the same details view. A failed later page
keeps earlier revisions visible and retries that page; overlapping revision IDs
are displayed only once if the history changes during review.

Desktop and mobile detail views in `SidePanelLayout` share one mounted pane
ancestry. Crossing the viewport breakpoint only changes chrome and spacing;
it must not remount an editor or lose its selection, draft, or signed preview.
The mobile root list still has no pane: returning to that list is an intentional
navigation through the existing leave guard. Regression coverage resizes the
shared memory editor in both directions with a reviewed batch waiting to apply.
