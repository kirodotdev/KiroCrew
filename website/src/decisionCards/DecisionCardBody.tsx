/**
 * What an open decision card shows: the Bot it is from, its question, the page its
 * Bot wrote when there is one, its answers as one choice (picked first when the Bot
 * marked one recommended, which the answer then says, or when there is only one), "Ask
 * in chat", the Bot's "Later" answer when it gave one, and Send. Every press works
 * while the Bot is at work too: its chat steers or queues the answer.
 *
 * Presentation only: the data path is `useDecisionCards` and the place and motion are
 * the tray's (`tray/`). Every string a Bot wrote renders as text, never as a catalog
 * key; its page is drawn by `CardPageText`, which knows a short allow-list of elements
 * and shows everything else as source text, so whatever the stored page holds, nothing
 * in it mounts, loads or asks the network for anything.
 */
import { useId, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useQuery } from '@tanstack/react-query'
import { ChevronDown, ChevronRight } from 'lucide-react'
import { Btn } from '../components/ui'
import Clickable from '../components/Clickable'
import ErrorNotice from '../components/ErrorNotice'
import { CardPageText } from './CardPageText'
import { RadioChipGroup, radioChip } from '../components/RadioChipGroup'
import { LATER_ANSWER_ID, decisionCardPageKey, decisionCardsApi, type DecisionAnswer, type DecisionCard } from '../api/decisionCards'

function CardPage({ cardId, openId, id }: { cardId: string; openId?: string; id: string }) {
  const { t } = useTranslation()
  const { data, isError, isPending } = useQuery({
    queryKey: decisionCardPageKey(cardId, openId),
    queryFn: () => decisionCardsApi.page(cardId, openId),
    retry: false,
    staleTime: Infinity,
  })
  return (
    <div id={id} data-testid="decision-card-page" className="min-h-0 overflow-y-auto overflow-x-hidden text-[13px] text-text">
      {isError
        ? (
          <>
            {/* No hand-off: the composer draft under the tray is unsaved local state. */}
            <ErrorNotice message={t('decisionCards.page_unavailable')} variant="inline" />
          </>
        )
        : isPending ? null : <CardPageText html={data ?? ''} />}
    </div>
  )
}

/** The answer a press of Send sends now, or none yet. */
export function chosenAnswer(card: DecisionCard, picked: string | null): DecisionAnswer | undefined {
  // With two or more answers nothing is picked for the person unless the Bot marked one
  // recommended. A card with one answer has nothing to choose: that answer is picked.
  return card.answers.find(a => a.id === picked)
    ?? card.answers.find(a => a.recommended === true)
    ?? (card.answers.length === 1 ? card.answers[0] : undefined)
}

export interface DecisionCardBodyProps {
  card: DecisionCard
  /** The Bot's name as the dashboard shows it. */
  botName: string
  titleId: string
  /** *label* is the answer's name as the card showed it, for the done face. */
  onAnswer: (card: DecisionCard, answerId: string, label: string) => void
  /** The answer on its way, once one was pressed: its button says so and no answer takes a press. */
  sending?: string
  /** The answer last pressed, on its way or refused: picked again when the card opens again. */
  pressed?: string
  /** Why the last press did not go out: said beside Send, since the open card covers the page's line. */
  refused?: { text: string; onDismiss: () => void }
  onAsk: () => void
}

/** A busy button's words are the news here ("Sending…"), so they are not dimmed (`focus-and-state-cues.css`). */
const SENDING_LOOK = { opacity: 1, color: 'var(--text)' }

