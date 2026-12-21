import {
  continuation,
  joinTranscript,
  mapSelectionThroughWrite,
  spliceDictationText,
  takeOver,
} from './dictationText'
import type {
  DictationCaret,
  DictationWriteExtent,
  TakenWords,
  TranscriptParts,
} from './dictationText'

export interface OwnedDictationSpan {
  snapshot: string
  caret: DictationCaret
  value: string
  anchor: string
  write: DictationWriteExtent
  markedBefore: boolean
  completed: boolean
}

export interface PendingDictationInsert {
  text: string
  session: string | null
}

export interface HeldDictationDelivery {
  final: boolean
  parts: TranscriptParts
  session: string | null
}

export interface DictationSpanState {
  parts: TranscriptParts
  shown: number
  owned: OwnedDictationSpan | null
  taken: TakenWords | null
  pending: PendingDictationInsert | null
  held: HeldDictationDelivery | null
  composing: boolean
  stopped: boolean
  appendDisarmed: boolean
  disarmed: boolean
  stopCaret: DictationCaret | null
  lastWritten: string | null
  preWrite: string | null
  uncommittedWrites: readonly string[]
  hostValue: string
  userInputPending: boolean
  /** An edit that leaves the utterance's words and their separators as they
   *  are moves the span with it instead of taking its words over, so a later
   *  hypothesis or final still replaces them in place. */
  keepsSpanOnEdit: boolean
}

export type DictationSpanEvent =
  | { type: 'partial'; parts: TranscriptParts; session: string | null }
  | { type: 'final'; parts: TranscriptParts; session: string | null }
  | { type: 'compositionStart' }
  | { type: 'compositionEnd' }
  | { type: 'stop' }
  | { type: 'esc' }
  | { type: 'send' }
  | { type: 'start'; keepsSpanOnEdit?: boolean }
  | { type: 'reset' }
  | { type: 'observe' }
  | { type: 'userInput' }
  | { type: 'replay' }

export interface DictationSpanInput {
  value: string
  caret: DictationCaret | null
  session: string | null
  marked: boolean
}

export interface DictationSpanWrite {
  value: string
  caret: number | DictationCaret | null
  text: string
}

export interface DictationSpanResult {
  state: DictationSpanState
  write: DictationSpanWrite | null
  edited: boolean
  mark: 'set' | 'clear' | null
  dictatedEnd?: number
}

const EMPTY_PARTS: TranscriptParts = { parts: [], finals: 0 }

export function initialDictationSpanState(): DictationSpanState {
  return {
    parts: EMPTY_PARTS,
    shown: 0,
    owned: null,
    taken: null,
    pending: null,
    held: null,
    composing: false,
    stopped: false,
    appendDisarmed: false,
    disarmed: false,
    stopCaret: null,
    lastWritten: null,
    preWrite: null,
    uncommittedWrites: [],
    hostValue: '',
    userInputPending: false,
    keepsSpanOnEdit: false,
  }
}

function boundedCaret(caret: DictationCaret | null, value: string): DictationCaret {
  if (!caret) return { start: value.length, end: value.length }
  return {
    start: Math.max(0, Math.min(caret.start, value.length)),
    end: Math.max(0, Math.min(caret.end, value.length)),
  }
}

function rebaseCaret(caret: DictationCaret, before: string, after: string, live: DictationCaret | null): DictationCaret {
  let prefix = 0
  while (prefix < before.length && prefix < after.length && before[prefix] === after[prefix]) prefix++
  let suffix = 0
  while (
    suffix < before.length - prefix && suffix < after.length - prefix
    && before[before.length - 1 - suffix] === after[after.length - 1 - suffix]
  ) suffix++
  const move = (point: number) => point < prefix || (point === prefix && point < before.length)
    ? point
    : point >= before.length - suffix
      ? point + after.length - before.length
      : live?.start ?? point
  return boundedCaret({ start: move(caret.start), end: move(caret.end) }, after)
}

function withWrite(
  state: DictationSpanState,
  value: string,
): DictationSpanState {
  if (value === state.lastWritten) return state
  return {
    ...state,
    preWrite: state.preWrite ?? state.hostValue,
    lastWritten: value,
    uncommittedWrites: [...state.uncommittedWrites, value],
  }
}

