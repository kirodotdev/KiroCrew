/**
 * The App SDK's `SessionChanges` reaches only what the hosting app declares,
 * and its `DiffView` needs nothing.
 *
 * An external app's list and diff are backed by its scoped transport. The
 * list's read and the diff's read are sibling paths, so each is declared on its
 * own: an undeclared one is a refusal with no request, and declaring one never
 * admits the other. A builtin page keeps the dashboard's client, and a surface
 * with no app identity fails closed.
 *
 * The list and diff sit behind the SDK wrapper's lazy `import()`, so the first
 * thing they draw waits on that chunk (LAZY).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'

const mockApi = vi.hoisted(() => ({
  sessionFiles: vi.fn(),
  sessionFileDiff: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))
// The diff renderer draws each side's text; its own highlighting is not under test.
vi.mock('../pierre', () => ({
  PierreFilePair: ({ oldFile, newFile }: { oldFile: { contents: string } | null; newFile: { contents: string } | null }) => (
    <div data-testid="pierre-pair">
      <span data-testid="pierre-old">{oldFile?.contents ?? ''}</span>
      <span data-testid="pierre-new">{newFile?.contents ?? ''}</span>
    </div>
  ),
}))

// The dashboard's own diff of a chat's edit; its paging is pinned in PagedFileDiff.test.tsx.
// While `paged.noSnapshot` is set it answers as a chat edit with no whole sides
// on record: it draws the caller's recorded view around a stand-in notice.
const paged = vi.hoisted(() => ({ noSnapshot: false }))
vi.mock('../components/largeDiff/PagedFileDiff', () => ({
  default: (p: { path: string; slot?: string; initialBase?: string; change?: string; recorded?: (notice: ReactNode) => ReactNode }) => (
    <div data-testid="paged-diff" data-path={p.path} data-slot={p.slot ?? ''} data-base={p.initialBase ?? ''} data-change={p.change ?? ''}>
      {paged.noSnapshot && p.recorded ? p.recorded(<div data-testid="paged-notice" />) : null}
    </div>
  ),
}))

import { AppApiProvider, DiffView, SessionChanges, type AppApi } from '../app-sdk/index'
import { AppScopedApiProvider, apiPathAllowed } from '../app-sdk/scopedApi'
import { AppIdentityProvider } from '../app-sdk/identity'
import { SESSION_CHANGES_PATHS, scopedSessionFilesClient } from '../app-sdk/SessionChanges'
import { consumeChatHandoff, installSoftNavigate } from '../utils/errorReport'

const SLOT = 'dashboard:chat-7-1787502679'
const DIR = '/home/u/proj'
const FILE = `${DIR}/src/app.ts`

// The wait for the lazy chunk to load and commit (docs/testing.md).
const LAZY = { timeout: 5000 }

const listing = {
  files: [{ path: FILE, ts: '2026-11-20T12:00:00Z', exists: true }],
  truncated: false,
}
const pair = { path: FILE, available: true, before: 'const a = 1\n', after: 'const a = 2\n' }

let fetchMock: ReturnType<typeof vi.fn>
let diffBody: unknown
let appSeq = 0

function pathOf(call: unknown[]): string {
  return new URL(String(call[0]), 'http://localhost').pathname
}

beforeEach(() => {
  for (const fn of Object.values(mockApi)) fn.mockReset()
  mockApi.sessionFiles.mockResolvedValue(listing)
  mockApi.sessionFileDiff.mockResolvedValue(pair)
  diffBody = pair
  paged.noSnapshot = false
  fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const path = new URL(String(input), 'http://localhost').pathname
    const body = path === SESSION_CHANGES_PATHS.sessionFiles ? listing
      : path === SESSION_CHANGES_PATHS.sessionFileDiff ? diffBody
        : {}
    return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
  })
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function externalApp(allowedApiPaths: string[], children: ReactNode) {
  // One app id per mount: an external app's query client is held per id.
  appSeq += 1
  return (
    <AppApiProvider appName={`changes-app-${appSeq}`} allowedApiPaths={allowedApiPaths} navigateFn={() => {}}>
      {children}
    </AppApiProvider>
  )
}

const changes = <SessionChanges slotKey={SLOT} projectDir={DIR} />

/** Clicks a refusal's hand-off and returns the draft it staged for the new chat. */
function draftOf(refusal: HTMLElement): string | null {
  installSoftNavigate(() => {})
  try {
    fireEvent.click(within(refusal).getByRole('button', { name: 'Ask the agent to explain this' }))
  } finally {
    installSoftNavigate(null)
  }
  return consumeChatHandoff()
}

