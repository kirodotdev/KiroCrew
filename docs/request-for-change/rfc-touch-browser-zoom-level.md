---
title: Zoom Level scales the whole page in a phone browser, through the viewport meta
status: draft
author: Kiro Crew, for the repository owner
created: 2026-12-14
last-audited: 2026-12-14
audited-at: 4f35540039
doc-pr: null
implementation-prs: []
tracking-issues: [49712]
supersedes: []
superseded-by: []
---

# RFC: Zoom Level scales the whole page in a phone browser

Status: draft. Acceptance requested from a maintainer (bolichen97 asked for an RFC on
[#49712](https://github.com/kirodotdev/KiroCrew/issues/49712)). The implementation is
open beside this document, not stacked on it; it lands only after this is accepted.

## Problem

In a phone browser there is no way to make the dashboard bigger.

- Pinch zoom is off on purpose: `website/index.html:28` (`maximum-scale=1,
  user-scalable=no`), the root `touch-action: pan-x pan-y`, and the WebKit gesture
  cancel in `website/src/utils/pageZoom.ts`. The reason is in the page-zoom section of
  `website/docs/narrow-viewport.md`: a pinch pushes the top bar and the message box off
  a fixed app shell.
- Settings > Display > Zoom Level needs the desktop app's `window.zoomAPI`
  (`website/src/hooks/useZoom.ts`). In a browser it shows a `Cmd/Ctrl +/-` hint
  (the `zoomSupported` branch of `DisplayPanel` in
  `website/src/pages/settings/DisplayPanel.tsx`), and a phone has no such keys.
- The View menu's Content Text Size ladder is in the desktop app only (#41910).
- Settings > Chat > Message Font Size works in a browser, but scales the conversation only.

A user reported this on 2026-12-14 from the iOS AEA Browser on a large iPhone: "Font is
too small for me to read", "all the default font in kirocrew". The only size setting
the Settings search found was the Terminal one, and "It doesn't have option for Kiro
Crew the normal pages". Issue #49712 records two more users on iOS Safari and Android
Chrome.

`website/docs/narrow-viewport.md:350-357` keeps the axe `meta-viewport` finding on as
"the only automated reminder that suppressing page zoom is an accessibility trade with
no in-app text-size control substituting for it". This RFC is that control.

## Change

On a touch-first device (`isTouchFirst()` in `lib/touchLayoutForm.ts`: coarse pointer
that cannot hover) with no desktop zoom bridge, Settings > Display > Zoom Level becomes
a stepper from 100% to 200% (100, 110, 125, 150, 175, 200). It is the same control in
the same place. No new text is added. The keyboard hint goes, because a phone has no
keys to press.

The stepper rewrites the viewport meta (`utils/viewportScale.ts`):

- `initial-scale`, `minimum-scale` and `maximum-scale` all set to the factor;
- `width=device-width` dropped;
- every other shipped key kept (`user-scalable=no`, `interactive-widget`,
  `viewport-fit`).

The browser then lays the page out on a viewport `1 / factor` as wide and as tall and
draws it `factor` times bigger. This is what its own zoom does. `innerHeight` and `100dvh`
read the smaller viewport, so the shell frame fits the screen with no compensation in
the components (see Costs). At 100% the shipped content is put back exactly. The choice is saved on this
browser only (`kc-viewport-scale` in localStorage), like `kc-touch-layout`.

The desktop app keeps native zoom and never takes this path, so the two never stack. A
desktop browser keeps its own `Cmd/Ctrl +/-` and the hint, because it ignores the
viewport meta.

## Costs

Measured in mobile-emulated Chromium (Playwright 1.58) at 390x844 with
`website/scripts/capture-viewport-scale.mjs`. The page is a stand-in for the shell
frame (a `100dvh` column with a top bar, a scroller and the message box, plus an
`innerHeight`-sized fixed panel), not the whole app:

| Scale | Layout viewport | Shell, message box and an `innerHeight` panel end at |
|---|---|---|
| 100% | 390 x 844 | 844 |
| 150% | 260 x 563 | 562-563 (screen bottom) |
| 200% | 195 x 422 | 422 (screen bottom) |

- **Layout at 390px.** At 150% the layout is 260 CSS px wide and at 200% it is 195px.
  Rows truncate sooner and fewer list items fit on one screen. 200% is the top step
  because there is not much room below 195px.
- **Wide phones and tablets.** The layout width is the screen width divided by the
  factor, so an unfolded foldable around 950px wide at 150% (about 630px) moves from the
  desktop form to the phone form below 768px. On a phone, that is often the readable form.
- **At 2x and 3x screens.** The engine draws text and vectors at the device scale, so
  scaled text stays sharp. Raster images are drawn bigger and can look soft.
- **Inputs.** `maximum-scale` equals the factor, so a field under 16px should not zoom
  the page when it takes focus. Not measured: Chromium does not focus-zoom, and the
  iPhone check (Sign-off item 2) covers it.
- **Code that reads the scale.** At 150% `visualViewport.scale` reads 1.5 with no
  pinch. Three readers took any scale above 1 as a pinch and stepped aside: the
  keyboard lift (`hooks/useKeyboardLift.ts`), the chat keyboard viewport
  (`hooks/useKeyboardChatViewport.ts`) and `pinchZoomed()` for the drawer swipes
  (`hooks/useVisualViewport.ts`). They now divide by `pageScale()` first, with a test
  for each at 150%. A new reader of the scale has to do the same.
- **Pinch.** It stays off: `minimum-scale` equals `maximum-scale`, and the gesture
  cancel in `utils/pageZoom.ts` is unchanged. A spread at 150% left the scale at 1.5.
- **Engines.** The probe ran in Chromium only. The reported case is iOS WebKit, and it
  has not been run there: the WebKit build on the probe host would not start. Whether
  WebKit applies a viewport meta changed at run time is the open risk. It is checked
  by hand on an iPhone before merge (Sign-off item 2).

## Alternatives rejected

- **Turn page pinch zoom back on** (drop `user-scalable=no`). Rejected: the page-zoom
  section of `website/docs/narrow-viewport.md` explains why it is off. A pinch magnifies
  a `position: fixed` / `h-dvh` shell whose scrollers are all inside, so the top bar,
  message box and drawer leave the screen together.
- **CSS `zoom` on `#root`** (the `mc-zoom` path that #225 removed). Rejected: it scales
  `100dvh` and `innerHeight`-sized panels too. A 100dvh shell measured 1266px on an
  844px screen at 150%, so the message box is off the screen. Fixing that means changing
  every file that reads viewport units or `innerHeight`: `git grep -l` finds 106 for
  viewport units and 111 for `innerHeight`/`innerWidth`/`visualViewport` under
  `website/src` at `4f35540039`.
- **Keep `width=device-width` and only raise `initial-scale`.** Rejected: the layout
  stays at the device width, so the scaled shell runs off the right and bottom of the
  screen (the `keep-width` control of the capture: shell bottom 844 on a 563px
  visible screen).
- **Scale `html` font-size.** Rejected: most dashboard text is sized in px
  (`text-[13px]`), so a rem scale moves little of it.

## Sign-off

1. A maintainer accepts the change on #49712 or on this PR.
2. One manual run on an iPhone (Safari or the AEA Browser) at 150%: the top bar and the
   message box stay on screen, the keyboard opens without zooming the page, and 100%
   brings back the shipped viewport.
