/**
 * Artifact-action seam: lets an edition add its own actions to every library
 * entry (the Home rows and cards, the library table and grid) and to the
 * artifact viewer, without the core knowing what those actions do.
 *
 * A contribution supplies up to two components, both handed the artifact and
 * the surface they render on:
 *
 * - `menuItems` renders extra `DropdownMenuItem`s: in the viewer's More menu, in
 *   a library card's "More actions" menu, and in the "More actions" menu this
 *   module puts on an entry that has no menu of its own.
 * - `detail` renders under the entry's name (or in the viewer header's status
 *   row): an action in progress, its result, or the error it ended in. A menu
 *   closes when an item is picked, so this is where an action reports back.
 *
 * Three properties are deliberate.
 *
 * **The stock build is unchanged.** The core registers nothing, and with no
 * contribution every surface renders exactly what it did before this seam:
 * the same pop-out button, no extra menu, no extra line.
 *
 * **It only draws.** Every action a contribution offers goes through the
 * edition's own routes, which authorize the caller server-side; rendering a
 * menu item here grants nothing.
 *
 * **A throwing contribution costs only itself.** Each component renders inside
 * an ErrorBoundary, so a broken contribution loses its own items or line and
 * never the entry or the page.
 *
 * Registration is module-load, like every other frontend seam (see
 * `extensions.ts`); registering later is not reactive.
 */
import { useId, type ComponentType, type ReactNode } from 'react'
import { ExternalLink, MoreHorizontal } from 'lucide-react'
import type { Artifact } from '../../types'
import { reportSeamCollision } from '../../apps/seamCollision'
import ErrorBoundary from '../ErrorBoundary'
import ErrorNotice, { ErrorNoticeMenuItem } from '../ErrorNotice'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../ui/dropdown-menu'
import { IconButton } from '../ui'
import { openPopout } from '../../utils/artifactPopout'
import { i18nT } from '../../i18n/t'

/** Where a contributed component is drawn: a library entry, or the viewer. */
export type ArtifactActionSurface = 'list' | 'viewer'

/** What each contributed component is handed. */
export interface ArtifactActionProps {
  artifact: Artifact
  surface: ArtifactActionSurface
}

export interface ArtifactActions {
  /** A stable name for the contribution, unique across registrations. */
  id: string
  /** Extra menu items: render `DropdownMenuItem`s, or null for none. */
  menuItems?: ComponentType<ArtifactActionProps>
  /** A line under the entry's name (the viewer's status row), or null for none. */
  detail?: ComponentType<ArtifactActionProps>
}

const CONTRIBUTIONS: ArtifactActions[] = []

/**
 * Register one edition's artifact actions.
 *
 * Rejected through `reportSeamCollision` (throws in dev/test, warns and ignores
 * in production) when the id is not a usable string, is already registered, or
 * the contribution supplies no component. First registration wins.
 */
export function registerArtifactActions(actions: ArtifactActions): void {
  const id = typeof actions.id === 'string' ? actions.id : ''
  if (!id || id !== id.trim()) {
    reportSeamCollision('artifactActions', 'artifact actions need a non-empty id with no surrounding whitespace')
    return
  }
  if (!actions.menuItems && !actions.detail) {
    reportSeamCollision('artifactActions', `artifact actions ${id} supply neither menuItems nor detail`)
    return
  }
  if (CONTRIBUTIONS.some((c) => c.id === id)) {
    reportSeamCollision('artifactActions', `artifact actions ${id} are already registered; ignoring the duplicate`)
    return
  }
  CONTRIBUTIONS.push({ id, menuItems: actions.menuItems, detail: actions.detail })
}

/** True when any contribution adds menu items, so an entry needs a menu. */
export function hasArtifactMenuItems(): boolean {
  return CONTRIBUTIONS.some((c) => c.menuItems)
}

/** Every contribution's menu items, each isolated by its own ErrorBoundary. */
export function ArtifactActionMenuItems({ artifact, surface }: ArtifactActionProps) {
  return (
    <>
      {CONTRIBUTIONS.map((c) => c.menuItems && (
        // A broken contribution says so in the menu instead of vanishing.
        <ErrorBoundary key={c.id} scope={`artifact-actions-menu:${c.id}`} fallback={(error) => <MenuItemsError error={error} surface={surface} />}>
          <c.menuItems artifact={artifact} surface={surface} />
        </ErrorBoundary>
      ))}
    </>
  )
}

