import { useCallback, useRef, useState, type MutableRefObject } from 'react'
import { store, type AppDispatch } from '../store'
import { deleteSlot } from '../store/chatSlice'
import type { MemoryMode } from './MemoryModeChip'
import type { ChatSlot } from '../types'
import type { PaneDraft } from '../utils/chatPaneDrafts'
import { memorySwitchTimeoutMs } from '../utils/memorySwitchTimeout'
import { errMessage } from '../utils/thunkError'
import { forgetSlotSuccession } from '../utils/slotSuccession'
import { i18nT } from '../i18n/t'

/**
 * The Memory mode chip's switch in a Split View pane: the main chat's switch
 * (paneLayout's `switchMemoryMode`) for the pane's own slot, whose replacement
 * the host puts in the pane's place (`replace`). The pane's composer is held
 * while it runs, bounded as on the main chat, and an optimize in flight must
 * settle first, as it delivers its rewrite to the session it started in.
 */
export function useChatPaneMemorySwitch({ slotKey, paneSlot, dispatch, replace, carryHostDraft, readDraft, mountedRef, showError }: {
  slotKey: string
  paneSlot: ChatSlot | undefined
  dispatch: AppDispatch
  /** Absent: the host cannot replace the pane's session, so nothing switches. */
  replace: ((next: string) => void) | undefined
  /** The host page's own draft of `slotKey`, moved to the replacement. */
  carryHostDraft?: (from: string, next: string) => void
  readDraft: () => PaneDraft
  mountedRef: MutableRefObject<boolean>
  showError: (message: string) => void
}) {
  const [switching, setSwitching] = useState(false)
  const switchingRef = useRef(false)
  const [optimizing, setOptimizing] = useState(false)
  const optimizingRef = useRef(false)
  const onOptimizingChange = useCallback((on: boolean) => {
    optimizingRef.current = on
    setOptimizing(on)
  }, [])
  const switchMode = async (newMode: MemoryMode) => {
    if (!replace || switchingRef.current || optimizingRef.current) return
    switchingRef.current = true
    setSwitching(true)
    const unlock = () => {
      switchingRef.current = false
      if (mountedRef.current) setSwitching(false)
    }
    // On timeout the lock lifts, and the switch, whenever it settles, keeps both sessions.
    const attempt = { timedOut: false }
    const timer = setTimeout(() => {
      attempt.timedOut = true
      unlock()
      showError(i18nT('components.welcomeView.memory_switch_timed_out'))
    }, memorySwitchTimeoutMs())
    let handedOver = false
    try {
      const { runPaneMemorySwitch } = await import('../pages/chat/memoryModeSwitch')
      handedOver = await runPaneMemorySwitch({ dispatch, store, slot: paneSlot, mountedRef, readDraft, replace, carryHostDraft, showError }, slotKey, newMode, attempt)
    } catch (error) {
      // The module failed to load (an offline reload of a stale tab).
      if (!attempt.timedOut) showError(errMessage(error) || i18nT('pages.chatPage.unknown_error'))
    } finally {
      clearTimeout(timer)
      if (!attempt.timedOut) unlock()
    }
    // The replacement holds the pane now. A refused close reports itself in
    // the sessions list, as every close does, and `slotKey`, still alive, is
    // no longer replaced.
    if (handedOver) void dispatch(deleteSlot(slotKey)).unwrap().catch(() => forgetSlotSuccession(slotKey))
  }
  return { switchMode, switching, optimizing, onOptimizingChange }
}
