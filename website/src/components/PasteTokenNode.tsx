import { useEffect, useId, useRef, useState } from 'react'
import { OverlayPortal } from './overlayRoot'
import { useLexicalComposerContext } from '@lexical/react/LexicalComposerContext'
import { useLexicalNodeSelection } from '@lexical/react/useLexicalNodeSelection'
import {
  $applyNodeReplacement,
  $createLineBreakNode,
  $createNodeSelection,
  $createTextNode,
  $getNodeByKey,
  $getRoot,
  $getSelection,
  $isNodeSelection,
  $isTextNode,
  $setSelection,
  DecoratorNode,
  type EditorConfig,
  type LexicalEditor,
  type LexicalNode,
  type LineBreakNode,
  type TextNode,
  type NodeKey,
  type SerializedLexicalNode,
} from 'lexical'
import type { JSX } from 'react'
import PastePreviewTooltip from './PastePreviewTooltip'
import { usePreviewScrollDismiss } from './usePreviewScrollDismiss'
import { PREVIEW_MAX_HEIGHT, PREVIEW_OPEN_DELAY_MS } from './pastePreviewConstants'
import { blockExpansion, formatToken, type PasteBlock } from '../utils/pasteTokens'
import { i18nT } from '../i18n/t'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import Clickable from './Clickable'

export type SerializedPasteTokenNode = SerializedLexicalNode & {
  block: PasteBlock
  type: 'paste-token'
  version: 1
}

/** Convert plain text into Lexical nodes: one TextNode per non-empty line,
 *  a LineBreakNode between lines. The one place the composer turns text into
 *  nodes, shared by the draft loader and paste-chip expansion. */
export function appendPlainText(text: string, append: (node: TextNode | LineBreakNode) => void): void {
  const lines = text.split('\n')
  lines.forEach((line, index) => {
    if (line) append($createTextNode(line))
    if (index < lines.length - 1) append($createLineBreakNode())
  })
}

/** The offset of `node` in the root's text content. */
export function $nodeStartOffset(node: LexicalNode): number {
  let offset = 0
  let current: LexicalNode | null = node
  while (current) {
    let sibling = current.getPreviousSibling()
    while (sibling) {
      offset += sibling.getTextContentSize()
      sibling = sibling.getPreviousSibling()
    }
    current = current.getParent()
  }
  return offset
}

/** Replace the paste-token node `nodeKey` with the text the draft would send
 *  for it (`blockExpansion`, as the textarea composer's expansion does) as
 *  plain text (one TextNode per line, LineBreakNodes between them) and put the
 *  caret right after the inserted text. A no-op when the key is not a paste
 *  token. */
export function $expandPasteTokenNode(nodeKey: NodeKey): void {
  const node = $getNodeByKey(nodeKey)
  if (!$isPasteTokenNode(node)) return
  const draft = $getRoot().getTextContent()
  const start = $nodeStartOffset(node)
  const text = blockExpansion(draft, start, start + node.getTextContentSize(), node.getBlock())
  const parts: LexicalNode[] = []
  appendPlainText(text, part => parts.push(part))
  const [first, ...rest] = parts
  if (!first) {
    node.selectNext(0, 0)
    node.remove()
    return
  }
  node.replace(first)
  let last = first
  for (const part of rest) {
    last.insertAfter(part)
    last = part
  }
  if ($isTextNode(last)) last.select()
  else last.selectNext(0, 0)
}