function observedOwnValue(state: DictationSpanState, value: string): DictationSpanState | null {
  if (value === state.hostValue) return state
  if (state.lastWritten === null) return null
  if (value === state.lastWritten) {
    return { ...state, hostValue: value, preWrite: null, uncommittedWrites: [] }
  }
  if (value === state.preWrite) return { ...state, hostValue: value }
  const index = state.uncommittedWrites.indexOf(value)
  if (index < 0) return null
  return {
    ...state,
    hostValue: value,
    preWrite: value,
    uncommittedWrites: state.uncommittedWrites.slice(index + 1),
  }
}

/**
 * The owned span moved onto `value`, an edit of the field it last wrote that
 * lies wholly before or wholly after the dictated words. Null when the edit
 * reaches the words themselves: they are the person's then.
 */
function rebaseOwned(state: DictationSpanState, value: string): OwnedDictationSpan | null {
  const owned = state.owned
  if (!owned) return null
  const before = owned.value
  let prefix = 0
  while (prefix < before.length && prefix < value.length && before[prefix] === value[prefix]) prefix++
  let suffix = 0
  while (
    suffix < before.length - prefix && suffix < value.length - prefix
    && before[before.length - 1 - suffix] === value[value.length - 1 - suffix]
  ) suffix++
  const start = Math.min(owned.caret.start, owned.snapshot.length)
  let snapshot: string
  let caret: DictationCaret
  let extent: DictationWriteExtent
  if (prefix >= owned.write.caret) {
    const from = prefix >= owned.write.replacementEnd ? owned.write.replacementEnd : owned.write.caret
    snapshot = owned.snapshot.slice(0, owned.caret.end) + value.slice(from)
    caret = owned.caret
    extent = { caret: owned.write.caret, replacementEnd: from }
  } else if (before.length - suffix <= start) {
    const head = value.slice(0, value.length - (before.length - start))
    const shift = head.length - start
    snapshot = head + owned.snapshot.slice(start)
    caret = { start: owned.caret.start + shift, end: owned.caret.end + shift }
    extent = { caret: owned.write.caret + shift, replacementEnd: owned.write.replacementEnd + shift }
  } else return null
  // Typing hard against the words keeps their place; the next write of them
  // separates the two the way any dictated insertion is separated.
  const spliced = spliceDictationText(snapshot, joinTranscript([...state.parts.parts].slice(state.shown)), caret)
  const write = spliced.value === value ? spliced : extent
  return {
    ...owned,
    snapshot,
    caret,
    value,
    anchor: value.slice(0, write.caret),
    write,
  }
}

function observeEdit(
  state: DictationSpanState,
  input: DictationSpanInput,
): { state: DictationSpanState; edited: boolean } {
  if (input.value === state.hostValue) return { state, edited: false }

  const observed = observedOwnValue(state, input.value)
  if (state.userInputPending && observed && input.value === state.lastWritten) {
    return { state: { ...observed, userInputPending: false }, edited: false }
  }
  if (!state.userInputPending && observed) return { state: observed, edited: false }

  const written = state.lastWritten
  if (written === null) {
    return {
      state: { ...state, hostValue: input.value, userInputPending: false },
      edited: state.userInputPending,
    }
  }

  const moved = state.keepsSpanOnEdit && written === state.owned?.value
    ? rebaseOwned(state, input.value)
    : null
  if (moved) {
    return {
      state: {
        ...state,
        owned: moved,
        lastWritten: input.value,
        preWrite: null,
        uncommittedWrites: [],
        hostValue: input.value,
        userInputPending: false,
      },
      edited: true,
    }
  }

  const taken = state.taken ?? takeOver(state.parts)
  const rebasedStopCaret = state.stopped && !state.owned && !taken && state.stopCaret
    ? rebaseCaret(state.stopCaret, written, input.value, input.caret)
    : state.stopCaret
  const stopCaret = rebasedStopCaret
    ? { start: rebasedStopCaret.start, end: rebasedStopCaret.start }
    : null
  return {
    state: {
      ...state,
      shown: taken ? state.shown : state.parts.parts.length,
      owned: null,
      taken,
      stopCaret,
      lastWritten: input.value,
      preWrite: null,
      uncommittedWrites: [],
      hostValue: input.value,
      userInputPending: false,
    },
    edited: true,
  }
}

