/** The session's creator, inline on the row's agent/meta line after the agent
 *  name (AUTOSDE session-row-fixed-height): plain muted text that yields first
 *  when the line is tight, never a new stacked line.
 *
 *  It reads "You" for the verified viewer, a person's name, the trigger behind
 *  unattended work ("Scheduled: <job>"), or Unattributed. It renders nothing for
 *  a slot the gateway sent no attribution for, and nothing on a personal Crew
 *  (`SharedCrewBylineContext.hidden`), where every session is the operator's.
 *
 *  After it, under the same rule, the initials of the people who have written in
 *  the session (`participants`).
 *
 *  `SessionAppMark`, beside it under the same rule, names the App that opened the
 *  chat through the Crew API. Unlike the byline it shows on a personal Crew too. */
import { createContext, useContext } from 'react'
import { AppWindow } from 'lucide-react'
import type { PublicPrincipal, SessionAttribution } from '../../api/sharedCrew'
import { ParticipantChips } from '../chat/shared-crew/ParticipantChips'
import { creatorDisplay, creatorTitle } from '../../api/sharedCrewMode'
import { i18nT } from '../../i18n/t'

export interface SharedCrewBylineView {
  /** True on a personal Crew, or until the Crew's mode is known. */
  hidden: boolean
  /** Every principal id that names the verified viewer (the mode's
   *  `viewer_ids`), for the "You" label; empty when unknown. */
  viewerIds: readonly string[]
}

/** Provided by the session sidebar from the Crew's mode (`useSharedCrewListView`). */
export const SharedCrewBylineContext = createContext<SharedCrewBylineView>({ hidden: false, viewerIds: [] })

export function creatorLabel(attribution: SessionAttribution, viewerIds?: readonly string[]): string {
  return creatorDisplay(attribution, viewerIds)
}

export function SessionCreatorByline({ attribution, participants, participantsDropped }: { attribution?: SessionAttribution | null; participants?: readonly PublicPrincipal[] | null; participantsDropped?: number }) {
  const { hidden } = useContext(SharedCrewBylineContext)
  if (hidden) return null
  return (
    <>
      {attribution && <CreatorName attribution={attribution} />}
      <ParticipantChips
        participants={participants}
        dropped={participantsDropped}
        // The byline already names a person creator, so the chips are everyone else.
        excludeId={attribution && attribution.creator.kind === 'human' ? attribution.creator.id : ''}
        testId="session-participants"
      />
    </>
  )
}

function CreatorName({ attribution }: { attribution: SessionAttribution }) {
  const { viewerIds } = useContext(SharedCrewBylineContext)
  const label = creatorDisplay(attribution, viewerIds)
  const spoken = attribution.trigger && attribution.creator.kind !== 'human'
    ? i18nT('sharedCrew.started_by', { name: label })
    : i18nT('sharedCrew.created_by', { name: label })
  return (
    <span
      data-testid="session-creator-byline"
      className="min-w-0 max-w-[40%] truncate font-normal text-muted"
      title={creatorTitle(attribution, viewerIds)}
    >
      <span aria-hidden data-meta-sep>{'\u00A0·\u00A0'}</span>
      <span className="sr-only">{spoken}</span>
      <span aria-hidden>{label}</span>
    </span>
  )
}

/** The `app` prefix of a chat a Crew API grant opened (`crew_api_app_turn.LOCAL_GRANT_APP_PREFIX`). */
const GRANT_APP_PREFIX = 'local-grant:'
/** The most characters of the App's name the row shows; the tooltip has all of it. */
const APP_NAME_MAX = 32

function shortened(name: string): string {
  const chars = Array.from(name)
  return chars.length > APP_NAME_MAX ? `${chars.slice(0, APP_NAME_MAX - 1).join('')}…` : name
}

/** The App mark's sentence for a row, or `null` for a chat no App opened through the
 *  Crew API. *label* is the grant's name (`app_label`, `dashboard/crew_api_app_chat_labels.py`);
 *  without one it says "an App". */
export function appMarkText(app?: string | null, label?: string | null): string | null {
  if (typeof app !== 'string' || !app.startsWith(GRANT_APP_PREFIX)) return null
  const name = typeof label === 'string' ? label.trim() : ''
  if (!name) return i18nT('pages.chatSidebar.opened_by_an_app')
  return i18nT('pages.chatSidebar.opened_by_app', { name })
}

/** The App that opened this chat: an App glyph and its name, the sentence in the
 *  tooltip and for screen readers. The name is the App's own text: a text node, never markup. */
export function SessionAppMark({ app, label }: { app?: string | null; label?: string | null }) {
  const sentence = appMarkText(app, label)
  if (sentence === null) return null
  const name = typeof label === 'string' ? label.trim() : ''
  return (
    <span data-testid="session-app-mark" className="min-w-0 max-w-[50%] inline-flex items-center gap-1 font-normal text-muted" title={sentence}>
      <span aria-hidden data-meta-sep>{'\u00A0·'}</span>
      <AppWindow size={10} className="shrink-0" aria-hidden />
      <span className="sr-only">{sentence}</span>
      {name && <span aria-hidden className="truncate">{shortened(name)}</span>}
    </span>
  )
}
