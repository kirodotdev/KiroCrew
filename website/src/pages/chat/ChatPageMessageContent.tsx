import { useEffect, useRef, useState } from 'react'
import type React from 'react'
import { BookOpen, Folder, Play } from 'lucide-react'

import { FILE_TILE_BOX, FileTileFace, TileLabel } from '../../components/chat-input/AttachmentTile'
import { fileTypeLabel } from '../../lib/fileTypeIcon'
import Clickable from '../../components/Clickable'
import ErrorNotice from '../../components/ErrorNotice'
import { revealOrOpen, useRevealFailure } from '../../components/FilePathMenu'
import MarkdownRenderer from '../../components/MarkdownRenderer'
import { LocalMedia, localMediaUrl, reservedImageClass, reservedImageStyle } from '../../components/markdown/ImgWithFallback'
import { getImageDims } from '../../utils/imageDims'
import { LiteralHtmlCtx, ReadOnlyCodeCtx } from '../../components/markdown/contexts'
import MessageErrorBoundary from '../../components/MessageErrorBoundary'
import PastedChip from '../../components/PastedChip'
import { i18nT } from '../../i18n/t'
import { Btn } from '../../components/ui'
import { fmtNumber } from '../../i18n/format'
import type { ChatMessage } from '../../types'
import {
  buildFileLabels,
  findUnreferencedAttachments,
  leadingMentionBoundary,
  MENTION_LINE_SUFFIX,
  mentionBoundary,
  mentionTokenRegex,
  parseDirs,
  parseFiles,
  resolveDirSegment,
  resolveFileSegment,
  restoreUnreferencedImages,
  splitLeadingImageBlock,
} from '../../utils/fileTokens'
import { findTokenRanges, recollapsePastes, type PasteBlock } from '../../utils/pasteTokens'
import { rowKnowledgeEnvelopeMark, stripKnowledgeEnvelope } from '../../utils/knowledgeEnvelope'
import { shownPath } from '../../utils/pathBasename'
import { mediaKindOf } from '../../utils/mediaExts'

/** Per-message identity key with row-id tie-break. `msgKey` alone is NOT
 *  unique — a coarse OS clock can stamp two rows appended in one tick with the
 *  same `ts` (see isRedeliveredMessage in transcript.ts under store/chat on
 *  why row identity is `meta.mid`, not a ts tuple). `mid` is stamped once per
 *  row and survives every delivery door (HTTP rebuild, WS broadcast, JSONL
 *  round trip), so the suffix is as reload-stable as the key it disambiguates.
 *  Rows without a `mid` (locally-minted streaming/optimistic bubbles) fall
 *  back to `msgKey` alone, which is exactly the uniqueness they had before. */
/** Row-identity builders live in chat-core (P5-e); re-exported here so the
 *  page, the store, and the tests keep their import path. */
export {
  msgIdentityKey,
  turnLeadKey,
  virtualKeyFor,
  uniqueRowKeys,
  stableAnchorIdFor,
  anchorAltIdFor,
} from '../../chat-core/transcript/rowKeys'

/** React key for a message row's INNER bubble (the virtualizer row key is
 *  virtualKeyFor). Prefer the optimistic client ts (stashed by the steer-echo
 *  reconcile, and stamped at birth on streaming/thinking messages) over the
 *  server ts, so a mid-stream ts overwrite never remounts the bubble.
 *
 *  Role-prefixed for cross-role uniqueness, EXCEPT that 'streaming' normalizes
 *  to 'assistant': finalization (`_done` / `_segment`) mutates the SAME logical
 *  message's role from streaming to assistant, and a role-sensitive key
 *  remounted the bubble at end-of-turn — destroying useSmoothStream's drain
 *  state, so the trailing unrevealed text (a standing ~LAG_SECS of it under the
 *  constant-latency controller) snapped into view instead of finishing its
 *  reveal. Exported for tests. */
export function messageRowKey(m: ChatMessage, i: number): string {
  const keyTs = (m.meta?.clientTs as string | undefined) || m.ts
  const role = m.role === 'streaming' ? 'assistant' : m.role
  return keyTs ? `${role}-${keyTs}` : `${role}-${i}`
}


/** Render user message content with file chips and image markdown. Handles:
 *  - Fresh messages: meta.files present, displayTxt has @relative/path tokens
 *  - Replayed history: no meta.files, content has [attached_file N] /full/path
 *  - Mixed content: images + file attachments in the same message */
export function KnowledgeBubbleChip({ knowledge }: { knowledge: { items: number; tokens: number; titles: string[]; content?: { title: string; text: string }[] } }) {
  const [expanded, setExpanded] = useState(false)
  return (
    <span className="block mb-1">
      <button
        type="button"
        onClick={() => setExpanded(v => !v)}
        className="inline-flex items-center gap-1 text-[11px] text-accent bg-accent/10 rounded px-1.5 py-0.5 border-none cursor-pointer hover:bg-accent/20 transition-colors"
        aria-expanded={expanded}
        aria-label={expanded ? i18nT('pages.chatPage.collapse_knowledge_context') : i18nT('pages.chatPage.expand_knowledge_context')}
      >
        <BookOpen size={12} className="shrink-0" /> {i18nT('pages.chatPage.knowledge_item', { count: knowledge.items })} · {i18nT('pages.chatPage.knowledge_tokens', { count: knowledge.tokens, n: fmtNumber(knowledge.tokens) })}
      </button>
      {expanded && knowledge.content && (
        <div className="mt-1 max-h-[300px] overflow-auto rounded border border-border bg-bg-elevated p-2 text-[11px]">
          {knowledge.content.map((item, i) => (
            <div key={i} className="mb-2 last:mb-0">
              <div className="font-medium text-text-strong">{item.title}</div>
              <pre className="mt-0.5 whitespace-pre-wrap text-muted font-mono leading-[1.4]" style={{ wordBreak: 'break-word' }}>{item.text}</pre>
            </div>
          ))}
        </div>
      )}
    </span>
  )
}