async function showChanges() {
  const row = await screen.findByTestId('session-file-row', undefined, LAZY)
  fireEvent.click(within(row).getByTestId('session-file-diff'))
}

describe('scopedSessionFilesClient', () => {
  it('sends the queries the dashboard client sends', async () => {
    const api = { get: vi.fn(async () => ({})) } as unknown as AppApi & { get: ReturnType<typeof vi.fn> }
    const c = scopedSessionFilesClient(api)
    await c.sessionFiles(SLOT)
    await c.sessionFileDiff(SLOT, '/a b/c&d.ts')
    expect(api.get.mock.calls).toEqual([
      [`/api/project/session-files?slot=${encodeURIComponent(SLOT)}`],
      [`/api/project/session-file-diff?slot=${encodeURIComponent(SLOT)}&path=${encodeURIComponent('/a b/c&d.ts')}`],
    ])
  })

  it('needs each read declared on its own: neither path covers the other', () => {
    const { sessionFiles, sessionFileDiff } = SESSION_CHANGES_PATHS
    expect(apiPathAllowed([sessionFiles], sessionFileDiff)).toBe(false)
    expect(apiPathAllowed([sessionFileDiff], sessionFiles)).toBe(false)
    expect(apiPathAllowed(['/api/project/session-file'], sessionFileDiff)).toBe(false)
    expect(apiPathAllowed(['/api/project/*'], sessionFiles)).toBe(true)
    expect(apiPathAllowed(['/api/project/*'], sessionFileDiff)).toBe(true)
  })
})

