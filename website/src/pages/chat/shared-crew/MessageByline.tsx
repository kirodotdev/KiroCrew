/** The sender of a user message in a shared session, from the server's
 *  `meta.author` stamp. The viewer's own messages carry no label and keep the
 *  filled bubble; a message anyone else wrote, the session creator included, is
 *  outlined (`OtherSenderBubble`), drawn on the start side with the agent's
 *  replies (UserMessage), and named once per run of that person's messages, so
 *  a filled message on the end side is always the reader's own. Nobody stands
 *  in for the reader (`bylineSelfId`): only the server names them, by the viewer
 *  read or the mode read, under every id it knows them by (`useReader`), and
 *  until one does every stamped message is named, the reader's own included.
 *  Bylines follow the
 *  same mode gate as the session list: a
 *  personal Crew, one that cannot attribute, or one whose mode is not known yet
 *  shows none. A bubble is stricter: while the mode is not known a stamped
 *  message is drawn apart, unnamed, once the viewer and every id the mode read
 *  names them by are known not to be its sender, and otherwise it is drawn as
 *  nobody's (`otherSender`'s `held`). A message an app sent is the one exception: it
 *  always names the app, by its display name (`AppSenderByline`). */
import { useContext, useMemo, useSyncExternalStore, type ReactNode } from 'react'
import { ReactReduxContext } from 'react-redux'
import { QueryClientContext, useQuery } from '@tanstack/react-query'
import { api, type MemberRosterRow } from '../../../api/client'
import { MEMBERS_ROSTER_QUERY_KEY } from '../../../api/membersQuery'
import { crewDisplayName } from '../../../components/AgentSelector'
import { memberSlugOfSlot } from '../../../hooks/unreadOnAttention'
import { appDisplayName } from '../../../components/appstore/appManifest'
import { appSender, bylineFor, bylineSelfId, messageAuthor, principalName } from '../../../api/sharedCrewUi'
import { useSharedCrewMode, useSharedCrewViewer, useTeamAttributionState } from '../../../hooks/sharedCrew/useSharedCrew'
import type { PublicPrincipal } from '../../../api/sharedCrew'
import { parseSessionSeed, seedSender, type SeedRow, type SeedSender } from '../../../lib/crewSeed'
import { readRelay } from '../sessionRelay'
import { i18nT } from '../../../i18n/t'

const noSubscribe = () => () => {}

function SenderLine({ name }: { name: string }) {
  return (
    <div className="text-[12px] leading-5 text-muted mb-0.5 px-1 truncate max-w-full" data-testid="message-byline">
      {name}
    </div>
  )
}

/** Who a stamped message is drawn as, for the bubble, the byline and the
 *  spoken heading alike. */
interface SenderDrawing {
  /** The person the message belongs to when the reader is not known to be
   *  that person; `null` when it is the reader's own or the Crew is known not
   *  to attribute. The heading speaks this name; `null` is "You". */
  sender: PublicPrincipal | null
  /** The Crew is known to attribute, so the sender's name shows. */
  named: boolean
  /** Neither the Crew's attribution nor every id of the reader is known: the
   *  reads are pending, or failed with no answer. The message is then drawn as
   *  nobody's. */
  held: boolean
}

/** The one sender rule. Only a Crew known not to attribute skips the viewer
 *  rule (`bylineFor`); while that is not known yet (`useTeamAttributionState`
 *  is `null`) a viewer known with every id the mode read names them by
 *  (`viewer_ids`) still decides `sender`, so a teammate's message is drawn
 *  apart rather than as the reader's own, and no name shows until the Crew is
 *  known to attribute.
 *  A message stamped with the viewer's own id is theirs. Any other, with the
 *  viewer or those ids not known, is `held`: the owner writes under more than
 *  one id, so an id that is not the viewer's may still be theirs. A held
 *  message is not the
 *  reader's own (no fill, and the heading speaks the stamp's name, never
 *  "You"), and it is not a teammate's (it keeps the side every user row starts
 *  on, with no name). Both wrong drawings are thereby avoided: a teammate's
 *  message is never claimed as the reader's, and a personal Crew operator's
 *  own sends, which are stamped too, are not moved across or named while (or
 *  because) both reads have no answer. The mode read answering ends it; the
 *  viewer read alone ends it only for a message stamped with the viewer's own id. */
