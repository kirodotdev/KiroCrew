/**
 * The tray's clock and the list it opens: the cards answered last, from every Bot's own chat.
 * The list only shows. A press on a line opens that Bot's chat at the answer.
 */
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router-dom'
import { Check, History } from 'lucide-react'
import { recentAnswersQuery, type RecentAnswer } from '../../api/decisionCards'
import ErrorNotice from '../../components/ErrorNotice'
import { useGuardedLeave } from '../../components/NavigationLeaveGuard'
import Clickable from '../../components/Clickable'
import { requestMessageJump } from '../../lib/pendingMessageJump'
import { timeAgo } from '../../utils/timeAgo'
import { BotFace, useBots, type Bot } from '../BotFace'
import { TrayPanel, type PanelPlace } from './TrayPanel'

const NONE: readonly RecentAnswer[] = []

function Line({ a, bot, onGo }: { a: RecentAnswer; bot: Bot; onGo: () => void }) {
  const { t } = useTranslation()
  const said = a.how === 'typed' ? t('decisionCards.recent_typed') : a.how === 'declined' ? t('decisionCards.recent_declined') : a.answer
  return (
    <Clickable data-testid="decision-recent-answer" title={t('decisionCards.recent_open', { name: bot.name })} onClick={onGo} className="flex min-h-[44px] items-center gap-2.5 rounded-[10px] px-2 py-1.5 cursor-pointer hover:bg-bg-hover">
      <span aria-hidden className="flex-none w-6 h-6"><BotFace bot={bot} size={24} /></span>
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="truncate text-[13px] font-semibold text-text" title={a.title}>{a.title}</span>
        <span className="flex min-w-0 items-center text-[12px] text-muted">
          {a.how === 'picked' && <Check size={12} className="mr-1 flex-none text-accent" aria-hidden />}
          <span className="truncate">{said}</span>
          <span aria-hidden className="flex-none px-1">·</span>
          <span className="max-w-[50%] flex-none truncate">{bot.name}</span>
        </span>
      </span>
      <span className="flex-none text-[12px] text-muted">{a.waiting ? t('decisionCards.recent_waiting') : timeAgo(Date.parse(a.ts) / 1000)}</span>
    </Clickable>
  )
}

export interface RecentAnswersProps {
  reduced: boolean
  onCard?: PanelPlace
  /** A line was pressed: its chat opens, and the tray goes out of its way. */
  onGo: () => void
}

export function RecentAnswers({ reduced, onCard, onGo }: RecentAnswersProps) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const leave = useGuardedLeave()
  const [open, setOpen] = useState(false)
  // Read again at each opening: nothing tells the page of an answer given elsewhere. The last list stays up meanwhile.
  const read = useQuery({ ...recentAnswersQuery, enabled: open })
  const answers = read.data ?? NONE
  const botOf = useBots(answers)
  const go = (a: RecentAnswer, bot: Bot) => {
    const to = `/members?member=${encodeURIComponent(bot.seed)}`
    // The page under the tray can hold unsaved work: it is asked first, and a "stay" changes nothing.
    leave(() => {
      setOpen(false)
      // An answer that waits has no place in the chat yet (no `ts`): its Bot's chat opens at its end.
      requestMessageJump({ slotKey: a.slot, ts: a.ts, ...(a.mid ? { mid: a.mid } : {}) })
      navigate(to)
      onGo()
    }, to)
  }
  const note = read.isPending ? t('decisionCards.loading_details') : answers.length === 0 ? t('decisionCards.recent_none') : ''
  return (
    <TrayPanel open={open} onOpenChange={setOpen} reduced={reduced} onCard={onCard} nth={2} name={t('decisionCards.recent')} icon={History} id="recent" wide>
      <h2 className="px-2 pb-1 pt-1.5 text-[11.5px] font-medium text-muted">{t('decisionCards.recent')}</h2>
      {/* No hand-off: the page under the tray can hold an unsent draft. */}
      {read.isError ? <div className="px-2 pb-2 pt-1"><ErrorNotice message={t('decisionCards.recent_unavailable')} variant="inline" /></div> : note
        ? <p role="status" className="px-2 pb-2 pt-1 text-[12.5px] text-text">{note}</p>
        : <ul>{answers.map((a, i) => { const bot = botOf(a); return <li key={`${a.slot} ${a.mid || i}`}><Line a={a} bot={bot} onGo={() => go(a, bot)} /></li> })}</ul>}
    </TrayPanel>
  )
}
