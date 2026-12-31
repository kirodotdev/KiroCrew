import { useEffect, useRef, useState, memo, useId } from 'react'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { OverlayPortal } from './overlayRoot'
import { AnimatePresence, motion } from 'framer-motion'
import { ChevronRight } from 'lucide-react'
import type { PasteBlock } from '../utils/pasteTokens'
import { isTouchDevice } from '../utils/isTouchDevice'
import { PREVIEW_OPEN_DELAY_MS, PREVIEW_MAX_HEIGHT, PASTE_MARKDOWN_MAX_CHARS } from './pastePreviewConstants'
import PastePreviewTooltip from './PastePreviewTooltip'
import { usePreviewScrollDismiss } from './usePreviewScrollDismiss'

import MarkdownRenderer from './MarkdownRenderer'

import { i18nT } from '../i18n/t'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'

/**
 * Inline chip shown in a sent user bubble in place of a collapsed-paste token.
 *
 * Visual: tight accent-colored inline text matching body font. Click toggles an
 * animated inline reveal of the full content with a rounded accent bar gutter.
 * The content renders as markdown, as the rest of the sent message does, so a
 * pasted table or list reads as one. No popups, no overlays.
 *
 * Hovering (or keyboard-focusing) the collapsed chip shows a small floating
 * preview of the first PREVIEW_MAX_LINES lines, so a paste can be identified
 * without expanding it. The preview renders through a portal to the body-level overlay root,
 * anchored to the chip's viewport rect — the message bubble ancestors clip
 * overflow, so an in-tree absolutely-positioned panel would be invisible. It
 * is suppressed while the block is expanded (the full content is already
 * visible) and dismisses on mouse-out/blur, and on a scroll that moves the chip.
 */
function PastedChip({ block }: { block: PasteBlock }) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const [expanded, setExpanded] = useState(false)
  const [anchor, setAnchor] = useState<{ left: number; top: number; below: boolean } | null>(null)
  const btnRef = useRef<HTMLButtonElement | null>(null)
  const openTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const panelId = useId()

  // Clear any pending open-timer on unmount so a hover right before unmount
  // can't fire setState afterwards.
  useEffect(() => () => { if (openTimer.current) clearTimeout(openTimer.current) }, [])

  // The portal panel is position:fixed against the viewport, so a scroll that
  // moved the chip would leave it floating detached from it — dismiss instead.
  usePreviewScrollDismiss(anchor !== null, () => btnRef.current, () => setAnchor(null))

  // Escape dismisses the preview through the Escape stack (issue #25202), so
  // one press closes only the preview and not also a layer under it.
  useEscapeLayer(anchor !== null, e => {
    if (e.isComposing) return 'yield'
    setAnchor(null)
    if (openTimer.current) { clearTimeout(openTimer.current); openTimer.current = null }
    return 'take'
  }, ESCAPE_PRIORITY.flyout)

  // A pointerdown outside dismisses the preview (mirrors McpInfoButton).
  useEffect(() => {
    if (!anchor) return
    const onPointerDown = (e: PointerEvent) => {
      if (btnRef.current?.contains(e.target as Node)) return
      setAnchor(null)
      if (openTimer.current) { clearTimeout(openTimer.current); openTimer.current = null }
    }
    document.addEventListener('pointerdown', onPointerDown)
    return () => document.removeEventListener('pointerdown', onPointerDown)
  }, [anchor])

  const scheduleOpen = () => {
    if (expanded) return
    if (isTouchDevice()) return
    if (openTimer.current) clearTimeout(openTimer.current)
    openTimer.current = setTimeout(() => {
      const r = btnRef.current?.getBoundingClientRect()
      if (!r) return
      // Flip above the chip when there's not enough viewport room below.
      const below = window.innerHeight - r.bottom >= PREVIEW_MAX_HEIGHT + 24
      setAnchor({ left: r.left, top: below ? r.bottom + 4 : r.top - 4, below })
    }, PREVIEW_OPEN_DELAY_MS)
  }
  const cancelOpen = () => {
    if (openTimer.current) clearTimeout(openTimer.current)
    openTimer.current = null
    setAnchor(null)
  }

  const previewOpen = !!anchor && !expanded

  return (
    <span style={{ display: 'block' }} data-paste-seq={block.seq}>
      <button
        ref={btnRef}
        type="button"
        onClick={() => { cancelOpen(); setExpanded(v => !v) }}
        onMouseEnter={scheduleOpen}
        onMouseLeave={cancelOpen}
        onFocus={scheduleOpen}
        onBlur={cancelOpen}
        className="inline-flex items-center gap-0.5 align-baseline p-0 bg-transparent border-none text-accent text-[12px] cursor-pointer hover:text-accent-hover transition-colors focus-ring-accent rounded-sm"
        aria-expanded={expanded}
        aria-describedby={previewOpen ? panelId : undefined}
        aria-label={expanded
          ? i18nT('components.pastedChip.collapse_pasted_lines', { count: block.lines })
          : i18nT('components.pastedChip.expand_pasted_lines', { count: block.lines })}
        title={expanded ? i18nT('components.pastedChip.collapse_paste') : i18nT('components.pastedChip.expand_paste')}
      >
        <ChevronRight
          size={12}
          aria-hidden
          className={`shrink-0 transition-transform ${expanded ? 'rotate-90' : ''}`}
        />
        {i18nT('components.pastedChip.paste_lines', { seq: block.seq, count: block.lines })}
      </button>
      <OverlayPortal>
        <PastePreviewTooltip open={previewOpen} panelId={panelId} anchor={anchor} content={block.content} seq={block.seq} escapeOwner />
      </OverlayPortal>
      <AnimatePresence initial={false}>
        {expanded && (
          <motion.div
            key="expanded"
            initial={{ height: 0, width: 0, opacity: 0, marginTop: 0, marginBottom: 0 }}
            animate={{ height: 'auto', width: 'auto', opacity: 1, marginTop: 6, marginBottom: 4 }}
            exit={{ height: 0, width: 0, opacity: 0, marginTop: 0, marginBottom: 0 }}
            transition={{ type: 'spring', damping: 26, stiffness: 280, mass: 0.8 }}
            style={{ overflow: 'hidden' }}
          >
            <div className="max-h-[280px] overflow-auto">
              {block.content.length > PASTE_MARKDOWN_MAX_CHARS ? (
                <div className="flex gap-3 py-1 text-[12px] font-mono text-muted leading-[1.55] whitespace-pre-wrap" style={{ wordBreak: 'break-word' }} data-testid="pasted-chip-raw">
                  <span aria-hidden className="w-[3px] shrink-0 self-stretch rounded-full bg-accent" />
                  <span className="flex-1 min-w-0">{block.content}</span>
                </div>
              ) : (
                // The same rendering as the rest of a sent message
                // (renderFileSegment): what was pasted reads as the message did.
                <div className="flex gap-3 py-1" data-testid="pasted-chip-markdown">
                  <span aria-hidden className="w-[3px] shrink-0 self-stretch rounded-full bg-accent" />
                  <div className="flex-1 min-w-0"><MarkdownRenderer content={block.content} softBreaks compactImages /></div>
                </div>
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </span>
  )
}

export default memo(PastedChip)
