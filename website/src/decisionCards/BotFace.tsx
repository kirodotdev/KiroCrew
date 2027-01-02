/**
 * The Bot a decision card is from: the face the rest of the page draws for it, and the name it is called.
 *
 * Both come from the Bots page's own roster query, so a face can never differ between a card and the page.
 * The two are apart on purpose. A face, drawn or uploaded, belongs to the Bot's own name (`seed`), which
 * never changes; `name` is the label people gave it, for words only.
 */
import { useCallback } from 'react'
import { useQuery } from '@tanstack/react-query'
import CrewAvatar from '../components/CrewAvatar'
import { membersRosterQuery } from '../api/membersQuery'
import type { MemberRosterRow } from '../api/client'
import { useMemberRosterViews } from '../state/useMemberProjection'
import { queryReadFailed } from '../utils/queryReadFailed'
import { memberSlugOf } from './memberSlug'

export interface Bot {
  /** What its face is drawn, and its picture is asked for, by. */
  seed: string
  /** What it is called. */
  name: string
  avatar?: unknown
  /** The roster has not been read yet, so whether it wears a face of its own is not known. */
  waits?: boolean
}
/** A card's Bot as the card names it: its own name, and the thread that asked. */
export interface BotRef { owner_name: string; owner_kind?: string; slot?: string | null }

const slugOf = (b: BotRef) => (b.slot && memberSlugOf(b.slot)) || b.owner_name

/** The Bots of *cards*, as the page has them now. Nothing is read while there are none. */
export function useBots(cards: readonly BotRef[]): (b: BotRef) => Bot {
  const roster = useQuery({ ...membersRosterQuery, enabled: cards.length > 0 })
  const views = useMemberRosterViews([...new Set(cards.map(slugOf))])
  const rows: readonly MemberRosterRow[] | null = Array.isArray(roster.data) ? roster.data : null
  const failed = queryReadFailed(roster)
  return useCallback((b: BotRef): Bot => {
    // An ordinary chat goes by its title, which can be some Bot's slug too.
    if (b.owner_kind === 'chat') return { seed: b.owner_name, name: b.owner_name }
    const slug = slugOf(b), same = rows?.filter(r => r.slug === slug) ?? []
    // A slug can be two Bots' (`MembersPage`): then only the exact name tells, and a pushed change is no one's.
    const row = same.find(r => r.name === b.owner_name) ?? (same.length === 1 ? same[0] : undefined)
    const view = same.length > 1 ? undefined : views.get(slug)
    return {
      seed: row?.name ?? b.owner_name,
      name: (view?.display_name ?? row?.display_name) || row?.name || b.owner_name,
      avatar: view?.avatar ?? row?.avatar,
      waits: !rows && !failed && !view,
    }
  }, [rows, failed, views])
}

/** Its face, filling the box it is put in. Until the roster is read a plain disc stands there: a face drawn too soon would turn into another. */
export function BotFace({ bot, size, className = '' }: { bot: Bot; size: number; className?: string }) {
  if (bot.waits) return <span data-face-waits="" className={`block rounded-full bg-bg-hover ${className}`} />
  return <CrewAvatar seed={bot.seed} avatar={bot.avatar} size={size} className={className} />
}
