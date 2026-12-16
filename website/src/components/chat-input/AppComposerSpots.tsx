/**
 * AppComposerSpots — the docked composer's region for startup apps' boxes
 * (`useComposerSpots`, `docs/request-for-change/rfc-app-composer-spot.md`).
 *
 * `ComposerDockView` alone hands it to `ChatInput`, which draws it at the end of its
 * right-hand cluster, after the send slot. It registers the dock (session, `empty`,
 * `canSend`) with `app-sdk/composerSpots` and draws one box per app holding one. With
 * no app holding a box it renders nothing, so the composer lays out as it would
 * without it. The phone layout gets no dock.
 *
 * The host owns each box; the app draws inside it:
 * - the box is 32px square and clips what the app draws (`overflow: hidden` and
 *   `contain: layout paint`, which also makes it the containing block of a
 *   `position: fixed` descendant), so nothing leaves it or covers send;
 * - its accessible name and the name shown on hover and focus are the host's, from
 *   the app's display name, so the app cannot change either;
 * - key and composition events stop at the box, so a key pressed there never
 *   reaches the editor or `ChatInput`'s handlers. React still delivers them to the
 *   app's own handlers: it listens on a portal's container too;
 * - after the app's control acts, focus returns to the editor only when the editor
 *   had it before, and only when focus would otherwise be lost.
 */
import { useEffect, useId, useState } from 'react'
import {
  closeComposerDock,
  composerSpotHolders,
  openComposerDock,
  setComposerDockBox,
  updateComposerDock,
  useComposerSpotsVersion,
  type ComposerSpotCaller,
} from '../../app-sdk/composerSpots'
import { createImeLatch } from '../../hooks/useImeGuard'
import { useIsMobile } from '../../hooks/useIsMobile'
import { i18nT } from '../../i18n/t'

/** What `ChatInput` tells the region about its draft and send slot. */
export interface ComposerSpotDraftState {
  empty: boolean
  canSend: boolean
}

const BOX_PX = 32

const STOPPED_EVENTS = ['keydown', 'keyup', 'keypress', 'compositionstart', 'compositionupdate', 'compositionend'] as const

const EDITOR_SELECTOR = '[data-composer-input]'

function inEditor(target: EventTarget | null | undefined): boolean {
  return target instanceof Element && !!target.closest(EDITOR_SELECTOR)
}

/** The composer that holds this region: the nearest ancestor holding its editor. */
function composerRoot(region: HTMLElement): HTMLElement | null {
  let el = region.parentElement
  while (el && !el.querySelector(EDITOR_SELECTOR)) el = el.parentElement
  return el
}

function useEditorComposition(region: HTMLElement | null): boolean {
  const [composing, setComposing] = useState(false)
  useEffect(() => {
    const root = region && composerRoot(region)
    if (!root) return
    const latch = createImeLatch()
    const start = (e: Event) => {
      if (!inEditor(e.target)) return
      latch.onCompositionStart()
      setComposing(true)
    }
    const end = (e: Event) => {
      if (!inEditor(e.target)) return
      latch.onCompositionEnd((e as CompositionEvent).data)
      setComposing(false)
    }
    root.addEventListener('compositionstart', start, true)
    root.addEventListener('compositionend', end, true)
    return () => {
      root.removeEventListener('compositionstart', start, true)
      root.removeEventListener('compositionend', end, true)
      latch.reset()
    }
  }, [region])
  return composing
}

/** Focus is nowhere: on the page itself, or on an element that has left it. */
function focusLost(): boolean {
  const active = document.activeElement
  return !active || active === document.body || !active.isConnected
}

function useFocusReturn(group: HTMLElement | null, region: HTMLElement | null): void {
  useEffect(() => {
    if (!group || !region) return
    let editorHadFocus = false
    let frame = 0
    const giveBack = () => {
      const back = editorHadFocus
      editorHadFocus = false
      if (!back) return
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(() => {
        if (focusLost()) composerRoot(region)?.querySelector<HTMLElement>(EDITOR_SELECTOR)?.focus()
      })
    }
    const onPointerDown = () => { editorHadFocus = inEditor(document.activeElement) }
    const onFocusIn = (e: FocusEvent) => { if (inEditor(e.relatedTarget)) editorHadFocus = true }
    const onFocusOut = (e: FocusEvent) => {
      const next = e.relatedTarget
      if (next instanceof Node && group.contains(next)) return
      if (next) { editorHadFocus = false; return }
      giveBack()
    }
    // Checked a frame later, once the app has rendered what its control did: a
    // control that removed itself, or content that takes no focus, leaves focus nowhere.
    const onClick = () => giveBack()
    group.addEventListener('pointerdown', onPointerDown, true)
    group.addEventListener('focusin', onFocusIn)
    group.addEventListener('focusout', onFocusOut)
    group.addEventListener('click', onClick)
    return () => {
      cancelAnimationFrame(frame)
      group.removeEventListener('pointerdown', onPointerDown, true)
      group.removeEventListener('focusin', onFocusIn)
      group.removeEventListener('focusout', onFocusOut)
      group.removeEventListener('click', onClick)
    }
  }, [group, region])
}

