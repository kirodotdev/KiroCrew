/** The "Where you left off" row: what it shows from the session summary when a
 *  person returns to a chat, which summaries and opens it leaves out, what a
 *  failed read shows, its Dismiss, and when it goes for the visit. */
import { Provider } from 'react-redux'
import { QueryClientProvider, useQuery } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ChatMessage } from '../../types'
import type { SessionIntent, SessionSummary } from '../../types/sessionSummary'

const api = vi.hoisted(() => ({ sessionSummary: vi.fn() }))
vi.mock('../../api/client', async importActual => {
  const actual = await importActual<typeof import('../../api/client')>()
  return { ...actual, api }
})

import WhereYouLeftOffRow from './WhereYouLeftOffRow'
import { AWAY_MS, DISMISSED_KEY_PREFIX, loadLeftAt } from './whereYouLeftOff'
import { newQueryClient } from '../../api/queryClient'
import { store } from '../../store'
import { appendMessage, replaceMessages, setActiveSlot } from '../../store/chatSlice'

const SLOT = 'chat-left-off'
const KEY = ['session-summary', SLOT]
const NOW = Date.parse('2026-12-08T10:00:00Z')
const MINUTE = 60_000
/** The fixture summary's write time, in epoch seconds: well before NOW. */
const GENERATED = 1765000000
const RECAP = 'Where you left off: Fix the login redirect. The redirect test passes'
const SAVE_REFUSED = 'Not saved: the browser\'s storage is full. Free some space and try again.'
const FAILED = 'Could not load where you left off.'

function intent(title: string, turn: number, state: SessionIntent['state'] = 'in-progress'): SessionIntent {
  return {
    title, initial_intent: '', progress: ['The redirect test passes'], next_steps: [], ranges: [[1, turn]],
    status: state === 'dropped' ? 'abandoned' : 'active', verified: null, state, last_touched_turn: turn, origin_turn: null,
  }
}

function summary(over: Partial<SessionSummary> = {}): SessionSummary {
  return {
    enabled: true, stale: false, constraints: [], generated_at: GENERATED, user_turns: 9, last_activity: null,
    intents: [intent('Draft the release notes', 2), intent('Fix the login redirect', 6), intent('Rename the repo', 9, 'dropped')],
    ...over,
  }
}

function row(role: string, ts: string, content: string): ChatMessage {
  return { role, ts, content, cls: '' }
}

/** Reads the same cache entry with no fetch of its own. It renders in the same
 *  notification as the row, so once it shows the data the row has drawn it too. */
function SummaryRead() {
  const { data, isError } = useQuery<SessionSummary>({ queryKey: KEY, queryFn: () => api.sessionSummary(SLOT), enabled: false })
  return (
    <>
      {data && <span data-testid="summary-read" data-stale={String(data.stale)} />}
      {isError && <span data-testid="summary-error" />}
    </>
  )
}

function mount({ busy = false, cached }: { busy?: boolean; cached?: SessionSummary } = {}) {
  // The dashboard's own caching policy (staleTime Infinity), so a cached entry behaves as in the app.
  const qc = newQueryClient()
  if (cached) qc.setQueryData(KEY, cached)
  const ui = (isBusy: boolean) => (
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <WhereYouLeftOffRow slot={SLOT} busy={isBusy} />
        <SummaryRead />
      </QueryClientProvider>
    </Provider>
  )
  const view = render(ui(busy))
  return { setBusy: (isBusy: boolean) => view.rerender(ui(isBusy)), leave: () => view.unmount() }
}

/** One visit that ends the way a switch to another chat ends it: the row unmounts. */
async function visitAndLeave() {
  const visit = mount()
  await screen.findByTestId('summary-read')
  visit.leave()
}

/** Reopens the chat at `at` and waits for that open's own read. */
async function reopenAt(at: number) {
  vi.setSystemTime(at)
  mount()
  await screen.findByTestId('summary-read')
}

const rowText = () => screen.queryByTestId('where-you-left-off')?.textContent ?? null

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  // The previous test's unmount stamped its leave; every case starts with no visit on record.
  localStorage.clear()
  api.sessionSummary.mockReset()
  store.dispatch(setActiveSlot(SLOT))
  store.dispatch(replaceMessages([
    row('user', '2026-12-08T09:00:00Z', 'Fix the login redirect'),
    row('assistant', '2026-12-08T09:04:00Z', 'Fixed, and the redirect test passes.'),
  ]))
})

