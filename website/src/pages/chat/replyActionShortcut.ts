import { useEffect, useRef, type RefObject } from 'react'
import { REPLY_ACTION_EVENT, type ReplyActionRequest } from '../../lib/panelToggleShortcuts'
import type { ChatMessage } from '../../types'
import { latestFooterReply } from './replyFooter'
import { renderedCopyChips } from '../../components/markdown/InlineCode'

/**
 * Whether the reply stamped `ts` is the chat's latest finished reply: the newest
 * reply that draws a footer (`latestFooterReply`). While the newest reply is
 * streaming, or its turn goes on, no reply is, so an older one is never picked
 * in its place. A reply with no `ts` is never it.
 */
export function isLatestFinishedReply(messages: readonly ChatMessage[], running: boolean, ts: string | undefined): boolean {
  if (!ts) return false
  const row = latestFooterReply(messages, running)
  return row?.role === 'assistant' && row.ts === ts
}

/**
 * Whether a copy chip this app rendered is shown: every closed `<details>` it sits
 * in shows it only in that section's own summary.
 */
function shown(chip: HTMLElement): boolean {
  if (!renderedCopyChips.has(chip)) return false
  for (let d = chip.parentElement?.closest('details'); d; d = d.parentElement?.closest('details')) {
    if (d.open) continue
    const summary = [...d.children].find(child => child.tagName === 'SUMMARY')
    if (!summary || !summary.contains(chip)) return false
  }
  return true
}

/**
 * The reply's half of the user's reply shortcuts (Settings → Shortcuts, unbound
 * by default): Quote, Copy as Markdown, Copy as rich text and the inline copy
 * chips. The keydown handler asks through `requestReplyAction`; a reply listens
 * while `answering` and answers only when `actions.isLatest()` holds at the
 * press, which its host reads from the chat's current rows, so a row that has
 * not re-rendered since a newer reply arrived never answers.
 *
 * Each press runs the same handler as the button or chip, so it confirms the
 * same way. The command key presses the reply's shown copy chips in turn, from
 * the first again after the last. A request this reply cannot meet (no Quote
 * offered, no copy chip) is not claimed, and a held key's auto-repeat is
 * claimed but runs nothing.
 */
export function useReplyActionShortcut(
  answering: boolean,
  content: RefObject<HTMLElement | null>,
  text: string,
  actions: { isLatest: () => boolean; quote?: () => void; copy: (format: 'markdown' | 'rich') => void },
): void {
  const latest = useRef(actions)
  latest.current = actions
  // Which copy chip the command key presses next; a new text starts from the first.
  const nextChip = useRef(0)
  useEffect(() => { nextChip.current = 0 }, [text])
  useEffect(() => {
    if (!answering) return
    const onReplyAction = (e: Event) => {
      if (!latest.current.isLatest()) return
      const { action, repeat } = (e as CustomEvent<ReplyActionRequest>).detail
      if (action === 'quote') {
        const quote = latest.current.quote
        if (!quote) return
        e.preventDefault()
        if (!repeat) quote()
        return
      }
      if (action === 'copy-command') {
        const chips = [...(content.current?.querySelectorAll<HTMLElement>('[data-chip-action="copy"]') ?? [])].filter(shown)
        if (chips.length === 0) return
        e.preventDefault()
        if (repeat) return
        const index = nextChip.current % chips.length
        nextChip.current = index + 1
        chips[index].click()
        return
      }
      e.preventDefault()
      if (!repeat) latest.current.copy(action === 'copy-rich' ? 'rich' : 'markdown')
    }
    window.addEventListener(REPLY_ACTION_EVENT, onReplyAction)
    return () => window.removeEventListener(REPLY_ACTION_EVENT, onReplyAction)
  }, [answering, content])
}
