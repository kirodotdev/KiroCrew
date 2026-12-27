import { useState, useRef, useEffect, useCallback, useId } from 'react'
import { ChevronDown, ChevronRight, MessageSquare, MessageSquarePlus, X, Pencil, Check, Send } from 'lucide-react'
import { Btn, SendBtn } from './ui'
import TruncatedText from './TruncatedText'
import FolderBody from './FolderBody'
import { offlineProps } from '../utils/offline'
import { useImeGuard } from '../hooks/useImeGuard'
import { useSubmitCommentsChord } from './submitCommentsShortcut'

import { i18nT } from '../i18n/t'
import { fmtNumber } from '../i18n/format'
import { shortImageLabel } from '../utils/imageComments'
import { sliceCodePoints } from '../utils/codePoints'
export interface InlineComment {
  id: string
  /** Anchor text from the document (prefix for matching). */
  anchor: string
  /** User's comment text. */
  text: string
  /** 1-based line number where the anchor starts in the source content, if resolved. */
  line?: number
  /** 1-based column of the first char of the anchor on its source line. */
  column?: number
  /** Character offset of the anchor in the rendered text (textContent space). Used to disambiguate repeated occurrences of the same anchor text. */
  startOffset?: number
  /** The anchor as it reads in the rendered text (`Range.toString()`, the space
   *  `startOffset` counts in), used only to find it there. It differs from
   *  `anchor` when the selection crosses table cells, rows or blocks: the
   *  browser's selection text puts a tab or newline between them, the rendered
   *  text has none. Absent when the two are the same or it was never measured. */
  renderedQuote?: string
  /** The anchor was selected inside a code block, whose text is not in that space: no offset exists and the first match elsewhere would be the wrong passage. */
  inCode?: boolean
  /** For an `inCode` anchor: its block, source line and column, packed by `codePassagePosition`. Absent when it could not be packed. */
  codePosition?: number
  /** In a markdown preview: whether the selection was in the frontmatter (true:
   *  the strip, or the block shown as plain text) or the body (false), so the
   *  restore searches that part only. Absent when the file had no frontmatter,
   *  the selection spanned both, or the comment predates it. */
  inFrontmatter?: boolean
  /** For a body comment: where the body began in the preview's text when the
   *  comment was saved (the strip's length, the plain block's, or 0 with no
   *  frontmatter), which `startOffset` counts before the body. Absent when unknown. */
  bodyStart?: number
  /** For a comment made inside one field of the frontmatter strip: that field's
   *  top-level key, and which copy of the quote in the field's text (key and
   *  value) it is, counted from 0. The restore looks only in that field. */
  frontmatterKey?: string
  frontmatterIndex?: number
  /** Set when the comment is on a box drawn over an image rather than on text.
   *  `line`/`column` then locate the image in the source and `anchor` carries
   *  its alt text, so code that reads only `anchor` still has a label. */
  image?: InlineCommentImage
}

/** The box on an image a comment is about, as fractions (0..1) of the rendered
 *  image: `x`/`y` its top-left corner, `w`/`h` its size. Independent of display
 *  size and pixel density. */
export interface InlineCommentImage {
  /** The image destination exactly as written in the markdown, e.g. `states/a.png`. */
  src: string
  /** The file the preview resolved `src` to and loaded, decoded, which the
   *  agent payload names. Absent when the preview had no file for it. */
  path?: string
  x: number
  y: number
  w: number
  h: number
  /** Which use of the file the box was drawn on: the `nth` (0-based) of `uses`
   *  images with the same `src`, in document order. Lets a box on one of two
   *  uses of a file find the same use again after an edit moves both. */
  nth?: number
  uses?: number
}

/** Unfinished inline edits of pending comments, by `<list draft key>#<comment
 *  id>`: in memory for this page's lifetime only, like `extraPromptDrafts`.
 *  An edit is kept while its row is open and dropped when it is saved,
 *  cancelled or its comment removed. */
const rowEditDrafts = new Map<string, string>()

/** Whether a pending comment of the list kept under `draftKey` has an inline
 *  edit open: text that lives in this page's memory only, so closing the
 *  window loses it. Read-only. */
export function hasRowEditDraft(draftKey: string | undefined): boolean {
  if (draftKey === undefined) return false
  for (const key of rowEditDrafts.keys()) if (key.startsWith(`${draftKey}#`)) return true
  return false
}