/** One options object for the user-message render helpers (renderUserContent →
 *  renderUserContentInner → renderFileSegment) instead of ever-growing
 *  positional signatures. The optional session triple mirrors what the
 *  assistant / note rows hand MarkdownRenderer, so a `/chat?sid=…` link in a
 *  USER message switches session in place exactly like every other row kind
 *  (#8253) instead of falling into the external-link branch and gaining
 *  `target="_blank"`.
 *
 *  Shared by every dashboard surface that draws a user row: ChatPage hands
 *  it directly, and the app-sdk registry's default `user` entry (ChatPane,
 *  member DMs, embeds) calls it too, so the two can no longer drift on how an
 *  attachment renders. `onFileOpen` is optional: a host without a file viewer
 *  still shows every attachment — an image inline, a file as a card — it just
 *  has no opener to call. Every host with a viewer (main chat, split panes,
 *  member DMs) supplies it (#9487). */
/** Most file mentions one message segment renders as inline chips; the token
 *  pattern is capped so a message cannot build an unbounded alternation. */
const MAX_INLINE_FILE_CHIPS = 20

export type UserContentRenderOpts = {
  content: string
  meta?: Record<string, unknown>
  onFileOpen?: (path: string) => void
  onFolderOpen?: (path: string) => void
  /** The chat's side Artifacts panel opener, the same one assistant and note
   *  rows pass, so an `/artifacts/<slug>` link in a USER message opens the
   *  panel instead of a new tab. Absent, the link stays a new-tab link. */
  onArtifactOpen?: (slug: string) => void
  linkPreviews?: boolean
  onSessionOpen?: (key: string) => void
  sessions?: ReadonlyMap<string, string>
  activeSession?: string
  /** When this row was written, ISO. Only the session chip's SHORT-name form uses
   *  it, to refuse a slot minted after the text naming it; absent, no short name
   *  resolves here (the full key still does). */
  messageTs?: string
  /** The rows' paths name files on ANOTHER machine (a peer's rows in the crew
   *  window). This dashboard cannot stream them, so a media attachment keeps
   *  today's file card instead of a press-to-play card. */
  remoteFiles?: boolean
}

/** renderFileSegment's own two knobs live on a private extension, not on the
 *  exported type: renderUserContentInner sets both unconditionally, so a
 *  caller-supplied value would type-check and silently do nothing. */
type FileSegmentOpts = UserContentRenderOpts & {
  /** React key namespace for the segment. */
  keyBase?: string
  /** Folder-token label → path map. */
  dirMap?: Map<string, string>
}

export function renderUserContent(opts: UserContentRenderOpts) {
  // Per-message containment (defense-in-depth): a render crash in a
  // user/inject bubble must degrade to a per-message fallback, not unwind to
  // the root boundary and blank the whole dashboard.
  //
  // Sent-prompt images render small: renderFileSegment passes `compactImages`
  // to MarkdownRenderer, which owns the CompactImagesCtx provider internally.
  // (Done there, not here, so tests that mock MarkdownRenderer don't need the
  // context export.)
  //
  // Fenced code in a user's message is copy-only: Edit & resend is the
  // message's edit. The context reaches every renderer below, an expanded
  // paste chip included. HTML the person typed shows as typed, the way the
  // agent read it.
  return (
    <MessageErrorBoundary rawContent={opts.content}>
      <ReadOnlyCodeCtx.Provider value={true}>
        <LiteralHtmlCtx.Provider value={true}>
          {renderUserContentInner(opts)}
        </LiteralHtmlCtx.Provider>
      </ReadOnlyCodeCtx.Provider>
    </MessageErrorBoundary>
  )
}

