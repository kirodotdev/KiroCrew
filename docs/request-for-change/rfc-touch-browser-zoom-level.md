---
title: Zoom Level scales the whole page in a phone browser, through the viewport meta
summary: "Maintainer bolichen97 approved it as a draft on [#53042](https://github.com/kirodotdev/KiroCrew/pull/53042#pullrequestreview-6381285368) and named the iPhone run of its Sign-off item 2 as the step before acceptance; that run passed on 2026-12-17. Acceptance is recorded by his approval of the PR that adds this row. Answers [#49712](https://github.com/kirodotdev/KiroCrew/issues/49712). Built by [#53041](https://github.com/kirodotdev/KiroCrew/pull/53041), not merged yet. Verified at `598dd756ac`: in a browser Settings > Display > Zoom Level is only a `Cmd/Ctrl +/-` hint (`pages/settings/DisplayPanel.tsx`, no `window.zoomAPI`), and page pinch zoom is off on purpose (`index.html` viewport meta)."
status: in-progress
author: buluoray
created: 2026-12-14
last-audited: 2026-12-17
audited-at: 598dd756ac
doc-pr: 53042
implementation-prs: [53041]
tracking-issues: [49712]
supersedes: []
superseded-by: []
---

# RFC: Zoom Level scales the whole page in a phone browser

Status: in-progress. Maintainer bolichen97 asked for this RFC on
[#49712](https://github.com/kirodotdev/KiroCrew/issues/49712) and approved it as a draft in
[review 6381285368 on #53042](https://github.com/kirodotdev/KiroCrew/pull/53042#pullrequestreview-6381285368)
("I expect to accept it once the iPhone run in Sign-off item 2 passes"). That run passed
on 2026-12-17 (Sign-off, below). Acceptance is recorded by bolichen97's approval of the
PR that adds this line. The implementation is
[#53041](https://github.com/kirodotdev/KiroCrew/pull/53041), open; nothing is on main yet.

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

A user reported this on 2026-12-14 from an iPhone browser on a large iPhone: "Font is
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
  was not run there by the probe: the WebKit build on the probe host would not start.
  Whether WebKit applies a viewport meta changed at run time was the open risk. The
  iPhone run of Sign-off item 2 answered it: it does.

## If WebKit ignores the run-time change

#53041 rewrites the meta after the first render, on every load in a touch browser with
a saved factor above 100% (`useLayoutEffect` in `hooks/useZoom.ts`). If WebKit ignores that, the stepper reads 150% and the page
stays at 100%, and a reload does not help. The keyboard lift and the chat keyboard
viewport then divide a scale of 1 by `pageScale()` (1.5), read that as a pinch and
step aside, so the message box can sit under the keyboard.

The fallback, before any rejected alternative comes back: apply the saved factor
before the first layout. A short inline script in `website/index.html`, after the
viewport meta (the head already runs inline scripts; the first sits just after the
meta), reads `kc-viewport-scale` and writes the meta, only when there is no
`window.zoomAPI` and the device is touch-first, the same test `useZoom` makes. The
stepper then saves the factor and asks for a reload to apply it. The follow-up also
changes `pageScale()` to read the factor the browser shows (`visualViewport.scale` at
load) instead of the one it asked for, so the keyboard code is right either way. This
is one follow-up change to #53041, built only if Sign-off item 2 fails. It passed
(below), so the fallback is not built.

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
2. One manual run on an iPhone (Safari) at 150%: the top bar and the
   message box stay on screen, the keyboard opens without zooming the page, a spread
   (pinch out) at 150% leaves the page at 150%, and 100% brings back the shipped
   viewport.

Result, 2026-12-17: buluoray ran item 2 on an iPhone (iOS WebKit) against a live
dashboard built with #53041's head `9d087a7113f0`. Every check passed: at 150% the whole
page scales, the top bar and the message box stay on screen, the keyboard opens without
zooming the page, a spread leaves the page at 150%, and 100% brings back the shipped
page. Once, going back to 100% left the message box drawn blurred and empty; it did not
come back on later tries. It could not be reproduced on the capture page
(`website/capture/viewport-scale.html`, Playwright Chromium with Pixel 7 emulation, a
stand-in message box with a backdrop blur, five 100% -> 150% -> 100% cycles); WebKit
would not start on the probe host.