describe('the App SDK SessionChanges', () => {
  it('refuses an external app that does not declare the list, and sends nothing', async () => {
    // The diff's path, or a neighbour, is not the list's read.
    render(externalApp(['/api/apps/changes-app', SESSION_CHANGES_PATHS.sessionFileDiff, '/api/project/tree'], changes))
    const listRefusal = await screen.findByTestId('app-session-changes-not-declared')
    expect(listRefusal).toHaveTextContent(SESSION_CHANGES_PATHS.sessionFiles)
    // What the app can't show, then who can turn it on, then the path.
    expect(listRefusal).toHaveTextContent(`This app can't show this chat's changes. Only its developer can turn this on. Developer: add ${SESSION_CHANGES_PATHS.sessionFiles} to the app's permissions.`)
    // The hand-off says what the agent does, not a second person to fix it.
    expect(within(listRefusal).getByRole('button', { name: 'Ask the agent to explain this' })).toBeInTheDocument()
    expect(screen.queryByTestId('session-file-row')).toBeNull()
    expect(fetchMock).not.toHaveBeenCalled()
    expect(mockApi.sessionFiles).not.toHaveBeenCalled()
  })

  it('fails closed with no app identity and no SDK provider', async () => {
    const client = new QueryClient()
    render(<QueryClientProvider client={client}>{changes}</QueryClientProvider>)
    expect(await screen.findByTestId('app-session-changes-not-declared')).toBeInTheDocument()
    expect(fetchMock).not.toHaveBeenCalled()
    expect(mockApi.sessionFiles).not.toHaveBeenCalled()
  })

  it('fails closed with no app identity even under a scoped provider that declares both reads', async () => {
    const client = new QueryClient()
    render(
      <QueryClientProvider client={client}>
        <AppScopedApiProvider appName="scoped-no-identity" allowedApiPaths={[SESSION_CHANGES_PATHS.sessionFiles, SESSION_CHANGES_PATHS.sessionFileDiff]} navigateFn={() => {}}>
          {changes}
        </AppScopedApiProvider>
      </QueryClientProvider>,
    )
    expect(await screen.findByTestId('app-session-changes-not-declared')).toBeInTheDocument()
    expect(fetchMock).not.toHaveBeenCalled()
    expect(mockApi.sessionFiles).not.toHaveBeenCalled()
  })

  it('shows the list with only its read declared, and refuses the diff without asking for it', async () => {
    render(externalApp([SESSION_CHANGES_PATHS.sessionFiles], changes))
    await showChanges()
    const diffRefusal = await screen.findByTestId('app-session-changes-diff-not-declared')
    expect(diffRefusal).toHaveTextContent(SESSION_CHANGES_PATHS.sessionFileDiff)
    // Said as the one file's changes, the row's "Show changes": the list of
    // changes beside it does show. Then who can turn it on, then the path.
    expect(diffRefusal).toHaveTextContent(`This app can't show this file's changes. Only its developer can turn this on. Developer: add ${SESSION_CHANGES_PATHS.sessionFileDiff} to the app's permissions.`)
    expect(within(diffRefusal).getByRole('button', { name: 'Ask the agent to explain this' })).toBeInTheDocument()
    expect(screen.queryByTestId('pierre-pair')).toBeNull()
    const paths = fetchMock.mock.calls.map(pathOf)
    expect(paths).toContain(SESSION_CHANGES_PATHS.sessionFiles)
    expect(paths).not.toContain(SESSION_CHANGES_PATHS.sessionFileDiff)
    expect(Object.values(mockApi).every(fn => fn.mock.calls.length === 0)).toBe(true)
  })

  it('both refusals hand off a request to explain them, and put the hand-off under the message on a phone', async () => {
    const list = render(externalApp([], changes))
    const listRefusal = await screen.findByTestId('app-session-changes-not-declared')
    const listDraft = draftOf(listRefusal)
    list.unmount()
    render(externalApp([SESSION_CHANGES_PATHS.sessionFiles], changes))
    await showChanges()
    const diffRefusal = await screen.findByTestId('app-session-changes-diff-not-declared')
    for (const [refusal, draft, path] of [
      [listRefusal, listDraft, SESSION_CHANGES_PATHS.sessionFiles],
      [diffRefusal, draftOf(diffRefusal), SESSION_CHANGES_PATHS.sessionFileDiff],
    ] as const) {
      // The label says "explain", so the draft asks for that, not the error
      // hand-off's fix: only the app's developer can change this.
      expect(draft).toMatch(/^Explain this message an app showed me/)
      expect(draft).toContain(`Developer: add ${path} to the app's permissions.`)
      expect(draft).not.toMatch(/Diagnose the root cause/)
      // actionPlacement="below-on-phone": the longer label wraps under the message.
      expect(refusal.className).toContain('sm:flex-nowrap')
    }
  })

  it('shows the picked file\'s recorded change once both reads are declared, through the app transport', async () => {
    render(externalApp([SESSION_CHANGES_PATHS.sessionFiles, SESSION_CHANGES_PATHS.sessionFileDiff], changes))
    expect(await screen.findByTestId('app-session-changes-none', undefined, LAZY)).toBeInTheDocument()
    await showChanges()
    expect(await screen.findByTestId('pierre-old', undefined, LAZY)).toHaveTextContent('const a = 1')
    expect(screen.getByTestId('pierre-new')).toHaveTextContent('const a = 2')
    const diffCall = fetchMock.mock.calls.find(call => pathOf(call) === SESSION_CHANGES_PATHS.sessionFileDiff)!
    const query = new URL(String(diffCall[0]), 'http://localhost').searchParams
    expect([query.get('slot'), query.get('path')]).toEqual([SLOT, FILE])
    expect(Object.values(mockApi).every(fn => fn.mock.calls.length === 0)).toBe(true)
  })

  it.each([
    ['snapshot: true', { path: FILE, available: false, snapshot: true, before: '', after: '', before_blob: 'b-old', after_blob: 'b-new' }],
    ['blob ids beside an empty pair', { path: FILE, available: true, before: '', after: '', before_blob: 'b-old', after_blob: 'b-new' }],
  ])('says the diff is unavailable for a change held as stored sides (%s), never an empty diff', async (_name, answer) => {
    diffBody = answer
    render(externalApp([SESSION_CHANGES_PATHS.sessionFiles, SESSION_CHANGES_PATHS.sessionFileDiff], changes))
    await showChanges()
    expect(await screen.findByTestId('app-session-changes-diff-unavailable', undefined, LAZY)).toBeInTheDocument()
    expect(screen.queryByTestId('pierre-pair')).toBeNull()
  })

  it('draws the excerpt windows a large edit keeps beside its stored sides', async () => {
    diffBody = {
      path: FILE, available: true, snapshot: true, before_blob: 'b-old', after_blob: 'b-new',
      before: '... (9000 lines not shown)\nconst a = 1', after: '... (9000 lines not shown)\nconst a = 2',
    }
    render(externalApp([SESSION_CHANGES_PATHS.sessionFiles, SESSION_CHANGES_PATHS.sessionFileDiff], changes))
    await showChanges()
    expect(await screen.findByTestId('pierre-new', undefined, LAZY)).toHaveTextContent('const a = 2')
    expect(screen.queryByTestId('app-session-changes-diff-unavailable')).toBeNull()
  })

  it('says so when the record holds no whole pair', async () => {
    diffBody = { path: FILE, available: false, before: '', after: '' }
    render(externalApp([SESSION_CHANGES_PATHS.sessionFiles, SESSION_CHANGES_PATHS.sessionFileDiff], changes))
    await showChanges()
    expect(await screen.findByTestId('app-session-changes-diff-unavailable')).toBeInTheDocument()
    expect(screen.queryByTestId('pierre-pair')).toBeNull()
  })

  it('keeps the dashboard client for a builtin page, and shows the whole edit against the chat\'s snapshot', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <AppIdentityProvider appId="issue-radar" origin="builtin">{changes}</AppIdentityProvider>
      </QueryClientProvider>,
    )
    await showChanges()
    const paged = await screen.findByTestId('paged-diff', undefined, LAZY)
    expect([paged.dataset.path, paged.dataset.slot, paged.dataset.base]).toEqual([FILE, SLOT, 'snapshot'])
    // The edit's time keys the summary, so a newer edit never reuses this one's.
    expect(paged.dataset.change).toBe('2026-11-20T12:00:00Z')
    expect(mockApi.sessionFiles).toHaveBeenCalledWith(SLOT)
    expect(mockApi.sessionFileDiff).not.toHaveBeenCalled()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('draws a builtin page\'s recorded pair when the snapshot base has no whole sides, else its notice', async () => {
    paged.noSnapshot = true
    mockApi.sessionFileDiff.mockResolvedValue({
      path: FILE, available: true, before: '... (9000 lines not shown)\nconst a = 1\n', after: '... (9000 lines not shown)\nconst a = 2\n',
    })
    const builtin = () => {
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      return render(
        <QueryClientProvider client={client}>
          <AppIdentityProvider appId="issue-radar" origin="builtin">{changes}</AppIdentityProvider>
        </QueryClientProvider>,
      )
    }
    const first = builtin()
    await showChanges()
    expect(await screen.findByTestId('pierre-new', undefined, LAZY)).toHaveTextContent('const a = 2')
    expect(mockApi.sessionFileDiff).toHaveBeenCalledWith(SLOT, FILE)
    expect(screen.queryByTestId('paged-notice')).toBeNull()
    first.unmount()
    // No pair on record either: the paged view's own notice, not the app's empty state.
    mockApi.sessionFileDiff.mockResolvedValue({ path: FILE, available: false, before: '', after: '' })
    builtin()
    await showChanges()
    expect(await screen.findByTestId('paged-notice', undefined, LAZY)).toBeInTheDocument()
    expect(screen.queryByTestId('app-session-changes-diff-unavailable')).toBeNull()
    expect(fetchMock).not.toHaveBeenCalled()
  })
})

describe('the App SDK DiffView', () => {
  it('renders both texts with no app identity and sends nothing', async () => {
    render(<DiffView filePath="src/app.ts" original="old text" modified="new text" />)
    expect(await screen.findByTestId('pierre-old', undefined, LAZY)).toHaveTextContent('old text')
    expect(screen.getByTestId('pierre-new')).toHaveTextContent('new text')
    expect(screen.getByText('src/app.ts')).toBeInTheDocument()
    await waitFor(() => expect(fetchMock).not.toHaveBeenCalled())
    expect(mockApi.sessionFileDiff).not.toHaveBeenCalled()
  })
})
