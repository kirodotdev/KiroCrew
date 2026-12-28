import { describe, expect, it } from 'vitest'
import {
  checkInvariants,
  initialDictationSpanState,
  step,
} from './dictationSpan'
import type {
  DictationSpanEvent,
  DictationSpanState,
} from './dictationSpan'
import type { DictationCaret, TranscriptParts } from './dictationText'

const p = (parts: readonly string[], finals = 0): DictationSpanEvent => ({
  type: 'partial', parts: { parts, finals }, session: 'slot-a',
})
const f = (parts: readonly string[], finals = parts.length): DictationSpanEvent => ({
  type: 'final', parts: { parts, finals }, session: 'slot-a',
})

type Action = DictationSpanEvent | { type: 'edit'; value: string; caret?: DictationCaret }

function scenario(start = '', startCaret: DictationCaret | null = null, keepsSpanOnEdit = false) {
  let state = initialDictationSpanState()
  let value = start
  let caret = startCaret ?? { start: start.length, end: start.length }
  let edited = false
  let marked = false
  let lastResult = step(state, { type: 'start', keepsSpanOnEdit }, { value, caret, session: 'slot-a', marked })
  state = lastResult.state

  const accept = () => {
    state = lastResult.state
    edited ||= lastResult.edited
    if (lastResult.write) {
      value = lastResult.write.value
      const next = lastResult.write.caret
      if (typeof next === 'number') caret = { start: next, end: next }
      else if (next) caret = next
    }
    if (lastResult.mark === 'set') marked = true
    if (lastResult.mark === 'clear') marked = false
    expect(checkInvariants(state)).toEqual([])
  }
  const run = (...actions: Action[]) => {
    for (const action of actions) {
      if (action.type === 'edit') {
        value = action.value
        caret = action.caret ?? { start: value.length, end: value.length }
        continue
      }
      lastResult = step(state, action, { value, caret, session: 'slot-a', marked })
      accept()
      if (action.type === 'compositionEnd' && state.held && !state.held.final) {
        lastResult = step(state, { type: 'replay' }, { value, caret, session: 'slot-a', marked })
        accept()
      }
    }
    return api
  }
  const api = {
    run,
    edit: (next: string, nextCaret?: DictationCaret) => run({ type: 'edit', value: next, caret: nextCaret }),
    value: () => value,
    state: () => state,
    edited: () => edited,
    marked: () => marked,
    autoSendAllowed: () => !edited && !state.disarmed && !state.appendDisarmed
      && !state.stopped && !state.composing && !state.pending && !state.held,
  }
  return api
}

function ownedRange(state: DictationSpanState): [number, number] | null {
  if (!state.owned) return null
  return [Math.min(state.owned.caret.start, state.owned.snapshot.length), state.owned.write.replacementEnd]
}

function commitDriver(start = '') {
  let state = initialDictationSpanState()
  let host = start
  let caret = { start: start.length, end: start.length }
  let output = start
  let edited = false
  const input = () => ({ value: host, caret, session: 'slot-a', marked: false })
  const apply = (event: DictationSpanEvent) => {
    const result = step(state, event, input())
    state = result.state
    edited ||= result.edited
    if (result.write) output = result.write.value
    expect(checkInvariants(state)).toEqual([])
    return result
  }
  apply({ type: 'start' })
  return {
    partial: (parts: readonly string[], finals = 0) => apply(p(parts, finals)),
    close: (parts: readonly string[], finals = parts.length) => apply(f(parts, finals)),
    signal: () => apply({ type: 'userInput' }),
    stop: () => apply({ type: 'stop' }),
    commit: (value: string) => {
      host = value
      caret = { start: value.length, end: value.length }
      output = value
      return apply({ type: 'observe' })
    },
    output: () => output,
    edited: () => edited,
    state: () => state,
  }
}

