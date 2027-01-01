/**
 * The rows of a restart card that more than one chat asked for.
 *
 * Each setting row carries the chat that asked for it (`asked_in`), and each asking
 * chat keeps its own reason (`params.reasons`), so the rows are drawn per chat: the
 * chat they came from (its title, opening that chat; "This chat" where the card is
 * read), that chat's reason beside its own rows only, then its rows. Read in one of
 * those chats, where Decline takes off only that chat's rows, each other chat's group
 * says its rows stay on the card. Each reason is labelled with the one who asked in
 * that chat: the Bot whose chat it is, else the product name. The Restart row,
 * which no one chat asked for, comes last. A card one chat asked for draws its rows
 * as any card does, with its one reason in the card's reason row.
 */
import { Fragment } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { i18nT } from '../i18n/t'
import type { Card, CardChange } from '../api/cards'
import { membersRosterQuery } from '../api/membersQuery'
import { useAppDispatch, useAppSelector } from '../store'
import { switchSlot } from '../store/chatSlice'
import { slotRowByKey } from '../store/slotIndex'
import { sessionDisplayTitle } from '../utils/sessionDisplayTitle'
import { CardChanges } from './CardChanges'
import { CARD_AUTHOR_DEFAULT, cardProposer, useCardAuthor } from './cardAuthor'
import { CardRow } from './kindBodies'

export interface KindRowsProps {
  card: Card
  /** The rows to draw, worded for the reader (`cardChanges`). */
  changes: CardChange[]
  /** The chat the card is drawn in. */
  slot?: string
}

/** The chats that asked for the card, in the order the card lists them. */
export function askingChats(card: Pick<Card, 'params'>): string[] {
  const asking = card.params.asking
  return asking && typeof asking === 'object' ? Object.keys(asking) : []
}

/** Whether a Decline in *slot* takes only that chat's lines off *card*: a restart card
 *  more than one chat asked for, read in one of them. */
export function declinesOwnLines(card: Pick<Card, 'kind' | 'params'>, slot: string | undefined): boolean {
  const chats = askingChats(card)
  return card.kind === 'restart.gateway' && !!slot && chats.length > 1 && chats.includes(slot)
}

function reasonOf(card: Pick<Card, 'params'>, slot: string): string {
  const reasons = card.params.reasons
  const why = reasons && typeof reasons === 'object' ? (reasons as Record<string, unknown>)[slot] : undefined
  return typeof why === 'string' ? why : ''
}

function AskedIn({ chat, here }: { chat: string; here: boolean }) {
  const dispatch = useAppDispatch()
  const row = useAppSelector(s => slotRowByKey(s.dashboard.slots, chat))
  if (here) return <span>{i18nT('components.changeCards.asked_in_this_chat')}</span>
  if (!row) return <span>{i18nT('components.changeCards.asked_in_other_chat')}</span>
  return (
    <Link
      to="/chat"
      onClick={() => { void dispatch(switchSlot({ key: chat, announceOnMissing: true, gesture: true })) }}
      className="text-accent hover:underline [overflow-wrap:anywhere]"
      data-testid="change-card-asked-in-link"
    >
      {sessionDisplayTitle(row)}
    </Link>
  )
}

export function RestartCardRows({ card, changes, slot }: KindRowsProps) {
  const author = useCardAuthor()
  const joined = askingChats(card).length > 1
  const { data: roster } = useQuery({ ...membersRosterQuery, enabled: joined })
  if (!joined) return <CardChanges changes={changes} />
  // `author` is this page's name for its own chat, unless the card's proposer took
  // its place (`ConversationCard`), which names only the card's first chat.
  const pageAuthor = cardProposer(card.slot_key, roster) ? CARD_AUTHOR_DEFAULT : author
  const askedBy = (chat: string) => cardProposer(chat, roster) ?? (chat === slot ? pageAuthor : CARD_AUTHOR_DEFAULT)
  const ownDecline = declinesOwnLines(card, slot)
  const groups = new Map<string, CardChange[]>()
  for (const c of changes) {
    if (!c.asked_in) continue
    const rows = groups.get(c.asked_in)
    if (rows) rows.push(c)
    else groups.set(c.asked_in, [c])
  }
  return (
    <>
      {[...groups].map(([chat, rows]) => {
        const why = reasonOf(card, chat)
        return (
          <Fragment key={chat}>
            <CardRow label={i18nT('components.changeCards.asked_in_label')} testId="change-card-asked-in">
              <AskedIn chat={chat} here={chat === slot} />
              {ownDecline && chat !== slot && (
                <p className="m-0 text-[12px] leading-5 text-muted" data-testid="change-card-asked-in-stays">
                  {i18nT('components.changeCards.asked_in_stays')}
                </p>
              )}
            </CardRow>
            {why && (
              <CardRow label={i18nT('components.changeCards.reason_label', { name: askedBy(chat) })} testId="change-card-chat-reason">
                <p className="m-0 whitespace-pre-wrap">{why}</p>
              </CardRow>
            )}
            <CardChanges changes={rows} />
          </Fragment>
        )
      })}
      <CardChanges changes={changes.filter(c => !c.asked_in)} />
    </>
  )
}
