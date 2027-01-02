/**
 * The compact `ask_question` card, as the desktop agent's panel shows it: 352
 * pt wide, on the panel's columns (the slot at 40 pt, the words at 72 pt).
 *
 * - The head row: the host's `lead` (the run's Stop, which the host follows
 *   with Stopping once a Stop is on its way) in the slot, and on a card of
 *   several questions the page (`1/2`) between Previous question and Next
 *   question at its right end. The card puts no words of its own there.
 * - The question, the agent's header as a quiet uppercase prefix before it:
 *   at most 96 pt of it, with its own scroll, so the first choices show
 *   under a long one.
 * - The choices as pills, a check on the chosen one; a `multiSelect`
 *   question's pills carry boxes, any number of them on, and those of a browser step's card
 *   (`choicesOnly`) a round mark, on or off, so they read as a choice. Choices that say more
 *   (`description`) stand one under the other, each with its description in
 *   full under its label, or with what the asker says in its place (`short`, nothing when empty).
 * - On a card that only a choice answers, all of them stay in sight: the question gives up its
 *   height first, and there is no Dismiss, since a choice says no.
 * - One answer row: Custom answer, Dismiss, then Submit, or Next until the
 *   last page. On the last page of several, `{n} still unanswered` under it.
 * - Under them, what Dismiss does, in a quiet note: the agent goes on
 *   without the answer, or skips all of a card's several questions. The
 *   label alone reads as "hide this for now".
 * - `{n} characters left` only in the answer's last 20 characters, and
 *   `Answer cut at {n} characters` when a paste reaches the limit.
 *
 * The head row and the answer row stay where they are: a card taller than
 * the room its host gives it scrolls only its body (the question and the
 * choices) between them, so the `lead`, the pages, Dismiss and Submit are
 * always in view, whatever the question's length. In a room too short for the
 * answer row and a line of the body, the two scroll together under the head
 * row, so every answer stays in reach.
 *
 * The selection rule is said to assistive technology only. Nothing takes the
 * focus when the card comes, and Submit, Next and Enter in the answer take no
 * press while the card's arm (`usePressArm`) runs. The answers are the chat
 * card's (`useQuestionCard`). The rest of a run of
 * clicks that turned the page picks nothing on the next one, however slow, so the
 * second click of a double-click never answers the next question. While the host holds the card closed (`closed`,
 * the run's Stop on its way) nothing on it answers, the choices and the
 * answer box included, and the Dismiss note, which says the agent goes on,
 * is gone. While an answer is on its way (`busy`) its choices and its box take
 * no change, which the card would lose as it goes, but keep the focus: a
 * request that failed leaves them as they were.
 */
import { memo, useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type MouseEvent as ReactMouseEvent, type ReactNode } from 'react'
import { Check, ChevronLeft, ChevronRight } from 'lucide-react'
import { Btn, IconButton, Input } from './ui'
import { useScrollEdgesY } from '../hooks/useScrollEdges'
import { edgeAttrs, edgeMask } from './chat-input/CuedScrollBox'
import { i18nT } from '../i18n/t'
import { fmtNumber } from '../i18n/format'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import { ASK_MAX_ANSWER_LEN, NATIVE_MAX_ANSWER_LEN } from '../utils/askQuestionTool'
import type { DraftAnswers } from '../utils/questionAnswers'
import { StepScript } from './chat-input/ExactCommand'
import { useQuestionCard, type Question } from './useQuestionCard'
import { ArmFade, COMMITS, usePressArm } from './pressArm'
import { CARD_BUTTON_SM, CARD_BUTTON_TONE, CARD_FOCUS, CARD_ROOT } from './compactCard'
import { desktopAgentBridge } from '../hooks/useDesktopAgent'

/** How near the limit, in characters, the count of what is left shows. */
const CHARS_LEFT_FROM = 20

export interface CompactQuestionCardProps {
  questions: Question[]
  /** Present only when this card blocks an ask_question tool call. */
  askId?: string
  onSubmit: (answers: Record<string, string>) => void
  /** Stored answers to show again when a still-pending card remounts. */
  draftAnswers?: DraftAnswers
  /** Unblock the agent with no answer, or take a card that blocks nothing off screen. */
  onDismiss?: () => void
  /** True while a submission is in flight, or while the host holds the card closed. */
  busy?: boolean
  /** The host holds the card closed: a Stop is on its way. */
  closed?: boolean
  /** Publishes the unsent answers so owners can restore them if authority disappears. */
  onDraftChange?: (answers: DraftAnswers) => void
  /** The head row's first control, in the slot: the run's Stop. */
  lead?: ReactNode
  /** A voice speaks: the count of the pages is told after it. */
  quiet?: boolean
  /** The page to open at, else the first question with no answer, and the page on screen. */
  at?: number
  onPage?: (page: number) => void
}

