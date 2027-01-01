import { memo } from 'react'
import { OfflineInert } from './OfflineInert'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'
import { Check, ChevronLeft, ChevronRight, MessageSquare } from 'lucide-react'
import { Glass } from './Glass'
import { Badge } from './ui'

import { i18nT } from '../i18n/t'
import { ASK_MAX_ANSWER_LEN, NATIVE_MAX_ANSWER_LEN } from '../utils/askQuestionTool'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import { useIsMobile } from '../hooks/useIsMobile'
import { StepScript } from './chat-input/ExactCommand'
import type { DraftAnswers } from '../utils/questionAnswers'
import { useQuestionCard, type Question } from './useQuestionCard'

interface QuestionCardProps {
  questions: Question[]
  /** Present only when this card blocks an ask_question tool call. */
  askId?: string
  onSubmit: (answers: Record<string, string>) => void
  /** Stored answers to show again when a still-pending card remounts. */
  draftAnswers?: DraftAnswers
  /** Unblock the agent with no answer, or — for a legacy card, where nothing is
   *  blocked — just take the card off screen. Always supplied by
   *  PendingQuestionCard: a card the user can neither answer nor remove sits on
   *  top of the composer forever. */
  onDismiss?: () => void
  /** True while a submission is in flight: both controls lock so a second
   *  click cannot produce a duplicate resolution or a duplicate chat turn. */
  busy?: boolean
  /** Surface-specific action copy; other chat callers keep the standard label. */
  submitLabel?: string
  /** Publishes the unsent answers so owners can restore them if authority disappears. */
  onDraftChange?: (answers: DraftAnswers) => void
}