function insertAtLive(
  state: DictationSpanState,
  input: DictationSpanInput,
  text: string,
): { state: DictationSpanState; value: string; caret: DictationCaret; write: DictationSpanWrite | null } {
  if (!text) return { state, value: input.value, caret: boundedCaret(input.caret, input.value), write: null }
  const spliced = spliceDictationText(input.value, text, input.caret)
  const next = withWrite(state, spliced.value)
  return {
    state: next,
    value: spliced.value,
    caret: { start: spliced.caret, end: spliced.caret },
    write: { value: spliced.value, caret: spliced.caret, text },
  }
}

function rewriteOwned(
  state: DictationSpanState,
  input: DictationSpanInput,
  text: string,
  seed?: { value: string; caret: DictationCaret },
): DictationSpanResult {
  let owned = state.owned
  const firstWrite = !owned
  if (!owned) {
    const snapshot = seed?.value ?? input.value
    const caret = seed?.caret ?? state.stopCaret ?? boundedCaret(input.caret, snapshot)
    const empty = spliceDictationText(snapshot, '', caret)
    owned = {
      snapshot,
      caret,
      value: snapshot,
      anchor: snapshot.slice(0, empty.caret),
      write: empty,
      markedBefore: input.marked,
      completed: false,
    }
  }

  const spliced = spliceDictationText(owned.snapshot, text, owned.caret)
  let nextValue = spliced.value
  let caret: number | DictationCaret | null = spliced.caret
  if (!state.stopped) {
    if (!firstWrite) {
      const start = Math.min(owned.caret.start, owned.snapshot.length)
      const mapped = mapSelectionThroughWrite(input.caret, start, owned.write, spliced)
      caret = mapped.start === mapped.end ? mapped.start : mapped
    }
  } else if (!firstWrite && owned.anchor) {
    if (!input.value.startsWith(owned.anchor)) return { state, write: null, edited: false, mark: null }
    nextValue = spliced.value.slice(0, spliced.caret) + input.value.slice(owned.anchor.length)
    const live = input.caret
    caret = live && live.start >= owned.anchor.length
      ? live.start + spliced.caret - owned.anchor.length
      : null
  }

  const changed = nextValue !== owned.value
  const nextOwned: OwnedDictationSpan = {
    ...owned,
    value: nextValue,
    anchor: spliced.value.slice(0, spliced.caret),
    write: spliced,
  }
  const ownedState = { ...state, owned: nextOwned }
  const next = changed ? withWrite(ownedState, nextValue) : ownedState
  return {
    state: next,
    write: changed ? { value: nextValue, caret, text } : null,
    edited: false,
    mark: text.trim() ? 'set' : owned.markedBefore ? null : 'clear',
    dictatedEnd: spliced.caret,
  }
}

function seedAfterCompleted(
  owned: OwnedDictationSpan,
  input: DictationSpanInput,
): { value: string; caret: DictationCaret } {
  if (input.value === owned.value) {
    return { value: input.value, caret: boundedCaret(input.caret, input.value) }
  }
  return {
    value: owned.value,
    caret: { start: owned.write.caret, end: owned.write.caret },
  }
}

