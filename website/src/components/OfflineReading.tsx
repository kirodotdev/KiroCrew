import { useEffect, useRef, useSyncExternalStore } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import { Check, CloudOff } from 'lucide-react'
import { useReducedMotion } from '../hooks/useReducedMotion'
import { getTransportOutage, subscribeTransportOutage } from '../api/transportHealth'
import { refetchQueriesThatNeverLoaded } from '../api/queryClient'
import { noteConnection, readsOffline, useOfflineNow, useSocketConnected } from '../lib/offlineReading'
import { i18nT } from '../i18n/t'

const SPRING = { type: 'spring', damping: 30, stiffness: 340, mass: 0.6 } as const

/** What a press can activate. */
const CONTROLS = 'button, [href], input, select, textarea, summary, [role="button"], [role="tab"], [role="menuitem"], [role="checkbox"], [role="radio"], [role="switch"], [role="option"], [role="combobox"], [contenteditable="true"]'

function useEnter() {
  const reduce = useReducedMotion()
  return reduce
    ? { initial: { opacity: 0 }, animate: { opacity: 1 }, exit: { opacity: 0 }, transition: { duration: 0.12 } }
    : { initial: { opacity: 0, y: 6, scale: 0.98 }, animate: { opacity: 1, y: 0, scale: 1 }, exit: { opacity: 0, y: 4, scale: 0.98 }, transition: SPRING }
}

/** A key that would change a held text field. Moving, selecting and copying
 *  (Ctrl/Cmd+C or A) stay native; cut, paste, undo and typing are refused.
 *  A number, range, date or time field steps its value on the arrow and page
 *  keys, so there those keys are refused too. */
const FIELD_NAV_KEY = /^(?:Tab|Escape|Arrow(?:Left|Right|Up|Down)|Home|End|Page(?:Up|Down)|Shift|Control|Meta|Alt)$/
const STEP_TYPES = new Set(['number', 'range', 'date', 'time', 'datetime-local', 'month', 'week'])
const STEP_KEY = /^(?:Arrow(?:Left|Right|Up|Down)|Home|End|Page(?:Up|Down))$/
function editsField(e: KeyboardEvent, el: Element): boolean {
  const steps = el instanceof HTMLInputElement && STEP_TYPES.has(el.type)
  if (steps && STEP_KEY.test(e.key)) return el.type === 'range' || !/^Arrow(?:Left|Right)$|^(?:Home|End)$/.test(e.key)
  if (FIELD_NAV_KEY.test(e.key)) return false
  if ((e.ctrlKey || e.metaKey) && !e.altKey && (e.key.toLowerCase() === 'c' || e.key.toLowerCase() === 'a')) return false
  return true
}

/** A field whose pointer presses only place the caret or select text. A
 *  number or date field steps on its spinner, so it is left out. */
const TEXT_TYPES = new Set(['text', 'search', 'email', 'url', 'tel', 'password'])
const POINTER_KINDS = new Set(['click', 'dblclick', 'pointerdown', 'mousedown'])
function holdsText(el: Element): boolean {
  if (el instanceof HTMLTextAreaElement) return true
  if (el instanceof HTMLInputElement) return TEXT_TYPES.has(el.type)
  return el.getAttribute('contenteditable') === 'true'
}

/**
 * Feeds the offline clock and, when the socket is back, asks again for every
 * read that failed while the link was down and never loaded, so their stale errors do not
 * linger. Mounted once by the shell for the page's life; renders nothing.
 */
