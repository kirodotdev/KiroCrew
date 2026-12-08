/**
 * The welcome screen's "Continue a previous chat?" suggestions answer Escape
 * through the Escape stack (issue #25202). They used to close from a document
 * bubble listener, which ran after the stack's document capture listener: with
 * a lower layer on the stack (an optimize in flight in the composer), one
 * Escape went to that layer and the suggestions stayed. Now they are the top
 * layer, so one Escape dismisses only them, and the next reaches the layer below.
 * A press meant for an open menu or for another text field is left to it.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, fireEvent, render } from '@testing-library/react'
import { useRef } from 'react'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { useWelcomeState } from '../pages/chat/page/welcomeState'
import type { SessionInfo } from '../types'

const HISTORY = [{ key: 's1', title: 'Deploy notes' }] as unknown as SessionInfo[]
const KNOWLEDGE = { results: [], loading: false, pendingKnowledge: null } as never

type Api = { query?: (t: string) => void; shown?: boolean }

/** The composer's optimize-in-flight layer, registered first, as it is when
 *  the user starts an optimize and then types. */
function Below({ log }: { log: string[] }) {
  useEscapeLayer(true, () => { log.push('composer'); return 'take' }, ESCAPE_PRIORITY.composer)
  return null
}

function Welcome({ log, api }: { log: string[]; api: Api }) {
  const sendingRef = useRef(false)
  const w = useWelcomeState({
    messages: [], slotRunning: false, slotLoading: false, sendingRef,
    knowledgeFetch: KNOWLEDGE, pendingQuestion: null as never, history: HISTORY,
  })
  api.query = w.updateHistoryQuery
  api.shown = w.showHistorySuggestions
  return (
    <>
      <textarea aria-label="composer" data-composer-input="" />
      {/* Another field with its own Escape, as the Folder panel's file search has. */}
      <input aria-label="file search" onKeyDown={e => { if (e.key === 'Escape') log.push('search') }} />
      <div role="menu" aria-label="row menu"><button type="button" role="menuitem">Open</button></div>
    </>
  )
}

function showSuggestions(log: string[], { below = false } = {}) {
  vi.useFakeTimers()
  const api: Api = {}
  const utils = render(<>{below && <Below log={log} />}<Welcome log={log} api={api} /></>)
  act(() => { api.query!('deploy') })
  act(() => { vi.advanceTimersByTime(300) })
  expect(api.shown).toBe(true)
  return { api, ...utils }
}

describe('welcome history suggestions on the Escape stack', () => {
  afterEach(() => { vi.useRealTimers() })

  it('one Escape dismisses only the suggestions, the next reaches the layer below', () => {
    const log: string[] = []
    const { api, getByLabelText } = showSuggestions(log, { below: true })
    const composer = getByLabelText('composer')
    act(() => { fireEvent.keyDown(composer, { key: 'Escape' }) })
    expect(api.shown).toBe(false)
    expect(log).toEqual([])

    act(() => { fireEvent.keyDown(composer, { key: 'Escape' }) })
    expect(log).toEqual(['composer'])
  })

  it('leaves an Escape that ends IME composition alone', () => {
    const log: string[] = []
    const { api, getByLabelText } = showSuggestions(log, { below: true })
    act(() => { fireEvent.keyDown(getByLabelText('composer'), { key: 'Escape', isComposing: true }) })
    expect(api.shown).toBe(true)
    expect(log).toEqual([])
  })

  it('leaves an Escape in another text field to that field', () => {
    const log: string[] = []
    const { api, getByLabelText } = showSuggestions(log)
    act(() => { fireEvent.keyDown(getByLabelText('file search'), { key: 'Escape' }) })
    expect(log).toEqual(['search'])
    expect(api.shown).toBe(true)
  })

  it('leaves an Escape inside an open menu to the menu', () => {
    const log: string[] = []
    const { api, getByRole } = showSuggestions(log, { below: true })
    act(() => { fireEvent.keyDown(getByRole('menuitem'), { key: 'Escape' }) })
    expect(api.shown).toBe(true)
    expect(log).toEqual([])
  })
})