function QuestionCard({ questions, askId, onSubmit, draftAnswers, onDismiss, busy = false, onDraftChange, submitLabel }: QuestionCardProps) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const answerLimit = askId ? ASK_MAX_ANSWER_LEN : NATIVE_MAX_ANSWER_LEN
  const charsLeftHintAt = Math.floor(answerLimit * 0.9)
  const reduceMotion = useReducedMotion()
  const card = useQuestionCard({ questions, onSubmit, draftAnswers, busy, onDraftChange })
  const { page, direction, paged, isLast, selections, questionTextId, selectionRuleId, isAnswered, allAnswered, unansweredCount, firstUnanswered, toggleOption, prevArrowRef, nextArrowRef } = card
  // The hint is the only sign a pasted answer reached this card's cap.
  const customLength = card.customValue.length
  const showCharsLeft = customLength >= charsLeftHintAt
  const atLimit = customLength >= answerLimit
  /* Which primary action the footer offers: Next on every question except the
     last, Submit only there. The button under the pointer is then always the one
     that moves the card forward — otherwise a multi-select (where auto-advance
     deliberately does not fire, since one click does not finish it) leaves a
     disabled Submit as the only primary control and the corner `›` as the sole
     way on.

     Strictly positional, not "Submit once complete": one card is one atomic ask,
     so Submit belongs at the end of the walk and nowhere else. Completing the
     questions out of order therefore costs a trip to the last page, which the
     corner arrows and the unanswered jump both make one click. */
  const showSubmit = isLast
  const q = card.q
  // A browser step's own card (`browser_card_ask.py`): its call over its choices.
  const step = q.choicesOnly ?? false
  const narrow = useIsMobile()
  /* Off-screen questions are unmounted, so an unanswered one is invisible — and
     on a paged card Submit is disabled with nothing on screen explaining why.
     This is the replacement for the answer summaries folded rows used to carry,
     and it is a button rather than a label because naming the problem without
     offering the jump would leave the user paging to hunt for it.

     Except when the outstanding question is the one already on screen, where the
     jump would land where the user is standing: an affordance that produces no
     visible change reads as broken, so it degrades to plain text and keeps only
     the count. */
  const showUnansweredJump = paged && !allAnswered
  const unansweredIsOnScreen = firstUnanswered === page
  /* Distance, not offset: reduced motion drops the slide entirely (the crossfade
     still marks the change) and the pages otherwise travel a short, equal
     distance in whichever direction the move went. */
  const slide = reduceMotion ? 0 : 12
  /* Dynamic variants rather than object-valued `initial` / `exit`: an object
     `exit` is captured with the page that rendered it, so the leaving question
     slides using the direction from BEFORE the move and the first reversal
     animates the wrong way. A function variant is resolved at exit time, and
     `custom` on AnimatePresence is what reaches it — which is the whole reason
     that prop exists. */
  const pageSlide = {
    enter: (d: number) => ({ opacity: 0, x: d * slide }),
    center: { opacity: 1, x: 0, pointerEvents: 'auto' as const },
    /* `mode="wait"` keeps the leaving page mounted for the whole exit. Keep the
       pointer fence so a rapid second click lands nowhere; `toggleOption` also
       rejects stale-page activation because pointer events do not stop Enter or
       key auto-repeat on the focused exiting button. */
    exit: (d: number) => ({ opacity: 0, x: d * -slide, pointerEvents: 'none' as const }),
  }

  return (
    /* Height-capped, and the question scrolls inside that cap. The card mounts in
       a static block above the composer, so a card taller than the remaining
       column height grows PAST the top of the viewport and is clipped there,
       unreachable because nothing between it and the window edge scrolls. Paging
       makes that far less likely than stacking did — one question, not four — but
       a single question with many long options can still overflow a short window,
       and the failure mode is bad enough to keep insured against. A browser step's card
       leaves the header and the composer their room, and in the lowest windows (a page
       zoomed to 400%) still has three lines to scroll in. */
    <Glass variant="chip" radius={12} className={`glass-accent glass-shadow rounded-xl animate-scale-in flex flex-col ${step ? 'max-h-[min(70vh,max(calc(100vh-16rem),min(calc(100vh-12rem),12rem),3rem))]' : 'max-h-[min(60vh,32rem)]'}`}>
      {/* The clip lives one level in, not on the pane: the pane's hairlines sit
          half a pixel OUTSIDE its top and bottom edges, and `overflow: hidden`
          on the pane itself would cut them. The inner box inherits the radius
          so the scroller's edge and its scrollbar are still clipped to the arc. */}
      <div className={`flex flex-col min-h-0 rounded-[inherit] ${step ? 'overflow-y-auto' : 'overflow-hidden'}`}>
      {/* The scroller holds ONLY the question; the action row below stays out of
          it so Submit / Dismiss are reachable without scrolling to the end. A browser
          step's card scrolls as a whole instead, and its script scrolls inside its own
          box: the box is as high as leaves its choices in sight, down to three lines. */}
      <div className={step ? 'shrink-0' : 'flex-1 min-h-0 overflow-y-auto'}>
        <div className="px-4 py-2.5">
          {/* Narrow-first: the row wraps, and the pager takes a full row of its
              own under the text until `md:` hands it back its corner. The badge
              (up to 50 chars) and the pager (two 36px arrows plus "N/M") are both
              natural-width, so on one row at 320px they left the question a
              ~56px column; the badge may also shrink and wrap rather than push
              the question out, which on a desktop never triggers because it is
              never wider than the row. */}
          <div className={step ? 'flex flex-col gap-2' : 'flex flex-wrap gap-2 items-start'}>
            {q.header && <span className="self-start text-[11px] font-semibold uppercase tracking-wider text-accent bg-accent-subtle px-2 py-0.5 rounded mt-px">{q.header}</span>}
            {step ? (
              <StepScript key={page} id={questionTextId} text={q.question} label={q.header} cap="max-h-[clamp(3.75rem,calc(100vh-35.5rem),10rem)]" openCap="max-h-[max(12.5rem,min(calc(100vh-35.5rem),calc(70vh-22.5rem)))]" />
            ) : (
              <span id={questionTextId} className="flex-1 min-w-0 text-[13px] font-medium text-text">{q.question}</span>
            )}
            {/* Top-right pager. Only when there is more than one question: on a
                single question it would be a permanently disabled pair of arrows
                next to "1/1", which says nothing and takes the header's width. */}
            {paged && (
              <div className="w-full md:w-auto shrink-0 flex items-center justify-end gap-0.5 -mt-0.5 -mr-1">
                {/* Paging is local: it stays usable while the pane is offline. */}
                <button
                  data-offline-local=""
                  ref={prevArrowRef}
                  type="button"
                  onClick={card.previous}
                  disabled={page === 0}
                  aria-label={i18nT('components.questionCard.previous_question')}
                  className="inline-flex items-center justify-center min-h-9 min-w-9 rounded-md bg-transparent border-none text-muted enabled:hover:text-text enabled:cursor-pointer disabled:opacity-30 transition-colors"
                >
                  <ChevronLeft size={14} />
                </button>
                {/* Announced on change: the question text swaps without any focus
                    move, so a screen-reader user otherwise gets no signal that
                    the card advanced. `atomic` so the position is read as one
                    phrase rather than a bare changed digit. */}
                <span
                  aria-live="polite"
                  aria-atomic="true"
                  className="text-[12px] tabular-nums text-muted px-0.5 select-none"
                >
                  <span className="sr-only">
                    {i18nT('components.questionCard.question_x_of_y', { current: page + 1, total: questions.length })}
                  </span>
                  <span aria-hidden="true">{page + 1}/{questions.length}</span>
                </span>
                <button
                  data-offline-local=""
                  ref={nextArrowRef}
                  type="button"
                  onClick={card.forward}
                  disabled={page === questions.length - 1}
                  aria-label={i18nT('components.questionCard.next_question')}
                  className="inline-flex items-center justify-center min-h-9 min-w-9 rounded-md bg-transparent border-none text-muted enabled:hover:text-text enabled:cursor-pointer disabled:opacity-30 transition-colors"
                >
                  <ChevronRight size={14} />
                </button>
              </div>
            )}
          </div>
          {/* `mode="wait"` so the leaving question is gone before the next one
              lands: overlapping absolutely-positioned pages would need a fixed
              height, which is the thing paging exists to avoid. */}
          <AnimatePresence initial={false} mode="wait" custom={direction}>
            <motion.div
              key={page}
              custom={direction}
              variants={pageSlide}
              initial="enter"
              animate="center"
              exit="exit"
              transition={{ duration: reduceMotion ? 0.1 : 0.16 }}
            >
              {/* The options' group, named by the question and described by its
                  selection rule. aria-pressed tells each option's state; only the
                  group can say whether one or several may be chosen, and the
                  single-select sentence also says a second press clears the pick,
                  which is why this is a plain group and not a radiogroup. */}
              <div
                role="group"
                aria-labelledby={questionTextId}
                aria-describedby={selectionRuleId}
                className="pt-2.5 flex flex-col gap-1.5"
              >
                <span id={selectionRuleId} className="sr-only">
                  {q.multiSelect
                    ? i18nT('components.questionCard.select_many_rule')
                    : i18nT('components.questionCard.select_one_rule')}
                </span>
                {q.options.map((opt, optIndex) => {
                  const isSelected = !!selections[page]?.has(opt.label)
                  // The asker's recommendation, only when it names this option, and
                  // what the option leads to later: read out with the option, and
                  // the badge is a word, so neither rests on colour.
                  const recommended = !!q.recommended && q.recommended === opt.label
                  const reason = recommended ? q.recommended_reason?.trim() : ''
                  const consequence = opt.consequence?.trim()
                  // A narrow window has room for a step's script and its choices with the
                  // short words alone, those the desktop panel shows.
                  const note = step && narrow ? opt.short ?? opt.description : opt.description
                  const detailId = reason || consequence ? `${questionTextId}-q${page}-o${optIndex}-detail` : undefined
                  return (
                    <button
                      key={opt.label}
                      aria-describedby={detailId}
                      onClick={() => toggleOption(page, opt.label, q.multiSelect ?? false)}
                      /* WCAG 4.1.2: the selected state must be programmatic, not
                         CSS-only. aria-pressed (toggle button) in BOTH modes: it
                         matches multiSelect's independent toggles exactly, and for
                         single-select it keeps the intended click-again-to-deselect
                         honest — role=radio would promise a control that cannot be
                         unchecked by re-activating it, which this one can. */
                      aria-pressed={isSelected}
                      className={`flex items-start gap-2 text-left px-3 py-2 rounded-lg text-[13px] cursor-pointer transition-all border ${
                        isSelected
                          ? 'border-accent text-text bg-accent-subtle/60'
                          : 'border-border text-muted hover:text-text hover:border-accent/40 bg-bg'
                      }`}
                    >
                      {/* A multi-select is visually identical to a single-select
                          until you try a second option and watch the first one
                          stay lit, so the box is the only thing on screen that
                          says more than one pick is allowed. Rendered ONLY for
                          multiSelect: an indicator on both modes would erase the
                          very distinction it exists to draw.

                          Decorative, hence aria-hidden. The button already
                          carries its state programmatically via aria-pressed
                          above; a second, differently-shaped state cue inside
                          the accessible name would announce a checkbox nested in
                          a pressed toggle and describe one control as two. */}
                      {q.multiSelect && (
                        <span
                          aria-hidden="true"
                          className={`mt-[3px] shrink-0 w-3.5 h-3.5 rounded-sm border flex items-center justify-center ${
                            isSelected ? 'border-accent bg-accent text-accent-fg' : 'border-border bg-bg'
                          }`}
                        >
                          {isSelected && <Check size={10} strokeWidth={3} />}
                        </span>
                      )}
                      <span className="min-w-0">
                        <span className="font-medium">{opt.label}</span>
                        {recommended && <Badge variant="ok" className="ml-2 align-middle text-[11px] px-1.5 py-0 font-body">{i18nT('components.questionCard.recommended')}</Badge>}
                        {note && <span className="text-muted text-[12px] ml-2">{note}</span>}
                        {/* Seen here; heard as the option's description (the copy below), so
                            the option's name stays its label and the badge. */}
                        {detailId && <span aria-hidden="true" className="block mt-1 space-y-0.5">
                          {reason && <span className="block text-[12px] text-ok-text break-words" data-testid="question-option-reason">{reason}</span>}
                          {consequence && <span className="block text-[12px] text-muted break-words" data-testid="question-option-consequence">{consequence}</span>}
                        </span>}
                      </span>
                      {detailId && <span id={detailId} hidden>{[reason, consequence].filter(Boolean).join(' ')}</span>}
                    </button>
                  )
                })}
              </div>
              {/* A browser step's card is answered by a choice alone: no box. */}
              {!step && (
                <>
                <input
                  ref={card.bindCustomInput}
                  type="text"
                  aria-label={i18nT('components.questionCard.custom_answer')}
                  placeholder={i18nT('components.questionCard.or_type_a_custom_answer')}
                  maxLength={answerLimit}
                  value={card.customValue}
                  onChange={card.onCustomChange}
                  {...card.composition}
                  onKeyDown={card.onCustomKeyDown}
                  className="mt-2 w-full px-3 py-2 rounded-lg border border-border bg-bg text-text text-[13px] placeholder:text-muted focus-visible:border-accent focus:outline-hidden"
                />
                {/* Always mounted so the live region exists before the count lands in it. */}
                <p aria-live="polite" className="mt-1 text-[12px] leading-4 text-muted empty:hidden" data-testid="custom-answer-chars-left">
                  {atLimit
                    ? i18nT('components.questionCard.answer_at_limit', { count: answerLimit })
                    : showCharsLeft && i18nT('components.questionCard.chars_left', { count: answerLimit - customLength })}
                </p>
                </>
              )}
            </motion.div>
          </AnimatePresence>
        </div>
      </div>
      <div className="px-4 py-3 border-t border-border flex flex-col gap-1.5 shrink-0">
        {/* Its own row, not a sibling of Dismiss and Next: three peer controls in
            one horizontal group carry no ranking, so the row has to be read
            label-by-label before anything can be clicked, and it is the first
            thing to clip under width pressure. This one is also not the same KIND
            of control — it navigates rather than acting on the card. */}
        {showUnansweredJump && (
          <div className="flex">
            {unansweredIsOnScreen ? (
              <span className="px-2 py-1.5 text-[12px] font-medium text-muted">
                {i18nT('components.questionCard.n_still_unanswered', { count: unansweredCount })}
              </span>
            ) : (
              <button
                type="button"
                /* The landing page is the unanswered one, so on arrival this
                   button degrades to the plain-text span above and the focused
                   node UNMOUNTS — focus would fall to <body>, the same silent
                   end of the keyboard walk the corner arrows guard against. Hand
                   it, as they do, to the arrow pointing back the way the user
                   came: the jump never lands on the page it left, so a forward
                   jump has `‹` enabled and a backward one has `›`. */
                data-offline-local=""
                onClick={card.jumpToUnanswered}
                className="inline-flex items-center gap-1 px-2 py-1.5 rounded-md text-[12px] font-medium cursor-pointer transition-all bg-transparent text-muted underline decoration-dotted underline-offset-2 hover:text-text hover:decoration-solid border-none"
              >
                <ChevronRight size={12} aria-hidden="true" />
                {i18nT('components.questionCard.n_still_unanswered', { count: unansweredCount })}
              </button>
            )}
          </div>
        )}
        <div className="flex justify-end items-center gap-2">
          {onDismiss && (
            <button
              onClick={onDismiss}
              disabled={busy}
              aria-label={i18nT('components.questionCard.dismiss_question_without_answering')}
              title={i18nT('components.questionCard.dismiss_hint')}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-[13px] font-medium cursor-pointer transition-all disabled:opacity-30 disabled:cursor-not-allowed bg-transparent text-muted hover:text-text border border-border"
            >
              {i18nT('components.questionCard.dismiss')}
            </button>
          )}
          {showSubmit ? (
            <button
              onClick={card.handleSubmit}
              disabled={!allAnswered || busy}
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-md text-[13px] font-medium cursor-pointer transition-all disabled:opacity-30 disabled:cursor-not-allowed bg-accent text-accent-fg hover:bg-accent-hover border-none"
            >
              <MessageSquare size={14} /> {submitLabel ?? i18nT('components.questionCard.submit')}
            </button>
          ) : (
            /* Gated on THIS question having an answer, so the card cannot be walked
               past a question without settling it — Submit's own `allAnswered` gate
               would otherwise be the first place a skipped question surfaced, at
               the far end of the card. The corner arrows stay ungated: they are
               review, not progress, and a user returning to check an earlier answer
               must not be held there.

               Focus is handed off only when the footer's primary control will be
               disabled on the page reached — Next there while its question is
               unanswered, or Submit on the last page while any question is.
               React reuses this node for Submit, so when the walk is complete
               focus rides along onto an enabled Submit and Enter finishes it;
               and on an answered middle page Next stays enabled under focus,
               which is what lets Enter keep walking. */
            <button
              onClick={card.advance}
              disabled={busy || !isAnswered(page)}
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-md text-[13px] font-medium cursor-pointer transition-all disabled:opacity-30 disabled:cursor-not-allowed bg-accent text-accent-fg hover:bg-accent-hover border-none"
            >
              {i18nT('components.questionCard.next')} <ChevronRight size={14} />
            </button>
          )}
        </div>
      </div>
      {/* Dismiss is the only control that ends a question nobody is going to
          answer, so it has to say what it does: the label alone reads as "hide
          this for now" and a user who suspects it might throw the question away
          leaves a dead card parked above the composer instead. Rendered as a
          line rather than only as the button's title, because a tooltip does not
          exist for touch or for a keyboard user reading the row. */}
      {onDismiss && (
        <div className="px-4 pb-3 -mt-1.5 text-[12px] text-muted shrink-0 text-right">
          {i18nT('components.questionCard.dismiss_hint')}
        </div>
      )}
      </div>
    </Glass>
  )
}

export default memo(function OfflineAwareQuestionCard(props: QuestionCardProps) {
  return <OfflineInert><QuestionCard {...props} /></OfflineInert>
})