function otherSender(author: PublicPrincipal, team: boolean | null, reader: Reader): SenderDrawing {
  const selfId = bylineSelfId(reader.viewer)
  const own = selfId !== '' && !!reader.ids?.includes(author.id)
  return {
    sender: team === false || own ? null : bylineFor(author, selfId),
    named: team === true,
    held: team === null && (selfId === '' || (reader.ids === undefined && bylineFor(author, selfId) !== null)),
  }
}

interface Reader {
  viewer: PublicPrincipal | null | undefined
  /** Every id the mode read names that same reader by (`viewer_ids`): the
   *  owner writes under each local and tailnet id (a connected crew stamps the
   *  crew window's sends with a local one), so a message stamped with any of
   *  them is theirs, as the session list's You reads it. */
  ids: readonly string[] | undefined
}

/** The reader as the server named them: the viewer read (`/api/auth/me`), else
 *  the Crew's mode read, which carries the same server-derived viewer
 *  (`CreatorFilter` reads it too). The mode is read from the cache
 *  `useTeamAttributionState` fills, never fetched here, so a Crew known to
 *  attribute always knows its reader and the reader's own message never moves
 *  across. */
/** Whether a user row is known to be the reader's own send, by the byline's
 *  sender rule. An unstamped row is a personal Crew's own; a held one is not known. */
export function useOwnMessage(meta: Record<string, unknown> | undefined): boolean {
  const team = useTeamAttributionState()
  const reader = useReader()
  const author = messageAuthor(meta)
  if (!author) return true
  const drawn = otherSender(author, team, reader)
  return drawn.sender === null && !drawn.held
}

/** Classify each user row by the bubble's sender rule. Unstamped rows are
 *  own; stamped rows may be held while sender attribution is unresolved.
 *  The reader and the Crew's mode are read once for the whole transcript. */
export function useSenderTest(): (meta: Record<string, unknown> | undefined) => 'own' | 'other' | 'held' {
  const team = useTeamAttributionState()
  const reader = useReader()
  return (meta) => {
    const author = messageAuthor(meta)
    if (!author) return 'own'
    const drawn = otherSender(author, team, reader)
    if (drawn.held) return 'held'
    return drawn.sender === null ? 'own' : 'other'
  }
}

function useReader(enabled = true): Reader {
  const mode = useSharedCrewMode(false).data
  const viewer = useSharedCrewViewer(enabled).data ?? mode?.viewer
  // A mode answer that names this viewer and lists no other ids says they have none.
  return { viewer, ids: mode?.viewer && mode.viewer.id === viewer?.id ? mode.viewer_ids ?? [] : undefined }
}

function useOtherSender(author: PublicPrincipal): SenderDrawing {
  const team = useTeamAttributionState()
  return otherSender(author, team, useReader())
}

function AuthoredBy({ author }: { author: PublicPrincipal }) {
  const { sender, named } = useOtherSender(author)
  if (!sender || !named) return null
  return <SenderLine name={principalName(sender) || i18nT('sharedCrew.unattributed')} />
}

/** The installed app's display name for *id*, or *id* until the app list arrives.
 *  Reads the shared `['apps']` query, and only for a row an app sent. A failed
 *  read leaves the id; the composer dock reports that failure once per chat
 *  (`useSessionControls` reads the same query), so a row repeats nothing. */
function useAppName(id: string): string {
  const { data: apps } = useQuery({
    queryKey: ['apps'],
    queryFn: () => api.listApps(),
    enabled: !!id,
    staleTime: 60_000,
  })
  return appNameIn(apps, id)
}

function appNameIn(apps: Awaited<ReturnType<typeof api.listApps>> | undefined, id: string): string {
  const app = id ? (apps ?? []).find(a => a.name === id) : undefined
  return (app && appDisplayName(app)) || id
}

function AppSenderLine({ id }: { id: string }) {
  const name = useAppName(id)
  return (
    <div className="text-[12px] leading-5 text-muted mb-0.5 pr-1 truncate max-w-full" data-testid="message-app-sender">
      {name ? i18nT('components.mcpApp.from_app', { app: name }) : i18nT('sharedCrew.sent_by_an_app')}
    </div>
  )
}