/** Single comment row with inline edit support. */
function CommentRow({ comment, number, onEdit, onRemove, onEditingChange, draftKey }: {
  comment: InlineComment; number: number; onEdit: (id: string, text: string) => void; onRemove: (id: string) => void
  onEditingChange?: (id: string, editing: boolean) => void
  /** Keeps an open edit across an unmount; see `rowEditDrafts`. */
  draftKey?: string
}) {
  const editKey = draftKey !== undefined ? `${draftKey}#${comment.id}` : undefined
  const keptEdit = editKey !== undefined ? rowEditDrafts.get(editKey) : undefined
  const [editing, setEditing] = useState(keptEdit !== undefined)
  const [draft, setDraft] = useState(keptEdit ?? comment.text)
  const inputRef = useRef<HTMLInputElement>(null)
  const cancelledRef = useRef(false)
  const committedRef = useRef(false)
  const ime = useImeGuard()
  // Dropped here, not only when `editing` turns false: a save that lands as
  // the row unmounts never re-runs the effect below.
  const dropEdit = useCallback(() => { if (editKey !== undefined) rowEditDrafts.delete(editKey) }, [editKey])
  useEffect(() => {
    if (editKey !== undefined && editing) rowEditDrafts.set(editKey, draft)
  }, [editKey, editing, draft])

  const commitEdit = useCallback(() => {
    if (cancelledRef.current) { cancelledRef.current = false; return }
    if (committedRef.current) return
    const trimmed = draft.trim()
    if (trimmed && trimmed !== comment.text) onEdit(comment.id, trimmed)
    committedRef.current = true
    dropEdit()
    setEditing(false)
  }, [draft, comment.id, comment.text, onEdit, dropEdit])

  const preventBlur = useCallback((e: React.MouseEvent) => e.preventDefault(), [])

  useEffect(() => { if (editing) { committedRef.current = false; inputRef.current?.focus() } }, [editing])
  // Let the owner know a row holds typed text that is not saved yet, so a
  // late send delivery does not remove the row out from under the edit.
  useEffect(() => {
    if (!editing || !onEditingChange) return
    onEditingChange(comment.id, true)
    return () => onEditingChange(comment.id, false)
  }, [editing, comment.id, onEditingChange])

  return (
    <div data-comment-id={comment.id} className="flex items-start gap-2 text-[13px] bg-bg-elevated rounded-md px-2.5 py-1.5">
      <span className="text-muted shrink-0"><MessageSquare className="lucide-inline" /></span>
      <div className="flex-1 min-w-0">
        {comment.image ? (
          <TruncatedText full={comment.image.src} className="block text-muted text-[11px] font-mono">{i18nT('components.commentOverlay.image_anchor', { number: fmtNumber(number), label: shortImageLabel(comment.anchor) })}</TruncatedText>
        ) : (
          <TruncatedText full={`"${comment.anchor}"`} className="block text-muted text-[11px] font-mono" />
        )}
        {editing ? (
          <input ref={inputRef} value={draft} onChange={e => setDraft(e.target.value)}
            aria-label={i18nT('components.commentsSidebar.edit_comment_2')}
            {...ime.bindComposition<HTMLInputElement>({ onBlur: commitEdit })}
            onKeyDown={e => {
              if (e.key === 'Enter' && draft.trim()) { if (ime.claimEnter(e)) commitEdit() }
              if (e.key === 'Escape') { ime.reset(); cancelledRef.current = true; dropEdit(); setDraft(comment.text); setEditing(false) }
            }}
            className="bg-bg border border-border rounded px-1.5 py-0.5 text-text text-[13px] w-full outline-hidden focus-ring" />
        ) : (
          <div
            role="button"
            tabIndex={0}
            className="text-text cursor-pointer"
            onClick={() => { setDraft(comment.text); setEditing(true) }}
            onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setDraft(comment.text); setEditing(true) } }}
          >{comment.text}</div>
        )}
      </div>
      {editing ? (
        <button aria-label={i18nT('components.commentOverlay.save')} onMouseDown={preventBlur} className="text-ok hover:text-ok text-[12px] shrink-0 cursor-pointer bg-transparent border-none" onClick={commitEdit}><Check className="lucide-inline" /></button>
      ) : (
        <button aria-label={i18nT('components.commentOverlay.edit')} className="text-muted hover:text-accent text-[12px] shrink-0 cursor-pointer bg-transparent border-none" onClick={() => { setDraft(comment.text); setEditing(true) }}><Pencil className="lucide-inline" /></button>
      )}
      <button aria-label={i18nT('components.commentOverlay.remove')} onMouseDown={preventBlur} className="text-muted hover:text-danger text-[12px] shrink-0 cursor-pointer bg-transparent border-none" onClick={() => { dropEdit(); onRemove(comment.id) }}><X className="lucide-inline" /></button>
    </div>
  )
}

