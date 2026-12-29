/**
 * The state of a pending `ask_question` card, apart from how it is drawn: the
 * picks and the typed answer of each question, the page on screen, the walk
 * from one question to the next, and the answers it submits. The chat's card
 * (`QuestionCard`) and the desktop agent panel's compact card
 * (`CompactQuestionCard`) both draw it, so both answer a card the same way.
 */
import { useCallback, useEffect, useId, useMemo, useRef, useState, type ChangeEvent, type KeyboardEvent, type RefObject } from 'react'
import { flushSync } from 'react-dom'
import { answersOf, type DraftAnswers } from '../utils/questionAnswers'
import { useImeGuard } from '../hooks/useImeGuard'
import { reportUiControlClick } from '../lib/uiControlTelemetry'
import type { QuestionOptionBrief, QuestionRecommendation } from '../types/questionBrief'

export interface QuestionOption extends QuestionOptionBrief {
  label: string
  description?: string
}

export interface Question extends QuestionRecommendation {
  question: string
  header?: string
  options: QuestionOption[]
  multiSelect?: boolean
  /** Only a choice answers it: the free-text box is not drawn. The gateway sets
   *  it on a browser step's card; an agent's own question never carries it. */
  choicesOnly?: boolean
}

export interface QuestionCardState {
  questions: Question[]
  onSubmit: (answers: Record<string, string>) => void
  /** Stored answers to show again when a still-pending card remounts. */
  draftAnswers?: DraftAnswers
  /** True while a submission is in flight: Enter in the answer box does nothing. */
  busy: boolean
  /** Publishes the unsent answers so owners can restore them if authority disappears. */
  onDraftChange?: (answers: DraftAnswers) => void
  /** False while the card takes no press yet, or *box* is cut off: Enter in the answer box then does nothing. */
  ready?: (box: HTMLElement) => boolean
  /** The card takes every Enter in its answer box as its own, default included. */
  ownsEnter?: boolean
  /** The card opens at the first question its stored answers leave open. */
  resumes?: boolean
  /** The page it opens at in place of that. */
  at?: number
}

function seedDraft(questions: Question[], answers: DraftAnswers | undefined) {
  const selections: Record<number, Set<string>> = {}
  const customInputs: Record<number, string> = {}
  questions.forEach((question, index) => {
    const stored = answers && Object.hasOwn(answers, question.question) ? answers[question.question] : undefined
    if (Array.isArray(stored)) {
      const picks = stored.filter(label => question.options.some(option => option.label === label))
      if (picks.length > 0) selections[index] = new Set(picks)
    } else if (stored?.trim() && !question.choicesOnly) {
      // Typed text, exactly as typed: a draft saved mid-answer ("New ") must resume
      // with its trailing space, or continuing to type joins the words. Submit trims.
      customInputs[index] = stored
    }
  })
  return { selections, customInputs }
}

/** The question a card that `resumes` opens at: the first its stored answers
 *  leave open, or the last with all of them answered. */
export function openQuestion(questions: Question[], answers: DraftAnswers | undefined): number {
  const { selections, customInputs } = seedDraft(questions, answers)
  const open = questions.findIndex((_, i) => !selections[i]?.size && !customInputs[i]?.trim())
  return open === -1 ? questions.length - 1 : open
}

