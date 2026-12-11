/**
 * The surface's pieces of a canvas page, for `CanvasArtifactBody` to place:
 *
 * - `hostTools`: the **ghost** dock tool, which opens a small input to the board's
 *   chat just above the dock;
 * - `aboveDock`: that input, while it is open and the chat is not open beside the
 *   board. Its expand button opens the chat in the page's right column;
 * - `overlay`: the section stickers: protection and agent status (`SurfaceOverlay`);
 * - `menuItems`: Protect / Let agents edit, for the section under a right-click;
 * - `notice`: a failed surface write.
 *
 * The board's chat is the artifact's companion chat (the header's chat button):
 * on a live canvas it is adopted as the surface's conductor the first time the
 * person talks to the board, from the ghost's input or by opening that chat. The
 * page owns the companion; this hook gets it as `companion`. A past version has no
 * surface to act on.
 */

import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import ErrorNotice from '../../ErrorNotice'
import { KiroGhostMark } from '../../KiroGhostMark'
import type { ExtraMenuItem } from '../CanvasContextMenu'
import type { HostTool, OverlayView } from '../CanvasEditor'
import type { Pt, Shape } from '../canvasModel'
import SurfaceConductorBar from './SurfaceConductorBar'
import { isWorkBoard } from '../workLook'
import SurfaceOverlay from './SurfaceOverlay'
import { isProtected, sectionAt } from './surfaceModel'
import WorkInProgress from './WorkInProgress'
import { useCanvasSurface } from './useCanvasSurface'

/** The artifact page's companion chat, as the board sees it. */
export interface CanvasCompanion {
  /** The companion chat's slot, or null while it has none. */
  slotKey: string | null
  /** Creates the companion chat; resolves to its slot key, or null when that failed. */
  create: () => Promise<string | null>
  /** Opens the companion chat in the page's right column. */
  openChat: () => void
  /** Closes it there. */
  closeChat: () => void
  /** The companion chat is open in the page's right column. */
  chatOpen: boolean
}

interface Args {
  slug: string
  isCurrent: boolean
  shapes: readonly Shape[]
  companion?: CanvasCompanion
  /** Run before each message to the conductor: the page saves the board, so the
   *  conductor reads a mode just picked. */
  beforeSend?: () => Promise<unknown>
  /** The board's mode: a Work board shows the work going on on it. */
  mode?: string
}

export function useCanvasSurfaceUi({ slug, isCurrent, shapes, companion, beforeSend, mode }: Args) {
  const { t } = useTranslation()
  const live = isCurrent && !!companion
  const s = useCanvasSurface(slug, isCurrent)
  const [conductorOpen, setConductorOpen] = useState(false)
  const [conductorRunning, setConductorRunning] = useState(false)
  const [queued, setQueued] = useState<{ id: number; text: string } | null>(null)
  // Something was sent to the conductor from this page, or the picker was skipped.
  const [started, setStarted] = useState(false)
  const chatOpen = !!companion?.chatOpen
  const companionKey = companion?.slotKey ?? null
  const conductorKey = s.surface?.conductor?.conversation ?? null
  const adopted = !!companionKey && conductorKey === companionKey

  // Opening the companion chat on the live board makes it the board's chat.
  const { adopt } = s
  useEffect(() => {
    if (!live || !chatOpen || !companionKey || s.loading || adopted) return
    void adopt(companionKey)
  }, [live, chatOpen, companionKey, s.loading, adopted, adopt])

  const hostTools: HostTool[] = !live ? [] : [
    {
      id: 'conductor',
      mode: 'toggle',
      key: 'G',
      icon: <KiroGhostMark size={20} />,
      label: t('components.canvasSurface.tool_conductor'),
      // The ghost is the board's one way into its chat: lit while the input or the
      // chat column is open, and turning it off closes whichever is.
      active: conductorOpen || chatOpen,
      onToggle: () => {
        if (chatOpen) { companion?.closeChat(); setConductorOpen(false); return }
        setConductorOpen(v => !v)
      },
    },
  ]

  const ensure = useCallback(async () => {
    if (!companion) return null
    const key = companion.slotKey ?? await companion.create()
    return key ? adopt(key) : null
  }, [companion, adopt])

  const aboveDock: ReactNode = conductorOpen && !chatOpen && live ? (
    <SurfaceConductorBar
      conversation={adopted ? companionKey : null}
      ensure={ensure}
      onOpenFull={() => companion?.openChat()}
      onClose={() => setConductorOpen(false)}
      onRunning={setConductorRunning}
      queued={queued}
      onSend={() => { setStarted(true); return beforeSend?.() }}
    />
  ) : null

  // The ghost's input is open on a board that is not a surface yet: the page offers
  // the board modes as an empty state until something is sent.
  const choosingMode = conductorOpen && !chatOpen && live && !started && !s.loading && !s.surface?.conductor
  const startWith = useCallback((text: string) => setQueued(q => ({ id: (q?.id ?? 0) + 1, text })), [])
  const skipChoosing = useCallback(() => setStarted(true), [])

  // A Work board also shows the work going on on it: rings on the shapes being worked
  // on and a caption saying what is being done.
  const overlay = s.surface
    ? (view: OverlayView) => (
      <>
        <SurfaceOverlay record={s.surface!} shapes={shapes} view={view} />
        {isWorkBoard(mode) && <WorkInProgress record={s.surface!} shapes={shapes} view={view} />}
      </>
    )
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

  // The person is talking to the board: the ghost's input or the board's chat beside
  // it is open. Changes then play on the board.
  const conversing = live && (conductorOpen || chatOpen)
  const agentRunning = conversing && conductorOpen && !chatOpen && conductorRunning
  return {
    hostTools, aboveDock, overlay, menuItems, notice, conversing, agentRunning,
    choosingMode, startWith, skipChoosing, surfaceId: s.surface?.id ?? null,
  }
}