/** Pending comments list with batch submit.
 *  When `enableExtraPrompt` is set, an "Add overall instruction" toggle appears in the
 *  header. The optional free-form textarea is hidden by default and only
 *  revealed when the user clicks that toggle, so the default view stays a
 *  single (comment) input box rather than two competing inputs. Its value is
 *  passed to `onSubmitAll` alongside the comments only when it was opened, and
 *  it collapses again after submit. A send the host refuses, or that is not
 *  delivered, hands the instruction back. */
/** Unsent "Add instruction" text per document, in memory for this page's
 *  lifetime only: never persisted to storage or sent anywhere. The key names
 *  the chat as well as the document (see `MarkdownPanel`), so one chat's draft
 *  never shows in another. */
const extraPromptDrafts = new Map<string, {
  text: string
  open: boolean
  /** Set on an instruction handed back after a send that did not go out: the
   *  comments of that send. It belongs to them, and goes when they are gone. */
  sent?: ReadonlySet<string>
}>()

/** How often a document's instruction box was opened or closed, in any list
 *  showing it. A send closes the box, so a toggle after it means the user has
 *  taken the instruction up again. Keyed like `extraPromptDrafts`; a list
 *  with no key shares with nobody. */
const instructionToggles = new Map<string, number>()
/** The documents whose pending list the user folded to its header row, keyed
 *  like `extraPromptDrafts`: in memory for this page's lifetime only. A list
 *  with no key starts open and remembers nothing. */
const foldedLists = new Set<string>()
/** Dispatched (bubbling) on a pending comment row to open its list when it is
 *  folded: a click on the comment's highlight or image box shows the row. */
export const REVEAL_COMMENT_ROW_EVENT = 'kirocrew:reveal-comment-row'
/** The lists on screen for a document, each ready to take back an instruction
 *  that was not sent. A send can outlive the list that started it (the panel
 *  goes full screen and mounts another), so it hands back by document. */
const instructionTakers = new Map<string, Set<(note: string, sent: ReadonlySet<string>) => void>>()

/** Hands `note` back to the document's list after a send that did not go
 *  out, unless the user has toggled the box since `mark` (and so opened it
 *  again, typed or not). With no list on screen, a keyed draft waits for the
 *  next one. */
function handInstructionBack(key: string, kept: boolean, mark: number, note: string, sent: ReadonlySet<string>): void {
  if ((instructionToggles.get(key) ?? 0) !== mark) return
  // The instruction comes back to be read again, never into a folded list,
  // whether a list takes it now or a later one picks up the draft.
  foldedLists.delete(key)
  const takers = instructionTakers.get(key)
  if (takers?.size) for (const take of takers) take(note, sent)
  else if (kept) extraPromptDrafts.set(key, { text: note, open: true, sent })
}

/** The instruction-draft key for a document a side-panel tab shows: the tab's
 *  chat-scoped identity (slot + tab id) and the gateway-local path. No tab
 *  identity, no key: such a draft is not kept. */
export function instructionDraftKeyFor(tabKey: string | undefined, filePath: string): string | undefined {
  return tabKey ? `local:${tabKey}:${filePath}` : undefined
}

/** Whether an "Add instruction" text is kept under `draftKey`: typed into the
 *  open box, with comments to send it with. It lives in this page's memory
 *  only, so closing the window loses it. Read-only. */
export function hasInstructionDraft(draftKey: string | undefined): boolean {
  return draftKey !== undefined && (extraPromptDrafts.get(draftKey)?.text.trim() ?? '') !== ''
}