function PasteTokenChip({ block, nodeKey }: { block: PasteBlock; nodeKey: NodeKey }) {
  useLanguageGeneration()
  const serializedLabel = i18nT('components.pastedChip.paste_lines', { seq: block.seq, count: block.lines })
  const displayLabel = serializedLabel.replace(/^\[\s*/, '').replace(/\s*\]$/, '')
  const [editor] = useLexicalComposerContext()
  const [selected] = useLexicalNodeSelection(nodeKey)
  const [anchor, setAnchor] = useState<{ left: number; top: number; below: boolean } | null>(null)
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const panelId = useId()

  const closePreview = () => {
    if (timerRef.current) clearTimeout(timerRef.current)
    timerRef.current = null
    setAnchor(null)
  }

  const openPreview = () => {
    if (timerRef.current) clearTimeout(timerRef.current)
    timerRef.current = null
    const nodeElement = editor.getElementByKey(nodeKey)
    if (!nodeElement) return
    const rect = nodeElement.getBoundingClientRect()
    const below = window.innerHeight - rect.bottom >= PREVIEW_MAX_HEIGHT + 24
    setAnchor({ left: rect.left, top: below ? rect.bottom + 4 : rect.top - 4, below })
  }

  const schedulePreview = () => {
    if (timerRef.current) clearTimeout(timerRef.current)
    timerRef.current = setTimeout(openPreview, PREVIEW_OPEN_DELAY_MS)
  }

  useEffect(() => () => {
    if (timerRef.current) clearTimeout(timerRef.current)
  }, [])

  usePreviewScrollDismiss(anchor !== null, () => editor.getElementByKey(nodeKey), () => setAnchor(null))

  const previewOpen = anchor !== null
  const actionLabel = i18nT(previewOpen ? 'components.pastedChip.hide_paste_preview' : 'components.pastedChip.show_paste_preview')
  return (
    <>
      <Clickable
        contentEditable={false}
        data-testid={`paste-token-${block.seq}`}
        data-paste-seq={block.seq}
        aria-label={`${actionLabel}: ${displayLabel}`}
        title={actionLabel}
        aria-expanded={previewOpen}
        aria-describedby={previewOpen ? panelId : undefined}
        onKeyDown={(event) => {
          if (event.key !== 'Backspace' && event.key !== 'Delete') return
          event.preventDefault()
          closePreview()
          editor.update(() => { $getNodeByKey(nodeKey)?.remove() })
        }}
        onClick={(event) => {
          event?.preventDefault()
          // A read-only editor keeps its state untouched: the click still
          // toggles the preview, but does not select the chip. A double-click
          // sends two clicks first, so this also keeps that gesture inert.
          if (editor.isEditable()) {
            const extend = event?.shiftKey ?? false
            editor.update(() => {
              const current = $getSelection()
              const selection = extend && $isNodeSelection(current) ? current : $createNodeSelection()
              if (!selection.has(nodeKey)) selection.add(nodeKey)
              $setSelection(selection)
            })
          }
          if (previewOpen) closePreview()
          else openPreview()
        }}
        // A double-click inserts the full pasted text in the chip's place, the
        // same gesture the textarea composer honours (pasteEditor's
        // handleTextareaClick) and the preview hint names. The block drops out
        // of the sidecar on its own: the composer derives it from the nodes.
        onDoubleClick={(event) => {
          if (!editor.isEditable()) return
          event.preventDefault()
          closePreview()
          editor.update(() => { $expandPasteTokenNode(nodeKey) })
          editor.focus()
        }}
        // Opened from the pointer's own enter, not from mouseenter: a tap's
        // replayed mouseenter would open the preview mid-tap (iOS then drops
        // the click), and a touch pointerenter is skipped here. A mouse or pen
        // still previews on hover, on a touch device too; the tap toggles the
        // preview through onClick, and keyboard focus still previews.
        onPointerEnter={(event) => { if (event.pointerType !== 'touch') schedulePreview() }}
        onMouseLeave={closePreview}
        onFocus={schedulePreview}
        onBlur={closePreview}
        className={`inline-flex max-w-full items-center rounded-md border px-1.5 py-0.5 align-baseline text-[12px] font-body leading-none cursor-default select-none transition-colors focus-ring-accent ${selected ? 'border-accent bg-accent-subtle text-accent' : 'border-border bg-accent-subtle text-text'}`}
      >
        {displayLabel}
      </Clickable>
      <OverlayPortal>
        <PastePreviewTooltip
          open={previewOpen}
          panelId={panelId}
          anchor={anchor}
          content={block.content}
          seq={block.seq}
          testIdPrefix="lexical-paste-preview"
        />
      </OverlayPortal>
    </>
  )
}

export class PasteTokenNode extends DecoratorNode<JSX.Element> {
  __block: PasteBlock

  static getType(): string {
    return 'paste-token'
  }

  static clone(node: PasteTokenNode): PasteTokenNode {
    return new PasteTokenNode(node.__block, node.__key)
  }

  static importJSON(serializedNode: SerializedPasteTokenNode): PasteTokenNode {
    return $createPasteTokenNode(serializedNode.block)
  }

  constructor(block: PasteBlock, key?: NodeKey) {
    super(key)
    this.__block = block
  }

  exportJSON(): SerializedPasteTokenNode {
    return {
      ...super.exportJSON(),
      block: this.__block,
      type: 'paste-token',
      version: 1,
    }
  }

  createDOM(_config: EditorConfig): HTMLElement {
    const element = document.createElement('span')
    element.contentEditable = 'false'
    element.dataset.pasteTokenId = this.__block.id
    element.style.display = 'inline'
    return element
  }

  updateDOM(): false {
    return false
  }

  decorate(_editor: LexicalEditor, _config: EditorConfig): JSX.Element {
    return <PasteTokenChip block={this.__block} nodeKey={this.__key} />
  }

  getTextContent(): string {
    return formatToken(this.__block)
  }

  getBlock(): PasteBlock {
    return this.getLatest().__block
  }

  isInline(): true {
    return true
  }
}

export function $createPasteTokenNode(block: PasteBlock): PasteTokenNode {
  return $applyNodeReplacement(new PasteTokenNode(block))
}

export function $isPasteTokenNode(node: unknown): node is PasteTokenNode {
  return node instanceof PasteTokenNode
}
