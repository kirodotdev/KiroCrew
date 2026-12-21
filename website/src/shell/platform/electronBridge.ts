import { useEffect, useState } from 'react'
import { electronPlatform, isMacElectron, MAC_FULLSCREEN_TOP_RESERVE_PX } from '../../lib/electron'

/**
 * The shell's calls into the Electron preload bridge (`window.electronAPI`).
 * Every one reads the bridge at call time, so a browser tab (no bridge) and a
 * test that installs one after the shell's modules load both see the current
 * value; each is a no-op when the bridge or the method is absent.
 */

/** Native window chrome (traffic lights, the injected drag bar) follows focus mode's header. */
export function setNativeFocusChrome(visible: boolean): void {
  const api = window.electronAPI
  api?.setFocusModeChrome?.(visible)
}

/** The dock / taskbar badge mirrors the bell's unread attention count. */
export function setNativeBadgeCount(count: number): void {
  const api = window.electronAPI
  api?.setBadgeCount?.(count)
}

/** Show the View > Toggle Developer Tools menu item. A desktop shell older
 *  than this dashboard builds that item hidden and reveals it only on this
 *  call, so the shell sends it once at startup. */
export function showNativeDevTools(): void {
  const electronAPI = window.electronAPI
  electronAPI?.setDevMode?.(true)
}

/**
 * In-app paths the main process sends (native app-menu items, the Crew
 * Companion's "Open session"). Accept only plain absolute app paths — rejects
 * protocol-relative ("//host") and external URLs by construction. Returns the
 * unsubscribe, or nothing outside the desktop app.
 */
export function subscribeNativeNavigate(onPath: (path: string) => void): (() => void) | undefined {
  const electronAPI = window.electronAPI
  if (!electronAPI?.onNavigate) return
  return electronAPI.onNavigate(path => {
    if (typeof path !== 'string' || !/^\/(?!\/)/.test(path)) return
    onPath(path)
  })
}

/**
 * The prompts the permission guide's "Ask the agent" staged, which the desktop
 * app sends to the main window only (`permission-guide:stage-handoff`), for
 * this window to stage in a fresh chat. The desktop app hands them over only
 * once this window took the request up, which it grants only while that
 * request is the newest and in time: that is the one check of either, made
 * before anything here asks the page on screen to be left. From then on the
 * hand-off is this window's, with no deadline. `take` answers, now or later,
 * whether it staged them; the answer goes back to the desktop app, which closes
 * the guide only on true. One at a time: a hand-off that arrives while one is
 * held answers false, as the desktop app does for one it would send then.
 * Accepts only a non-empty list of non-empty strings, and answers false for
 * anything else. Returns the unsubscribe, or nothing outside the macOS desktop
 * app.
 */
export function subscribeGuideHandoff(
  take: (prompts: string[]) => boolean | Promise<boolean>,
): (() => void) | undefined {
  const api = window.permissionGuideAPI
  if (typeof api?.onHandoff !== 'function') return
  let holding = false
  return api.onHandoff(prompts => {
    if (holding) return false
    if (!Array.isArray(prompts) || !prompts.length) return false
    if (!prompts.every((prompt: unknown) => typeof prompt === 'string' && prompt.length > 0)) return false
    holding = true
    const end = (staged: boolean) => {
      holding = false
      return staged
    }
    let answer: boolean | Promise<boolean>
    try {
      answer = take(prompts as string[])
    } catch {
      return end(false)
    }
    return Promise.resolve(answer).then(staged => end(staged === true), () => end(false))
  })
}

/**
 * The native View > Toggle Focus Mode item. Returns the unsubscribe, or nothing
 * outside the desktop app.
 */
export function subscribeNativeFocusModeToggle(onToggle: () => void): (() => void) | undefined {
  const electronAPI = window.electronAPI
  return electronAPI?.onToggleFocusMode?.(onToggle)
}

/**
 * One route-history step the main process relays from a macOS swipe (mouse
 * software such as Logitech's Options sends Back/Forward as swipes).
 * Accepts only -1 (Back) and 1 (Forward). Returns the unsubscribe, or nothing
 * outside the desktop app.
 */
export function subscribeNativeHistoryStep(onStep: (delta: -1 | 1) => void): (() => void) | undefined {
  const electronAPI = window.electronAPI
  if (!electronAPI?.onHistoryStep) return
  return electronAPI.onHistoryStep(delta => {
    if (delta === -1 || delta === 1) onStep(delta)
  })
}

/**
 * Windows and Linux fullscreen hides the caption buttons and the menu bar, and
 * F11 is the only way out, so the shell says so each time the window enters
 * it. `onEnter` runs on the way in, `onLeave` on the way out. macOS keeps its
 * own reveal-on-hover controls, and a fullscreen a page's video raised leaves
 * on Esc, so neither gets the hint. Undefined when there is no bridge.
 */
export function subscribeFullScreenExitHint(onEnter: () => void, onLeave: () => void): (() => void) | undefined {
  if (!window.kirocrew?.isElectron || electronPlatform() === 'darwin') return
  const api = window.electronAPI
  if (!api?.onFullScreenChanged) return
  let hinted = false
  return api.onFullScreenChanged((fs, _overlap, pageRaised) => {
    if (fs && !pageRaised && !hinted) {
      hinted = true
      onEnter()
    } else if (!fs && hinted) {
      hinted = false
      onLeave()
    }
  })
}

/**
 * macOS fullscreen hides the native traffic lights, so the header's 84px
 * clearance inset drops while fullscreen (mac-fullscreen class on the root).
 * Native traffic lights sit over the consolidated 42px header, so there is no
 * separate strip inset to relay to Electron — positionTrafficLights centers on
 * the header height directly. Remote panes get their own inset via `macInset`.
 */
export function useMacFullscreen() {
  const [macFullscreen, setMacFullscreen] = useState(false)
  // On a notched built-in display macOS places the fullscreen window below the
  // menu bar, so the menu bar never covers the header and no band is kept.
  // The shell says so per event; a shell that does not keeps the band.
  const [menuBarOverlap, setMenuBarOverlap] = useState(true)
  const [zoomFactor, setZoomFactor] = useState(1)
  useEffect(() => {
    if (!isMacElectron) return
    const api = (window as { electronAPI?: { onFullScreenChanged?: (cb: (fs: boolean, menuBarOverlap?: boolean) => void) => () => void } }).electronAPI
    return api?.onFullScreenChanged?.((fs, overlap) => {
      setMacFullscreen(fs)
      setMenuBarOverlap(overlap !== false)
    })
  }, [])
  // The strip AppKit keeps at the top of a fullscreen window is measured in
  // screen points, while the reserve is laid out in CSS px, which native zoom
  // scales. A zoom change resizes the CSS viewport, so re-read on 'resize'.
  useEffect(() => {
    const zoom = window.zoomAPI
    if (!macFullscreen || !zoom) return
    let alive = true
    const sync = () => {
      void zoom.get().then(f => { if (alive && f > 0) setZoomFactor(f) }).catch(() => {})
    }
    sync()
    window.addEventListener('resize', sync)
    return () => { alive = false; window.removeEventListener('resize', sync) }
  }, [macFullscreen])
  const macInset = isMacElectron && !macFullscreen
  // CSS px kept clear above the header, so the header sits below that strip.
  const topReservePx = macFullscreen && menuBarOverlap
    ? Math.round(MAC_FULLSCREEN_TOP_RESERVE_PX / zoomFactor)
    : 0
  return { macFullscreen, macInset, topReservePx }
}