function processPartial(
  state: DictationSpanState,
  event: Extract<DictationSpanEvent, { type: 'partial' }>,
  input: DictationSpanInput,
): DictationSpanResult {
  if (state.disarmed) return { state, write: null, edited: false, mark: null }
  if (state.composing) {
    return {
      state: { ...state, held: state.held?.final ? state.held : { final: false, parts: event.parts, session: event.session } },
      write: null,
      edited: false,
      mark: null,
    }
  }

  const observed = observeEdit(state, input)
  const startsNewTranscript = !observed.state.owned && !observed.state.taken
    && observed.state.shown === observed.state.parts.parts.length
    && observed.state.parts.finals === observed.state.parts.parts.length
    && event.parts.parts.length <= observed.state.parts.parts.length
    && event.parts.finals < event.parts.parts.length
  let next = {
    ...observed.state,
    parts: event.parts,
    shown: startsNewTranscript ? 0 : observed.state.shown,
  }
  let seed: { value: string; caret: DictationCaret } | undefined
  let inserted: DictationSpanWrite | null = null
  const finishedOwned = next.owned?.completed ?? false
  if (finishedOwned && event.parts.parts.length > next.shown) {
    seed = seedAfterCompleted(next.owned!, input)
    next = { ...next, owned: null }
  }

  if (next.taken) {
    if (next.taken.seg >= event.parts.finals) {
      return { state: next, write: null, edited: observed.edited, mark: null }
    }
    const seg = next.taken.seg
    const current = {
      parts: event.parts.parts.slice(0, seg + 1),
      finals: Math.min(event.parts.finals, seg + 1),
    }
    const text = continuation(current, next.taken).text
    next = { ...next, shown: seg + 1, taken: null, owned: null }
    const landed = insertAtLive(next, input, text)
    next = landed.state
    inserted = landed.write
    seed = { value: landed.value, caret: landed.caret }
  }

  const spanText = joinTranscript([...event.parts.parts].slice(next.shown))
  if (!spanText && finishedOwned && next.owned) {
    return { state: next, write: null, edited: observed.edited, mark: null }
  }
  if (!spanText && !next.owned) {
    if (inserted) {
      const caret = boundedCaret(input.caret, input.value)
      const extent = spliceDictationText(input.value, inserted.text, caret)
      next = {
        ...next,
        owned: {
          snapshot: input.value,
          caret,
          value: extent.value,
          anchor: extent.value.slice(0, extent.caret),
          write: extent,
          markedBefore: input.marked,
          completed: true,
        },
      }
    }
    return { state: next, write: inserted, edited: observed.edited, mark: inserted ? 'set' : null }
  }

  const rewritten = rewriteOwned(next, input, spanText, seed)
  return {
    ...rewritten,
    edited: observed.edited,
    write: rewritten.write ?? inserted,
    mark: rewritten.mark ?? (inserted ? 'set' : null),
  }
}

function processFinal(
  state: DictationSpanState,
  event: Extract<DictationSpanEvent, { type: 'final' }>,
  input: DictationSpanInput,
): DictationSpanResult {
  if (state.disarmed) return { state, write: null, edited: false, mark: null }
  if (state.composing) {
    const observed = observeEdit(state, input)
    if (observed.state.keepsSpanOnEdit && observed.state.owned) {
      // The words still stand in the field: the final rewrites them in place
      // once the composition commits.
      return {
        state: { ...observed.state, held: { final: true, parts: event.parts, session: event.session } },
        write: null,
        edited: observed.edited,
        mark: null,
      }
    }
    const fresh = observed.state.taken
      ? continuation(event.parts, observed.state.taken).text
      : joinTranscript([...event.parts.parts].slice(observed.state.shown))
    return {
      state: {
        ...observed.state,
        parts: event.parts,
        shown: event.parts.parts.length,
        owned: null,
        taken: null,
        pending: fresh ? { text: fresh, session: event.session } : observed.state.pending,
        held: { final: true, parts: event.parts, session: event.session },
      },
      write: null,
      edited: observed.edited,
      mark: null,
    }
  }

  const observed = observeEdit(state, input)
  let next = { ...observed.state, parts: event.parts }
  const finishedOwned = next.owned?.completed ?? false
  let seed: { value: string; caret: DictationCaret } | undefined
  if (finishedOwned && event.parts.parts.length > next.shown) {
    seed = seedAfterCompleted(next.owned!, input)
    next = { ...next, owned: null }
  }
  if (next.taken || (next.appendDisarmed && !next.owned)) {
    const fresh = next.taken
      ? continuation(event.parts, next.taken).text
      : joinTranscript([...event.parts.parts].slice(next.shown))
    next = { ...next, shown: event.parts.parts.length, owned: null, taken: null }
    const landed = insertAtLive(
      next,
      seed ? { ...input, value: seed.value, caret: seed.caret } : input,
      fresh,
    )
    return {
      state: { ...landed.state, owned: null },
      write: landed.write,
      edited: observed.edited,
      mark: landed.write ? 'set' : null,
    }
  }

  const fresh = joinTranscript([...event.parts.parts].slice(next.shown))
  if (!fresh && finishedOwned) {
    return {
      state: { ...next, shown: event.parts.parts.length, owned: null },
      write: null,
      edited: observed.edited,
      mark: null,
    }
  }
  if (!fresh && !next.owned) {
    return {
      state: { ...next, shown: event.parts.parts.length },
      write: null,
      edited: observed.edited,
      mark: null,
    }
  }
  const rewritten = rewriteOwned(next, input, fresh, seed)
  return {
    ...rewritten,
    state: { ...rewritten.state, shown: event.parts.parts.length, owned: null, taken: null },
    edited: observed.edited,
  }
}