/** An app's send is labelled in every Crew mode and on every branch of the user
 *  row, a steered answer included: an app holding a session grant writes into the
 *  owner's own chats, so without the label its message reads as the owner's own
 *  typing. Draws nothing for a row no app sent. */
export function AppSenderByline({ meta }: { meta?: Record<string, unknown> }) {
  const app = appSender(meta)
  return app ? <AppSenderLine id={app.name} /> : null
}

/** The name a user row's sender goes by when it is not the viewer: the app that
 *  sent it, or the person `otherSender` gives. *fallback* (the viewer's own
 *  "You") otherwise. The heading's rule, as plain text: "You" only on a row
 *  known to be the viewer's own or in a Crew known not to attribute. */
export function MessageSenderName({ meta, fallback }: { meta?: Record<string, unknown>; slotKey?: string; fallback: string }) {
  const app = appSender(meta)
  if (app) return <AppName id={app.name} fallback={fallback} />
  const author = messageAuthor(meta)
  if (!author) return <>{fallback}</>
  return <AuthorName author={author} fallback={fallback} />
}

function AppName({ id, fallback }: { id: string; fallback: string }) {
  const name = useAppName(id)
  return <>{name || i18nT('sharedCrew.sent_by_an_app') || fallback}</>
}

function AuthorName({ author, fallback }: { author: PublicPrincipal; fallback: string }) {
  const { sender } = useOtherSender(author)
  return <>{sender ? principalName(sender) || i18nT('sharedCrew.unattributed') : fallback}</>
}

/** `continuesRun`: the message above is the same person's
 *  (`continuesAuthorRun`), so the name is said once per run of messages. An
 *  app's label is not part of a run: it shows on every row an app sent. */
export function MessageByline({ meta, continuesRun = false }: { meta?: Record<string, unknown>; slotKey?: string; continuesRun?: boolean }) {
  if (appSender(meta)) return <AppSenderByline meta={meta} />
  const author = messageAuthor(meta)
  if (!author || continuesRun) return null
  return <AuthoredBy author={author} />
}

/** The positioned zero-height box keeps the `sr-only` heading's containing block inside the scroller, so a screen reader's
 *  landing scroll moves the transcript; `visible` keeps it in the accessibility tree while the pinned banner hides its row. */
export function SpeakerHeadingText({ text }: { text: string }) {
  return <div className="relative self-stretch"><h2 className="sr-only in-[[data-pinned-standin]]:visible">{text}</h2></div>
}

function AuthorSpeakerHeading({ author }: { author: PublicPrincipal }) {
  const { sender } = useOtherSender(author)
  const text = sender
    ? principalName(sender) || i18nT('sharedCrew.unattributed')
    : i18nT('pages.chat.userMessage.speaker_heading')
  return <SpeakerHeadingText text={text} />
}

function AppSpeakerHeading({ id }: { id: string }) {
  const name = useAppName(id)
  return <SpeakerHeadingText text={name || i18nT('sharedCrew.sent_by_an_app')} />
}

/** The offscreen heading that opens a user-role message, naming who is
 *  speaking. It follows the byline's rule, so a screen reader hears the same
 *  speaker the visible byline names: the app for a row an app sent, the
 *  teammate for a message someone else wrote, and "You" for the viewer's own.
 *  A held message (`otherSender`) is spoken by its stamp's name, which is true
 *  whoever the reader turns out to be. */
export function SpeakerHeading({ meta, relayedFrom }: {
  meta?: Record<string, unknown>
  slotKey?: string
  /** The sender `UserMessage` shows above a message another session delivered
   *  (its "From …" line); that row names that sender, never "You". */
  relayedFrom?: string
}) {
  const app = appSender(meta)
  if (app) return <AppSpeakerHeading id={app.name} />
  if (relayedFrom) return <SpeakerHeadingText text={relayedFrom} />
  const author = messageAuthor(meta)
  if (!author) return <SpeakerHeadingText text={i18nT('pages.chat.userMessage.speaker_heading')} />
  return <AuthorSpeakerHeading author={author} />
}