function CompactQuestionCard({ questions, askId, onSubmit, draftAnswers, onDismiss, busy = false, closed = false, onDraftChange, quiet = false, lead, at, onPage }: CompactQuestionCardProps) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const [turn, setTurn] = useState(0)
  const press = usePressArm(turn, desktopAgentBridge()?.pointerAt)
  const answerLimit = askId ? ASK_MAX_ANSWER_LEN : NATIVE_MAX_ANSWER_LEN
  const card = useQuestionCard({ questions, onSubmit, draftAnswers, busy, onDraftChange, ready: press.ready, ownsEnter: true, resumes: true, at })
  const { q, page, paged, isLast, selections, questionTextId, selectionRuleId, allAnswered, unansweredCount } = card
  if (turn !== page) setTurn(page)
  // What the live region holds changes only once no voice speaks.
  const [told, setTold] = useState(page)
  if (!quiet && told !== page) setTold(page)
  useEffect(() => { onPage?.(page) }, [onPage, page])
  const dismissHintId = `${useId()}-dismiss`
  const choiceId = `${useId()}-choice`
  const multi = q.multiSelect ?? false
  const waiting = !press.armed
  const customLength = card.customValue.length
  const atLimit = customLength >= answerLimit
  const showCharsLeft = customLength >= answerLimit - CHARS_LEFT_FROM
  // A pick that turned the page left the pointer over another question's
  // choice: the rest of its double-click picks nothing there.
  const pick = (e: ReactMouseEvent, label: string) => {
    if (!press.carried(e) && !busy) card.toggleOption(page, label, multi)
  }
  const says = q.options.some(opt => opt.description)
  const choicesOnly = q.choicesOnly ?? false
  const dismiss = choicesOnly ? undefined : onDismiss
  // A card with nothing for the head row (no Stop, one page) has none.
  const head = (lead !== null && lead !== undefined) || paged
  // The body's and the question's scrollbars are hidden at rest, so a cut
  // would read as the end: the edge that hides more of each fades
  // (`edgeMask`). Their content is watched too, since a box at its cap does
  // not resize as the page turns.
  const [attachBody, bodyEdges, measureBody, attachBodyContent] = useScrollEdgesY<HTMLDivElement>()
  const [attachQuestion, questionEdges, measureQuestion, attachQuestionContent] = useScrollEdgesY<HTMLParagraphElement>()
  // The next question starts at its first line, whatever the one before was
  // scrolled to: the boxes stay as the page turns.
  const boxes = useRef<HTMLDivElement | null>(null)
  // The box around both scrolls once the answer row has no room under the body.
  const [attachBoxes, boxesEdges, measureBoxes, attachAnswers] = useScrollEdgesY<HTMLDivElement>()
  const setBoxes = useCallback((el: HTMLDivElement | null) => { boxes.current = el; attachBoxes(el) }, [attachBoxes])
  useLayoutEffect(() => {
    for (const box of [boxes.current, ...(boxes.current?.querySelectorAll<HTMLElement>('[data-page-scroll]') ?? [])]) if (box) box.scrollTop = 0
    measureBody()
    measureQuestion()
    measureBoxes()
  }, [page, measureBody, measureQuestion, measureBoxes])
  return (
    <div ref={press.ref} className="flex min-h-0 w-88 max-w-full flex-col" {...CARD_ROOT} data-testid="compact-question-card" data-armed={press.armed ? 'true' : 'false'}>
      {head && <div className="flex h-(--da-row) shrink-0 items-center justify-between gap-2 pr-2 pl-(--da-slot)" data-testid="compact-question-head">
        <span className="inline-flex h-6 min-w-0 items-center">{lead}</span>
        {paged && (
          <span className="inline-flex shrink-0 items-center gap-0.5 text-[12px] text-muted">
            <IconButton
              ref={card.prevArrowRef}
              aria-label={i18nT('components.questionCard.previous_question')}
              title={i18nT('components.questionCard.previous_question')}
              onClick={card.previous}
              disabled={page === 0}
              className="inline-flex size-6 items-center justify-center rounded-full p-0"
            >
              <ChevronLeft size={14} aria-hidden="true" />
            </IconButton>
            {/* Announced on change, with the question's words: it swaps without a
                focus move. */}
            <span aria-live="polite" aria-atomic="true" className="tabular-nums select-none">
              <span className="sr-only">{i18nT('components.questionCard.question_x_of_y', { current: told + 1, total: questions.length })} {questions[told]?.question}</span>
              <span aria-hidden="true">{fmtNumber(page + 1)}/{fmtNumber(questions.length)}</span>
            </span>
            <IconButton
              ref={card.nextArrowRef}
              aria-label={i18nT('components.questionCard.next_question')}
              title={i18nT('components.questionCard.next_question')}
              onClick={card.forward}
              disabled={isLast}
              className="inline-flex size-6 items-center justify-center rounded-full p-0"
            >
              <ChevronRight size={14} aria-hidden="true" />
            </IconButton>
          </span>
        )}
      </div>}
      <div ref={setBoxes} className={`flex min-h-0 flex-col overflow-y-auto ${edgeMask(boxesEdges)}`} {...edgeAttrs(boxesEdges)} data-testid="compact-question-scroll">
      {/* The body: what scrolls between the head row and the answer row. It
          keeps a line of the question and a choice (48 pt, never more than its
          content has); past that the box around both scrolls. */}
      <div ref={attachBody} data-page-scroll="" className={`min-h-12 overflow-y-auto ${choicesOnly ? 'flex flex-col' : ''} ${edgeMask(bodyEdges)}`} {...edgeAttrs(bodyEdges)} data-testid="compact-question-body">
        <div ref={attachBodyContent} className={choicesOnly ? 'flex min-h-0 flex-col' : undefined}>
          {choicesOnly ? (
            // A browser step's own card: the header, then the call as it runs, whole. The
            // script gives way to the choices; opened, it does not, and the body scrolls to them.
            <div className={`${head ? '' : 'pt-[calc((var(--da-row)-20px)/2)] '}flex min-h-0 flex-col pr-2.5 pl-(--da-words) has-[[data-cut]]:min-h-28 has-[[data-open]]:shrink-0`} data-testid="compact-question-text">
              {q.header && <span className="block shrink-0 pb-1 text-[11px] leading-5 font-medium tracking-[.04em] text-muted uppercase" data-testid="compact-question-header">{q.header}</span>}
              <StepScript key={page} id={questionTextId} text={q.question} label={q.header} cap="max-h-42" openCap="max-h-42" />
            </div>
          ) : (
          <p ref={attachQuestion} data-page-scroll="" className={`${head ? '' : 'pt-[calc((var(--da-row)-20px)/2)] '}max-h-24 min-h-5 overflow-y-auto pr-2.5 pl-(--da-words) text-[14px] leading-5 font-medium break-words text-text-strong ${edgeMask(questionEdges)}`} {...edgeAttrs(questionEdges)} data-testid="compact-question-text">
            <span ref={attachQuestionContent} className="block">
              {q.header && <span className="mr-1.5 text-[11px] font-medium tracking-[.04em] text-muted uppercase" data-testid="compact-question-header">{q.header}</span>}
              <span id={questionTextId}>{q.question}</span>
            </span>
          </p>
          )}
          {/* Named by the question and described by its selection rule; each
              choice says its state with aria-pressed. The panel's carried keys
              land on the group (`CARD_FOCUS`), outside the Tab order. Boxes stand
              one under the other, as on the chat's card. */}
          <div role="group" tabIndex={-1} aria-labelledby={questionTextId} aria-describedby={selectionRuleId} className={`flex shrink-0 gap-1.5 pt-1.5 pr-2.5 pl-(--da-words) ${multi ? 'flex-col items-start' : 'flex-wrap'}`} {...CARD_FOCUS} data-testid="compact-question-choices">
            <span id={selectionRuleId} className="sr-only">
              {multi ? i18nT('components.questionCard.select_many_rule') : i18nT('components.questionCard.select_one_rule')}
            </span>
            {q.options.map((opt, i) => {
              const on = !!selections[page]?.has(opt.label)
              const more = opt.short ?? opt.description
              return (
                <Btn
                  key={opt.label}
                  type="button"
                  data-testid="compact-question-choice"
                  aria-pressed={on}
                  aria-labelledby={`${choiceId}-${i}`}
                  aria-describedby={more ? `${choiceId}-${i}-more` : undefined}
                  onClick={e => pick(e, opt.label)}
                  disabled={closed}
                  aria-disabled={busy || undefined}
                  className={`${CARD_BUTTON_SM} max-w-full aria-disabled:cursor-not-allowed aria-disabled:opacity-30 text-left break-words ${says ? 'w-full items-start rounded-[12px]' : ''} ${on ? 'border-accent bg-accent-subtle text-text-strong hover:border-accent hover:bg-accent-subtle' : CARD_BUTTON_TONE}`}
                >
                  {multi || choicesOnly ? (
                    <span aria-hidden="true" className={`inline-grid size-3 shrink-0 place-items-center ${multi ? 'rounded-[3px]' : 'mt-0.5 rounded-full'} ${on ? 'bg-accent text-accent-fg' : 'border-[1.5px] border-border-strong'}`}>
                      {on && <Check size={9} strokeWidth={3} />}
                    </span>
                  ) : on && <Check size={12} className="shrink-0" aria-hidden="true" />}
                  <span className="min-w-0">
                    <span id={`${choiceId}-${i}`}>{opt.label}</span>
                    {more && (
                      <span id={`${choiceId}-${i}-more`} className="block font-normal text-muted" data-testid="compact-question-description">{more}</span>
                    )}
                  </span>
                </Btn>
              )
            })}
          </div>
        </div>
      </div>
      {/* The answer row and the lines under it, pinned under the body. */}
      <div ref={attachAnswers} className="shrink-0" data-testid="compact-question-answers">
        <div className="flex flex-wrap items-center justify-end gap-1 py-2 pr-2 pl-(--da-words)">
          {!choicesOnly && (
            <Input
              ref={card.bindCustomInput}
              type="text"
              aria-label={i18nT('components.questionCard.custom_answer')}
              placeholder={i18nT('components.questionCard.custom_answer')}
              maxLength={answerLimit}
              value={card.customValue}
              onChange={card.onCustomChange}
              disabled={closed}
              readOnly={busy}
              {...card.composition}
              onKeyDown={card.onCustomKeyDown}
              className="h-7 min-w-24 flex-1 rounded-[14px] border-border-strong bg-bg-accent px-3 py-0 text-[14px] placeholder:text-muted read-only:opacity-30 disabled:opacity-30"
              data-testid="compact-question-answer"
            />
          )}
          {dismiss && (
            <Btn
              type="button"
              onClick={press.beside(dismiss)}
              disabled={busy}
              aria-label={i18nT('components.questionCard.dismiss_question_without_answering')}
              aria-describedby={closed ? undefined : dismissHintId}
              className={`${CARD_BUTTON_SM} border-transparent px-2 text-muted hover:border-transparent hover:bg-transparent hover:text-text`}
              data-testid="compact-question-dismiss"
            >
              {i18nT('components.questionCard.dismiss')}
            </Btn>
          )}
          <ArmFade arm={press}>
            {isLast ? (
              <Btn primary type="button" {...COMMITS} onClick={press.press(card.handleSubmit)} disabled={!allAnswered || busy} aria-disabled={waiting || undefined} className={CARD_BUTTON_SM} data-testid="compact-question-submit">
                {i18nT('components.questionCard.submit')}
              </Btn>
            ) : (
              <Btn primary type="button" {...COMMITS} onClick={press.press(card.advance)} disabled={busy || !card.isAnswered(page)} aria-disabled={waiting || undefined} className={CARD_BUTTON_SM} data-testid="compact-question-next">
                {i18nT('components.questionCard.next')}
              </Btn>
            )}
          </ArmFade>
        </div>
        {paged && isLast && unansweredCount > 0 && (
          <p className="-mt-1 pr-2 pb-2 pl-(--da-words) text-[12px] leading-4 text-muted" data-testid="compact-question-unanswered">
            {i18nT('components.questionCard.n_still_unanswered', { count: unansweredCount })}
          </p>
        )}
        {/* Always mounted, so the live region is there before the count lands in it. */}
        <p aria-live={quiet ? 'off' : 'polite'} className="-mt-1 pr-2 pb-2 pl-(--da-words) text-[12px] leading-4 text-muted empty:hidden" data-testid="custom-answer-chars-left">
          {atLimit
            ? i18nT('components.questionCard.answer_at_limit', { count: answerLimit })
            : showCharsLeft && i18nT('components.questionCard.chars_left', { count: answerLimit - customLength })}
        </p>
        {dismiss && !closed && (
          <p id={dismissHintId} className="-mt-1 pr-2.5 pb-2 pl-(--da-words) text-[12px] leading-4 text-muted" data-testid="compact-question-dismiss-hint">
            {questions.length > 1
              ? i18nT('components.questionCard.dismiss_hint_short_all', { count: questions.length, n: fmtNumber(questions.length) })
              : i18nT('components.questionCard.dismiss_hint_short')}
          </p>
        )}
      </div>
      </div>
    </div>
  )
}

export default memo(CompactQuestionCard)