function rollbackOwned(state: DictationSpanState, input: DictationSpanInput): DictationSpanWrite | null {
  const owned = state.owned
  if (!owned) return null
  const region = spliceDictationText(owned.snapshot, joinTranscript([...state.parts.parts].slice(state.shown)), owned.caret)
  const current = input.value
  if (
    current === owned.value || current === region.value || current === state.preWrite
    || state.uncommittedWrites.includes(current)
  ) {
    return { value: owned.snapshot, caret: owned.caret.start, text: '' }
  }
  const head = owned.anchor || region.value.slice(0, region.caret)
  const tail = region.value.slice(region.caret)
  const at = Math.min(owned.caret.start, owned.snapshot.length)
  const resumeAt = Math.max(at, Math.min(owned.caret.end, owned.snapshot.length))
  if (
    current.length < head.length + tail.length
    || !current.startsWith(head) || !current.endsWith(tail)
    || head.slice(0, at) !== owned.snapshot.slice(0, at)
  ) return null
  const typed = current.slice(head.length, current.length - tail.length)
  const before = owned.snapshot.slice(0, resumeAt)
  const after = owned.snapshot.slice(resumeAt)
  const inserted = spliceDictationText(before + after, typed, { start: before.length, end: before.length })
  return { value: inserted.value, caret: inserted.caret, text: '' }
}

