// An expanded finding's detail catches up with what the run changed.
//
// The dashboard's query client never marks a read stale on its own
// (`staleTime: Infinity`) and nothing pushes app data, so a detail read once stays on
// screen until the page reloads unless its query asks to be re-read. The run changes a
// finding's pull request, gate and history while the row is closed or the tab is
// hidden; the detail must show that when the row is opened again or the tab is shown.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider, focusManager } from '@tanstack/react-query'

import { i18nT } from '../../i18n/t'
import FindingDetail, { FINDING_DETAIL_STALE_MS, type FindingDetailData } from './FindingDetail'

const FP = 'fp-1'
const URL_PATH = `/api/apps/auto-improvement/findings/${encodeURIComponent(FP)}`
const PAST_STALE = FINDING_DETAIL_STALE_MS + 1
const STILL_FRESH = FINDING_DETAIL_STALE_MS - 1

/** The dashboard's own default: a read is never stale on its own. */
function hostClient() {
  return new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
}

function mount(client: QueryClient) {
  return render(
    <QueryClientProvider client={client}>
      <FindingDetail fp={FP} />
    </QueryClientProvider>,
  )
}

const QUEUED: FindingDetailData = {
  fp: FP,
  kind: 'bug',
  target: 'src/x.py',
  status: 'queued',
  note: '',
  pr: 'QUEUED:local',
  history: [{ status: 'seen', ts: 1 }],
}
const OPENED: FindingDetailData = {
  ...QUEUED,
  status: 'kept',
  pr: 'https://code.example.test/pr/42',
  history: [
    { status: 'seen', ts: 1 },
    { status: 'queued', ts: 2 },
    { status: 'kept', ts: 3 },
  ],
}

/** Answer the first read with the queued finding and every later read with the opened one. */
function stubReplies(first: FindingDetailData, later: FindingDetailData) {
  let reads = 0
  const fetchMock = vi.fn((url: string) => {
    if (url !== URL_PATH) return Promise.reject(new Error(`unexpected url ${url}`))
    const finding = reads++ === 0 ? first : later
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ finding }) })
  })
  vi.stubGlobal('fetch', fetchMock as unknown as typeof fetch)
  return fetchMock
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
})

afterEach(() => {
  focusManager.setFocused(undefined)
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('FindingDetail after the run changed the finding', () => {
  it('shows the pull request the run opened while the row was closed, when it is opened again', async () => {
    stubReplies(QUEUED, OPENED)
    const client = hostClient()
    const first = mount(client)
    expect(await screen.findByText(i18nT('autoImprovement.queuedOnly'))).toBeTruthy()
    expect(screen.queryByText(OPENED.pr!)).toBeNull()
    first.unmount()

    vi.setSystemTime(Date.now() + PAST_STALE)
    mount(client)

    expect(await screen.findByText(OPENED.pr!)).toBeTruthy()
  })

  it('shows the pull request the run opened while the tab was hidden, when the tab is shown again', async () => {
    stubReplies(QUEUED, OPENED)
    mount(hostClient())
    expect(await screen.findByText(i18nT('autoImprovement.queuedOnly'))).toBeTruthy()

    vi.setSystemTime(Date.now() + PAST_STALE)
    await act(async () => {
      focusManager.setFocused(false)
      focusManager.setFocused(true)
    })

    expect(await screen.findByText(OPENED.pr!)).toBeTruthy()
  })

  it('does not read a detail again when the row is reopened inside the window', async () => {
    const fetchMock = stubReplies(QUEUED, OPENED)
    const client = hostClient()
    const first = mount(client)
    expect(await screen.findByText(i18nT('autoImprovement.queuedOnly'))).toBeTruthy()
    const reads = fetchMock.mock.calls.length
    first.unmount()

    vi.setSystemTime(Date.now() + STILL_FRESH)
    mount(client)

    expect(await screen.findByText(i18nT('autoImprovement.queuedOnly'))).toBeTruthy()
    expect(fetchMock.mock.calls.length).toBe(reads)
  })
})
