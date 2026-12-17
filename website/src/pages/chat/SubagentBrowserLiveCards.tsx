/** The live browser cards of the sub-agents a `spawn_run` launch started.
 *
 *  A sub-agent's `browser` calls are rows of its own transcript, so the chat that
 *  started it has no row for `TurnBlock` to anchor a card on. Each member of the
 *  launch gets the same `BrowserLiveCard` here, under its launch card: the
 *  stream, takeover and the sign-in asks of that run. The gateway keys the run's
 *  browsing by `subagent_<id>` and accepts the card's routes for it from the chat
 *  that started it; a member that never browsed draws nothing. */
import { memo, useEffect } from 'react'
import { shallowEqual } from 'react-redux'
import { useAppSelector, type RootState } from '../../store'
import { isActiveSubagent } from '../../store/chatSlice'
import { browserLiveStore } from '../../hooks/useBrowserLive'
import BrowserLiveCard from './BrowserLiveCard'

/** The live hub's key for a sub-agent's run: `subagent:<id>` with its colon folded. */
export function subagentBrowserLiveKey(id: string): string {
  return `subagent_${id}`
}

function runningIds(s: RootState, slot: string, ids: readonly string[]): string[] {
  const subagents = slot === s.chat.activeSlot ? s.chat.subagents : s.chat.slotActivity[slot]?.subagents
  return ids.filter(id => {
    const a = subagents?.[id]
    return !!a && isActiveSubagent(a)
  })
}

const SubagentBrowserLiveCards = memo(function SubagentBrowserLiveCards({ ids, slot }: { ids: readonly string[]; slot: string }) {
  const running = useAppSelector(s => runningIds(s, slot, ids), shallowEqual)
  // A hand-back note no agent op takes goes to this chat; the Preview tab shows
  // each run's big view (`SidePanel` follows the chat's sub-agent keys).
  useEffect(() => {
    for (const id of ids) browserLiveStore.routeNotes(subagentBrowserLiveKey(id), slot)
  }, [ids, slot])
  return (
    <>
      {ids.map(id => (
        <BrowserLiveCard
          key={id}
          sessionKey={subagentBrowserLiveKey(id)}
          anchorKey={`subagent:${id}`}
          anchorTs={null}
          running={running.includes(id)}
        />
      ))}
    </>
  )
})

export default SubagentBrowserLiveCards