export function OfflineWatcher() {
  const offline = useOfflineNow()
  const wasOffline = useRef(false)
  // The grey look of refused controls (index.css) applies only in a page that
  // reads offline; a top-level dashboard keeps its own offline cover.
  const offlineRef = useRef(offline)
  offlineRef.current = offline
  useEffect(() => {
    if (!readsOffline()) return
    document.documentElement.setAttribute('data-reads-offline', '')
    // A control marked `data-offline` keeps its focus and tooltip, so it is not
    // natively disabled: refuse its presses here, before its own handler runs.
    // Menu rows keep their own refusal, which leaves the menu open.
    const refuse = (e: Event) => {
      if (!offlineRef.current) return
      // The control the press lands on, so a local control nested in a marked
      // one (a tab's close button, a folder's toggle) keeps working. Inside an
      // offline card region every control is refused, while the card's text
      // stays readable to assistive tech.
      const target = e.target as Element | null
      const ctl = target?.closest?.(CONTROLS)
      if (!ctl || ctl.getAttribute('role') === 'menuitem' || ctl.hasAttribute('data-offline-local')) return
      const el = ctl.hasAttribute('data-offline') || ctl.closest('[data-offline-inert]') ? ctl : null
      if (!el) return
      // A pointer press in a held text field focuses it and selects its text
      // for copying; its edits are refused by the key, cut, paste, drop and
      // beforeinput cases.
      if (POINTER_KINDS.has(e.type) && holdsText(el)) return
      if (e instanceof KeyboardEvent) {
        const typing = el.tagName === 'INPUT'
        // A menu trigger also opens on the arrow keys.
        const opens = e.key === 'Enter' || e.key === ' ' || (el.hasAttribute('aria-haspopup') && (e.key === 'ArrowDown' || e.key === 'ArrowUp'))
        if (typing ? !editsField(e, el) : !opens) return
      }
      e.preventDefault()
      e.stopPropagation()
    }
    // `cut` and `beforeinput` catch edits that come with no key in the field
    // (the browser's Edit menu, a context-menu Cut or Delete, dictation).
    const kinds = ['click', 'dblclick', 'pointerdown', 'mousedown', 'keydown', 'paste', 'drop', 'cut', 'beforeinput'] as const
    for (const k of kinds) document.addEventListener(k, refuse, true)
    return () => { for (const k of kinds) document.removeEventListener(k, refuse, true) }
  }, [])
  // The host reads this to drop its "connection lost" card the moment the
  // pane is back, ahead of its own tunnel poll. It is the socket's own state:
  // a first connect still opening is no connection, so the host's Reconnect
  // stays until one is made.
  const socketUp = useSocketConnected()
  useEffect(() => {
    if (!readsOffline()) return
    // nosemgrep: javascript.browser.security.wildcard-postmessage-configuration.wildcard-postmessage-configuration
    try { window.parent?.postMessage({ type: 'mc-pane-online', v: 1, online: socketUp }, '*') } catch { /* no parent */ }
  }, [socketUp])
  useEffect(() => {
    if (!readsOffline()) return
    noteConnection(offline)
    if (offline) { wasOffline.current = true; return }
    if (wasOffline.current) {
      wasOffline.current = false
      refetchQueriesThatNeverLoaded()
    }
  }, [offline])
  return null
}

/**
 * The line above the composer while the pane is offline, and the moment it is
 * back. The connection banner, when it shows, already says the Crew cannot be
 * reached and carries Retry; the line then says only what still works, so the
 * page gives one offline message.
 */
export function OfflineComposerNotice({ offline, back }: { offline: boolean; back: boolean }) {
  const enter = useEnter()
  const bannerUp = useSyncExternalStore(subscribeTransportOutage, () => getTransportOutage() !== null)
  let node: JSX.Element | null = null
  if (offline) {
    node = (
      <motion.div key="off" {...enter} role="status" data-testid="offline-strip"
        className="flex items-center justify-center gap-2 rounded-full border border-border bg-bg-elevated px-3 py-1 text-[12.5px] shadow-sm">
        <CloudOff aria-hidden="true" size={13} strokeWidth={2.25} className="text-warn" />
        <span className="font-medium text-text">
          {i18nT(bannerUp ? 'components.offlineReading.showing_loaded_draft_kept' : 'components.offlineReading.offline_showing_loaded')}
        </span>
      </motion.div>
    )
  } else if (back) {
    node = (
      <motion.div key="back" {...enter} role="status" data-testid="offline-back"
        className="flex items-center justify-center gap-1.5 rounded-full border border-ok/30 bg-ok-subtle px-3 py-1 text-[12.5px] font-medium text-text shadow-sm">
        <Check aria-hidden="true" size={13} strokeWidth={2.5} className="text-ok" />
        {i18nT('components.offlineReading.back_online')}
      </motion.div>
    )
  }
  return (
    <div className="flex justify-center px-3 [&>*]:mb-1.5" data-testid="offline-notice-slot">
      <AnimatePresence mode="wait" initial={false}>{node}</AnimatePresence>
    </div>
  )
}