/** A contribution's menu items failed to render: the notice in the menu, then,
 *  on a list entry, its hand-off as a menu item. */
function MenuItemsError({ error, surface }: { error: Error; surface: ArtifactActionSurface }) {
  const id = useId()
  const message = error.message || error.name
  return (
    <>
      <ErrorNotice id={id} variant="inline" className="px-2 py-1.5" title={i18nT('components.errorBoundary.something_went_wrong')} message={message} messageClassName="sr-only" />
      {/* The hand-off is on for a list entry, which holds no unsaved input.
        * No hand-off: in the viewer an unsent comment draft or a board waiting
        * to autosave would be lost when the hand-off leaves for chat. */}
      {surface === 'list' && <ErrorNoticeMenuItem Item={DropdownMenuItem} message={message} describedBy={id} />}
    </>
  )
}

/** A failed detail line's notice. It sits in a narrow column (a table's name
 *  cell), so its message takes its own line under the title instead of a
 *  column beside it, which would squeeze the title to a letter per line. */
function detailNotice(error: Error) {
  return {
    variant: 'inline' as const,
    className: 'whitespace-normal',
    title: i18nT('components.errorBoundary.something_went_wrong'),
    message: error.message || error.name,
    messagePlacement: 'below' as const,
    messageClassName: 'sr-only',
  }
}

/** Every contribution's detail line, each isolated by its own ErrorBoundary. */
export function ArtifactActionDetails({ artifact, surface, overOpenButton = surface === 'list' }: ArtifactActionProps & {
  /** The entry is one stretched open button the line must sit above (Home
   *  rows and cards, gallery cards). Off for a table row, whose sticky
   *  actions cell a lifted line would cover. */
  overOpenButton?: boolean
}) {
  return (
    <>
      {CONTRIBUTIONS.map((c) => c.detail && (
        <DetailSlot key={c.id} surface={surface} overOpenButton={overOpenButton}>
        <ErrorBoundary
          scope={`artifact-actions-detail:${c.id}`}
          // The caught error's own message rides along (screen-reader only), so
          // the hand-off finds the journalled report for this exception.
          fallback={(error) => surface === 'list'
            // The hand-off is on: a list entry holds no unsaved input.
            ? <ErrorNotice {...detailNotice(error)} askAgent />
            // No hand-off: the viewer can hold an unsaved edit buffer, an unsent
            // comment draft or a board waiting to autosave, and leaving for chat
            // would drop it.
            : <ErrorNotice {...detailNotice(error)} />}
        >
          <c.detail artifact={artifact} surface={surface} />
        </ErrorBoundary>
        </DetailSlot>
      ))}
    </>
  )
}

/** On a list the click stays in the line, so a link or button in it (or the
 *  fallback's hand-off) does not also open the entry. Over a stretched open
 *  button `relative z-10` also lifts the line above it; a table row has none,
 *  and a lifted line there would draw over its sticky actions cell. */
function DetailSlot({ surface, overOpenButton, children }: { surface: ArtifactActionSurface; overOpenButton: boolean; children: ReactNode }) {
  if (surface !== 'list') return <>{children}</>
  return <span role="presentation" className={overOpenButton ? 'relative z-10 block' : 'block'} onClick={(e) => e.stopPropagation()}>{children}</span>
}

/**
 * A "More actions" menu for an entry with no menu of its own: pop-out, then the
 * contributed items. Renders nothing when no contribution adds menu items, so a
 * caller keeps its own controls unchanged in the stock build.
 */
export function ArtifactActionsMenu({ artifact }: { artifact: Artifact }) {
  if (!hasArtifactMenuItems()) return null
  return (
    // `relative z-10` lifts the trigger above the entry's open button, and the
    // click stays here so it does not open the entry.
    <span role="presentation" className="relative z-10 inline-flex shrink-0" onClick={(e) => e.stopPropagation()}>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <IconButton aria-label={i18nT('pages.artifactsPage.more_actions')} title={i18nT('pages.artifactsPage.more_actions')}>
            <MoreHorizontal size={13} />
          </IconButton>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuItem onSelect={() => openPopout(artifact.slug, artifact.name)}>
            <ExternalLink size={13} className="text-muted shrink-0" aria-hidden="true" />
            <span>{i18nT('pages.artifactsPage.pop_out_to_window')}</span>
          </DropdownMenuItem>
          <ArtifactActionMenuItems artifact={artifact} surface="list" />
        </DropdownMenuContent>
      </DropdownMenu>
    </span>
  )
}