/** Hover or focus anywhere in the group, read natively: an app's content is a
 *  portal, so React's own enter and focus events for it travel the app's tree. */
function useNamed(group: HTMLElement | null): boolean {
  const [hovered, setHovered] = useState(false)
  const [focused, setFocused] = useState(false)
  useEffect(() => {
    if (!group) return
    const enter = () => setHovered(true)
    const leave = () => setHovered(false)
    const focusIn = () => setFocused(true)
    const focusOut = (e: FocusEvent) => {
      if (!(e.relatedTarget instanceof Node && group.contains(e.relatedTarget))) setFocused(false)
    }
    group.addEventListener('mouseenter', enter)
    group.addEventListener('mouseleave', leave)
    group.addEventListener('focusin', focusIn)
    group.addEventListener('focusout', focusOut)
    return () => {
      group.removeEventListener('mouseenter', enter)
      group.removeEventListener('mouseleave', leave)
      group.removeEventListener('focusin', focusIn)
      group.removeEventListener('focusout', focusOut)
    }
  }, [group])
  return hovered || focused
}

function SpotBox({ dockId, app, region }: { dockId: string; app: ComposerSpotCaller; region: HTMLElement | null }) {
  const [group, setGroup] = useState<HTMLDivElement | null>(null)
  const [box, setBox] = useState<HTMLDivElement | null>(null)
  const named = useNamed(group)
  useFocusReturn(group, region)
  useEffect(() => {
    if (!box) return
    const stop = (e: Event) => e.stopPropagation()
    for (const type of STOPPED_EVENTS) box.addEventListener(type, stop)
    setComposerDockBox(dockId, app.name, box)
    return () => {
      for (const type of STOPPED_EVENTS) box.removeEventListener(type, stop)
      setComposerDockBox(dockId, app.name, null)
    }
  }, [dockId, app.name, box])
  return (
    <div
      ref={setGroup}
      role="group"
      aria-label={i18nT('components.chatInput.appSpotLabel', { app: app.displayName })}
      className="relative shrink-0"
      data-app-spot={app.name}
    >
      {/* Inline rather than utility classes: the clip is what keeps an app's drawing
          inside its box, so it must hold even before a stylesheet loads. */}
      <div
        ref={setBox}
        style={{ width: BOX_PX, maxWidth: BOX_PX, height: BOX_PX, overflow: 'hidden', contain: 'layout paint', position: 'relative' }}
        data-testid={`composer-app-spot-${app.name}`}
      />
      {named && (
        <span
          aria-hidden
          className="pointer-events-none absolute bottom-full right-0 z-10 mb-1 whitespace-nowrap rounded-md border border-border bg-card px-1.5 py-0.5 text-[11px] text-text shadow-sm"
          data-testid="composer-app-spot-name"
        >
          {app.displayName}
        </span>
      )}
    </div>
  )
}

function SpotRegion({ sessionKey, empty, canSend }: { sessionKey: string } & ComposerSpotDraftState) {
  const dockId = useId()
  const [region, setRegion] = useState<HTMLDivElement | null>(null)
  const composing = useEditorComposition(region)
  const shownEmpty = empty && !composing
  const [opened] = useState(() => ({ sessionKey, empty: shownEmpty, canSend }))
  useEffect(() => {
    openComposerDock(dockId, opened)
    return () => closeComposerDock(dockId)
  }, [dockId, opened])
  useEffect(() => {
    updateComposerDock(dockId, { sessionKey, empty: shownEmpty, canSend })
  }, [dockId, sessionKey, shownEmpty, canSend])
  useComposerSpotsVersion()
  const holders = composerSpotHolders()
  if (!holders.length) return null
  return (
    <div ref={setRegion} className="ml-1 flex shrink-0 items-center gap-1 border-l border-border pl-1" data-testid="composer-app-spots">
      {holders.map(app => <SpotBox key={app.name} dockId={dockId} app={app} region={region} />)}
    </div>
  )
}

export default function AppComposerSpots({ sessionKey, empty, canSend }: { sessionKey: string } & ComposerSpotDraftState) {
  const isMobile = useIsMobile()
  if (isMobile || !sessionKey) return null
  return <SpotRegion sessionKey={sessionKey} empty={empty} canSend={canSend} />
}