afterEach(() => {
  vi.useRealTimers()
})

describe('WhereYouLeftOffRow', () => {
  it('shows the newest live intent and what is true now, under the label, with Dismiss after it', async () => {
    api.sessionSummary.mockResolvedValue(summary())
    mount()
    const card = await screen.findByTestId('notice-card')
    expect(rowText()).toBe(`${RECAP} Dismiss`)
    expect(card.getAttribute('data-tone')).toBe('info')
    expect(screen.getByRole('button', { name: 'Dismiss' })).toBeTruthy()
    expect(api.sessionSummary).toHaveBeenCalledWith(SLOT)
  })

  it.each([
    ['summaries are off', summary({ enabled: false })],
    ['the summary is behind the transcript', summary({ stale: true })],
    ['every intent was dropped', summary({ intents: [intent('Rename the repo', 9, 'dropped')] })],
    ['there is no summary yet', summary({ intents: [], generated_at: null })],
  ])('draws nothing when %s', async (_case, body) => {
    api.sessionSummary.mockResolvedValue(body)
    mount()
    await screen.findByTestId('summary-read')
    expect(rowText()).toBeNull()
    expect(screen.queryByTestId('where-you-left-off-failed')).toBeNull()
  })

  it('goes for the rest of the visit once the chat gets busy', async () => {
    api.sessionSummary.mockResolvedValue(summary())
    const { setBusy } = mount()
    await screen.findByTestId('where-you-left-off')
    setBusy(true)
    expect(rowText()).toBeNull()
    setBusy(false)
    expect(rowText()).toBeNull()
  })

  it('goes once a new row lands, and stays while older rows load above', async () => {
    api.sessionSummary.mockResolvedValue(summary())
    mount()
    await screen.findByTestId('where-you-left-off')
    act(() => {
      store.dispatch(replaceMessages([row('user', '2026-12-08T08:00:00Z', 'Earlier ask'), ...store.getState().chat.messages]))
    })
    expect(rowText()).not.toBeNull()
    act(() => { store.dispatch(appendMessage(row('assistant', '2026-12-08T10:00:00Z', 'A scheduled check ran.'))) })
    expect(rowText()).toBeNull()
  })

  it('shows nothing, and reads nothing, for a chat that is busy when it opens', () => {
    api.sessionSummary.mockResolvedValue(summary())
    const { setBusy } = mount({ busy: true })
    expect(rowText()).toBeNull()
    setBusy(false)
    expect(rowText()).toBeNull()
    expect(api.sessionSummary).not.toHaveBeenCalled()
  })

  it('shows from the open\'s own read when a copy is already cached', async () => {
    api.sessionSummary.mockResolvedValue(summary())
    mount({ cached: summary() })
    await screen.findByTestId('where-you-left-off')
    expect(api.sessionSummary).toHaveBeenCalledTimes(1)
  })

  it('waits for its own read instead of a summary cached before the chat opened', async () => {
    // The cached copy is fresh; this open's own read says the transcript has moved on.
    api.sessionSummary.mockResolvedValue(summary({ stale: true }))
    mount({ cached: summary() })
    expect(rowText()).toBeNull()
    await waitFor(() => expect(screen.getByTestId('summary-read').dataset.stale).toBe('true'))
    expect(rowText()).toBeNull()
    expect(api.sessionSummary).toHaveBeenCalledTimes(1)
  })

  it('shows the failed notice with its hand-off, never the cached recap, when a return\'s read fails', async () => {
    // A failed read keeps the copy cached before the open, which can be stale by now.
    api.sessionSummary.mockRejectedValue(new Error('read failed'))
    mount({ cached: summary() })
    await screen.findByTestId('summary-error')
    const failed = await screen.findByTestId('where-you-left-off-failed')
    expect(failed.textContent).toContain(FAILED)
    expect(within(failed).getByText('Ask the agent')).toBeTruthy()
    expect(rowText()).toBeNull()
    expect(screen.queryByText(RECAP, { exact: false })).toBeNull()
  })

  it('shows no failed notice when the cached copy says summaries are off', async () => {
    api.sessionSummary.mockRejectedValue(new Error('read failed'))
    mount({ cached: summary({ enabled: false }) })
    await screen.findByTestId('summary-error')
    expect(screen.queryByTestId('where-you-left-off-failed')).toBeNull()
    expect(rowText()).toBeNull()
  })

  it('removes the failed notice for the rest of the visit once the chat gets busy', async () => {
    api.sessionSummary.mockRejectedValue(new Error('read failed'))
    const { setBusy } = mount()
    await screen.findByTestId('where-you-left-off-failed')
    setBusy(true)
    expect(screen.queryByTestId('where-you-left-off-failed')).toBeNull()
    setBusy(false)
    expect(screen.queryByTestId('where-you-left-off-failed')).toBeNull()
  })
})

