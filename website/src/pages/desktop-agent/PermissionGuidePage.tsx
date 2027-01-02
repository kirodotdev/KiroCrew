import { useQuery } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { motion } from 'framer-motion'
import { ArrowUp, GripVertical, X } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn, IconButton } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import type { AskableGrant } from '../settings/computerUseSetup'
import { useIslandDocument } from './useIslandWindow'

/** The tile the desktop app answers: its bundle's name and Finder icon. */
export interface GuideTile {
  name: string
  /** A `data:image/png` URL, or '' when the icon could not be read. */
  icon: string
}

/** The tile. Rejects when there is no bridge, when the call was refused, and
 *  when the answer is not a tile: main answers null only when it could not read
 *  one, since it shows no guide without a bundle to name. Only an image data URL
 *  is kept as the icon. */
export async function readGuideTile(): Promise<GuideTile> {
  const api = window.permissionGuideAPI
  if (typeof api?.tile !== 'function') throw new Error('permission-guide:tile is not offered here')
  const answer: unknown = await api.tile()
  if (!answer || typeof answer !== 'object') throw new Error('permission-guide:tile answered no tile')
  const { name, icon } = answer as Record<string, unknown>
  if (typeof name !== 'string' || !name) throw new Error('permission-guide:tile answered no name')
  return { name, icon: typeof icon === 'string' && icon.startsWith('data:image/') ? icon : '' }
}

const TILE_QK = ['permission-guide-tile']

/** The heading for each grant the guide opens for, naming that grant's list in
 *  System Settings, and the tile's caption, which says to turn on the app's
 *  switch in the list above the guide, where macOS has already listed it, and
 *  to drag the tile in when the list does not show it. Literal keys so the i18n
 *  key checker resolves them. */
export const GUIDE_TEXT: Record<AskableGrant, { heading: string; caption: string }> = {
  accessibility: { heading: 'desktopAgent.guide.heading_accessibility', caption: 'desktopAgent.guide.turn_on_or_drag_accessibility' },
  screen_recording: { heading: 'desktopAgent.guide.heading_screen_recording', caption: 'desktopAgent.guide.turn_on_or_drag_screen_recording' },
}

/** The grant the guide's route names (`?grant=`, which main sets), or null for any other word. */
export function guideGrantOf(word: string | null): AskableGrant | null {
  return word === 'accessibility' || word === 'screen_recording' ? word : null
}

/**
 * The permission guide's window (`/desktop-agent/guide?grant=<word>`): a
 * heading naming the grant, this app's tile with a caption that says to turn
 * on the app's switch in the list above, or to drag the tile in when the list
 * does not show the app, and a close button, under System Settings' window.
 * The desktop app starts a drag of the tile itself, of its own bundle, so the
 * page names no file. The tile reads as something to pick up: a
 * grip, a raised card whose border and grip take the accent under the pointer
 * and whose shadow presses flatter on a grab, and an arrow before the heading
 * that points up at the list above the window, bobbing gently (still under
 * reduced motion, through the app's motion config). A tile read that
 * fails shows an error line, its hand-off and Retry in the tile's place. The
 * window is transparent, so only this rounded surface shows.
 */
export default function PermissionGuidePage() {
  useIslandDocument()
  const api = window.permissionGuideAPI
  const [params] = useSearchParams()
  const grant = guideGrantOf(params.get('grant'))
  const text = grant ? GUIDE_TEXT[grant] : null
  const tile = useQuery({ queryKey: TILE_QK, queryFn: readGuideTile, enabled: Boolean(api), retry: false, staleTime: Infinity })
  const name = tile.data?.name ?? ''
  const icon = tile.data?.icon ?? ''
  return (
    <main className="h-screen w-screen p-1.5" data-testid="permission-guide">
      <div className="relative flex h-full flex-col gap-2 overflow-hidden rounded-xl border border-border bg-bg p-3 text-text">
        <div className="flex items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-1.5">
            <motion.span
              aria-hidden="true"
              className="inline-flex shrink-0 text-accent"
              data-testid="permission-guide-up"
              animate={{ y: [0, -2, 0] }}
              transition={{ duration: 1.6, ease: 'easeInOut', repeat: Infinity }}
            >
              <ArrowUp size={14} />
            </motion.span>
            <h1 className="m-0 min-w-0 truncate text-[13px] font-medium" data-testid="permission-guide-heading">
              {text && i18nT(text.heading)}
            </h1>
          </div>
          <IconButton aria-label={i18nT('app.close')} onClick={() => api?.close()} data-testid="permission-guide-close">
            <X size={14} aria-hidden="true" />
          </IconButton>
        </div>
        {tile.isError && (
          <div className="my-auto flex flex-wrap items-center gap-2">
            {/* The hand-off loads nothing here: this window's hard exit
                (`PermissionGuideHardExit`) hands the prompt to the main
                window's chat, and the desktop app closes the guide once that
                window staged it. */}
            <ErrorNotice variant="inline" askAgent askAgentTone="neutral" message={i18nT('desktopAgent.guide.tile_failed')} testId="permission-guide-error" className="min-w-0" />
            <Btn onClick={() => { void tile.refetch() }} disabled={tile.isFetching} busy={tile.isFetching} data-testid="permission-guide-retry">
              {i18nT('pages.settings.computerUsePanel.retry')}
            </Btn>
          </div>
        )}
        {tile.data && (
          // eslint-disable-next-line jsx-a11y/no-static-element-interactions -- a drag source only, with no action a role or key could announce; System Settings' own add button is the keyboard path.
          <div
            draggable
            onDragStart={event => {
              // The app starts the drag of its own bundle; the page's own drag is dropped.
              event.preventDefault()
              api?.drag()
            }}
            className="group my-auto flex cursor-grab items-center gap-2 rounded-lg border border-border-strong bg-bg-elevated py-2 pr-2 pl-1.5 shadow-md transition-[box-shadow,border-color] duration-150 hover:border-accent active:cursor-grabbing active:shadow-sm motion-reduce:transition-none"
            data-testid="permission-guide-tile"
          >
            <GripVertical size={16} aria-hidden="true" className="-mx-1 shrink-0 text-muted transition-colors group-hover:text-accent motion-reduce:transition-none" data-testid="permission-guide-grip" />
            {icon && <img src={icon} alt="" width={36} height={36} draggable={false} className="shrink-0" />}
            <div className="min-w-0">
              <div className="truncate text-[13px]">{name}</div>
              {text && <div className="text-[12px] text-muted">{i18nT(text.caption)}</div>}
            </div>
          </div>
        )}
      </div>
    </main>
  )
}