function CommentList({ comments, onEdit, onRemove, onSubmitAll, enableExtraPrompt, connected = true, connecting = false, submitting = false, onEditingChange, draftKey, shortcut = false }: {
  comments: InlineComment[]; onEdit: (id: string, text: string) => void; onRemove: (id: string) => void; onSubmitAll: (extraPrompt?: string) => void | boolean | Promise<void | boolean>; enableExtraPrompt?: boolean
  /** This list is the one on screen, so the Submit All chord is its to answer
   *  (`useSubmitCommentsChord`). Off for a list in a background tab, which
   *  the user cannot see. */
  shortcut?: boolean
  /** Keeps the typed instruction across an unmount (the panel withholding the
   *  tab for a moment, say), keyed by the document it belongs to. */
  draftKey?: string
  /** Told when a row opens or closes an inline edit (typed, not yet saved). */
  onEditingChange?: (id: string, editing: boolean) => void
  /** Gateway connection flag — mirrors ChatInput's Send gating so a batch
   *  submit can't fire (and clear pending comments) while the send path would
   *  silently refuse it. Defaults true for non-chat embeddings. */
  connected?: boolean
  /** With `connected` false: the page's first socket is still opening (`useGatewayConnecting()`). */
  connecting?: boolean
  submitting?: boolean
}) {
  const kept = draftKey !== undefined ? extraPromptDrafts.get(draftKey) : undefined
  const [extraPrompt, setExtraPrompt] = useState(kept?.text ?? '')
  const [showExtraPrompt, setShowExtraPrompt] = useState(kept?.open ?? false)
  // The comments a handed-back instruction was sent with, until the user edits
  // the instruction or sends it again.
  const [handedBackFor, setHandedBackFor] = useState<ReadonlySet<string> | null>(kept?.sent ?? null)
  // Folded to the header row (count, instruction toggle, Submit All). The rows
  // and the instruction box stay mounted in a closed `FolderBody`, so an open
  // edit and a typed instruction survive a fold, and Submit All still sends both.
  const [folded, setFolded] = useState(() => draftKey !== undefined && foldedLists.has(draftKey))
  // A tab body can stay mounted while its chat (and so `draftKey`) changes:
  // the fold then follows the panel now shown.
  const [foldKey, setFoldKey] = useState(draftKey)
  if (foldKey !== draftKey) {
    setFoldKey(draftKey)
    setFolded(draftKey !== undefined && foldedLists.has(draftKey))
  }
  const setFold = (next: boolean) => {
    setFolded(next)
    if (draftKey === undefined) return
    if (next) foldedLists.add(draftKey)
    else foldedLists.delete(draftKey)
  }
  const bodyId = useId()
  // Kept only while the box is open with text and comments to send it with:
  // closing the box or removing every comment is a discard, and Submit All
  // empties it.
  const keep = showExtraPrompt && extraPrompt !== '' && comments.length > 0
  useEffect(() => {
    if (draftKey === undefined) return
    if (keep) extraPromptDrafts.set(draftKey, { text: extraPrompt, open: true, ...(handedBackFor ? { sent: handedBackFor } : {}) })
    else extraPromptDrafts.delete(draftKey)
  }, [draftKey, keep, extraPrompt, handedBackFor])
  // An edit kept for a comment that is no longer pending (sent, or removed
  // while the list was away) has nothing to return to.
  const pendingIds = comments.map(c => c.id).join('\n')
  useEffect(() => {
    if (draftKey === undefined) return
    const live = new Set(pendingIds === '' ? [] : pendingIds.split('\n'))
    for (const key of rowEditDrafts.keys()) {
      if (key.startsWith(`${draftKey}#`) && !live.has(key.slice(draftKey.length + 1))) rowEditDrafts.delete(key)
    }
  }, [draftKey, pendingIds])
  const extraPromptRef = useRef<HTMLTextAreaElement>(null)
  // Focus the textarea when the toggle reveals it. A handed-back instruction
  // opens without taking the focus, so Enter on Submit All still retries.
  const handedBack = useRef(false)
  useEffect(() => {
    if (!showExtraPrompt) return
    if (handedBack.current) handedBack.current = false
    else extraPromptRef.current?.focus()
  }, [showExtraPrompt])
  const ownKey = useId()
  const shareKey = draftKey ?? ownKey
  const countToggle = () => { instructionToggles.set(shareKey, (instructionToggles.get(shareKey) ?? 0) + 1) }
  useEffect(() => {
    const take = (note: string, sent: ReadonlySet<string>) => {
      handedBack.current = true
      setExtraPrompt(note)
      setShowExtraPrompt(true)
      setHandedBackFor(sent)
      // Shown, not left under a fold (`handInstructionBack` forgets the fold).
      setFolded(false)
    }
    const takers = instructionTakers.get(shareKey) ?? new Set()
    instructionTakers.set(shareKey, takers.add(take))
    return () => {
      takers.delete(take)
      if (takers.size === 0) instructionTakers.delete(shareKey)
      if (shareKey === ownKey) instructionToggles.delete(shareKey)
    }
  }, [shareKey, ownKey])
  // A handed-back instruction goes with the last comment it was sent with.
  useEffect(() => {
    if (!handedBackFor || pendingIds.split('\n').some(id => handedBackFor.has(id))) return
    setExtraPrompt('')
    setShowExtraPrompt(false)
    setHandedBackFor(null)
  }, [handedBackFor, pendingIds])
  const submit = () => {
    const note = enableExtraPrompt && showExtraPrompt ? extraPrompt : undefined
    setExtraPrompt('')
    setShowExtraPrompt(false)
    setHandedBackFor(null)
    let verdict: void | boolean | Promise<void | boolean>
    try { verdict = onSubmitAll(note) } catch { verdict = false }
    if (!note) return
    const mark = instructionToggles.get(shareKey) ?? 0
    const sent = new Set(comments.map(c => c.id))
    void Promise.resolve(verdict).catch(() => false).then(delivered => {
      if (delivered === false) handInstructionBack(shareKey, draftKey !== undefined, mark, note, sent)
    })
  }
  // The chord presses the button itself, so it sends what a click sends (the
  // open instruction included) and a button that is off refuses it the same way.
  const listRef = useRef<HTMLDivElement>(null)
  const hasComments = comments.length > 0
  useEffect(() => {
    const root = listRef.current
    if (!root) return
    const reveal = () => {
      setFolded(false)
      if (draftKey !== undefined) foldedLists.delete(draftKey)
    }
    root.addEventListener(REVEAL_COMMENT_ROW_EVENT, reveal)
    return () => root.removeEventListener(REVEAL_COMMENT_ROW_EVENT, reveal)
  }, [draftKey, hasComments])
  const submitRef = useRef<HTMLButtonElement>(null)
  const chord = useSubmitCommentsChord(shortcut && comments.length > 0, { root: listRef, submit: submitRef, instruction: extraPromptRef }, connected && !submitting)
  if (comments.length === 0) return null
  return (
    <div ref={listRef} className="border-t border-border bg-chrome px-3 py-2">
      <div className="flex items-center justify-between">
        {/* The hint is a line of its own under the count and the toggle. `w-0
            min-w-full` keeps it out of the row's width, so it cannot wrap the
            controls in a language where it is the longest text here. */}
        <div className="flex flex-col min-w-0">
        <div className="flex items-center gap-2">
          {/* The count is the fold toggle: its name is the count, its state
              `aria-expanded`. The text sits directly in the button. */}
          <Btn
            type="button"
            aria-expanded={!folded}
            aria-controls={bodyId}
            onClick={() => setFold(!folded)}
            className="gap-1 p-0 border-none rounded-sm font-semibold hover:bg-transparent hover:text-accent focus-ring"
          >{folded ? <ChevronRight size={13} aria-hidden="true" className="shrink-0" /> : <ChevronDown size={13} aria-hidden="true" className="shrink-0" />}{i18nT('components.commentOverlay.comments_pending', { count: comments.length })}</Btn>
          {enableExtraPrompt && (
            <button
              type="button"
              aria-label={i18nT('components.commentOverlay.toggle_additional_prompt')}
              title={i18nT('components.commentOverlay.overall_instruction_hint')}
              aria-pressed={showExtraPrompt}
              onClick={() => { handedBack.current = false; countToggle(); if (!showExtraPrompt) setFold(false); setShowExtraPrompt(v => !v) }}
              className={`flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[11px] font-medium border cursor-pointer transition-all ${showExtraPrompt ? 'border-accent text-accent bg-accent-subtle' : 'border-border text-muted hover:text-text hover:border-border-strong'}`}
            ><MessageSquarePlus className="lucide-inline" /> {i18nT('components.commentOverlay.add_instruction')}</button>
          )}
        </div>
        {chord.hint && <span className="w-0 min-w-full truncate text-[11px] leading-[14px] text-muted">{chord.hint}</span>}
        </div>
        {/* `aria-disabled` after the offline props: online they report it false, which would hide the busy state. */}
        <SendBtn ref={submitRef} disabled={!connected} busy={submitting} aria-keyshortcuts={chord.ariaKeyshortcuts} {...offlineProps(connected, i18nT('utils.offline.submit_comments'), i18nT('components.commentOverlay.submit_all'), connecting)} aria-disabled={!connected || submitting} onClick={submit}>{i18nT('components.commentOverlay.submit_all')} <Send className="lucide-inline" /></SendBtn>
      </div>
      {/* `FolderBody` animates the fold; with reduced motion asked for it
          snaps (the class beats its inline transition). */}
      <div id={bodyId} className="motion-reduce:*:transition-none!">
      <FolderBody open={!folded} padding="0">
      {/* The gap under the header is inside the fold, so it closes with it. */}
      <div className="pt-2">
      <div className="space-y-1.5 max-h-[200px] overflow-y-auto">
        {comments.map((c, i) => <CommentRow key={c.id} comment={c} number={i + 1} onEdit={onEdit} onRemove={onRemove} onEditingChange={onEditingChange} draftKey={draftKey} />)}
      </div>
      {enableExtraPrompt && showExtraPrompt && (
        <textarea
          ref={extraPromptRef}
          aria-label={i18nT('components.commentOverlay.additional_prompt')}
          placeholder={i18nT('components.commentOverlay.optional_overall_feedback_or_an_extra_instructio')}
          value={extraPrompt}
          onChange={e => { setHandedBackFor(null); setExtraPrompt(e.target.value) }}
          rows={2}
          className="mt-2 w-full bg-bg-elevated border border-border rounded-md px-2.5 py-1.5 text-text text-[13px] font-body outline-hidden resize-none focus-ring leading-[18px]"
        />
      )}
      </div>
      </FolderBody>
      </div>
    </div>
  )
}