function renderUserContentInner(opts: UserContentRenderOpts) {
  const { meta, onFileOpen, onFolderOpen, remoteFiles } = opts
  // An image that only `meta.files` knows about (a split-pane / member-DM row
  // written before the pane serialized attachments the way the main chat
  // does) is re-emitted as its `![image](dest)` line FIRST, so everything
  // below sees the one content shape every surface has always produced.
  const knowledge = meta?.knowledge as { items: number; tokens: number; titles: string[]; content?: { title: string; text: string }[]; envelope?: unknown } | undefined
  // A row sent with knowledge comes back from history as its wire text, which
  // opens with the injected block (#18075). The send recorded that block's
  // length and hash, so exactly that block comes off; the chip shows it. A send
  // that waited in the queue carries only the mark, so its block comes off too.
  const typed = stripKnowledgeEnvelope(opts.content, rowKnowledgeEnvelopeMark(meta))
  let content = restoreUnreferencedImages(typed, meta)
  const pastes = (meta?.pastes as PasteBlock[] | undefined) || []

  // Folder references resolve FIRST, on the whole message: `[attached_dir N]
  // /path` markers (history replay / steer echo) rewrite to `@label/` display
  // tokens, and fresh `@rel/` tokens map to their meta.dirs path. One pass
  // here — before the paste split — so every segment renderer below sees the
  // token form and one shared label->path map. Dir markers never appear
  // inside paste blocks (they serialize from the typed text only), so the
  // rewrite cannot break paste-token ranges recomputed on the result.
  const { display: dirResolved, dirMentionMap } = resolveDirSegment(content, parseDirs(content, meta))
  content = dirResolved

  const knowledgeBadge = knowledge ? (
    <KnowledgeBubbleChip knowledge={knowledge} />
  ) : null

  if (!pastes.length) return <>{knowledgeBadge}{renderFileSegment({ ...opts, content, keyBase: 'seg', dirMap: dirMentionMap })}</>


  // History load re-serves the fully-EXPANDED content (what the LLM saw), so a
  // message whose bubble was a `[ Paste #N ]` chip when sent comes back as the
  // raw paste text with no token in it. If mergePreservedPastes couldn't
  // re-collapse it (no optimistic bubble, side-table entry evicted/missing),
  // handing that raw text — potentially hundreds of KB / tens of thousands of
  // lines — to renderFileSegment → MarkdownRenderer parses and lays it out on
  // the main thread and freezes the tab. Re-collapse deterministically from the
  // blocks that travel with the message so the chip is restored regardless of
  // external state. See recollapsePastes.
  //
  let collapsedText = content
  if (!findTokenRanges(content, pastes).length) {
    const collapsed = recollapsePastes(content, pastes)
    if (collapsed !== content) collapsedText = collapsed
  }
  // The producer's leading image block (`[imgMd, body].join('\n\n')`) comes
  // off next: the inline segments below are plain spans, so an image line
  // left in them would show as raw `![image](…)` text (#22401). It is drawn
  // through MarkdownRenderer ahead of the chip flow instead. The split runs
  // AFTER the re-collapse, so a paste whose own text opens with an image
  // line is still matched whole and stays a chip.
  const { images, body: text } = splitLeadingImageBlock(collapsedText)
  const ranges = findTokenRanges(text, pastes)
  if (!ranges.length) return <>{knowledgeBadge}{renderFileSegment({ ...opts, content: collapsedText, keyBase: 'seg', dirMap: dirMentionMap })}</>

  // Paste chips are inline by nature, so to keep them flowing with the
  // surrounding text (e.g. "hey [chip] thanks"), render each text segment
  // inline — preserves whitespace and doesn't wrap text in a <p> the way
  // MarkdownRenderer does. Trade-off: block-level markdown (lists, code
  // blocks, headings) inside a message that also contains a paste will
  // render as literal text. That's a rare combination for user messages.
  const out: React.ReactNode[] = []
  if (images) {
    out.push(<MarkdownRenderer key="msg-images" content={images} softBreaks compactImages />)
  }
  let lastIdx = 0
  ranges.forEach((r, i) => {
    // Consume one newline on each side of the token so the chip (inline) and
    // its expanded block absorb the line-break that ChatInput.handlePaste
    // forces around the token. Without this, expanding the chip adds an extra
    // visible line (its own block-level display + the still-rendered \n).
    const trimStart = text[r.start - 1] === '\n' ? r.start - 1 : r.start
    const trimEnd = text[r.end] === '\n' ? r.end + 1 : r.end
    if (trimStart > lastIdx) {
      const seg = text.slice(lastIdx, trimStart)
      if (seg) out.push(renderInlineSegment(seg, meta, onFileOpen, `t${i}`, dirMentionMap, onFolderOpen))
    }
    out.push(<PastedChip key={`p${i}-${r.block.id}`} block={r.block} />)
    lastIdx = trimEnd
  })
  if (lastIdx < text.length) {
    const seg = text.slice(lastIdx)
    if (seg) out.push(renderInlineSegment(seg, meta, onFileOpen, 'tend', dirMentionMap, onFolderOpen))
  }

  // Attachments never referenced by any segment (e.g. an upload with no inline
  // token in the caption) belong to the MESSAGE, not any one segment — render
  // them once here as cards so a multi-segment paste message can't duplicate
  // them (see resolveFileSegment: cardPaths is deliberately segment-scoped).
  // findUnreferencedAttachments owns the referenced/unreferenced decision with
  // the SAME original-list token indexing resolveFileSegment uses (single
  // source of truth; token N indexes the original list, not image-filtered).
  const orderedFiles = parseFiles(text, meta)
  const unreferenced = orderedFiles.length ? findUnreferencedAttachments(text, orderedFiles) : []
  if (unreferenced.length) {
    // Labelled against the whole list, as the segments' chips are, so a card
    // and a chip of one message never read the same.
    const labels = buildFileLabels(orderedFiles)
    // Right after the leading images and before the text, as in the tray.
    out.splice(images ? 1 : 0, 0,
      <div key="msg-cards" className={CARD_ROW}>
        {unreferenced.map((p, i) => (
          <SentAttachment key={`msg-c${i}`} fullPath={p} label={labels.get(p) || p} onFileOpen={onFileOpen} remoteFiles={remoteFiles} />
        ))}
      </div>,
    )
  }
  return knowledgeBadge ? <>{knowledgeBadge}{out}</> : out
}

/** Boundary-checked presence of an `@token` in a text segment — the same rule
 *  the split regex uses, so a key is only offered to a segment that can
 *  actually match it. The SHARED matcher, not a local pattern: the send path
 *  widened to the leadingMentionBoundary/mentionBoundary contract, and a
 *  renderer still splitting on whitespace-only turned every punctuated or
 *  wrapped mention's attachment invisible — no chip AND no card, where base
 *  drew a card (fork Opus review). */