describe('WhereYouLeftOffRow on a reopen', () => {
  it('shows nothing when the chat left the screen moments ago', async () => {
    api.sessionSummary.mockResolvedValue(summary())
    await visitAndLeave()
    await reopenAt(NOW + 5_000)
    expect(rowText()).toBeNull()
  })

  it('shows no failed notice either when that quick reopen\'s read fails', async () => {
    api.sessionSummary.mockResolvedValue(summary())
    await visitAndLeave()
    vi.setSystemTime(NOW + 5_000)
    api.sessionSummary.mockRejectedValue(new Error('read failed'))
    mount()
    await screen.findByTestId('summary-error')
    expect(screen.queryByTestId('where-you-left-off-failed')).toBeNull()
    expect(rowText()).toBeNull()
  })

  it('shows the failed notice when the read fails after 30 minutes away', async () => {
    api.sessionSummary.mockResolvedValue(summary())
    await visitAndLeave()
    vi.setSystemTime(NOW + AWAY_MS)
    api.sessionSummary.mockRejectedValue(new Error('read failed'))
    mount()
    expect((await screen.findByTestId('where-you-left-off-failed')).textContent).toContain(FAILED)
  })

  it.each([
    ['29 minutes', false, 29 * MINUTE],
    ['30 minutes', true, AWAY_MS],
  ])('after %s off screen, shows the row: %s', async (_case, shows, away) => {
    api.sessionSummary.mockResolvedValue(summary())
    await visitAndLeave()
    await reopenAt(NOW + away)
    expect(rowText() !== null).toBe(shows)
  })

  it('shows a summary written after the chat left the screen, however soon the reopen', async () => {
    api.sessionSummary.mockResolvedValue(summary())
    await visitAndLeave()
    api.sessionSummary.mockResolvedValue(summary({ generated_at: (NOW + MINUTE) / 1000 }))
    await reopenAt(NOW + 2 * MINUTE)
    expect(rowText()).toBe(`${RECAP} Dismiss`)
  })

  it('counts the page hiding as leaving, which a reload or a closed tab does without an unmount', async () => {
    api.sessionSummary.mockResolvedValue(summary())
    mount()
    await screen.findByTestId('where-you-left-off')
    vi.setSystemTime(NOW + 40 * MINUTE)
    const hidden = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    document.dispatchEvent(new Event('visibilitychange'))
    hidden.mockRestore()
    expect(loadLeftAt(SLOT)).toBe(NOW + 40 * MINUTE)
  })
})

describe('WhereYouLeftOffRow Dismiss', () => {
  /** Opens the chat, dismisses its row, and leaves. */
  async function dismissAndLeave() {
    api.sessionSummary.mockResolvedValue(summary())
    const visit = mount()
    fireEvent.click(await screen.findByRole('button', { name: 'Dismiss' }))
    expect(rowText()).toBeNull()
    visit.leave()
  }

  it('hides the row, and a later return to the same summary stays hidden', async () => {
    await dismissAndLeave()
    await reopenAt(NOW + 2 * 60 * MINUTE)
    expect(rowText()).toBeNull()
  })

  it('shows the row again once a newer summary exists', async () => {
    await dismissAndLeave()
    api.sessionSummary.mockResolvedValue(summary({ generated_at: GENERATED + 1 }))
    await reopenAt(NOW + 2 * 60 * MINUTE)
    expect(rowText()).toBe(`${RECAP} Dismiss`)
  })

  it('keeps the row and says why when the browser refuses to save the dismissal', async () => {
    api.sessionSummary.mockResolvedValue(summary())
    mount()
    const dismiss = await screen.findByRole('button', { name: 'Dismiss' })
    const realSet = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, k, v) {
      if (k.startsWith(DISMISSED_KEY_PREFIX)) throw new DOMException('full', 'QuotaExceededError')
      return realSet.call(this, k, v)
    })
    fireEvent.click(dismiss)
    refuse.mockRestore()
    expect(rowText()).toContain(RECAP)
    expect(screen.getByText(SAVE_REFUSED)).toBeTruthy()
  })
})