// The agent payload is model-facing text, so it lives behind the `.prompt.ts`
// boundary; re-exported here so its importers keep one import site.
export { formatCommentsMessage } from '../utils/commentsMessage.prompt'

/** Minimal shape of a durable artifact comment for chat-submission formatting.
 *  Projected from `ArtifactComment` so this formatter is independent of the
 *  full type and testable in isolation. */
export interface ArtifactCommentForChat {
  /** The comment text (durable comments store this in `body`). */
  body: string
  /** Anchor quote the comment was attached to, if any. */
  anchor?: { quote?: string } | null
  /** Whether the comment was authored by an agent. NEVER submitted to chat. */
  is_agent?: boolean
  /** Whether an app wrote the comment through the Crew API. NEVER submitted to
   *  chat: it is the app's text, and the message is sent as the user's. */
  from_app?: boolean
}

/** Format durable artifact comments into a structured USER message for the
 *  originating chat session. Mirrors the local-file `formatCommentsMessage`,
 *  including the hardened `esc()` (escapes `\`, `"`, `\n`, `\r`) so a comment
 *  body cannot inject a fake prompt block; keys each comment by its
 *  anchor quote rather than file line/col.
 *
 *  Agent-authored comments and comments an app wrote are filtered out
 *  structurally — the caller also gates the affordance, so this is defense in
 *  depth. */
