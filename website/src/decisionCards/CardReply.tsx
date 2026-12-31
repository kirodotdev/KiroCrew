/**
 * The box a card's own reply is typed in: it opens inside the card, which grows with it, since the
 * tray keeps the card at its content's height. The words and whether it stands open are kept per
 * question (`replyDraft`), so another card, a closed tray, a refused send or a reload loses nothing.
 * Return and the phone's keyboard work as in the chat's own box (`useComposerSendMode`).
 */
import { useRef, useState, type RefObject } from 'react'
import { flushSync } from 'react-dom'
import { useTranslation } from 'react-i18next'
import { AnimatePresence, motion } from 'framer-motion'
import { useAutoGrowTextarea } from '../hooks/useAutoGrowTextarea'
import { useComposerSendMode } from '../hooks/useComposerSendMode'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { useImeGuard } from '../hooks/useImeGuard'
import { useIsMobile } from '../hooks/useIsMobile'
import { useReducedMotion } from '../hooks/useReducedMotion'
import type { DecisionCard } from '../api/decisionCards'
import { replyDraft, saveReplyDraft } from './replyDraft'
import { computerPace, phonePace } from './tray/pace'

/** The box's own scroll starts here: about five lines, so a phone's keyboard leaves room for Send. */
const REPLY_MAX_H = 120

export interface CardReplyState {
  open: boolean
  text: string
  box: RefObject<HTMLTextAreaElement>
  /** The button that opens and closes it: the focus goes back there. */
  toggle: RefObject<HTMLElement>
  type: (text: string) => void
  /** Opens it with the cursor in it, or closes it and keeps the words. */
  show: (open: boolean) => void
}

/** *front*: the card stands open, so Escape is this box's before it is the card's. */
export function useCardReply(card: DecisionCard, front: boolean): CardReplyState {
  const [draft, setDraft] = useState(() => replyDraft(card))
  const box = useRef<HTMLTextAreaElement>(null)
  const toggle = useRef<HTMLElement>(null)
  /** The browser took the last save, so what it holds is at least as new as this box. */
  const saved = useRef(true)
  const put = (next: typeof draft) => { setDraft(next); saved.current = saveReplyDraft(card, next) }
  const show = (open: boolean) => {
    // Another tab may have typed on this card since, or cleared it: only whether the box is open changes here.
    const { text } = saved.current ? replyDraft(card) : draft
    // In the press itself: a phone brings its keyboard up only for a focus made in the touch.
    flushSync(() => put({ text, open }))
    ;(open ? box.current : toggle.current)?.focus({ preventScroll: true })
  }
  useEscapeLayer(front && draft.open, e => {
    if (e.isComposing || e.keyCode === 229) return 'yield'
    show(false)
  }, ESCAPE_PRIORITY.composer + 1)
  return { ...draft, box, toggle, type: text => put({ ...draft, text }), show }
}

export function CardReply({ reply, id, onSend }: { reply: CardReplyState; id: string; onSend: () => void }) {
  const reduced = useReducedMotion()
  // The card grows and shrinks for it as it opens and closes itself.
  const { ms, ease } = (useIsMobile() ? phonePace : computerPace)(reply.open)
  return (
    <AnimatePresence initial={false}>
      {reply.open && (
        <motion.div
          key="reply"
          id={id}
          className="shrink-0 overflow-hidden"
          // The gap over it opens and closes with it.
          initial={{ height: 0, opacity: 0, marginTop: -8 }}
          animate={{ height: 'auto', opacity: 1, marginTop: 0 }}
          exit={{ height: 0, opacity: 0, marginTop: -8 }}
          transition={{ duration: reduced ? 0 : ms / 1000, ease }}
        >
          <ReplyBox reply={reply} onSend={onSend} />
        </motion.div>
      )}
    </AnimatePresence>
  )
}

function ReplyBox({ reply, onSend }: { reply: CardReplyState; onSend: () => void }) {
  const { t } = useTranslation()
  const ime = useImeGuard()
  const sendMode = useComposerSendMode()
  useAutoGrowTextarea(reply.box, reply.text, REPLY_MAX_H)
  return (
    <textarea
      ref={reply.box}
      rows={2}
      value={reply.text}
      data-card-reply=""
      aria-label={t('decisionCards.type_reply')}
      placeholder={t('decisionCards.typed_placeholder')}
      // 16px under a finger: a phone zooms the page for anything smaller.
      className="block w-full resize-none rounded-md border border-border-strong bg-bg-elevated px-3 py-2 text-[14px] pointer-coarse:text-[16px] leading-[1.4] text-text placeholder:text-muted outline-hidden overscroll-contain focus:border-accent"
      onChange={e => reply.type(e.target.value)}
      {...ime.bindComposition<HTMLTextAreaElement>()}
      onKeyDown={e => {
        if (e.key !== 'Enter' || e.shiftKey) return
        const chord = e.metaKey || e.ctrlKey
        if (chord ? sendMode === 'enter-ctrl-newline' : sendMode === 'ctrl-enter') {
          // The browser starts a new line at Return alone, not at Ctrl or Cmd with it.
          if (!chord || !ime.claimEnter(e)) return
          const el = e.currentTarget, at = el.selectionStart
          flushSync(() => reply.type(`${el.value.slice(0, at)}\n${el.value.slice(el.selectionEnd)}`))
          el.setSelectionRange(at + 1, at + 1)
          return
        }
        // A key still held from the press that opened the box is no second press.
        if (ime.claimEnter(e) && !e.repeat) onSend()
      }}
    />
  )
}