function tokenPresent(text: string, token: string): boolean {
  return mentionTokenRegex(token).test(text)
}

/** Inline chip for a folder reference in a sent message. Clicking opens the
 *  directory in the side panel's file tree — the SAME handler assistant-message
 *  directory chips use (handleFolderOpen -> tabsCtl.openFolder), so a folder is
 *  equally actionable whichever side of the conversation names it. Shift-click
 *  reveals in the OS file manager, mirroring MarkdownRenderer's activatePath.
 *  Without a handler (export used outside ChatPage) it degrades to an inert
 *  span with the path in the tooltip. */
function DirChip({ label, fullPath, onOpen }: { label: string; fullPath: string; onOpen?: (path: string) => void }) {
  // A failed Shift+click reveal renders beside the chip (askAgent on: a sent
  // message's chip holds no draft; the composer draft is persisted per slot).
  const reveal = useRevealFailure(fullPath)
  const body = (
    <>
      <Folder size={11} aria-hidden="true" className="shrink-0 lucide-inline" />@{label}
    </>
  )
  if (!onOpen) {
    return (
      // `title` reaches a pointer only, and the visible text is just the short
      // label, so the full path is also carried as visually-hidden text. A
      // screen reader reads it wherever it reads the chip, including browse
      // mode. It is text rather than a name on the span, because naming needs a
      // role and a named non-interactive role is announced reliably only once
      // something moves focus into it -- which nothing here ever does, since an
      // inert chip has no action to reach and the transcript must not grow a tab
      // stop per chip. FileHeaderBreadcrumb names a FOCUSABLE region instead.
      // The visible label is aria-hidden so the path is spoken ONCE and whole,
      // rather than the basename twice; the path already contains it.
      // `select-none` keeps the hidden path out of a copied selection: `sr-only`
      // hides text visually but leaves it in the DOM, so selecting the bubble
      // would otherwise paste the path alongside the label a reader sees.
      <span className="inline-flex items-center gap-1 px-1.5 py-0.5 mx-0.5 rounded border border-accent/25 bg-accent/10 text-accent text-[12px] font-mono" title={fullPath}>
        <span aria-hidden="true" className="inline-flex items-center gap-1">{body}</span>
        <span className="sr-only select-none">{fullPath}</span>
      </span>
    )
  }
  return (
    <>
    <Clickable
      className="inline-flex items-center gap-1 px-1.5 py-0.5 mx-0.5 rounded bg-accent/15 text-accent text-[12px] font-mono cursor-pointer hover:bg-accent/25 transition-colors"
      title={fullPath}
      aria-label={i18nT('pages.chatPage.open_folder', { path: fullPath })}
      onClick={e => {
        // Shift+click reveals. Route through the shared helper, not bare
        // `api.revealPath`: the transport call is side-effect-free, so the
        // helper is what writes the clipboard when the gateway host could not
        // open a file manager (a remote session, a headless host), and
        // it says so in the notice beside the chip rather than copying
        // silently.
        if (e && 'shiftKey' in e && e.shiftKey) { void revealOrOpen(fullPath, 'reveal', reveal); return }
        onOpen(fullPath)
      }}
    >
      {body}
    </Clickable>
    {reveal.error && (
      <ErrorNotice variant="inline" className="ml-1 align-baseline" message={reveal.error} askAgent onDismiss={reveal.clear} testId="dir-chip-reveal-error" />
    )}
    </>
  )
}

/** Inline-flow renderer for a text segment adjacent to a paste chip.
 *  Handles @-file tokens as inline chips; other text is rendered as a
 *  whitespace-preserving span (no markdown). */
