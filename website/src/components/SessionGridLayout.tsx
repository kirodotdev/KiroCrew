import { Fragment, useEffect, useRef, type ReactNode } from 'react'
import { usePointerDrag } from '../hooks/usePointerDrag'
import type { GridNode, GridLeaf, GridSplit } from '../hooks/useSessionGrid'

const DIVIDER = 6 // px — draggable separator thickness between sibling panes

/**
 * SessionGridLayout — recursive "terminal split" renderer.
 *
 * Walks the split tree from useSessionGrid: a leaf renders via `renderLeaf`; a
 * split tiles its children along one axis (dir 'col' → left→right with vertical
 * dividers, dir 'row' → top→bottom with horizontal dividers) using flex-grow
 * ratios from the node's `sizes`. Each split owns its dividers, so dragging one
 * resizes only that split's two adjacent children (per-node resize, tmux style).
 * Layout-only: it never knows what a leaf contains.
 */
export default function SessionGridLayout({
  node,
  renderLeaf,
  onResize,
  ownsTopLeft = true,
  ownsTopRight = true,
}: {
  node: GridNode
  renderLeaf: (leaf: GridLeaf, ownsTopLeft: boolean) => ReactNode
  onResize: (splitId: string, index: number, deltaFrac: number) => void
  /** Whether this subtree reaches the surface's top-left corner. Exactly one
   *  leaf inherits it: the pane that hosts the shell's leading control (the
   *  sessions-sidebar toggle) or reserves its space. */
  ownsTopLeft?: boolean
  /** The opposite top corner, used to keep its header clear of a right rail. */
  ownsTopRight?: boolean
}) {
  if (node.type === 'leaf') {
    // The `data-split-*` marks are where the sidebar's session drag finds the
    // panes to drop on (SplitPaneDropZones).
    return (
      <div
        data-split-leaf={node.id}
        data-split-slot={node.kind === 'session' ? node.slot : undefined}
        data-split-top-left={ownsTopLeft ? '' : undefined}
        data-split-top-right={ownsTopRight ? '' : undefined}
        className="group/split-pane relative h-full w-full min-w-0 min-h-0 overflow-hidden"
      >
        {renderLeaf(node, ownsTopLeft)}
      </div>
    )
  }
  return <SplitContainer node={node} renderLeaf={renderLeaf} onResize={onResize} ownsTopLeft={ownsTopLeft} ownsTopRight={ownsTopRight} />
}

function SplitContainer({
  node,
  renderLeaf,
  onResize,
  ownsTopLeft,
  ownsTopRight,
}: {
  node: GridSplit
  renderLeaf: (leaf: GridLeaf, ownsTopLeft: boolean) => ReactNode
  onResize: (splitId: string, index: number, deltaFrac: number) => void
  ownsTopLeft: boolean
  ownsTopRight: boolean
}) {
  const ref = useRef<HTMLDivElement>(null)
  // Teardown for an in-progress divider drag, invoked on unmount so closing a
  // pane mid-drag still removes the overlay + window listeners (no leak).
  useEffect(() => () => { document.body.style.cursor = '' }, [])

  const horizontal = node.dir === 'col' // children flow left→right

  // Per-divider resize via Pointer Events (mouse + touch + pen). One hook
  // instance serves every divider in this split: pointerdown records which
  // divider (data-divider-index) plus the split's extent and start position;
  // onMove applies the fractional delta to that divider. setPointerCapture keeps
  // the drag glued to the handle even over iframe/canvas children, so no
  // full-screen overlay is needed.
  const dragState = useRef<{ index: number; extent: number; last: number } | null>(null)
  const gridResize = usePointerDrag({
    threshold: 0,
    onStart: (e) => {
      const el = ref.current
      if (!el) { dragState.current = null; return }
      const rect = el.getBoundingClientRect()
      const extent = horizontal ? rect.width : rect.height
      if (extent <= 0) { dragState.current = null; return }
      const index = Number((e.currentTarget as HTMLElement).dataset.dividerIndex)
      dragState.current = { index, extent, last: horizontal ? e.clientX : e.clientY }
      document.body.style.cursor = horizontal ? 'col-resize' : 'row-resize'
    },
    onMove: ({ x, y }) => {
      const st = dragState.current
      if (!st) return
      const pos = horizontal ? x : y
      const d = (pos - st.last) / st.extent
      if (d !== 0) { onResize(node.id, st.index, d); st.last = pos }
    },
    onEnd: () => {
      dragState.current = null
      document.body.style.cursor = ''
    },
  })

  return (
    <div
      ref={ref}
      className="flex h-full w-full min-w-0 min-h-0"
      style={{ flexDirection: horizontal ? 'row' : 'column' }}
    >
      {node.children.map((child, i) => (
        <Fragment key={child.id}>
          <div
            className="min-w-0 min-h-0 overflow-hidden"
            style={{ flexGrow: node.sizes[i] ?? 1, flexBasis: 0, flexShrink: 1 }}
          >
            <SessionGridLayout
              node={child}
              renderLeaf={renderLeaf}
              onResize={onResize}
              // Top-left is the first child along either axis.
              ownsTopLeft={ownsTopLeft && i === 0}
              // Top-right is the last child horizontally, the first vertically.
              ownsTopRight={ownsTopRight && i === (horizontal ? node.children.length - 1 : 0)}
            />
          </div>
          {i < node.children.length - 1 && (
            <div
              {...gridResize}
              data-divider-index={i}
              onPointerDown={(e) => { e.stopPropagation(); gridResize.onPointerDown(e) }}
              className={`shrink-0 flex items-center justify-center group/div ${horizontal ? 'cursor-col-resize' : 'cursor-row-resize'}`}
              style={{ ...(horizontal ? { width: DIVIDER } : { height: DIVIDER }), touchAction: 'none' }}
              role="separator"
              aria-orientation={horizontal ? 'vertical' : 'horizontal'}
            >
              {/* Visual bar only — the 6px parent is the hit area and stays
                  full-length. The bar's ends are inset by the panes' border
                  radius (rounded-lg = 8px, so 16px total) so it spans exactly
                  the straight segment of the adjacent pane borders instead of
                  overshooting past where they curve away at the corners.
                  group-active: a pressed style is what makes Chromium treat the
                  divider as a touch target. */}
              <div
                className={`bg-border group-hover/div:bg-accent group-active/div:bg-accent-hover transition-colors rounded-full ${horizontal ? 'w-[2px] h-[calc(100%-16px)]' : 'h-[2px] w-[calc(100%-16px)]'}`}
              />
            </div>
          )}
        </Fragment>
      ))}
    </div>
  )
}
