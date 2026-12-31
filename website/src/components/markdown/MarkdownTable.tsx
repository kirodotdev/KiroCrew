import React, { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { Check, Copy, FileSpreadsheet, FoldHorizontal, UnfoldHorizontal } from 'lucide-react'
import type { Element as HastElement } from 'hast'
import { copyToClipboard } from '../../utils/clipboard'
import { hastTableToCsv, hastTableToMarkdown } from '../../utils/tableClipboard'
import { HOVER_NONE_ACTIONS_ROW_CLS } from '../../utils/touchActions'
import { useScrollEdges } from '../../hooks/useScrollEdges'
import { FOCUSABLE } from '../../hooks/useDialogFocusTrap'
import ErrorNotice from '../ErrorNotice'
import { i18nT } from '../../i18n/t'
import { loadChatConfig, saveChatConfig } from '../../pages/chat/ChatSettings'
import { sp } from './elements'
import { useMarkdownTableColumns } from './useMarkdownTableColumns'
import { hastLayoutText, offscreenKeyOf, useOffscreenSkip } from '../offscreenSkip'

/** 5u above the table (one step past a paragraph, so the grid reads as its own
 *  block) and nothing below: under the table sits the action row, and the
 *  next block's own top margin is the gap after it (#27001). */
const TABLE_WRAPPER_CLS = 'mt-[1.25em] mb-0'

const TABLE_ACTION_BTN_CLS = 'flex items-center gap-1 px-1.5 py-1 rounded text-[11px] text-muted hover:text-text hover:bg-bg-hover cursor-pointer'

/** The chat config's `widenTables`, read live: `saveChatConfig` announces every
 *  write with `mc-config-changed`, so one table's Widen / Narrow press reaches
 *  every table on screen, and the stored value seeds the next one rendered. */
const subscribeChatConfig = (cb: () => void) => { window.addEventListener('mc-config-changed', cb); return () => window.removeEventListener('mc-config-changed', cb) }
const readWidenTables = () => loadChatConfig().widenTables

/** A markdown table plus the row of copy actions beneath it.
 *
 *  Selecting a rendered table by hand and pasting it produces tab-separated
 *  cells at best and a run of words at worst, so the copy has to be offered.
 *  Two targets, because they are pasted into different places: GFM Markdown
 *  for a doc, an issue, or another chat, and CSV for a spreadsheet. Both are
 *  serialized from the hast `node` react-markdown hands this override, never
 *  from the DOM -- see `tableClipboard.ts` for why (alignment is not forwarded
 *  to the DOM, and inline-code chips carry UI a text walk cannot tell apart
 *  from content).
 *
 *  The row follows the code block's pattern exactly: hidden until the table is
 *  hovered or focused (`group-hover` / `group-focus-within`), and always shown
 *  on a hover-less (touch) device through `HOVER_NONE_ACTIONS_ROW_CLS`, so it
 *  is discoverable there without adding permanent chrome under every table on
 *  a desktop. It sits BELOW the table, not over the header cells, so it never
 *  covers a column label. Each button carries a short visible verb label
 *  beside its glyph ("Copy Markdown", "Copy CSV") -- a touch screen shows no
 *  tooltip, so the word alone must say what a tap does; it flips to "Copied!"
 *  on success so the confirmation reads as text, not only as a colour.
 *
 *  The horizontal-scroll wrapper and the table's own class contract are
 *  unchanged (`MarkdownRenderer.tableWrap.test.tsx` pins them): the scroller
 *  that directly wraps the table still owns `overflow-x-auto`, and this
 *  component only adds a sibling row after it.
 *
 *  A wide table on a phone scrolls sideways with a hidden scrollbar, so the row
 *  simply ends and nothing says columns sit off-screen. The scroller carries a
 *  `mask-image` that fades its own content to transparent over whichever edge
 *  still hides content, driven by `useScrollEdges` measuring the table (auto
 *  layout makes the table's border-box, not the scroller's own box, the
 *  overflow driver). A content mask reveals whatever surface sits behind the
 *  table, so it reads correctly over the `bg-bg-elevated` header and the `bg`
 *  body alike — a painted surface-colour overlay could only match one. It
 *  touches no layout and adds no node, so table-local scrolling, the copy
 *  controls and screen-reader announcements are untouched; it clears per edge
 *  as the reader scrolls and entirely when the table fits. The scroller stays
 *  the table's DIRECT child, so the `overflow-x-auto` breakout contract holds. */
export function MarkdownTable({ node, children }: { node?: HastElement; children?: React.ReactNode }) {
  type CopyTarget = 'markdown' | 'csv'
  type CopyOutcome = { state: 'idle' } | { state: 'ok'; target: CopyTarget } | { state: 'failed' }
  const [outcome, setOutcome] = useState<CopyOutcome>({ state: 'idle' })
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(() => () => { if (timerRef.current != null) clearTimeout(timerRef.current) }, [])
  // Auto layout means the TABLE's border-box sets scrollWidth (a locale switch
  // re-labelling headers, a webfont finishing load), not the scroller's own
  // box, so the table is the observed content node.
  const [attachScroller, edges, , attachTable] = useScrollEdges<HTMLDivElement>()
  const tableRef = useRef<HTMLTableElement | null>(null)
  // One table node feeds both owners: the column sizer reads tableRef, the
  // edge fade observes it through attachTable.
  const setTable = useCallback((el: HTMLTableElement | null) => {
    tableRef.current = el
    attachTable(el)
  }, [attachTable])
  const columns = useMarkdownTableColumns(tableRef)
  // A table wider than its column hides columns past the edge. A mouse or a
  // finger scrolls it; a keyboard needs something to focus first. On a desktop
  // the column grips are that stop (moving along them brings each column into
  // view), and a link in a cell is one too. With neither -- a touch screen
  // has no grips -- the scroller itself becomes the stop, with a name, so the
  // arrow keys scroll it. Never both: a second stop would cost every reader a
  // Tab press per wide table.
  const scrollerRef = useRef<HTMLDivElement | null>(null)
  const setScroller = useCallback((el: HTMLDivElement | null) => {
    scrollerRef.current = el
    attachScroller(el)
  }, [attachScroller])
  const clipped = edges.left || edges.right
  const [keyboardStop, setKeyboardStop] = useState(false)
  // Re-read whenever what sits inside the scroller can change: the streamed
  // rows (`children`) and the grips, which arrive after layout.
  useEffect(() => {
    setKeyboardStop(clipped && scrollerRef.current?.querySelector(FOCUSABLE) == null)
  }, [clipped, children, columns.grips])
  // Off by default: a transcript table sits in the reading column like the
  // prose around it, and widens into the pane only when the reader asks. The
  // choice is one chat setting every table follows. A press the storage
  // refused changes nothing and says so, as every chat setting does: showing
  // the width would promise a choice a reload discards.
  const expanded = useSyncExternalStore(subscribeChatConfig, readWidenTables)
  // Off screen, a table whose laid-out size is known is skipped by the
  // browser's style and layout until it nears the viewport (offscreenSkip).
  // A resized column changes the height, so a table the reader resized opts out.
  const offscreenKey = useMemo(
    () => (node && !columns.resized ? offscreenKeyOf(`tbl:${expanded ? 'wide' : ''}`, hastLayoutText(node)) : undefined),
    [node, columns.resized, expanded],
  )
  const offscreen = useOffscreenSkip(offscreenKey)
  const [widthSaveFailed, setWidthSaveFailed] = useState(false)
  const toggleExpanded = () => {
    setWidthSaveFailed(!saveChatConfig({ ...loadChatConfig(), widenTables: !expanded }))
  }

  const copy = (target: CopyTarget) => {
    if (!node) return
    const text = target === 'markdown' ? hastTableToMarkdown(node) : hastTableToCsv(node)
    if (text.length === 0) return
    copyToClipboard(text).then(
      ok => {
        if (!ok) { setOutcome({ state: 'failed' }); return }
        setOutcome({ state: 'ok', target })
        if (timerRef.current != null) clearTimeout(timerRef.current)
        timerRef.current = setTimeout(() => { setOutcome({ state: 'idle' }); timerRef.current = null }, 1500)
      },
      () => setOutcome({ state: 'failed' }),
    )
  }

  const label = (target: CopyTarget) => outcome.state === 'ok' && outcome.target === target
    ? i18nT('components.markdownRenderer.copied')
    : target === 'markdown'
      ? i18nT('components.markdownRenderer.copy_table_markdown')
      : i18nT('components.markdownRenderer.copy_table_csv')
  // The visible word carries the verb ("Copy Markdown"), because on a touch
  // screen it is the only label there is, and it flips to "Copied!" with the
  // check so the confirmation is readable, not just a colour change.
  const word = (target: CopyTarget) => outcome.state === 'ok' && outcome.target === target
    ? i18nT('components.markdownRenderer.copied')
    : target === 'markdown'
      ? i18nT('components.markdownRenderer.format_markdown')
      : i18nT('components.markdownRenderer.format_csv')
  const glyph = (target: CopyTarget, Icon: typeof Copy) => outcome.state === 'ok' && outcome.target === target
    ? <Check size={13} className="text-ok" aria-hidden="true" />
    : <Icon size={13} aria-hidden="true" />

  // Keep the default column order inside RTL prose. The native table still
  // takes an authored direction from sp(node).
  return (
    <div ref={offscreen.ref} style={offscreen.style} dir="ltr" className={`markdown-table ${TABLE_WRAPPER_CLS} group/table`} data-testid="markdown-table" data-expanded={expanded ? '' : undefined}>
      {/* A hidden scrollbar leaves no sign that columns sit past an edge, so
          fade whichever edge still clips. The fade is a `mask-image` on the
          scroller itself (the proven edge-fade pattern — ThinkingBlock,
          ChatInput, ModelEffortDropdown): it fades the TABLE'S OWN CONTENT to
          transparent at the clipped edge, revealing whatever surface sits
          behind it. That is surface-independent on purpose — a painted
          `from-bg` gradient overlay mismatched the `bg-bg-elevated` header
          cells it was drawn over, and would mismatch again on a card host; a
          content mask has no surface colour to get wrong. The fade is 24px,
          applied only to a measured clipped edge, and clears per edge as the
          reader scrolls (and entirely when the table fits). It touches only
          `mask-image`, so the scroll gesture, the copy controls and the
          accessibility tree are all untouched — no overlay, no extra node.

          The scroller stays `.markdown-table`'s DIRECT child with
          `relative overflow-x-auto`, so any absolute descendant keeps a local
          containing block and the breakout contract holds unchanged.

          `data-overflow` ('', 'left', 'right', 'both') drives the mask-image
          fade from the stylesheet (index.css, `.markdown-table
          .overflow-x-auto[data-overflow=…]`) — the gradient lives there, not as
          an inline-style string here. It also mirrors the live state for the
          unit test, exactly as ThinkingBlock mirrors its fade with
          `data-clipped`. */}
      <div
        ref={setScroller}
        data-testid="table-scroller"
        data-overflow={edges.left && edges.right ? 'both' : edges.left ? 'left' : edges.right ? 'right' : ''}
        className="relative overflow-x-auto"
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- the tab stop IS the fix (see `keyboardStop` above): a scroller that hides columns and holds nothing focusable cannot be reached by keyboard outside Chromium, and axe's scrollable-region-focusable asks for the explicit stop.
        tabIndex={keyboardStop ? 0 : undefined}
        role={keyboardStop ? 'region' : undefined}
        aria-label={keyboardStop ? i18nT('components.markdownRenderer.table_region') : undefined}
      ><table {...sp(node)} ref={setTable} style={columns.tableStyle} className={columns.resized
        // A narrowed fixed-layout column clips its content instead of painting
        // it over the neighbour; a header label ellipsizes (it never wraps).
        ? 'min-w-full border-collapse text-sm [overflow-wrap:normal] [word-break:normal] [&_tbody>tr:last-child>td]:border-b-0 [&_th]:overflow-hidden [&_th]:text-ellipsis [&_td]:overflow-hidden'
        : 'min-w-full border-collapse text-sm [overflow-wrap:normal] [word-break:normal] [&_tbody>tr:last-child>td]:border-b-0'}>{columns.colgroup}{children}</table>{columns.grips}</div>
      <div className={`mc-md-chrome mt-0.5 flex items-center justify-end gap-1 select-none opacity-0 group-hover/table:opacity-100 group-focus-within/table:opacity-100 transition-opacity ${HOVER_NONE_ACTIONS_ROW_CLS}`}>
        {/* Shown only where a table can widen (index.css: a top-level
            assistant table in an unbordered transcript bubble); everywhere
            else `.markdown-table-expand` stays display:none. The visible word
            flips Widen/Narrow, so the accessible name and title flip with it
            (a voice-control user says the word they see); `aria-expanded`
            still carries the state. */}
        <button type="button" data-testid="table-expand" className={`markdown-table-expand ${TABLE_ACTION_BTN_CLS}`}
          onClick={toggleExpanded} aria-expanded={expanded}
          title={expanded ? i18nT('components.markdownRenderer.narrow_table') : i18nT('components.markdownRenderer.expand_table')}
          aria-label={expanded ? i18nT('components.markdownRenderer.narrow_table') : i18nT('components.markdownRenderer.expand_table')}>
          {expanded ? <FoldHorizontal size={13} aria-hidden="true" /> : <UnfoldHorizontal size={13} aria-hidden="true" />}
          <span aria-hidden="true">{expanded ? i18nT('components.markdownRenderer.collapse_table_word') : i18nT('components.markdownRenderer.expand_table_word')}</span>
        </button>
        <button type="button" data-testid="table-copy-markdown" className={TABLE_ACTION_BTN_CLS} onClick={() => copy('markdown')} title={label('markdown')} aria-label={label('markdown')}>
          {glyph('markdown', Copy)}
          <span aria-hidden="true">{word('markdown')}</span>
        </button>
        <button type="button" data-testid="table-copy-csv" className={TABLE_ACTION_BTN_CLS} onClick={() => copy('csv')} title={label('csv')} aria-label={label('csv')}>
          {glyph('csv', FileSpreadsheet)}
          <span aria-hidden="true">{word('csv')}</span>
        </button>
      </div>
      {/* No hand-off on either notice, for the same reason as `MermaidBlock`'s:
          this renderer is embedded in hosts holding unsaved drafts it cannot
          identify -- MarkdownPanel's editable preview, the chat composer -- so
          navigating to the chat could discard what the user typed. Dismissable,
          like the mermaid copy notice: one refused clipboard or storage write
          must not leave a permanent red line under the table in the transcript. */}
      {outcome.state === 'failed' && (
        <ErrorNotice variant="inline" className="mc-md-chrome mt-1" message={i18nT('components.markdownRenderer.copy_failed')} onDismiss={() => setOutcome({ state: 'idle' })} />
      )}
      {widthSaveFailed && (
        <ErrorNotice variant="inline" className="mc-md-chrome mt-1" message={i18nT('components.markdownRenderer.table_width_not_saved')} onDismiss={() => setWidthSaveFailed(false)} />
      )}
    </div>
  )
}