/** The speaker and ownership `SpeakerHeading` resolves for a user-role row,
 *  for both the live-region wording and own-send detection. The same rules and
 *  reads as the heading keep the offscreen copy aligned with what H navigation
 *  lands on: an app, a relayed session, a teammate, or "You" for the viewer's
 *  own row. */
export function useUserRowSpeaker(
  meta: Record<string, unknown> | undefined,
  slotKey?: string,
  content?: string,
  sessions?: ReadonlyMap<string, string>,
): { speaker: string; own: boolean } {
  const rows = useMemo(() => [{ meta, content }], [meta, content])
  return useUserRowSpeakers(rows, slotKey, sessions)[0]
}

/** A row as `useUserRowSpeakers` reads it. */
export interface SpeakerRow { meta?: Record<string, unknown> | null; content?: string }

/** `useUserRowSpeaker` for every row of a list, with each read made once, so a
 *  host can resolve a list whose length varies (the app embed's polled page). */
export function useUserRowSpeakers(
  rows: readonly SpeakerRow[],
  slotKey?: string,
  sessions?: ReadonlyMap<string, string>,
): Array<{ speaker: string; own: boolean }> {
  const { data: apps } = useQuery({
    queryKey: ['apps'],
    queryFn: () => api.listApps(),
    enabled: rows.some(r => appSender(r.meta ?? undefined)),
    staleTime: 60_000,
  })
  const team = useTeamAttributionState()
  const reader = useReader(rows.some(r => messageAuthor(r.meta ?? undefined)))
  // A message another session delivered uses the same relayedFrom value as
  // SpeakerHeading: the linked session title when the host can open it, then
  // the sender role from the seed or relay record.
  const seeds = useMemo(() => rows.map(({ meta, content }) => {
    const relay = readRelay(meta ?? undefined)
    const seed = content === undefined ? null : parseSessionSeed(content, meta ?? undefined)
    return { relay, seed, key: relay?.senderKey ?? seed?.sender ?? '' }
  }), [rows])
  // The roles as one string, as `useSeedSenderRole` reads one, so a store update
  // re-renders the host only when a role this list names changes.
  const redux = useContext(ReactReduxContext)
  const roles = useSyncExternalStore(redux ? redux.store.subscribe : noSubscribe, () => {
    if (!seeds.some(s => s.key)) return ''
    const slots = ((redux?.store.getState() as { dashboard?: { slots?: SeedRow[] } } | undefined)?.dashboard?.slots) ?? []
    return seeds.map(s => (s.key ? seedSender(slots, s.key, slotKey) : '')).join('\n')
  })
  const botRoster = useCachedBotRoster(seeds.some(s => s.relay && memberSlugOfSlot(s.relay.senderKey) !== null))
  return useMemo(() => {
    const roleOf = roles.split('\n') as Array<SeedSender | ''>
    return rows.map(({ meta: m }, i) => {
      const meta = m ?? undefined
      const app = appSender(meta)
      if (app) return { speaker: appNameIn(apps, app.name) || i18nT('sharedCrew.sent_by_an_app'), own: false }
      const { relay, seed, key } = seeds[i]
      const seedFrom = seedFromLabel(key ? roleOf[i] ?? '' : '', relay ? botLabel(botSenderName(botRoster, relay.senderKey)) : '')
      const relayedFrom = (relay && sessions ? sessions.get(relay.senderKey) : undefined) || seedFrom
      if ((relay || seed) && relayedFrom) return { speaker: relayedFrom, own: false }
      const author = messageAuthor(meta)
      const sender = author ? otherSender(author, team, reader).sender : null
      if (sender) return { speaker: principalName(sender) || i18nT('sharedCrew.unattributed'), own: false }
      return { speaker: i18nT('pages.chat.userMessage.speaker_heading'), own: true }
    })
  }, [rows, seeds, roles, apps, team, reader, sessions, botRoster])
}

/** The Bot rows the Bots roster query already holds, read from the cache and
 *  subscribed to it, never fetched here: a host without a query client, or with
 *  no roster read yet, gets none. */