describe('dictation span event sequences', () => {
  it('Esc removes an untouched span across finished sentences', () => {
    const s = scenario('Hi')
    s.run(p(['foo']), p(['foo'], 1), p(['foo', 'bar'], 1))
    expect(s.value()).toBe('Hi foo bar')
    expect(ownedRange(s.state())).toEqual([2, 10])
    s.run({ type: 'esc' })
    expect(s.value()).toBe('Hi')
    expect(s.edited()).toBe(false)
  })

  it('keeps an untouched finalized segment on disconnect', () => {
    const s = scenario('draft')
    s.run(p(['hello']), p(['hello'], 1), f(['hello', ''], 1))
    expect(s.value()).toBe('draft hello')
    expect(s.state().owned).toBeNull()
  })

  it('does not duplicate a partial promoted by a close', () => {
    const s = scenario()
    s.run(p(['foo']), { type: 'stop' }, f(['foo'], 1))
    expect(s.value()).toBe('foo')
  })

  it('does not duplicate an all-final segment around composition', () => {
    const s = scenario()
    s.run(p(['foo']), p(['foo'], 1), { type: 'compositionStart' }, f(['foo'], 1), { type: 'compositionEnd' })
    expect(s.value()).toBe('foo')
    expect(s.edited()).toBe(true)
  })

  it('lands only the new segment after an all-final composition boundary', () => {
    const s = scenario()
    s.run(p(['foo']), p(['foo'], 1), { type: 'compositionStart' }, f(['foo', 'bar'], 1), { type: 'compositionEnd' })
    expect(s.value()).toBe('foo bar')
  })

  it('rebases the cold-stop release point through an edit', () => {
    const s = scenario('draft')
    s.run({ type: 'stop' })
    s.edit('draft x')
    s.run(f(['hello'], 1))
    expect(s.value()).toBe('draft x hello')
    expect(s.edited()).toBe(true)
  })

  it('does not take over a segment that does not exist yet', () => {
    const s = scenario()
    s.run(p(['foo']))
    s.edit('foo!')
    s.run(p(['foo bar'], 1))
    s.edit('foo! bar')
    s.run(p(['foo bar', 'baz'], 1))
    expect(s.value()).toBe('foo! bar baz')
    s.run({ type: 'esc' })
    expect(s.value()).toBe('foo! bar')
  })

  it('composes a remainder and held partial without rereading a stale host frame', () => {
    const s = scenario()
    s.run(p(['a']))
    s.edit('a!')
    s.run({ type: 'compositionStart' }, p(['a b'], 1), p(['a b', 'c'], 1), { type: 'compositionEnd' })
    expect(s.value()).toBe('a! b c')
  })

  it('keeps authored hypothesis text and inserts the recognizer final after it', () => {
    const s = scenario('Hi')
    s.run(p(['one hundred']))
    s.edit('Hi one hundred!')
    s.run(p(['100 dollars total'], 1))
    expect(s.value()).toBe('Hi one hundred! 100 dollars total')
  })

  it('uses the live selection for a completed remainder', () => {
    const s = scenario('Hi AB CD', { start: 3, end: 5 })
    s.run(p(['foo']))
    s.edit('Hi foo AB CD', { start: 7, end: 9 })
    s.run(p(['foo bar'], 1))
    expect(s.value()).toBe('Hi foo bar CD')
  })

  it('holds hypotheses during composition and lands the latest one on release', () => {
    const s = scenario()
    s.run({ type: 'compositionStart' }, p(['foo']), p(['foo bar']))
    expect(s.value()).toBe('')
    s.run({ type: 'compositionEnd' })
    expect(s.value()).toBe('foo bar')
  })

  it('send drops every pending delivery', () => {
    const s = scenario()
    s.run(p(['foo']), { type: 'compositionStart' }, f(['foo bar'], 1), { type: 'send' })
    expect(s.state().pending).toBeNull()
    expect(s.state().disarmed).toBe(true)
  })

  it('keeps a pending final across a refused start', () => {
    const s = scenario()
    s.run({ type: 'compositionStart' }, f(['foo'], 1))
    const pending = s.state().pending
    expect(pending?.text).toBe('foo')
    expect(pending).not.toBeNull()
  })

  it('drops a late final after a session reset', () => {
    const s = scenario('Hi')
    s.run(p(['foo']), { type: 'reset' }, f(['foo'], 1))
    expect(s.value()).toBe('Hi foo')
  })

  it('retracts a hypothesis to the untouched draft and clears its mark', () => {
    const s = scenario('Hi')
    s.run(p(['foo']), p(['fo']), p(['']))
    expect(s.value()).toBe('Hi')
    expect(s.marked()).toBe(false)
    expect(s.edited()).toBe(false)
  })

  it('keeps a selected replacement range across an empty segment', () => {
    const s = scenario('keep original tail', { start: 5, end: 13 })
    s.run(p(['hi']), p([''], 1), p(['', 'hello'], 1))
    expect(s.value()).toBe('keep hello tail')
    expect(s.edited()).toBe(false)
  })

  it('keeps a completed remainder when the connection closes', () => {
    const s = scenario()
    s.run(p(['foo']))
    s.edit('foo!')
    s.run(p(['foo bar'], 1))
    expect(s.value()).toBe('foo! bar')
    s.run(f(['foo bar', ''], 1))
    expect(s.value()).toBe('foo! bar')
  })

  it('records an empty-span restore as dictation own write', () => {
    const s = scenario('draft')
    s.run(p(['noise']), p([''], 1))
    expect(s.value()).toBe('draft')
    expect(s.state().lastWritten).toBe('draft')
    expect(s.state().preWrite).toBe('draft noise')
    s.run(p(['real words']))
    expect(s.edited()).toBe(false)
    expect(s.value()).toBe('draft real words')
  })

  it.each([1, 2, 3, 5])('accepts %i own writes between host commits', count => {
    const phrases = ['foo', 'foo bar', 'foo bar baz', 'foo bar baz qux', 'foo bar baz qux quux']
    let state = initialDictationSpanState()
    const hostValue = 'Hi'
    const caret = { start: hostValue.length, end: hostValue.length }
    let result = step(state, { type: 'start' }, {
      value: hostValue, caret, session: 'slot-a', marked: false,
    })
    state = result.state
    state = step(state, { type: 'observe' }, {
      value: hostValue, caret, session: 'slot-a', marked: false,
    }).state
    const writes: string[] = []

    for (const phrase of phrases.slice(0, count)) {
      result = step(state, p([phrase]), {
        value: hostValue, caret, session: 'slot-a', marked: false,
      })
      state = result.state
      expect(result.edited).toBe(false)
      if (result.write) writes.push(result.write.value)
    }

    expect(writes).toEqual(phrases.slice(0, count).map(phrase => `Hi ${phrase}`))
    const committed = writes.at(-1) ?? hostValue
    state = step(state, { type: 'observe' }, {
      value: committed,
      caret: { start: committed.length, end: committed.length },
      session: 'slot-a',
      marked: false,
    }).state
    expect(state.preWrite).toBeNull()
    expect(state.uncommittedWrites).toEqual([])
  })

  it('keeps a lagging owned span through a no-op final re-emit', () => {
    let state = initialDictationSpanState()
    let hostValue = 'Hi'
    let caret = { start: hostValue.length, end: hostValue.length }
    let result = step(state, { type: 'start' }, {
      value: hostValue, caret, session: 'slot-a', marked: false,
    })
    state = result.state
    result = step(state, p(['foo']), {
      value: hostValue, caret, session: 'slot-a', marked: false,
    })
    state = result.state
    hostValue = result.write?.value ?? hostValue
    caret = { start: hostValue.length, end: hostValue.length }
    state = step(state, { type: 'observe' }, {
      value: hostValue, caret, session: 'slot-a', marked: false,
    }).state

    result = step(state, p(['foo bar']), {
      value: hostValue, caret, session: 'slot-a', marked: false,
    })
    state = result.state
    expect(result.write?.value).toBe('Hi foo bar')
    result = step(state, p(['foo bar'], 1), {
      value: hostValue, caret, session: 'slot-a', marked: false,
    })
    state = result.state
    expect(result.write).toBeNull()
    result = step(state, p(['foo bar', 'baz'], 1), {
      value: hostValue, caret, session: 'slot-a', marked: false,
    })
    state = result.state
    expect(result.edited).toBe(false)
    expect(result.write?.value).toBe('Hi foo bar baz')

    result = step(state, { type: 'esc' }, {
      value: hostValue, caret, session: 'slot-a', marked: false,
    })
    expect(result.write?.value).toBe('Hi')
  })

  it('keeps a completed remainder when a close adds an unseen segment', () => {
    const s = scenario()
    s.run(p(['foo']))
    s.edit('foo!')
    s.run(p(['foo bar'], 1), f(['foo bar', 'baz'], 1))
    expect(s.value()).toBe('foo! bar baz')
  })

  it('starts the next partial span at the live selection after a completed remainder', () => {
    const s = scenario()
    s.run(p(['hello']))
    s.edit('hello!')
    s.run(p(['hello world'], 1))
    expect(s.value()).toBe('hello! world')

    s.edit(s.value(), { start: 0, end: 5 })
    s.run(p(['hello world', 'next'], 1))
    expect(s.value()).toBe('next! world')
  })

  it('starts the next close-time span at a moved live caret after a completed remainder', () => {
    const s = scenario()
    s.run(p(['hello']))
    s.edit('hello!')
    s.run(p(['hello world'], 1))
    s.edit(s.value(), { start: 7, end: 7 })
    s.run(f(['hello world', 'next'], 1))
    expect(s.value()).toBe('hello! next world')
  })

  it('uses a user-input signal to reject a colliding pending write value', () => {
    let state = initialDictationSpanState()
    const stale = { value: '', caret: { start: 0, end: 0 }, session: 'slot-a', marked: false }
    state = step(state, { type: 'start' }, stale).state
    state = step(state, p(['a']), stale).state
    state = step(state, p(['a b']), stale).state
    state = step(state, { type: 'userInput' }, stale).state

    const typed = { ...stale, value: 'a', caret: { start: 1, end: 1 } }
    const observed = step(state, { type: 'observe' }, typed)
    expect(observed.edited).toBe(true)
    expect(observed.state.owned).toBeNull()
    const escaped = step(observed.state, { type: 'esc' }, typed)
    expect(escaped.write).toBeNull()
  })

  it('seeds a stopped lagging close from its completed remainder', () => {
    let state = initialDictationSpanState()
    let host = { value: '', caret: { start: 0, end: 0 }, session: 'slot-a', marked: false }
    state = step(state, { type: 'start' }, host).state
    let result = step(state, p(['foo']), host)
    state = result.state
    host = { ...host, value: 'foo', caret: { start: 3, end: 3 } }
    state = step(state, { type: 'observe' }, host).state
    state = step(state, { type: 'userInput' }, host).state
    host = { ...host, value: 'foo!', caret: { start: 4, end: 4 } }
    state = step(state, { type: 'observe' }, host).state

    result = step(state, p(['foo bar'], 1), host)
    state = result.state
    expect(result.write?.value).toBe('foo! bar')
    state = step(state, { type: 'stop' }, host).state
    result = step(state, f(['foo bar', 'baz'], 1), host)
    expect(result.edited).toBe(false)
    expect(result.write?.value).toBe('foo! bar baz')
  })

  it('expires a no-op user-input signal without ending the owned span', () => {
    const s = scenario('Hi')
    s.run(p(['foo']), { type: 'userInput' }, p(['foo bar']))
    expect(s.value()).toBe('Hi foo bar')
    expect(s.edited()).toBe(false)
    expect(s.autoSendAllowed()).toBe(true)
    s.run({ type: 'esc' })
    expect(s.value()).toBe('Hi')
  })

  it('rewrites a recognizer revision after a no-op user-input signal', () => {
    const s = scenario()
    s.run(p(['one hundred']), { type: 'userInput' }, p(['100 dollars']), p(['100 dollars total'], 1))
    expect(s.value()).toBe('100 dollars total')
    expect(s.edited()).toBe(false)
  })

  it.each([
    {
      name: 'GPT lagging no-op catches up to the only own write',
      run: (d: ReturnType<typeof commitDriver>) => {
        d.partial(['one hundred'])
        d.signal()
        d.commit('one hundred')
        d.partial(['100 dollars'])
        d.partial(['100 dollars total'], 1)
      },
      output: '100 dollars total', edited: false,
    },
    {
      name: 'Opus M2 keeps a signal across another dictation write',
      run: (d: ReturnType<typeof commitDriver>) => {
        d.partial(['a'])
        d.partial(['a b'])
        d.signal()
        d.partial(['a b c'])
        d.commit('a')
      },
      output: 'a', edited: true,
    },
    {
      name: 'S1 chooses user ownership for an ambiguous queued value',
      run: (d: ReturnType<typeof commitDriver>) => {
        d.partial(['a'])
        d.partial(['a b'])
        d.signal()
        d.commit('a')
      },
      output: 'a', edited: true,
    },
    {
      name: 'plain no-op expires when the host catches the latest write',
      run: (d: ReturnType<typeof commitDriver>) => {
        d.partial(['foo'])
        d.commit('foo')
        d.signal()
        d.partial(['foo bar'])
        d.commit('foo bar')
      },
      output: 'foo bar', edited: false,
    },
    {
      name: 'real edit after a no-op is still user-owned',
      run: (d: ReturnType<typeof commitDriver>) => {
        d.partial(['foo'])
        d.commit('foo')
        d.signal()
        d.partial(['foo bar'])
        d.commit('foo bar')
        d.signal()
        d.commit('foo bar!')
      },
      output: 'foo bar!', edited: true,
    },
    {
      name: 'N1 rebases a cold-stop first final through a commit',
      start: 'draft',
      run: (d: ReturnType<typeof commitDriver>) => {
        d.stop()
        d.signal()
        d.commit('draft x')
        d.close(['hello'], 1)
      },
      output: 'draft x hello', edited: true,
    },
    {
      name: 'N2 keeps an edit between cumulative segments',
      run: (d: ReturnType<typeof commitDriver>) => {
        d.partial(['foo'])
        d.commit('foo')
        d.signal()
        d.commit('foo!')
        d.partial(['foo bar'], 1)
        d.commit('foo! bar')
        d.signal()
        d.commit('foo! bar!')
        d.partial(['foo bar', 'baz'], 1)
      },
      output: 'foo! bar! baz', edited: true,
    },
    {
      name: 'D1 accepts a burst that commits only its latest write',
      run: (d: ReturnType<typeof commitDriver>) => {
        d.partial(['a'])
        d.partial(['a b'])
        d.partial(['a b c'])
        d.commit('a b c')
      },
      output: 'a b c', edited: false,
    },
  ])('$name', ({ start = '', run, output, edited }) => {
    const driver = commitDriver(start)
    run(driver)
    expect(driver.output()).toBe(output)
    expect(driver.edited()).toBe(edited)
    expect(checkInvariants(driver.state())).toEqual([])
  })

  it('keeps the first visible taken words across repeated edits', () => {
    const s = scenario()
    s.run(p(['hello']))
    s.edit('hello!')
    s.run(p(['hello world']))
    s.edit('hello!!')
    s.run(p(['hello world'], 1))
    expect(s.value()).toBe('hello!! world')
  })

  it('keeps taken words when composition starts after a hidden revision', () => {
    const s = scenario()
    s.run(p(['hello']))
    s.edit('hello!')
    s.run(p(['hello world']), { type: 'compositionStart' }, f(['hello world'], 1), { type: 'compositionEnd' })
    expect(s.value()).toBe('hello! world')
  })

  it('keeps the first visible taken words across three edits', () => {
    const s = scenario()
    s.run(p(['hello']))
    s.edit('hello!')
    s.run(p(['hello world']))
    s.edit('hello!!')
    s.run(p(['hello world again']))
    s.edit('hello!!!')
    s.run(p(['hello world again'], 1))
    expect(s.value()).toBe('hello!!! world again')
  })

  it('takes over a newly visible segment after the previous final lands', () => {
    const s = scenario()
    s.run(p(['hello']))
    s.edit('hello!')
    s.run(p(['hello world'], 1), p(['hello world', 'next'], 1))
    expect(s.value()).toBe('hello! world next')
    s.edit('hello! world next!')
    s.run(p(['hello world', 'next words'], 1), p(['hello world', 'next words'], 2))
    expect(s.value()).toBe('hello! world next! words')
  })

  it('replays later held segments when the taken remainder is empty', () => {
    const s = scenario()
    s.run(
      p(['hello']),
      { type: 'compositionStart' },
      p(['hello', 'world'], 1),
      { type: 'compositionEnd' },
    )
    expect(s.value()).toBe('hello world')
  })

  it('represents an unchanged selection rollback without changing text', () => {
    let state = initialDictationSpanState()
    const input = {
      value: 'foo bar', caret: { start: 0, end: 3 }, session: 'slot-a', marked: false,
    }
    state = step(state, { type: 'start' }, input).state
    state = step(state, p(['foo']), input).state
    const escaped = step(state, { type: 'esc' }, input)
    expect(escaped.write).toEqual({ value: 'foo bar', caret: 0, text: '' })
  })

  it('keeps a clicked caret between untouched sentences', () => {
    const s = scenario('A B', { start: 1, end: 1 })
    s.run(p(['one']), p(['one'], 1))
    s.edit(s.value(), { start: 0, end: 0 })
    s.run(p(['one', 'two'], 1))
    expect(s.value()).toBe('A one two B')
    expect(s.state().owned).not.toBeNull()
  })

  it('keeps endpoint submission disarmed during composition', () => {
    const s = scenario()
    s.run(p(['foo']), { type: 'compositionStart' })
    expect(s.autoSendAllowed()).toBe(false)
    s.run({ type: 'compositionEnd' })
    expect(s.edited()).toBe(true)
  })
})