export function DecisionCardBody({ card, botName, titleId, onAnswer, sending, pressed, refused, onAsk }: DecisionCardBodyProps) {
  const { t } = useTranslation()
  const pageId = useId()
  const [open, setOpen] = useState(false)
  const [picked, setPicked] = useState<string | null>(null)
  const chosen = chosenAnswer(card, picked ?? pressed ?? null)
  const sendBusy = sending !== undefined && sending !== LATER_ANSWER_ID
  return (
    <div className="flex flex-col gap-2 min-h-0 max-h-full px-4 pt-3 pb-3">
      <div className="flex flex-col gap-0.5 shrink-0 pl-[34px]">
        <span className="text-[12px] text-muted truncate">{t('decisionCards.from_bot', { name: botName })}</span>
      </div>
      <div className="flex flex-col gap-0.5 shrink-0">
        {/* Read by a screen reader and holding the heading's place; the title drawn there is
            the tray card's shared one. */}
        <h3 id={titleId} data-testid="decision-card-title" data-title-slot="" className="text-[16px] leading-[1.25] font-semibold text-text break-words opacity-0">{card.title}</h3>
        {card.subtitle && <p className="text-[13px] text-muted break-words">{card.subtitle}</p>}
      </div>
      <div className="flex flex-col gap-2 min-h-0 overflow-y-auto overscroll-contain">
        {card.has_body && (
          <Clickable
            className="self-start inline-flex items-center gap-1 text-[13px] text-accent shrink-0"
            aria-expanded={open}
            aria-controls={pageId}
            onClick={() => setOpen(v => !v)}
          >
            {open ? <ChevronDown className="lucide-inline" aria-hidden /> : <ChevronRight className="lucide-inline" aria-hidden />}
            {open ? t('decisionCards.hide_page') : t('decisionCards.show_page')}
          </Clickable>
        )}
        {card.has_body && open && <CardPage cardId={card.card_id} openId={card.open_id} id={pageId} />}
        <RadioChipGroup ariaLabelledBy={titleId} className="flex flex-wrap gap-2 shrink-0">
          {card.answers.map(a => (
            <Btn
              key={a.id}
              type="button"
              {...radioChip(a.id === chosen?.id)}
              title={a.send}
              aria-disabled={sending !== undefined || undefined}
              onClick={() => { if (sending === undefined) setPicked(a.id) }}
              className={`flex flex-col items-start gap-0 min-w-0 max-w-full text-left ${a.id === chosen?.id ? 'border-accent bg-accent/10 text-text' : 'border-border-strong text-text hover:border-accent'}`}
            >
              {/* The name keeps the chip's whole width: the badge has its own line, so it
                  never squeezes the name, which wraps to two lines before it is cut. The
                  full name stays in the text a screen reader reads. */}
              <span data-testid="decision-answer-name" className="max-w-full break-words line-clamp-2">{a.label}</span>
              {a.recommended === true && <span data-decision-recommended="" className={`text-[11px] ${a.id === chosen?.id ? 'text-text' : 'text-muted'}`}>{t('decisionCards.recommended')}</span>}
            </Btn>
          ))}
        </RadioChipGroup>
      </div>
      {/* No hand-off: the answer picked here and what the page under the tray holds are unsaved local state. */}
      {refused && <div className="shrink-0"><ErrorNotice message={refused.text} variant="inline" onDismiss={refused.onDismiss} /></div>}
      {/* Two groups that never part: Ask in chat, and the answers. With Later the answers are two
          buttons, so a thin divider sets them apart from Ask in chat (`max-two-buttons-per-row`'s
          separated region); the row does not wrap, a long Ask in chat wraps inside its own group. */}
      <div data-decision-actions="" className="flex items-center gap-2 shrink-0">
        <Clickable className="mr-auto min-w-0 break-words text-[13px] text-muted hover:text-text" onClick={onAsk}>
          {t('decisionCards.ask_in_chat')}
        </Clickable>
        <div data-decision-answers="" className="flex flex-none items-center gap-2">
          {card.has_later && (
            <>
              <span aria-hidden="true" data-decision-divider="" className="w-px h-4 bg-border" />
              <Btn
                title={card.later_send}
                busy={sending === LATER_ANSWER_ID}
                style={sending === LATER_ANSWER_ID ? SENDING_LOOK : undefined}
                disabled={sending !== undefined && sending !== LATER_ANSWER_ID}
                onClick={() => onAnswer(card, LATER_ANSWER_ID, t('decisionCards.later'))}
              >
                {sending === LATER_ANSWER_ID ? t('decisionCards.sending') : t('decisionCards.later')}
              </Btn>
            </>
          )}
          <Btn
            primary
            data-decision-send=""
            busy={sendBusy}
            style={sendBusy ? SENDING_LOOK : undefined}
            disabled={!chosen || sending === LATER_ANSWER_ID}
            title={chosen?.send}
            onClick={() => chosen && onAnswer(card, chosen.id, chosen.label)}
          >
            {sendBusy ? t('decisionCards.sending') : t('decisionCards.send')}
          </Btn>
        </div>
      </div>
    </div>
  )
}