export function step(
  state: DictationSpanState,
  event: DictationSpanEvent,
  input: DictationSpanInput,
): DictationSpanResult {
  if (event.type === 'replay') {
    const held = state.held
    if (!held || held.final) return { state, write: null, edited: false, mark: null }
    return processPartial(
      { ...state, held: null },
      { type: 'partial', parts: held.parts, session: held.session },
      input,
    )
  }
  if (event.type === 'userInput') {
    const committed = observedOwnValue(state, input.value) ?? state
    return {
      state: { ...committed, userInputPending: true },
      write: null,
      edited: false,
      mark: null,
    }
  }
  if (event.type === 'observe') {
    const observed = state.userInputPending
      ? observeEdit(state, input)
      : { state: observedOwnValue(state, input.value) ?? state, edited: false }
    return {
      state: observed.state,
      write: null,
      edited: observed.edited,
      mark: null,
    }
  }
  if (event.type === 'start') {
    return {
      state: {
        ...initialDictationSpanState(),
        composing: state.composing,
        lastWritten: input.value,
        preWrite: input.value,
        hostValue: input.value,
        keepsSpanOnEdit: !!event.keepsSpanOnEdit,
      },
      write: null,
      edited: false,
      mark: null,
    }
  }
  if (event.type === 'reset') {
    return {
      state: { ...initialDictationSpanState(), composing: state.composing, disarmed: true },
      write: null,
      edited: false,
      mark: null,
    }
  }
  if (event.type === 'send') {
    return {
      state: { ...initialDictationSpanState(), composing: state.composing, disarmed: true },
      write: null,
      edited: false,
      mark: null,
    }
  }
  if (event.type === 'partial') return processPartial(state, event, input)
  if (event.type === 'final') return processFinal(state, event, input)

  if (event.type === 'compositionStart') {
    const observed = observeEdit(state, input)
    if (observed.state.keepsSpanOnEdit && observed.state.owned?.value === input.value) {
      return {
        state: {
          ...observed.state,
          composing: true,
          lastWritten: input.value,
          preWrite: null,
          uncommittedWrites: [],
          hostValue: input.value,
          userInputPending: false,
        },
        write: null,
        edited: true,
        mark: null,
      }
    }
    const taken = observed.state.taken ?? takeOver(observed.state.parts)
    return {
      state: {
        ...observed.state,
        composing: true,
        shown: taken ? observed.state.shown : observed.state.parts.parts.length,
        owned: null,
        taken,
        lastWritten: input.value,
        preWrite: null,
        uncommittedWrites: [],
        hostValue: input.value,
        userInputPending: false,
      },
      write: null,
      edited: true,
      mark: null,
    }
  }
  if (event.type === 'compositionEnd') {
    let next = { ...state, composing: false }
    let write: DictationSpanWrite | null = null
    let mark: DictationSpanResult['mark'] = null
    let value = input.value
    let caret = input.caret
    if (next.pending) {
      const pending = next.pending
      next = { ...next, pending: null }
      if (!pending.session || pending.session === input.session) {
        const landed = insertAtLive(next, { ...input, value, caret }, pending.text)
        next = landed.state
        write = landed.write
        value = landed.value
        caret = landed.caret
        if (write) mark = 'set'
      }
    }
    const held = next.held
    if (held?.final && next.owned && next.keepsSpanOnEdit) {
      next = { ...next, held: null }
      if (held.session && held.session !== input.session) return { state: next, write, edited: false, mark }
      const result = processFinal(
        next,
        { type: 'final', parts: held.parts, session: held.session },
        { ...input, value, caret },
      )
      return { state: result.state, write: result.write ?? write, edited: false, mark: result.mark ?? mark }
    }
    if (held && !held.final && next.taken && next.taken.seg < held.parts.finals) {
      const seg = next.taken.seg
      const current = {
        parts: held.parts.parts.slice(0, seg + 1),
        finals: Math.min(held.parts.finals, seg + 1),
      }
      const text = continuation(current, next.taken).text
      next = { ...next, parts: held.parts, shown: seg + 1, taken: null }
      const landed = insertAtLive(next, { ...input, value, caret }, text)
      next = landed.state
      write = landed.write ?? write
      const later = joinTranscript([...held.parts.parts].slice(seg + 1))
      if (landed.write) {
        const insertCaret = boundedCaret(caret, value)
        const extent = spliceDictationText(value, text, insertCaret)
        next = {
          ...next,
          owned: {
            snapshot: value,
            caret: insertCaret,
            value: extent.value,
            anchor: extent.value.slice(0, extent.caret),
            write: extent,
            markedBefore: input.marked,
            completed: true,
          },
          held: later ? held : null,
        }
        mark = 'set'
      } else next = { ...next, held: later ? held : null }
    } else {
      next = { ...next, held: null }
      if (held && !held.final) {
        const result = processPartial(
          next,
          { type: 'partial', parts: held.parts, session: held.session },
          { ...input, value, caret },
        )
        next = result.state
        write = result.write ?? write
        mark = result.mark ?? mark
      }
    }
    return { state: next, write, edited: false, mark }
  }
  if (event.type === 'stop') {
    const observed = observeEdit(state, input)
    const active = observed.state.owned !== null
    return {
      state: {
        ...observed.state,
        stopped: true,
        appendDisarmed: observed.edited || active,
        stopCaret: active ? observed.state.stopCaret : boundedCaret(input.caret, input.value),
        lastWritten: active ? observed.state.lastWritten : input.value,
      },
      write: null,
      edited: observed.edited,
      mark: null,
    }
  }

  const observed = state.stopped
    ? { state, edited: false }
    : observeEdit(state, input)
  const write = rollbackOwned(observed.state, input)
  return {
    state: {
      ...initialDictationSpanState(),
      composing: state.composing,
      disarmed: true,
      lastWritten: write?.value ?? input.value,
    },
    write,
    edited: observed.edited,
    mark: write && observed.state.owned && !observed.state.owned.markedBefore ? 'clear' : null,
  }
}

export function checkInvariants(state: DictationSpanState): string[] {
  const errors: string[] = []
  if (state.shown < 0 || state.shown > state.parts.parts.length) errors.push('shown must name a transcript boundary')
  if (state.taken && (
    state.shown > state.taken.seg || state.taken.seg >= state.parts.parts.length
  )) errors.push('taken must name a visible segment at or after shown')
  if (state.owned && state.taken) errors.push('owned and taken are mutually exclusive')
  if (!state.composing && state.pending) errors.push('pending inserts require an active composition')
  return errors
}