describe('a capture that keeps its span through an edit beside it', () => {
  const kept = (start = '') => scenario(start, null, true)

  it('a late final that rewrites the partial replaces it, beside text typed after it', () => {
    const s = kept()
    s.run(p(['Here.']))
    // The caret the field last reported is still at the end of the words.
    s.edit('Here. please', { start: 5, end: 5 })
    s.run({ type: 'stop' }, f(['Kuro.']))
    expect(s.value()).toBe('Kuro. please')
    expect(s.edited()).toBe(true)
  })

  it('a hypothesis after the typing rewrites the words in place, and so does the final', () => {
    const s = kept()
    s.run(p(['Here']))
    s.edit('Here please')
    s.run(p(['Kuro']))
    expect(s.value()).toBe('Kuro please')
    s.run(f(['Kuro.']))
    expect(s.value()).toBe('Kuro. please')
  })

  it('keeps text typed before the words and still rewrites them', () => {
    const s = kept('note')
    s.run(p(['call bob']))
    expect(s.value()).toBe('note call bob')
    s.edit('Re: note call bob', { start: 4, end: 4 })
    s.run({ type: 'stop' }, f(['call Rob']))
    expect(s.value()).toBe('Re: note call Rob')
  })

  it('text typed hard against the words stays the person\'s when the final rewrites them', () => {
    const s = kept()
    s.run(p(['Here.']))
    s.edit('Here.please')
    s.run(f(['Kuro.']))
    expect(s.value()).toBe('Kuro. please')
  })

  it('a final held through a composition beside the words replaces them once it commits', () => {
    const s = kept()
    s.run(p(['Here.']), { type: 'compositionStart' })
    s.edit('Here. ぷ')
    s.run(f(['Kuro.']))
    expect(s.value()).toBe('Here. ぷ')
    s.edit('Here. please')
    s.run({ type: 'compositionEnd' })
    expect(s.value()).toBe('Kuro. please')
  })

  it('a fix inside the words makes them the person\'s, and the final lands after them', () => {
    const s = kept()
    s.run(p(['call bob']))
    s.edit('call Bob')
    s.run(f(['call Rob']))
    expect(s.value()).toBe('call Bob call Rob')
  })
})