function renderInlineSegment(content: string, meta: Record<string, unknown> | undefined, onFileOpen: ((path: string) => void) | undefined, keyBase: string, dirMap?: Map<string, string>, onFolderOpen?: (path: string) => void) {
  const parsedFiles = parseFiles(content, meta)
  const dirKeys = dirMap ? [...dirMap.keys()].filter(k => tokenPresent(content, k)).slice(0, 20) : []
  if (!parsedFiles.length && !dirKeys.length) {
    return <span key={keyBase} data-message-body="" dir="auto" style={{ unicodeBidi: 'plaintext', whiteSpace: 'pre-wrap' }}>{content}</span>
  }
  // Inline-flow variant (adjacent to a paste chip): keep everything inline.
  // Non-image attachments referenced in the text render as inline chips; any
  // standalone-token upload in this segment also renders as an inline chip
  // appended to it (this path can't host block cards without breaking the
  // inline flow). Never-referenced attachments are handled once at message
  // level. Pass the ORIGINAL ordered list so token indices line up.
  const { display, mentionMap, cardPaths, labels } = resolveFileSegment(content, parsedFiles)
  if (!mentionMap.size && !cardPaths.length && !dirKeys.length) {
    return <span key={keyBase} data-message-body="" dir="auto" style={{ unicodeBidi: 'plaintext', whiteSpace: 'pre-wrap' }}>{display}</span>
  }

  // Folder tokens join the same split as file mentions. A dir key always ends
  // in `/` and a file key never does, so classification below is unambiguous.
  // Longest-first so a staged `report,` is tried before `report` at the same
  // position (ordered alternation); the shared boundary pair keeps the drawing
  // in lockstep with the send path and findUnreferencedAttachments' decision.
  const keys = [...[...mentionMap.keys()].slice(0, MAX_INLINE_FILE_CHIPS), ...dirKeys].sort((a, b) => b.length - a.length)
  const tokPattern = keys.map(t => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')
  const parts = tokPattern
    ? display.split(mentionSplitRe(tokPattern))
    : [display]
  return (
    <span key={keyBase} data-message-body="" dir="auto" style={{ unicodeBidi: 'plaintext', whiteSpace: 'pre-wrap' }}>
      {parts.map((part, i) => {
        const hit = mentionPart(part, key => mentionMap.has(key) || !!dirMap?.has(key))
        const tok = hit?.key
        const dirPath = tok && dirMap?.get(tok)
        if (dirPath) {
          return <DirChip key={`${keyBase}-d${i}`} label={tok} fullPath={dirPath} onOpen={onFolderOpen} />
        }
        const fullPath = tok && mentionMap.get(tok)
        if (hit && fullPath) {
          return <FileMentionChip key={`${keyBase}-f${i}`} label={hit.label} fullPath={fullPath} onOpen={onFileOpen} />
        }
        return <span key={`${keyBase}-p${i}`}>{part}</span>
      })}
      {cardPaths.map((p, i) => (
        <FileMentionChip key={`${keyBase}-uc${i}`} label={labels.get(p) || p} fullPath={p} onOpen={onFileOpen} />
      ))}
    </span>
  )
}

/** Inline chip for a file reference in a sent message: `@label`, the full path
 *  in the tooltip, opening the file in the host's viewer. Every host that can
 *  show a user row supplies the handler (#9487); a host without one still
 *  renders the chip as an inert span (#9921 kept the base's #13855 a11y pin). */
/** The transcript's mention split. A `:line` suffix rides INSIDE its pill
 *  (fork UX review): `(@src/main.ts:42)` draws `(` + pill `@src/main.ts:42` +
 *  `)`, one reference as the user typed it, instead of stranding `:42` as
 *  text beside the pill. The suffix grammar is the shared MENTION_LINE_SUFFIX
 *  (anchored for its exec() consumers, so the `^` is sliced off here), and
 *  the trailing boundary is the same one send serialization uses. */
function mentionSplitRe(tokPattern: string): RegExp {
  return new RegExp(`(${leadingMentionBoundary})(@(?:${tokPattern})(?:${MENTION_LINE_SUFFIX.source.slice(1)})?)(?=${mentionBoundary})`, 'g')
}

/** Resolve one split part to its map key and the label to draw: `@tok`, or
 *  `@tok:42` whose key is `tok`. A key that itself ends in `:digits` is
 *  tried whole first, so it is never cut. */
function mentionPart(part: string, known: (key: string) => boolean): { key: string; label: string } | null {
  const whole = part.match(/^@(.+)$/)?.[1]
  if (!whole) return null
  if (known(whole)) return { key: whole, label: whole }
  const split = whole.match(/^(.+)(:\d+)$/)
  return split && known(split[1]) ? { key: split[1], label: whole } : null
}

function FileMentionChip({ label, fullPath, onOpen }: { label: string; fullPath: string; onOpen?: (path: string) => void }) {
  const base = 'inline-flex items-center px-1.5 py-0.5 mx-0.5 rounded bg-accent/15 text-accent text-[12px] font-mono'
  const shown = shownPath(fullPath, label)
  if (!onOpen) {
    // No file viewer on this host (a split pane or member DM without an
    // opener): the same degrade DirChip makes, so the chip never LOOKS
    // clickable where clicking does nothing. `title` is pointer-only, so the
    // full path rides along as visually-hidden text; the visible label is
    // aria-hidden so the basename is not spoken twice; `select-none` keeps the
    // path out of a copied selection. Pinned by pointerOnlyPath.a11y.test.tsx.
    return <span className={base} title={shown}><span aria-hidden="true">@{label}</span><span className="sr-only select-none">{shown}</span></span>
  }
  return (
    <Clickable className={`${base} cursor-pointer hover:bg-accent/25 transition-colors`} title={shown} onClick={() => onOpen(fullPath)} aria-label={i18nT('pages.chatPage.open_file', { path: shown })}>@{label}</Clickable>
  )
}

/** The row of file cards, drawn above the message text like the composer tray.
 *  `justify-end` lines the cards up at the end edge, where a sent image sits
 *  (`ms-auto` in ImgWithFallback), so one message's attachments share an edge.
 *  A flex row's main axis follows the writing direction, so this is RTL-correct. */
const CARD_ROW = 'flex flex-wrap justify-end gap-2 my-1 first:mt-0 last:mb-0'

/** Block card for a single user-attached (non-image) file. Clickable to open
 *  the file in the host's viewer; without a handler it is an inert card (see
 *  FileMentionChip for why). It draws the composer tray's file tile face
 *  (type glyph, name, type label), so the file looks the same after send. */
function FileAttachmentCard({ fullPath, label, onFileOpen, takeFocus = false }: { fullPath: string; label: string; onFileOpen?: (path: string) => void; takeFocus?: boolean }) {
  // `takeFocus`: this card replaced a player that held the focus (playback
  // failed), so the keyboard user lands on the card (its open action, or the
  // inert card's sentence).
  const cardRef = useRef<HTMLElement | null>(null)
  const setCard = (el: HTMLElement | null) => { cardRef.current = el }
  useEffect(() => {
    if (takeFocus) cardRef.current?.focus()
  }, [takeFocus])
  const base = `${FILE_TILE_BOX} max-w-full no-underline animate-scale-in`
  const body = <FileTileFace name={fullPath} label={label} />
  const shown = shownPath(fullPath, label)
  if (!onFileOpen) {
    // The tooltip says WHERE the file opens, because the card looks exactly
    // like the main chat's clickable one and a click here answers nothing.
    // The same sentence rides along as visually-hidden text, since `title`
    // opens on pointer hover only. The visible body is aria-hidden: the
    // sentence already contains the path, so reading both would say the
    // filename twice per card. `select-none` keeps it out of a copied
    // selection. Pinned by pointerOnlyPath.a11y.test.tsx (#13855).
    const inert = i18nT('pages.chatPage.attached_file_inert', { path: shown })
    return (
      // tabIndex -1 only to take that focus: the inert card stays out of the
      // tab order.
      <span ref={setCard} tabIndex={takeFocus ? -1 : undefined} data-sent-attach-card="" className={base} title={inert}>
        <span aria-hidden="true" className="flex items-center gap-2.5 min-w-0">{body}</span>
        <span className="sr-only select-none">{inert}</span>
      </span>
    )
  }
  return (
    <Clickable
      ref={setCard}
      data-sent-attach-card=""
      className={`${base} hover:ring-accent transition-colors cursor-pointer focus-ring-accent`}
      title={shown}
      onClick={() => onFileOpen(fullPath)}
      aria-label={i18nT('pages.chatPage.open_file', { path: shown })}
    >
      {body}
    </Clickable>
  )
}

/** The box a sent video's press-to-play card holds when the clip's size is
 *  not known yet. The player pressed from it holds the box until the clip's
 *  metadata arrives, then takes the clip's own box. 16:9 at the sent image
 *  width. */
const VIDEO_CARD_DIMS = { w: 240, h: 135 }
/** Below this card height or width the name line does not fit under the
 *  play button, so the card draws one row: play tile, name, type. */
const VIDEO_CARD_TWO_ROW_MIN = 112
/** The one-row card is never shorter than the audio card. */
const VIDEO_CARD_ROW_MIN_H = 54

/** One user-attached file in the card row. A video or audio file first shows
 *  a press-to-play card: no media element exists, so nothing is fetched or
 *  decoded (a mounted <video> holds about 25-70 MB in Chromium, an <audio>
 *  about 3 MB). Pressing it mounts the compact player a `![clip](x.mp4)`
 *  reference gets (`LocalMedia`, streamed with Range from /api/file-stream)
 *  in the card's box and starts playback (a one-row card is wider than its
 *  small clip, so the player shrinks to the clip's box). If the browser cannot play the
 *  file, the player's `error` swaps in today's card, which still opens the
 *  file viewer. A row the transcript unmounts comes back as the card.
 *  Anything else is the card. */
function SentAttachment({ fullPath, label, onFileOpen, remoteFiles = false }: { fullPath: string; label: string; onFileOpen?: (path: string) => void; remoteFiles?: boolean }) {
  // A peer's row names a file on the peer's machine: this dashboard's
  // /api/file-stream cannot reach it, so it keeps today's card.
  const kind = remoteFiles ? null : mediaKindOf(fullPath)
  // Both belong to one file: rows are keyed by position, so a reused instance
  // handed another path must not inherit them (ImgWithFallback resets its
  // per-src flags for the same reason).
  const [failed, setFailed] = useState<{ path: string; hadFocus: boolean } | null>(null)
  const mediaRef = useRef<HTMLSpanElement>(null)
  // `dims` is the clip size the card was drawn with, so the player holds it.
  const [pressed, setPressed] = useState<{ path: string; dims?: { w: number; h: number } } | null>(null)
  if (!kind || failed?.path === fullPath) return <FileAttachmentCard fullPath={fullPath} label={label} onFileOpen={onFileOpen} takeFocus={failed?.path === fullPath && failed.hadFocus} />
  const shown = shownPath(fullPath, label)
  const src = localMediaUrl(fullPath, null)
  if (pressed?.path !== fullPath) {
    return <MediaPressCard kind={kind} src={src} fullPath={fullPath} label={label} shown={shown} onPress={() => setPressed({ path: fullPath, dims: getImageDims(src) })} />
  }
  return (
    <span ref={mediaRef} data-sent-attach-media={kind} className="min-w-0 max-w-full">
      <LocalMedia kind={kind} src={src} label={label} title={shown} compact autoPlay heldBox={kind === 'video' ? (pressed.dims ?? VIDEO_CARD_DIMS) : undefined} onError={() => setFailed({ path: fullPath, hadFocus: !!mediaRef.current?.contains(document.activeElement) })} />
    </span>
  )
}

/** The press-to-play face of a sent video or audio attachment, inside the
 *  same `my-2` wrapper the player uses. A video card takes a learned clip's
 *  box or VIDEO_CARD_DIMS: one card with the play button centred and the name
 *  and type as one line along the bottom. A first-seen clip that is not 16:9
 *  changes height once when its metadata arrives. A short or narrow clip, and
 *  the audio card (240x54, the compact <audio> height), draw one row: play
 *  tile, name, type, 240 px wide so the name always shows. */
function MediaPressCard({ kind, src, fullPath, label, shown, onPress }: { kind: 'video' | 'audio'; src: string; fullPath: string; label: string; shown: string; onPress: () => void }) {
  const name = i18nT('pages.chatPage.play_attachment', { name: shown })
  // `Btn` (website/AGENTS.md) with the attachment card's own surface: these
  // classes replace Btn's border, padding, gap, radius, font size and hover fill.
  const ring = 'border-0 py-0 rounded-lg bg-bg-elevated hover:bg-bg-elevated ring-1 ring-inset ring-border text-[12px] text-text text-start cursor-pointer hover:ring-accent transition-colors focus-ring-accent'
  if (kind === 'audio') {
    return (
      <span className="block my-2 min-w-0 max-w-full">
        <Btn type="button" data-sent-attach-press="audio" aria-label={name} title={shown} onClick={onPress}
          className={`ms-auto flex items-center gap-2.5 px-3 w-[240px] max-w-full h-[54px] ${ring}`}>
          <FileTileFace name={fullPath} label={label} glyph={<Play size={18} aria-hidden="true" />} />
        </Btn>
      </span>
    )
  }
  const learned = getImageDims(src)
  // The drawn size under `.mc-img-reserve-compact`: the clip's own width,
  // capped at 240 px wide and 180 px tall.
  const width = learned ? Math.min(learned.w, 240, 180 * learned.w / learned.h) : 240
  const height = learned ? width * learned.h / learned.w : 135
  const oneCard = height >= VIDEO_CARD_TWO_ROW_MIN && width >= VIDEO_CARD_TWO_ROW_MIN
  const playButton = (
    // Smaller in a card a narrow pane or a portrait clip squeezes. Hidden
    // only on a landscape card a pane under 140 px squeezes too short for the
    // icon and the name line (the whole card is still the Play button); a
    // portrait card is tall enough at any width and always shows it.
    <span aria-hidden="true" className={`grid place-items-center size-11 @max-[200px]:size-8 ${width > height ? '@max-[140px]:hidden ' : ''}shrink-0 rounded-full bg-bg-hover text-text`}>
      <Play size={20} />
    </span>
  )
  return (
    <span className="block my-2 min-w-0 max-w-full">
      <Btn type="button" data-sent-attach-press="video" aria-label={name} title={shown} onClick={onPress}
        // One card: the reserved box keeps the clip's aspect, and the 100% cap
        // fits it to a pane narrower than 240 px. One row: 240 px wide (capped
        // at the pane) whatever the clip's size, so a tiny clip keeps its name.
        className={oneCard
          ? `${reservedImageClass(true)} @container relative ms-auto flex flex-col items-stretch gap-0 px-0 max-w-[min(240px,100%)] max-h-[180px] overflow-hidden ${ring}`
          : `relative ms-auto flex items-center gap-2.5 px-3 w-[240px] max-w-full overflow-hidden ${ring}`}
        style={oneCard ? reservedImageStyle(learned ?? VIDEO_CARD_DIMS) : { height: `${Math.max(Math.round(height), VIDEO_CARD_ROW_MIN_H)}px` }}>
        {oneCard
          ? (
            // One card: the play button centred on the box, and the name and
            // type as one line along the bottom, in the attachment card's
            // padding and fonts. The name truncates and never wraps.
            <>
              <span className="flex-1 min-h-0 grid place-items-center pt-2.5">{playButton}</span>
              <span data-sent-attach-press-name="" className="flex items-baseline gap-1.5 min-w-0 px-3 pb-2.5 whitespace-nowrap">
                <span className="flex flex-col min-w-0"><TileLabel label={label} /></span>
                <span className="shrink-0 text-[11px] leading-4 text-muted">{fileTypeLabel(fullPath)}</span>
              </span>
            </>
          )
          : <FileTileFace name={fullPath} label={label} glyph={<Play size={18} aria-hidden="true" />} />}
      </Btn>
    </span>
  )
}

/** File-card + markdown rendering for a text segment (no paste tokens inside).
 *
 *  Attachment display is resolved by the shared resolveFileSegment helper
 *  (utils/fileTokens.ts), the single owner of attachment-marker knowledge —
 *  the same helper backs renderInlineSegment, so the two paths never diverge.
 *  It ALWAYS rewrites the LLM-facing `[attached_file N] /path` plumbing to an
 *  `@label` token (so raw tokens never leak as text) and recovers pre-existing
 *  `@relative` mentions. This handles the persisted-message shape where the
 *  server stores the token form in `content` AND keeps `meta.files` at once.
 *  Files referenced inline stay inline chips; the rest become block cards.
 *  Images keep their inline `![image](path)` markdown and are excluded here. */
function renderFileSegment(opts: FileSegmentOpts) {
  const { content, meta, onFileOpen, keyBase = 'seg', dirMap, onFolderOpen, onArtifactOpen, linkPreviews, onSessionOpen, sessions, activeSession, messageTs, remoteFiles } = opts
  const parsedFiles = parseFiles(content, meta)
  const dirKeys = dirMap ? [...dirMap.keys()].filter(k => tokenPresent(content, k)).slice(0, 20) : []

  // No attachments — plain markdown (bold, code, links, etc.).
  // softBreaks: preserve Shift+Enter line breaks as <br> (see MarkdownRenderer).
  // compactImages: this is user-message content, so attached images render small.
  // linkPreviews: mirrors the assistant path — a URL the user pasted unfurls
  // under the same opt-in gate as one the model wrote (issue #2580).
  // The session triple mirrors the assistant path too, so a `/chat?sid=…`
  // link switches session in place instead of opening a new tab (#8253).
  //
  // A folder token routes the message into the inline chip-split body below,
  // which renders surrounding text as plain whitespace-preserving spans — so
  // markdown in a folder-referencing message shows literally. This is the
  // same trade-off inline file mentions already make, accepted here because
  // the chip must sit inline in the sentence and MarkdownRenderer has no
  // inline-widget seam; a folder-referencing prompt with block markdown is
  // the uncommon combination.
  if (!parsedFiles.length && !dirKeys.length) {
    return <MarkdownRenderer content={content} softBreaks compactImages claimChatLinks linkPreviews={linkPreviews} textPreviews onArtifactOpen={onArtifactOpen} onSessionOpen={onSessionOpen} sessions={sessions} activeSession={activeSession} messageTs={messageTs} />
  }

  // Pass the ORIGINAL ordered list (images included) so [attached_file N] token
  // indices line up; resolveFileSegment filters images out of its output.
  const { display, mentionMap, cardPaths, labels } = resolveFileSegment(content, parsedFiles)

  // renderFileSegment handles the WHOLE message (non-paste path), so every
  // attachment belongs to this segment. Cards = standalone-upload tokens in the
  // text PLUS any attachment never referenced at all (e.g. optimistic
  // empty-caption bubble whose content carries no token yet). The
  // never-referenced set is computed by the shared findUnreferencedAttachments
  // (same original-list indexing), deduped against tokens already carded here.
  // Folder references never card: a folder is a path reference, not an upload,
  // and its token is by construction present in the text.
  //
  // Inline-mention split: the caption keeps files inline as one flow of
  // whitespace-preserving spans (NOT block MarkdownRenderer, which wraps each
  // run in a <p> and would break the line around the chip) with each @token
  // as an inline chip. Block markdown (bold, lists) inside a caption that also
  // carries an inline mention renders as literal text — a rare combination,
  // same trade-off as renderInlineSegment. Tokens are capped to prevent ReDoS
  // from many alternations. Folder tokens join the same split; a dir key
  // always ends in `/` and a file key never does, so classification is
  // unambiguous. The producer's leading image block would show as raw
  // `![image](…)` text in the plain-span flow, so it is drawn as markdown
  // first (#22401).
  const hasMentions = mentionMap.size > 0 || dirKeys.length > 0
  const keys = [...[...mentionMap.keys()].slice(0, MAX_INLINE_FILE_CHIPS), ...dirKeys].sort((a, b) => b.length - a.length)
  const tokPattern = keys.map(t => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')
  const { images, body: caption } = splitLeadingImageBlock(display)
  const parts = hasMentions ? caption.split(mentionSplitRe(tokPattern)) : []
  const resolvePart = (part: string) => {
    const hit = mentionPart(part, key => mentionMap.has(key) || !!dirMap?.has(key))
    const tok = hit?.key
    const dirPath = tok ? dirMap?.get(tok) : undefined
    const filePath = !dirPath && tok ? mentionMap.get(tok) : undefined
    return { hit, tok, dirPath, filePath }
  }
  // A file this segment draws as an inline chip is referenced too, whatever
  // label the chip carries; only chips the split above actually produces count.
  const chipped = new Set<string>()
  for (const part of parts) {
    const { hit, filePath } = resolvePart(part)
    if (hit && filePath) chipped.add(filePath)
  }
  const carded = new Set([...cardPaths, ...chipped])
  const allCardPaths = [
    ...cardPaths,
    ...findUnreferencedAttachments(display, parsedFiles).filter(p => !carded.has(p)),
  ]

  const cards = allCardPaths.length ? (
    <div key={`${keyBase}-cards`} className={CARD_ROW}>
      {allCardPaths.map((p, i) => (
        <SentAttachment key={`${keyBase}-c${i}`} fullPath={p} label={labels.get(p) || p} onFileOpen={onFileOpen} remoteFiles={remoteFiles} />
      ))}
    </div>
  ) : null

  // Attachments come first, in the composer tray's place: the leading images,
  // then the file cards, then the typed text.
  const imageBlock = images ? <MarkdownRenderer key={`${keyBase}-images`} content={images} softBreaks compactImages /> : null

  // No inline @-mentions of either kind: the text (if any) is plain markdown.
  if (!mentionMap.size && !dirKeys.length) {
    const text = (cards ? caption : display).trim()
    const head = cards ? imageBlock : null
    return <>{head}{cards}{text ? <MarkdownRenderer key={`${keyBase}-cap`} content={text} softBreaks compactImages claimChatLinks linkPreviews={linkPreviews} textPreviews onArtifactOpen={onArtifactOpen} onSessionOpen={onSessionOpen} sessions={sessions} activeSession={activeSession} messageTs={messageTs} /> : null}</>
  }

  // Inline-mention path: render the split computed above.
  const body = (
    <span key={`${keyBase}-body`} data-message-body="" dir="auto" style={{ unicodeBidi: 'plaintext', whiteSpace: 'pre-wrap' }}>
      {parts.map((part, i) => {
        const { hit, tok, dirPath, filePath } = resolvePart(part)
        if (tok && dirPath) {
          return <DirChip key={`${keyBase}-d${i}`} label={tok} fullPath={dirPath} onOpen={onFolderOpen} />
        }
        if (hit && filePath) {
          return <FileMentionChip key={`${keyBase}-f${i}`} label={hit.label} fullPath={filePath} onOpen={onFileOpen} />
        }
        return part ? <span key={`${keyBase}-p${i}`}>{part}</span> : null
      })}
    </span>
  )
  return <>{imageBlock}{cards}{body}</>
}
