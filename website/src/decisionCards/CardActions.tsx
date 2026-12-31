/**
 * The last line of an open card: Type a reply, and what sends an answer.
 *
 * A card with two answers has them as its two buttons, and one press sends (`pressSends`): what an
 * answer does stands in its button, under its name, and nowhere else. A card with
 * one answer has it as its one button (`onlyAnswer`). Any other card's answers are picked first
 * (`AnswerChoice`) and Send sends the pick. A button says all the words it sends: buttons with no room
 * side by side stand one over the other, and long words take two lines.
 */
import { useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { ChevronDown, ChevronRight } from 'lucide-react'
import { Btn } from '../components/ui'
import Clickable from '../components/Clickable'
import { effectInk, hasEffects, says } from './AnswerChoice'
import { lookOf } from './cardLook'
import type { CardReplyState } from './CardReply'
import type { DecisionAnswer, DecisionCard } from '../api/decisionCards'

/** Whether one press on an answer sends it: two answers, none a picture, none that cannot be taken back. */
export const pressSends = (answers: readonly DecisionAnswer[]) => answers.length === 2 && !answers.some(a => a.final || a.has_picture)

/** The one answer of a card with no other. Its name stands on the button alone. One that cannot be taken back is still picked first, and Send then reads Send. */
export const onlyAnswer = (answers: readonly DecisionAnswer[]): DecisionAnswer | undefined => (answers.length === 1 ? answers[0] : undefined)

/** The answers as the card shows them: beside one that cannot be taken back, none is recommended. */
export const shownAnswers = (answers: DecisionAnswer[]): DecisionAnswer[] => (answers.some(a => a.final) ? answers.map(a => ({ ...a, recommended: false })) : answers)

/**
 * Lets through only a press meant for the card as it stands: *still* says that it moves no more. A finger
 * counts by where the card was when it came down, so one that came down early does not count when it lifts.
 * Nor does the second click of a double one, or a key held down, which would go on into the next card.
 */
function useMeant(still: () => boolean) {
  const down = useRef<boolean | null>(null)
  return {
    guard: {
      onPointerDownCapture: () => { down.current = still() },
      onKeyDownCapture: (e: React.KeyboardEvent) => { if (e.repeat && e.key === 'Enter') e.preventDefault() },
    },
    meant: (e: React.MouseEvent, act: () => void) => {
      // A key's press makes a click with no count.
      const ok = e.detail === 0 ? still() : e.detail < 2 && (down.current ?? still())
      down.current = null
      if (ok) act()
    },
  }
}

export interface CardActionsProps {
  card: DecisionCard
  answers: DecisionAnswer[]
  chosen?: DecisionAnswer
  reply: CardReplyState
  replyId: string
  /** Whether the card stands open and moves no more. */
  still: () => boolean
  onSend: () => void
  onAnswer: (card: DecisionCard, answerId: string, label: string) => void
}

export function CardActions({ card, answers, chosen, reply, replyId, still, onSend, onAnswer }: CardActionsProps) {
  const { t } = useTranslation()
  const { guard, meant } = useMeant(still)
  // While a reply is typed, Send sends the words.
  const press = pressSends(answers) && !reply.open
  // The recommended one stands last, where Send stands on other cards.
  const pair = press && answers[0].recommended ? [answers[1], answers[0]] : answers
  const told = press && hasEffects(pair)
  const named = onlyAnswer(answers)?.final ? [] : answers.map(a => a.label)
  const words = !reply.open && chosen && named.length > 0 ? chosen.label : t('decisionCards.send')
  return (
    // Type a reply, and what sends: one over the other when they have no room side by side.
    <div data-decision-actions="" className="flex flex-wrap items-center gap-2 shrink-0" {...guard}>
      <div className="mr-auto flex items-center gap-2 min-w-0">
        <Clickable
          ref={reply.toggle as React.Ref<HTMLDivElement>}
          data-card-reply-toggle=""
          aria-expanded={reply.open}
          aria-controls={reply.open ? replyId : undefined}
          className={`inline-flex items-center gap-1 break-words text-[13px] hover:text-text ${reply.open ? (lookOf(card) ? 'text-text' : 'text-accent') : 'text-muted'}`} // a card's own accent is for marks: it need not read as small text
          onClick={() => reply.show(!reply.open)}
        >
          {reply.open ? <ChevronDown className="lucide-inline" aria-hidden /> : <ChevronRight className="lucide-inline" aria-hidden />}
          {t('decisionCards.type_reply')}
        </Clickable>
      </div>
      <div data-decision-answers="" className={told ? 'grid w-full gap-2 grid-cols-[repeat(auto-fit,minmax(min(100%,180px),1fr))]' : 'ml-auto flex flex-wrap min-w-0 max-w-full items-center justify-end gap-2'}>
        {press ? pair.map(a => (
          <Btn
            key={a.id}
            primary={a.recommended === true}
            data-decision-answer={a.id}
            {...(a.recommended ? { 'data-decision-send': '', 'aria-description': t('decisionCards.recommended') } : {})}
            {...(told ? { 'aria-label': a.label, 'aria-description': [a.recommended && t('decisionCards.recommended'), says(a)].filter(Boolean).join('. ') || undefined } : {})}
            className={told ? 'min-w-0 min-h-11 flex-col items-start justify-center gap-0.5 px-3 py-2 text-left whitespace-normal' : 'min-w-0 max-w-full justify-center px-3 py-1.5 text-center break-words'}
            onClick={e => meant(e, () => onAnswer(card, a.id, a.label))}
          >
            {told ? (
              <>
                <span className="flex flex-wrap items-baseline gap-x-2 max-w-full min-w-0">
                  <span data-testid="decision-answer-name" className="max-w-full min-w-0 break-words font-semibold">{a.label}</span>
                  {a.recommended === true && <span data-decision-recommended="" className="text-[11px] font-normal">{t('decisionCards.recommended')}</span>}
                </span>
                {says(a) && <span data-testid="decision-answer-effect" className={`max-w-full break-words text-[12px] leading-[1.4] font-normal ${a.recommended ? '' : effectInk}`}>{says(a)}</span>}
              </>
            ) : a.label}
          </Btn>
        )) : (
          <Btn primary data-decision-send="" className="min-w-0 max-w-full px-3 py-1.5" disabled={reply.open ? reply.text.trim() === '' : !chosen} onClick={e => meant(e, onSend)}>
            <SendWords words={words} labels={[...named, t('decisionCards.send')]} />
          </Btn>
        )}
      </div>
    </div>
  )
}

/** Send's words: the picked answer's name, which is what goes out. It has the room of the longest and the tallest of *labels*, so a pick never moves it. */
export function SendWords({ words, labels }: { words: string; labels: readonly string[] }) {
  return (
    <span className="grid min-w-0 items-center justify-items-center text-center [&>span]:[grid-area:1/1] [&>span]:max-w-full [&>span]:min-w-0 [&>span]:break-words">
      {labels.filter(l => l !== words).map(l => <span key={l} aria-hidden data-words={l} className="invisible before:content-[attr(data-words)]" />)}
      <span data-words={words}>{words}</span>
    </span>
  )
}
