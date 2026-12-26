import { useRef, useEffect } from 'react'
import { useAppSelector, type AppDispatch, type RootState } from '../store'
import { selectSlotRunEpoch, syncSlotRunningFromServer } from '../store/chatSlice'
import { useSlotStop } from '../chat-core/stop/useSlotStop'

/**
 * `ChatPane`'s hold on the running turn. `useChatPaneStop` is the Stop press
 * protocol for the pane's slot: the cooperative cancel, then the hard kill, the
 * optimistic `soft_pending` until the server speaks, and the in-pane failure
 * notice. `useChatPaneRunSync` settles the slot idle on an OBSERVED running
 * true->false transition of the server snapshot, for a turn whose end this tab
 * missed. Both reset when the pane is re-pointed at another slot.
 */

type PaneSlot = RootState['dashboard']['slots'][number] | undefined

/** ChatPane's Stop press for its slot: the shared `useSlotStop`. */
export const useChatPaneStop = useSlotStop

export function useChatPaneRunSync({ slotKey, paneSlot, dispatch }: {
  slotKey: string
  paneSlot: PaneSlot
  dispatch: AppDispatch
}) {
  // Reconcile this pane's run state from the server's slot snapshot, the way
  // ChatPage does for the active slot. The reducer only takes the idle
  // direction for a background slot; the running direction stays with the
  // live frames.
  //
  // Only on an OBSERVED running true->false transition, never on the value a
  // snapshot happens to hold when the pane mounts: a pane opened mid-turn can
  // hold a snapshot fetched before the turn started (`running: false`) while
  // live frames already mark it busy, and settling on that would idle the
  // composer and finalize an in-flight reply until the next chunk re-promotes
  // it. The `/stop`-reply settlement covers the stuck-pane press; this path
  // exists for the turn that ends while the tab misses its `_done`, and that
  // end is a transition this pane sees.
  const hasPaneSlot = !!paneSlot
  const paneRunning = !!paneSlot?.running
  const paneStopping = !!paneSlot?.stopping
  const paneRunEpoch = useAppSelector((s) => selectSlotRunEpoch(s, slotKey))
  // The observation and the slot it was made on. Reset together, inside this
  // effect, the moment `slotKey` changes: a pane re-pointed A -> B -> A must
  // not carry A's old observation back (it would settle A on a stale snapshot
  // while A's live frames mark it busy), and a separate reset effect would
  // run AFTER this one on mount and erase a fresh observation instead.
  const observedSlotRef = useRef<string | null>(null)
  const sawRunningRef = useRef(false)
  // WHICH turn was observed running: the slot's `runEpoch` as of the last
  // render in which the snapshot said `running`. The idle snapshot answers
  // about that turn only. A newer turn's first live frame bumps the epoch —
  // and it can land in the same render as the lagging idle snapshot, so the
  // epoch current at settle time may already be the new turn's. The reducer
  // compares against the observed one and drops a settlement that would idle
  // (and split the streaming reply of) a turn this effect never saw.
  const observedEpochRef = useRef(0)
  useEffect(() => {
    if (observedSlotRef.current !== slotKey) {
      observedSlotRef.current = slotKey
      sawRunningRef.current = false
      observedEpochRef.current = 0
    }
    if (!hasPaneSlot) return
    if (paneRunning) { sawRunningRef.current = true; observedEpochRef.current = paneRunEpoch; return }
    if (!sawRunningRef.current) return
    sawRunningRef.current = false
    dispatch(syncSlotRunningFromServer({ slot: slotKey, running: false, stopping: paneStopping, epoch: observedEpochRef.current }))
  }, [dispatch, slotKey, hasPaneSlot, paneRunning, paneStopping, paneRunEpoch])
}
