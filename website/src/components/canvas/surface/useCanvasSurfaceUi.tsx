/**
 * The surface's pieces of a canvas page, for `CanvasArtifactBody` to place:
 *
 * - `hostTools`: the **ghost** dock tool, which opens the surface conductor's input
 *   just above the dock;
 * - `aboveDock`: that conductor input, while it is open and not expanded. Its
 *   expand button is the one way into the conductor's sidebar view, which hides
 *   the input; the sidebar's X goes back to the input;
 * - `overlay`: the section stickers: protection and agent status (`SurfaceOverlay`);
 * - `menuItems`: Protect / Let agents edit, for the section under a right-click;
 * - `notice`: a failed surface write;
 * - `panel`: the conductor's conversation, for the page's right column;
 *   `closePanel` closes it when the page gives that column to something else.
 *
 * The page's companion chat (its own button in the header) is a different
 * conversation and is left alone. Only on the live canvas: a past version has no
 * surface to act on.
 */

import { useCallback, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import ErrorNotice from '../../ErrorNotice'
import { KiroGhostMark } from '../../KiroGhostMark'
import type { ExtraMenuItem } from '../CanvasContextMenu'
import type { HostTool, OverlayView } from '../CanvasEditor'
import type { Pt, Shape } from '../canvasModel'
import SurfaceChatPanel from './SurfaceChatPanel'
import SurfaceConductorBar from './SurfaceConductorBar'
import SurfaceOverlay from './SurfaceOverlay'
import { isProtected, sectionAt } from './surfaceModel'
import { useCanvasSurface } from './useCanvasSurface'

interface Args {
  slug: string
  isCurrent: boolean
  shapes: readonly Shape[]
  /** Run before each message to the conductor: the page saves the board, so the
   *  conductor reads a mode just picked. */
  beforeSend?: () => Promise<unknown>
}

export function useCanvasSurfaceUi({ slug, isCurrent, shapes, beforeSend }: Args) {
  const { t } = useTranslation()
  const s = useCanvasSurface(slug, isCurrent)
  // The conductor's conversation open in the page's right column, by slot key.
  const [expanded, setExpanded] = useState<string | null>(null)
  const [conductorOpen, setConductorOpen] = useState(false)
  const [conductorRunning, setConductorRunning] = useState(false)
  const [queued, setQueued] = useState<{ id: number; text: string } | null>(null)
  // Something was sent to the conductor from this page, or the picker was skipped.
  const [started, setStarted] = useState(false)

  const hostTools: HostTool[] = !isCurrent ? [] : [
    {
      id: 'conductor',
      mode: 'toggle',
      key: 'G',
      icon: <KiroGhostMark size={20} />,
      label: t('components.canvasSurface.tool_conductor'),
      active: conductorOpen,
      onToggle: () => {
        if (conductorOpen) setExpanded(null)
        setConductorOpen(v => !v)
      },
    },
  ]

  const conductorTitle = t('components.canvasSurface.conductor')
  const conductorExpanded = expanded !== null
  const aboveDock: ReactNode = conductorOpen && !conductorExpanded && isCurrent ? (
    <SurfaceConductorBar
      conversation={s.surface?.conductor?.conversation ?? null}
      ensure={() => s.conductor(conductorTitle)}
      onOpenFull={key => setExpanded(key)}
      onClose={() => setConductorOpen(false)}
      onRunning={setConductorRunning}
      queued={queued}
      onSend={() => { setStarted(true); return beforeSend?.() }}
    />
  ) : null

  // The conductor is open on a board that is not a surface yet: the page offers
  // the board modes as an empty state until something is sent.
  const choosingMode = conductorOpen && !conductorExpanded && isCurrent && !started && !s.loading && !s.surface?.conductor
  const startWith = useCallback((text: string) => setQueued(q => ({ id: (q?.id ?? 0) + 1, text })), [])
  const skipChoosing = useCallback(() => setStarted(true), [])

  const overlay = s.surface
    ? (view: OverlayView) => <SurfaceOverlay record={s.surface!} shapes={shapes} view={view} />
    : undefined

  const menuItems = (at: Pt, ids: string[]): ExtraMenuItem[] => {
    const picked = shapes.find(x => ids.includes(x.id) && x.kind === 'section') ?? sectionAt(shapes, at)
    if (!picked || !isCurrent) return []
    const locked = !!s.surface && isProtected(s.surface, picked.id)
    return [{
      id: 'surface-protect',
      label: locked ? t('components.canvasSurface.unprotect') : t('components.canvasSurface.protect'),
      disabled: s.busy,
      onSelect: () => { void s.setProtected(picked.id, !locked) },
    }]
  }

  const notice: ReactNode = s.error
    ? <ErrorNotice title={t('components.canvasSurface.error_title')} message={s.error} onDismiss={s.clearError} />
    : null

  /** Closes the conductor's conversation in the column; it collapses back to its input above the dock. */
  const expandedRef = useRef(expanded)
  expandedRef.current = expanded
  const closePanel = useCallback(() => {
    if (expandedRef.current !== null) setConductorOpen(true)
    setExpanded(null)
  }, [])
  const panel: ReactNode = expanded !== null && isCurrent
    ? <SurfaceChatPanel slotKey={expanded} title={conductorTitle} onClose={closePanel} />
    : null

  // The person is talking to the board's conductor: its input or its conversation
  // beside the board is open. Changes then play on the board.
  const conversing = isCurrent && (conductorOpen || conductorExpanded)
  const agentRunning = conversing && conductorOpen && !conductorExpanded && conductorRunning
  return {
    hostTools, aboveDock, overlay, menuItems, notice, panel, closePanel, conversing, agentRunning,
    choosingMode, startWith, skipChoosing,
  }
}