export function formatArtifactCommentsMessage(
  slug: string,
  name: string,
  comments: ArtifactCommentForChat[],
  extraPrompt?: string,
): string {
  const esc = (s: string) => s.replace(/\\/g, '\\\\').replace(/"/g, '\\"').replace(/\n/g, '\\n').replace(/\r/g, '\\r')
  // The user's own comments only: never submit an agent's or an app's to chat.
  const human = comments.filter(c => !c.is_agent && !c.from_app)
  // esc() the header too: name/slug are interpolated into the
  // submitted message, so an unescaped `"`/newline here could inject a fake
  // prompt block just like a comment body could.
  const label = name ? `${esc(name)} (${esc(slug)})` : esc(slug)
  const lines = [`[Artifact feedback on ${label} — ${human.length} comment${human.length === 1 ? '' : 's'}]`]
  const instruction = extraPrompt?.trim()
  if (instruction) {
    lines.push(
      '',
      `>>> OVERALL INSTRUCTION (applies to all ${human.length} comment${human.length === 1 ? '' : 's'} below; read first):`,
      esc(instruction),
      '<<<',
    )
  }
  lines.push('')
  human.forEach((c, i) => {
    const quote = c.anchor?.quote ?? ''
    const trimmed = quote.length > 80 ? sliceCodePoints(quote, 0, 80) + '…' : quote
    const anchorPart = trimmed ? `"${esc(trimmed)}": ` : ''
    lines.push(`${i + 1}. ${anchorPart}"${esc(c.body)}"`)
  })
  if (instruction) lines.push('', `>>> REMINDER — overall instruction: ${esc(instruction)}`)
  return lines.join('\n')
}

export { CommentList }
export type { InlineComment as Comment }
