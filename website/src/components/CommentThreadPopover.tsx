import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Loader2, X } from 'lucide-react'
import type { ArtifactComment } from '../types'
import { CommentDraftReportProvider, CommentRow, useCommentWrite, type CommentWrite } from './CommentsSidebar'
import { useImeGuard } from '../hooks/useImeGuard'
import { ESCAPE_PRIORITY } from '../hooks/useEscapeLayer'
import { useEscapeLayerAfterHandlers } from '../hooks/useEscapeLayerAfterHandlers'
import { useAutoGrowTextarea } from '../hooks/useAutoGrowTextarea'
import { codeAnchorElement, onCodeAnchorsChange } from './codeComments'
import { CommentVoiceButton } from './CommentVoiceButton'
import ErrorNotice from './ErrorNotice'
import { spliceDictationText } from '../lib/dictationText'

import { i18nT } from '../i18n/t'
import { SUBMIT_COMMENTS_PRESS_EVENT } from './submitCommentsShortcut'
import { isMacPlatform } from '../hooks/useKeyboardShortcuts'
/**
 * Floating thread popover (document-comment style): clicking a gutter bubble / highlight in
 * the doc opens this card right at the anchor, showing the whole conversation
 * (root + replies) with an inline reply box + actions — far more room than the
 * narrow sidebar. The sidebar stays as the chronological feed; this is the
 * positional, in-context view.
 *
 * Positioning: `position: fixed` at the anchor. For markdown the anchor is found
 * live in the DOM via `[data-mc-cid]`; for HTML/widgets the iframe posts a
 * viewport rect (the parent can't read inside the sandbox). Re-anchors on
 * scroll/resize so it tracks the text.
 */

const CARD_W = 360
const GAP = 8
/** Effective card width: the fixed 360px card shrinks on viewports too narrow
 * to hold it (e.g. 320px phones), so the close/reply controls stay reachable
 * for BOTH prose and code threads — the popover is shared by both surfaces. */
const cardW = (vw: number) => Math.min(CARD_W, vw - GAP * 2)

/** A prose thread's light-DOM highlight, else a code thread's chip (or the
 *  code block that owns it): both are read live, so the card follows them. */
const anchorElement = (rootId: string): HTMLElement | null =>
  (document.querySelector(`[data-mc-cid="${CSS.escape(rootId)}"]`) as HTMLElement | null) ?? codeAnchorElement(rootId)

/** Whether a modal outside `card` is open over the page. */
const modalOpenOutside = (card: Element | null): boolean => Array.from(
  document.querySelectorAll('[role="dialog"][aria-modal="true"], [role="alertdialog"]'),
).some(el => !card?.contains(el))

interface Props {
  comments: ArtifactComment[]
  rootId: string
  /** Viewport rect of the anchor (HTML/iframe path). Markdown omits it and the
   *  popover finds the anchor element via data-mc-cid. */
  rect?: { x: number; y: number; w: number; h: number }
  hideResolve?: boolean
  onClose: () => void
  onReply: (parentId: string, text: string) => CommentWrite
  onResolve: (id: string) => void
  onMarkReview: (id: string) => void
  onReopen: (id: string) => void
  onDelete: (id: string) => void
  onEditComment?: (id: string, text: string) => CommentWrite
  /** Whether the reply box or an in-place edit holds unsent text, so a host
   *  that is about to navigate away can ask before the popover unmounts. */
  onDraftDirtyChange?: (dirty: boolean) => void
}