export function useQuestionCard({ questions, onSubmit, draftAnswers, busy, onDraftChange, ready, ownsEnter = false, resumes = false, at }: QuestionCardState) {
  const ime = useImeGuard()
  const initialDraft = useRef<ReturnType<typeof seedDraft> | null>(null)
  if (initialDraft.current === null) initialDraft.current = seedDraft(questions, draftAnswers)
  const [selections, setSelections] = useState<Record<number, Set<string>>>(initialDraft.current.selections)
  const [customInputs, setCustomInputs] = useState<Record<number, string>>(initialDraft.current.customInputs)
  /* Ids for the option group's name (the question text) and its description (the
     selection rule), so assistive technology hears which rule the options follow. */
  const groupIdBase = useId()
  const questionTextId = `${groupIdBase}-question`
  const selectionRuleId = `${groupIdBase}-rule`
  /* One question is on screen at a time, so the card is never taller than its
     tallest question. The footer names how many questions are still unanswered
     and jumps to the first of them, which is how the whole card is reviewed. */
  /* A card that `resumes` starts where the person left it (`openQuestion`). */
  const [requestedPage, setPage] = useState(() => at ?? (resumes ? openQuestion(questions, draftAnswers) : 0))
  /* Which way the last move went, so the leaving and entering questions slide
     the same way. Kept in state: the leaving page is gone from state by the
     time it animates out. */
  const [direction, setDirection] = useState(1)
  /* The maps are keyed by question index, which holds only while the question
     set does. A card without an `ask_id` is keyed by its slot, so a second such
     card in the same slot does not remount. The whole payload is compared:
     array identity changes on a reconnect that sends the same card again, and
     the prompts alone can stay the same while the options change. */
  const questionKey = JSON.stringify(questions)
  const [lastKey, setLastKey] = useState(questionKey)
  if (questionKey !== lastKey) {
    const seeded = seedDraft(questions, draftAnswers)
    setLastKey(questionKey)
    setSelections(seeded.selections)
    setCustomInputs(seeded.customInputs)
    setPage(0)
    setDirection(1)
  }

  /* The reset above schedules `setPage(0)`, but this render still holds the old
     page. A shorter replacement set would index past its end and throw from the
     render, so the page is clamped once here and every value below reads the
     same in-range page. */
  const page = Math.max(0, Math.min(requestedPage, questions.length - 1))

  /** The answer for question *i*: a typed custom answer wins over picks, mirroring
   *  the mutual exclusion the two inputs enforce. `''` when unanswered. */
  const answerOf = (i: number) => {
    const custom = questions[i]?.choicesOnly ? '' : customInputs[i]?.trim()
    if (custom) return custom
    const selected = selections[i]
    return selected?.size ? [...selected].join(', ') : ''
  }

  const isAnswered = (i: number) => !!answerOf(i)

  /** Move to `next`, clamped, recording the direction for the slide. */
  const goTo = (next: number) => {
    const clamped = Math.max(0, Math.min(questions.length - 1, next))
    setDirection(clamped >= page ? 1 : -1)
    setPage(clamped)
  }

  /* A move can disable or unmount the control that made it: an arrow at its end
     is disabled, and the footer's Next is disabled on a page whose question is
     unanswered. Focus would then fall to <body>. It goes instead to the arrow
     pointing back the way the person came, the one control sure to be enabled
     on the page reached. The move commits first, because the receiving arrow
     can itself be disabled until the arrows render again. */
  const prevArrowRef = useRef<HTMLButtonElement>(null)
  const nextArrowRef = useRef<HTMLButtonElement>(null)
  const goToHandingFocus = (next: number, receiver: RefObject<HTMLButtonElement>) => {
    flushSync(() => goTo(next))
    receiver.current?.focus()
  }

  /* The page body is keyed by index, so a move unmounts the answer box and its
     focus. A move made with Enter carries the focus into the next page's box;
     a click does not. The callback ref runs when the entering box mounts, after
     the leaving page has gone. */
  const carryFocus = useRef(false)
  const bindCustomInput = useCallback((el: HTMLInputElement | null) => {
    if (!el || !carryFocus.current) return
    carryFocus.current = false
    el.focus()
  }, [])

  /* The leaving page stays mounted while it animates out, and its handlers keep
     their old render. The current page is read through a ref, so a press on a
     leaving page does nothing. */
  const pageRef = useRef(page)
  pageRef.current = page

  const toggleOption = (qIdx: number, label: string, multi: boolean) => {
    if (qIdx !== pageRef.current) return
    const wasSelected = !!selections[qIdx]?.has(label)
    setSelections(prev => {
      const current = prev[qIdx] || new Set<string>()
      const next = new Set(current)
      if (multi) {
        if (next.has(label)) next.delete(label); else next.add(label)
      } else {
        next.clear()
        if (!current.has(label)) next.add(label)
      }
      return { ...prev, [qIdx]: next }
    })
    setCustomInputs(prev => ({ ...prev, [qIdx]: '' }))
    /* A single-select pick on a card of several questions moves to the next
       question that still needs an answer. A multi-select is not done after one
       pick, and a press that clears the pick keeps the page. When nothing is
       outstanding the page holds still and Submit is what is left. */
    if (!multi && !wasSelected && questions.length > 1) {
      const answered = (i: number) =>
        i === qIdx ||
        (selections[i]?.size ?? 0) > 0 ||
        (customInputs[i] ?? '').trim() !== ''
      const nextUnanswered = questions.findIndex((_, i) => !answered(i))
      if (nextUnanswered !== -1) goTo(nextUnanswered)
    }
  }

  /* The draft keeps custom text exactly as typed, so a card restored mid-answer
     resumes with the same characters. Only the submitted map is trimmed. */
  const currentDraftAnswers = useMemo(() => {
    // Built from entries so any question text, `__proto__` included, stays an own key.
    const entries: Array<[string, string | string[]]> = []
    questions.forEach((q, i) => {
      const custom = q.choicesOnly ? '' : customInputs[i] ?? ''
      const selected = selections[i]
      if (custom.trim()) entries.push([q.question, custom])
      else if (selected?.size) entries.push([q.question, [...selected]])
    })
    return Object.fromEntries(entries) as DraftAnswers
  }, [questions, selections, customInputs])
  const draftRef = useRef(onDraftChange)
  draftRef.current = onDraftChange
  useEffect(() => {
    draftRef.current?.(currentDraftAnswers)
  }, [currentDraftAnswers])
  const handleSubmit = () => {
    // Only whether a typed answer was used is reported, never the answer.
    const typed = Object.values(customInputs).some(v => (v ?? '').trim() !== '')
    reportUiControlClick(typed ? 'question_card_freetext' : 'question_card_answer')
    onSubmit(answersOf(currentDraftAnswers))
  }

  /* Submit unlocks only when every question has an answer: the answer map is
     keyed by question text, and the agent cannot tell a missing entry from a
     question it never asked. */
  const allAnswered = questions.every((_, i) => isAnswered(i))
  const unansweredCount = questions.filter((_, i) => !isAnswered(i)).length
  const firstUnanswered = questions.findIndex((_, i) => !isAnswered(i))
  const isLast = page === questions.length - 1

  /** The corner arrow back one question. */
  const previous = () => (page - 1 === 0 ? goToHandingFocus(page - 1, nextArrowRef) : goTo(page - 1))
  /** The corner arrow on one question. */
  const forward = () => (page + 1 === questions.length - 1 ? goToHandingFocus(page + 1, prevArrowRef) : goTo(page + 1))
  /* The footer's Next, enabled only when this question has an answer. Focus is
     handed to an arrow only when the footer's primary control is disabled on
     the page reached. Otherwise the same node stays focused, as Next or as an
     enabled Submit, and Enter keeps walking. */
  const advance = () => {
    const landing = page + 1
    const primaryDisables = landing === questions.length - 1 ? !allAnswered : !isAnswered(landing)
    if (primaryDisables) goToHandingFocus(landing, prevArrowRef)
    else goTo(landing)
  }
  /** The footer's jump to the first question still unanswered. The jump never
   *  lands on the page it left, so the arrow back the way it came is enabled. */
  const jumpToUnanswered = () => goToHandingFocus(firstUnanswered, firstUnanswered > page ? prevArrowRef : nextArrowRef)

  const onCustomChange = (e: ChangeEvent<HTMLInputElement>) => {
    if (page !== pageRef.current) return
    setCustomInputs(prev => ({ ...prev, [page]: e.target.value }))
    setSelections(prev => ({ ...prev, [page]: new Set() }))
  }
  /** Enter in the answer box: Submit on the last page once every question has
   *  an answer, otherwise on to the next page once this one has an answer. */
  const onCustomKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (page !== pageRef.current) return
    if (e.key !== 'Enter') return
    // Rule 1: single-line input; the readiness test stays outside. A host
    // that moves the focus as an answer takes the card off the screen owns
    // every Enter (*ownsEnter*), one that answers nothing included: its
    // default would press the control the focus went to.
    if (ownsEnter ? !ime.claimEnter(e) : ime.isComposing(e)) return
    // A key held down is one press there too: its repeats answer no page it turned to.
    if (ownsEnter && e.repeat) return
    if (busy) return
    if (ready && !ready(e.currentTarget)) return
    if (allAnswered && isLast) { handleSubmit(); return }
    if (isAnswered(page) && !isLast) {
      carryFocus.current = true
      goTo(page + 1)
    }
  }

  return {
    q: questions[page],
    page,
    direction,
    paged: questions.length > 1,
    isLast,
    selections,
    customValue: customInputs[page] || '',
    questionTextId,
    selectionRuleId,
    isAnswered,
    allAnswered,
    unansweredCount,
    firstUnanswered,
    toggleOption,
    prevArrowRef,
    nextArrowRef,
    previous,
    forward,
    advance,
    jumpToUnanswered,
    bindCustomInput,
    composition: ime.bindComposition<HTMLInputElement>(),
    onCustomChange,
    onCustomKeyDown,
    handleSubmit,
  }
}