function useCachedBotRoster(enabled: boolean): readonly MemberRosterRow[] | undefined {
  const client = useContext(QueryClientContext)
  const subscribe = useMemo(() => (client && enabled ? (cb: () => void) => client.getQueryCache().subscribe(cb) : noSubscribe), [client, enabled])
  return useSyncExternalStore(subscribe, () => (client && enabled ? client.getQueryData<MemberRosterRow[]>(MEMBERS_ROSTER_QUERY_KEY) : undefined))
}

/** The Bot a relay sender key (`member-<slug>`, or `member-<slug>.memory-<store>`)
 *  names: its display name when the roster has that Bot, else the slug the key
 *  carries. '' for a key that is not a Bot's own chat. */
function botSenderName(roster: readonly MemberRosterRow[] | undefined, senderKey: string): string {
  const slug = memberSlugOfSlot(senderKey)
  if (!slug) return ''
  const row = Array.isArray(roster) ? roster.find(r => r.slug === slug) : undefined
  return row ? crewDisplayName(row) : slug
}

function botLabel(name: string): string {
  return name ? i18nT('pages.chat.userMessage.seed_from_bot', { name }) : ''
}

/** The "From …" label for a message a Bot's own chat delivered, read from
 *  `meta.relay` only (never the envelope line, which the sender's text can
 *  spell), or '' when the relay sender is not a Bot. It is resolved apart from
 *  the session roster, so it names the Bot without making its chat a link. */
export function useRelayBotLabel(relaySenderKey: string | undefined): string {
  const isBot = !!relaySenderKey && memberSlugOfSlot(relaySenderKey) !== null
  const roster = useCachedBotRoster(isBot)
  return isBot && relaySenderKey ? botLabel(botSenderName(roster, relaySenderKey)) : ''
}

/** The "From …" label for a delivered message: a sender in the receiver's crew
 *  (`conductor`, `worker`) keeps its role label, and only a sender outside it
 *  reads as the Bot its relay names (*relayBot*, '' when none). */
export function seedFromLabel(role: SeedSender | '', relayBot: string): string {
  return (role === 'conductor' || role === 'worker' ? '' : relayBot) || seedLabel(role)
}

function seedLabel(role: SeedSender | ''): string {
  if (role === 'conductor') return i18nT('pages.chat.userMessage.seed_from_conductor')
  if (role === 'worker') return i18nT('pages.chat.userMessage.seed_from_worker')
  return role ? i18nT('pages.chat.userMessage.seed_from_session') : ''
}

/**
 * Who a delivered message is from, by role (`seedSenderKey`), SUBSCRIBED to the
 * store when one is mounted, so a bubble drawn before the slots frame arrives is
 * relabelled when it does. Without a store the role is `session`.
 */
export function useSeedSenderRole(sender: string | undefined, slotKey: string | undefined): SeedSender | '' {
  const redux = useContext(ReactReduxContext)
  const subscribe = redux ? redux.store.subscribe : noSubscribe
  const role = useSyncExternalStore<SeedSender | ''>(subscribe, () => {
    if (!sender) return ''
    const rows = ((redux?.store.getState() as { dashboard?: { slots?: SeedRow[] } } | undefined)?.dashboard?.slots) ?? []
    return seedSender(rows, sender, slotKey)
  })
  return role
}

type DrawBubble = (other: boolean, held: boolean) => ReactNode

function OtherSenderTone({ author, children }: { author: PublicPrincipal; children: DrawBubble }) {
  const { sender, held } = useOtherSender(author)
  return <>{children(sender !== null && !held, held)}</>
}

/** Hands `children` whether this message is someone else's (`other`), by the
 *  byline's own rule, so the bubble that is named is the bubble drawn apart,
 *  and whether it is `held`: not known to be anyone's yet, so outlined like
 *  someone else's but left on its side, unnamed. Never both. A message with no
 *  author stamp is neither and runs no Shared Crew query. */
export function OtherSenderBubble({ meta, children }: { meta?: Record<string, unknown>; slotKey?: string; children: DrawBubble }) {
  const author = messageAuthor(meta)
  if (!author) return <>{children(false, false)}</>
  return <OtherSenderTone author={author}>{children}</OtherSenderTone>
}