describe('dictation span invariants', () => {
  it('reports invalid boundaries and overlapping ownership', () => {
    const state = initialDictationSpanState()
    const transcript: TranscriptParts = { parts: ['foo'], finals: 0 }
    const bad: DictationSpanState = {
      ...state,
      parts: transcript,
      shown: 2,
      taken: { seg: 1, words: '' },
      owned: {
        snapshot: '', caret: { start: 0, end: 0 }, value: 'foo', anchor: 'foo',
        write: { caret: 3, replacementEnd: 3 }, markedBefore: false, completed: false,
      },
    }
    expect(checkInvariants(bad)).toEqual([
      'shown must name a transcript boundary',
      'taken must name a visible segment at or after shown',
      'owned and taken are mutually exclusive',
    ])
  })

  it('checks every short ordering of stream and composer events', () => {
    const actions = [
      'extend', 'revise', 'segmentFinal', 'close', 'edit',
      'compositionStart', 'compositionEnd', 'stop', 'esc',
    ] as const
    type EnumeratedAction = typeof actions[number]

    const runSequence = (sequence: readonly EnumeratedAction[]) => {
      let state = initialDictationSpanState()
      let value = 'draft'
      let caret: DictationCaret = { start: value.length, end: value.length }
      let marked = false
      let speech = 'alpha'
      let typed = 0
      let edited = false
      let lastClose: string | null = null
      let closed = false
      let segmentEnded = false
      let segmentNumber = 0

      const apply = (event: DictationSpanEvent) => {
        const result = step(state, event, { value, caret, session: 'slot-a', marked })
        state = result.state
        edited ||= result.edited
        if (result.write) {
          value = result.write.value
          const next = result.write.caret
          if (typeof next === 'number') caret = { start: next, end: next }
          else if (next) caret = next
        }
        if (result.mark === 'set') marked = true
        if (result.mark === 'clear') marked = false
        expect(
          checkInvariants(state),
          `${sequence.join(' · ')} | event=${event.type}`,
        ).toEqual([])
      }

      apply({ type: 'start' })
      for (const action of sequence) {
        if (action === 'edit') {
          const token = `§${typed++}`
          value += token
          caret = { start: value.length, end: value.length }
          continue
        }
        if (action === 'extend') {
          speech = closed
            ? `delta${++segmentNumber}`
            : speech === 'alpha' ? 'alpha beta' : `${speech} gamma`
          closed = false
          apply(p([speech]))
        } else if (action === 'revise') {
          speech = closed
            ? `delta${++segmentNumber}`
            : speech.startsWith('alpha') ? speech.replace('alpha', 'alfa') : speech.replace('alfa', 'alpha')
          closed = false
          apply(p([speech]))
        } else if (action === 'segmentFinal') {
          segmentEnded = true
          apply(p([speech], 1))
        } else if (action === 'close') {
          lastClose = speech
          closed = true
          apply(f([speech], 1))
        } else {
          apply({ type: action })
          if (action === 'compositionEnd' && state.held && !state.held.final) apply({ type: 'replay' })
        }
      }

      for (let i = 0; i < typed; i++) expect(value).toContain(`§${i}`)
      if (lastClose && !state.disarmed && !segmentEnded) {
        expect(
          value.split(lastClose).length - 1,
          `${sequence.join(' · ')} | ${value} | shown=${state.shown}`,
        ).toBeLessThanOrEqual(1)
        if (!edited && !state.composing && !state.pending) expect(value).toContain(lastClose)
      }
      if (sequence.at(-1) === 'esc') {
        expect(state.disarmed).toBe(true)
        expect(state.owned).toBeNull()
        expect(state.taken).toBeNull()
        expect(state.pending).toBeNull()
        expect(state.held).toBeNull()
      }
    }

    const visit = (prefix: EnumeratedAction[], remaining: number) => {
      runSequence(prefix)
      if (!remaining) return
      for (const action of actions) visit([...prefix, action], remaining - 1)
    }
    visit([], 5)
  })
})