export function CommentThreadPopover({
  comments, rootId, rect, hideResolve, onClose, onReply, onResolve, onMarkReview, onReopen, onDelete, onEditComment,
  onDraftDirtyChange,
}: Props) {
  const cardRef = useRef<HTMLDivElement>(null)
  const composerRef = useRef<HTMLTextAreaElement>(null)
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null)
  const { pending: replyPending, run: runReply } = useCommentWrite()
  const [reply, setReply] = useState('')
  const [editingId, setEditingId] = useState<string | null>(null)
  const [voiceError, setVoiceError] = useState<string | null>(null)
  // A notice about another thread's dictation does not belong here.
  const [errorRoot, setErrorRoot] = useState(rootId)
  if (errorRoot !== rootId) { setErrorRoot(rootId); setVoiceError(null) }
  const ime = useImeGuard()
  useAutoGrowTextarea(composerRef, reply, 160)

  // The reply box here plus any in-place edit box a row reports.
  const dirtyBoxesRef = useRef(new Set<string>())
  const [editDirty, setEditDirty] = useState(false)
  const reportDraft = useCallback((id: string, dirty: boolean) => {
    const boxes = dirtyBoxesRef.current
    if (dirty) boxes.add(id)
    else boxes.delete(id)
    setEditDirty(boxes.size > 0)
  }, [])
  const draftDirty = reply.trim() !== '' || editDirty
  const draftDirtyRef = useRef(draftDirty)
  draftDirtyRef.current = draftDirty
  useEffect(() => { onDraftDirtyChange?.(draftDirty) }, [draftDirty, onDraftDirtyChange])
  useEffect(() => () => onDraftDirtyChange?.(false), [onDraftDirtyChange])

  const root = comments.find(c => c.id === rootId)
  const replies = comments
    .filter(c => c.parent_id === rootId)
    .sort((a, b) => (a.created_at < b.created_at ? -1 : a.created_at > b.created_at ? 1 : 0))

  const reposition = useCallback(() => {
    const vw = window.innerWidth
    const vh = window.innerHeight
    const cardH = cardRef.current?.offsetHeight ?? 320
    let aTop: number, aBottom: number, aLeft: number
    if (rect) {
      aTop = rect.y; aBottom = rect.y + rect.h; aLeft = rect.x
    } else {
      const el = anchorElement(rootId)
      if (!el) { setPos({ top: Math.max(GAP, (vh - cardH) / 2), left: Math.max(GAP, vw - cardW(vw) - 24) }); return }
      const r = el.getBoundingClientRect()
      aTop = r.top; aBottom = r.bottom; aLeft = r.left
    }
    let top = aBottom + GAP
    if (top + cardH > vh - GAP) {
      const above = aTop - cardH - GAP
      top = above >= GAP ? above : Math.max(GAP, vh - cardH - GAP)
    }
    const left = Math.min(Math.max(GAP, aLeft), Math.max(GAP, vw - cardW(vw) - GAP))
    setPos({ top, left })
  }, [rect, rootId])

  // A voice notice changes the card height without moving its anchor.
  useLayoutEffect(() => { reposition() }, [voiceError, reposition])

  useLayoutEffect(() => {
    // Bring the markdown anchor into view before positioning.
    if (!rect) {
      const el = anchorElement(rootId)
      el?.scrollIntoView({ block: 'center', behavior: 'smooth' })
    }
    reposition()
    const onMove = () => reposition()
    window.addEventListener('scroll', onMove, true)
    window.addEventListener('resize', onMove)
    const offAnchors = rect ? undefined : onCodeAnchorsChange(onMove)
    return () => {
      window.removeEventListener('scroll', onMove, true)
      window.removeEventListener('resize', onMove)
      offAnchors?.()
    }
  }, [rootId, rect, reposition])

  // Close on Esc / outside click (but not when clicking another bubble/anchor or
  // the iframe — those switch threads and re-open cleanly — nor inside a menu or
  // dialog layered over the page, such as the prompt that asks whether to
  // discard this popover's unsent reply: answering it must not drop the reply).
  // While a modal is open over the page the popover stays put on every input:
  // the modal's Escape and its backdrop click answer the modal, not the
  // popover. An Escape that closes a menu belongs to the menu. A press on the
  // toolbar's More trigger keeps the popover too, so the draft guard behind
  // Send to a session still sees the reply and can ask about it.
  const modalOpen = () => modalOpenOutside(cardRef.current)
  // Escape answers through the Escape stack (issue #25202), after the key
  // handlers on the press's way, as when it listened on document bubble: an
  // in-place edit box cancels its edit on Escape and claims the press, and
  // the popover then stays open. It ranks just under the chat composer's
  // layer, as when the composer's capture listener ran first: a press the
  // composer owns (cancelling an optimize) is the composer's. Every flyout,
  // sheet, menu and dialog answers first, the artifact panel's full-screen
  // preview included; the docked panel answers after it. A menu, a modal and
  // the IME (an Escape that cancels a candidate list in the reply box) are
  // left the press.
  useEscapeLayerAfterHandlers(true, e => {
    if (e.isComposing) return 'yield'
    const t = e.target as Element | null
    return t?.closest?.('[role="menu"]') || modalOpen() ? 'yield' : 'act'
  }, () => onClose(), { priority: ESCAPE_PRIORITY.composer - 1 })
  useEffect(() => {
    const onDown = (e: MouseEvent) => {
      if (modalOpen()) return
      const t = e.target as Element | null
      if (cardRef.current?.contains(t as Node)) return
      if (t?.closest?.('.mc-cmt-bubble, .mc-cmt-rect, iframe, [role="menu"], [role="dialog"], [role="alertdialog"], [data-ui-location="artifacts.detail.more"]')) return
      // A code-block thread chip is the code twin of `.mc-cmt-bubble`, but it
      // lives in Pierre's shadow DOM, where `e.target` is retargeted to the
      // host and `closest` cannot see it: read the composed path instead, so a
      // chip click switches threads like a bubble click does, not a close.
      if (e.composedPath?.().some(n => n instanceof Element && n.hasAttribute('data-mc-code-chip'))) return
      // A press that starts a close through the host's draft guard (a tab or
      // panel ×, a tab's middle-click or its close menu, the artifact panel's
      // Full screen) leaves the card to that guard, so the guard can ask about
      // an unsent reply before it goes.
      // The close menu opens on a secondary press, or Control with the primary
      // button on a Mac, anywhere on the tab's menu trigger (its separator
      // included). A plain primary press on a tab switches tabs and closes the card.
      const menuPress = e.button !== 0 || (e.ctrlKey && isMacPlatform())
      if (t?.closest?.('[data-guarded-close]') || (menuPress && t?.closest?.('[role="tab"], [data-tab-menu-trigger]'))) return
      onClose()
    }
    // The submit chord has no pointer to land outside the card: a card with
    // nothing typed closes for it as for a press on the submit button. One
    // holding an unsent reply or edit stays, as a typed comment box does.
    const onSubmitPress = () => { if (!modalOpen() && !draftDirtyRef.current) onClose() }
    document.addEventListener('mousedown', onDown, true)
    document.addEventListener(SUBMIT_COMMENTS_PRESS_EVENT, onSubmitPress)
    return () => {
      document.removeEventListener('mousedown', onDown, true)
      document.removeEventListener(SUBMIT_COMMENTS_PRESS_EVENT, onSubmitPress)
    }
  }, [onClose])

  useEffect(() => { composerRef.current?.focus() }, [rootId])

  if (!root) return null
  const count = 1 + replies.length
  const submit = () => { const t = reply.trim(); if (!t) return; runReply(() => onReply(rootId, t), () => setReply(prev => (prev.trim() === t ? '' : prev))) }

  return (
    <CommentDraftReportProvider value={reportDraft}>
      <div
        ref={cardRef}
        className="fixed z-[1000] w-[360px] max-w-[calc(100vw-16px)] max-h-[70vh] flex flex-col rounded-xl border-2 border-border-strong bg-bg-elevated shadow-2xl ring-1 ring-accent/30 overflow-hidden"
        style={{ top: pos?.top ?? -9999, left: pos?.left ?? -9999 }}
        role="dialog"
        data-escape-owner=""
        aria-label={i18nT('components.commentThreadPopover.comment_thread')}
      >
        <div className="flex items-center gap-2 px-3 py-2 border-b border-border bg-bg-elevated shrink-0">
          <span className="text-[13px] font-semibold text-text">{i18nT('components.commentThreadPopover.comment', { count: count })}</span>
          <button
            type="button"
            onClick={onClose}
            className="ml-auto p-1 rounded text-muted hover:text-text bg-transparent border-none cursor-pointer transition-colors"
            aria-label={i18nT('components.commentThreadPopover.close')}
          ><X size={14} /></button>
        </div>
        <div className="flex-1 min-h-0 overflow-y-auto px-3 py-2 space-y-2">
          <CommentRow
            comment={root}
            isReply={false}
            active
            hideResolve={hideResolve}
            onReply={() => composerRef.current?.focus()}
            onResolve={c => { onResolve(c.id); onClose() }}
            onMarkReview={c => onMarkReview(c.id)}
            onReopen={c => onReopen(c.id)}
            onDelete={c => { onDelete(c.id); onClose() }}
            editing={editingId === root.id}
            onEdit={onEditComment ? c => setEditingId(c.id) : undefined}
            onEditSubmit={onEditComment ? text => onEditComment(root.id, text) : undefined}
            onEditCancel={() => setEditingId(null)}
          />
          {replies.map(r => (
            <CommentRow
              key={r.id}
              comment={r}
              isReply
              hideResolve={hideResolve}
              onReply={() => composerRef.current?.focus()}
              onResolve={() => {}}
              onMarkReview={() => {}}
              onDelete={c => onDelete(c.id)}
              editing={editingId === r.id}
              onEdit={onEditComment ? c => setEditingId(c.id) : undefined}
              onEditSubmit={onEditComment ? text => onEditComment(r.id, text) : undefined}
              onEditCancel={() => setEditingId(null)}
            />
          ))}
        </div>
        <div className="border-t border-border p-2 shrink-0">
          {/* No hand-off: the reply draft here is unsaved, and the agent
              hand-off navigates to the chat, which would discard it. Pressing
              the mic again is the retry. */}
          {voiceError && (
            <ErrorNotice variant="inline" className="mb-1" message={voiceError} onDismiss={() => setVoiceError(null)} />
          )}
          <textarea
            data-comment-box
            ref={composerRef}
            value={reply}
            readOnly={replyPending}
            aria-busy={replyPending}
            rows={2}
            placeholder={i18nT('components.commentThreadPopover.reply')}
            aria-label={i18nT('components.commentThreadPopover.reply_2')}
            onChange={e => setReply(e.target.value)}
            {...ime.bindComposition()}
            onKeyDown={e => {
              // The emptiness test stays OUTSIDE the claim: on a blank box this Enter is
              // not a submit at all, and taking it would cost the newline it means there.
              if (e.key === 'Enter' && !e.shiftKey && reply.trim()) { if (ime.claimEnter(e)) submit() }
            }}
            className="w-full bg-bg-elevated border border-border rounded-md px-2 py-1.5 text-text text-[13px] font-body outline-hidden resize-none focus-ring leading-[18px]"
          />
          <div className="flex items-center justify-end gap-1 mt-1">
            {/* Keyed by thread: a dictation never lands in another thread's reply. */}
            <CommentVoiceButton
              key={rootId}
              disabled={replyPending}
              onError={setVoiceError}
              onText={t => { setReply(prev => spliceDictationText(prev, t.trim(), null).value); composerRef.current?.focus() }}
            />
            <button
              type="button"
              disabled={!reply.trim() || replyPending}
              aria-busy={replyPending || undefined}
              onClick={submit}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded text-[12px] font-medium border border-accent text-accent-fg bg-accent cursor-pointer hover:bg-accent-hover disabled:cursor-default ${replyPending ? '' : 'disabled:opacity-40'}`}
            >
              {replyPending && <Loader2 size={12} className="animate-spin motion-reduce:animate-none" aria-hidden="true" />}
              {i18nT('components.commentThreadPopover.reply_2')}
            </button>
          </div>
        </div>
      </div>
    </CommentDraftReportProvider>
  )
}
