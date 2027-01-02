/**
 * Coverage suite for `ArtifactPanel` — the side-panel Artifacts tab.
 *
 * The one existing sibling (`ArtifactPanel.copyIcon.test.tsx`) never mounts the
 * panel at all: it exercises `SelectionToolbar` in isolation. So everything the
 * panel itself owns was cold — the seed-vs-live artifact precedence, the
 * hydrating / load-failed branches, the three body kinds, the comments toggle,
 * the submit-to-chat bar, the Escape handling, and the whole fullscreen portal
 * (focus seeding, Tab trap, body-scroll lock). Each is pinned here.
 *
 * Kiro Crew convention: automocked api client + `renderWithProviders` on a real
 * route so `useNavigate` runs for real against a sibling route.
 *
 * Three harness substitutions, all deliberate:
 *  1. `ArtifactBody*` are replaced with markers. The real native body is a
 *     lazily-imported Monaco instance and the real iframe body navigates a blob
 *     page — neither belongs in a test of the panel's own wiring. The markers
 *     echo back the props the panel chose (kind, slug, flush) so the branch that
 *     selected them is still asserted.
 *  2. `SelectionToolbar` is replaced with plain buttons that invoke each action.
 *     A real toolbar needs a live DOM text selection with layout, which happy-dom
 *     does not produce, so the panel's selection actions are otherwise
 *     unreachable.
 *  3. `useFileArtifactComments` is replaced with a stateful stub. The real hook
 *     owns its own query + mutation graph (covered by its own suites); here it
 *     only has to hand back a controllable comment list and a working sidebar
 *     toggle, and to record the arguments the panel passes it.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, fireEvent, waitFor, within, act, render } from '@testing-library/react'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { Routes, Route } from 'react-router-dom'
import { createRef, type CSSProperties, type Ref } from 'react'
import ArtifactPanel, { type ArtifactPanelHandle } from '../components/ArtifactPanel'
import { renderWithProviders } from './helpers'
import { api } from '../api/client'
import { copyToClipboard } from '../utils/clipboard'
import { IS_MAC } from '../hooks/useKeyboardShortcuts'
import type { Artifact, ArtifactComment } from '../types'

// happy-dom has no layout, so the submit chord's hit test of its list is
// stubbed: on screen, unless a test draws something over the list.
vi.mock('../hooks/paneVisibility', async importOriginal => ({ ...(await importOriginal<typeof import('../hooks/paneVisibility')>()), elementOnScreen: vi.fn(() => true) }))

const SLUG = 'ops-widget'
const NAME = 'Ops Widget'
const SEED_CONTENT = 'seeded body text'
const LIVE_CONTENT = 'live body text'
const SELECTED_TEXT = 'a selected phrase'
/** The submit-reset guard window in the component, in ms. */
const SUBMIT_GUARD_MS = 400
/** Mirrors the focus-trap selector the fullscreen overlay queries with. */
const FOCUSABLE_SELECTOR = 'button:not([disabled]),textarea,input,a[href],select,[tabindex]:not([tabindex="-1"])'

vi.mock('../api/client')
vi.mock('../utils/clipboard', () => ({ copyToClipboard: vi.fn() }))

/** Arguments the panel hands each comment layer; asserted per instance. */
interface LayerArgs {
  slug: string | null
  usesIframe?: boolean
  sidebarDefaultOpen?: boolean
  sidebarClassName?: string
  sidebarStyle?: CSSProperties
  confirmDiscardDraft?: () => Promise<boolean>
  submitSentIds?: ReadonlySet<string>
}
const layerArgs: LayerArgs[] = []
/** Which layer's composer received each submit (`stacked` / `full`), with the text. */
const composerSubmits: Array<{ which: string; comment: string; text: string }> = []
let stubComments: ArtifactComment[] = []
/** The in-iframe selection the stub layers hand the toolbar, when a test sets one. */
let stubIframeSelection: { text: string; x: number; y: number } | null = null
/** Whether the stub layers report an open comment draft. */
let stubHasDraft = false
/** Whether the stub layers report the comment box open at all. */
let stubComposerOpen = false
const draftSlotClears: string[] = []
const threadCloses: string[] = []
/** How many times the panel ran a layer's draft guard (each run is one close/exit request). */
let guardCalls = 0
/** Whether each stub layer's sidebar reports unsent text, and the discards it was told of. */
const stubSidebarDraft: Record<string, boolean> = { stacked: false, full: false }
const sidebarDiscards: string[] = []

// A stateful stand-in: real `sidebarOpen` state (so the toggle is exercised for
// real) over a comment list the test controls. The two instances are told apart
// by `sidebarClassName` — only the non-fullscreen layer is given the stacked
// sizing — so each renders a distinguishable marker.
vi.mock('../components/FileArtifactComments', async () => {
  const { useState } = await import('react')
  const { pendingSubmitComments } = await import('../lib/commentFilter')
  function useFileArtifactComments(args: LayerArgs) {
    layerArgs.push(args)
    const [sidebarOpen, setSidebarOpen] = useState(args.sidebarDefaultOpen ?? true)
    const which = args.sidebarClassName ? 'stacked' : 'full'
    // A full-screen step asks about the host's own unsent text (`other`) in
    // the same prompt, as the real hook does.
    const guard = async (proceed: () => void, other?: { unsaved: () => boolean; discard: () => void }) => {
      guardCalls += 1
      if (stubHasDraft || other?.unsaved()) {
        if (!(await args.confirmDiscardDraft?.())) return
        if (stubHasDraft) draftSlotClears.push(which)
        other?.discard()
      }
      proceed()
    }
    // The close also asks about the host's own unsent text (`other`) in the
    // same prompt, as the real hook does.
    const closeGuard = async (proceed: () => void, other?: { unsaved: () => boolean; discard: () => void }) => {
      guardCalls += 1
      if (stubHasDraft || other?.unsaved()) {
        if (!(await args.confirmDiscardDraft?.())) return
        if (stubHasDraft) draftSlotClears.push(which)
        other?.discard()
      }
      proceed()
    }
    return {
      overlay: null,
      popovers: <div data-testid={`popovers-${which}`} />,
      sidebar: <div data-testid={`sidebar-${which}`} />,
      selectionComposer: { onSubmit: (comment: string, text: string) => { composerSubmits.push({ which, comment, text }) } },
      isComposerOpen: () => stubComposerOpen,
      // The layer's own guard, as the real hook shapes it: ask through the
      // host's prompt only while a draft is open; a confirmed discard clears
      // that layer's slot. The close variant does the same over every stored
      // draft, which the stub reports through the same flag.
      guardCommentDraft: guard,
      sidebarDraft: {
        unsaved: () => stubSidebarDraft[which],
        discard: () => { stubSidebarDraft[which] = false; sidebarDiscards.push(which) },
      },
      guardCommentClose: closeGuard,
      hasUnsavedDraft: () => stubHasDraft,
      discardDrafts: () => { draftSlotClears.push(`${which}:all`) },
      iframeSelection: stubIframeSelection,
      toggleSidebar: () => setSidebarOpen((v: boolean) => !v),
      sidebarOpen,
      commentCount: stubComments.length,
      comments: stubComments,
      // The real hook's batch rule, so the panel's count runs it for real.
      pendingSubmit: args.submitSentIds ? pendingSubmitComments(stubComments, args.submitSentIds) : [],
      activeCommentId: null,
      scrollNonce: 0,
      unreadRootIds: new Set<string>(),
      activateComment: () => {},
      closeThread: () => { threadCloses.push(which) },
      onIframeSelect: () => {},
      onIframeOpenThread: () => {},
      iframeScrollTarget: null,
    }
  }
  return { useFileArtifactComments }
})

const makeRect = () => document.createElement('div').getBoundingClientRect()

interface StubAction {
  id: string
  label: string
  onClick: (text: string, rect: DOMRect) => void
}
interface StubComposer {
  onSubmit: (comment: string, text: string) => void
}
// The stub exposes what the panel wires into the toolbar: the host actions,
// the layer's composer (a submit button drives it), and the bridge selection
// it is handed as `externalSelection`.
const toolbarContainers: React.RefObject<HTMLElement>[] = []
vi.mock('../components/SelectionToolbar', () => ({
  default: ({ actions, composer, externalSelection, containerRef, escapePriority }: { actions: StubAction[]; composer?: StubComposer; externalSelection?: { text: string } | null; containerRef: React.RefObject<HTMLElement>; escapePriority?: number }) => {
    toolbarContainers.push(containerRef)
    return (
    <div data-testid="selection-toolbar" data-external-selection={externalSelection?.text ?? ''} data-has-composer={String(!!composer)} data-escape-priority={escapePriority ?? ''}>
      {composer && (
        <button type="button" aria-label="composer submit" onClick={() => composer.onSubmit('a note', SELECTED_TEXT)}>submit</button>
      )}
      {actions.map((a) => (
        <span key={a.id}>
          <button type="button" aria-label={`selection ${a.id}`} onClick={() => a.onClick(SELECTED_TEXT, makeRect())}>
            {a.label}
          </button>
          <button type="button" aria-label={`selection ${a.id} blank`} onClick={() => a.onClick('', makeRect())}>
            {`${a.label} blank`}
          </button>
        </span>
      ))}
    </div>
    )
  },
}))

vi.mock('../components/ArtifactBody', () => ({
  ArtifactBodyNative: ({ kind, content, flush, onChange }: {
    kind: Artifact['kind']
    content: string
    flush?: boolean
    onChange: (v: string) => void
  }) => (
    <div data-testid="body-native" data-kind={kind} data-flush={String(!!flush)}>
      <span data-testid="body-native-content">{content}</span>
      <button type="button" onClick={() => onChange('edited')}>attempt body edit</button>
    </div>
  ),
  ArtifactBodyIframe: ({ artifact, slug, shown }: { artifact: Artifact; slug: string; shown?: boolean }) => (
    <div data-testid="body-iframe" data-kind={artifact.kind} data-slug={slug} data-shown={String(shown)} />
  ),
  ArtifactBodyImage: ({ artifact, slug }: { artifact: Artifact; slug: string }) => (
    <div data-testid="body-image" data-kind={artifact.kind} data-slug={slug} />
  ),
}))

const mkArtifact = (overrides: Partial<Artifact> = {}): Artifact => ({
  slug: SLUG,
  name: NAME,
  kind: 'markdown',
  source: 'chat',
  description: 'Panel fixture',
  tags: [],
  version: 3,
  created_at: '2026-06-01T00:00:00Z',
  updated_at: '2026-06-01T01:00:00Z',
  content: LIVE_CONTENT,
  ...overrides,
})

const mkComment = (overrides: Partial<ArtifactComment> = {}): ArtifactComment => ({
  id: 'c1',
  author: 'zezhen',
  is_agent: false,
  body: 'tighten this heading',
  thread_id: 'c1',
  status: 'open',
  scope: 'private',
  origin: 'local',
  sync_state: 'local_only',
  created_at: '2026-06-01T02:00:00Z',
  updated_at: '2026-06-01T02:00:00Z',
  ...overrides,
})

interface PanelOverrides {
  kind?: Artifact['kind']
  content?: string
  onSubmitComments?: (message: string) => void | boolean | Promise<void | boolean>
  embedded?: boolean
  connected?: boolean
  connecting?: boolean
  active?: boolean
  ref?: Ref<ArtifactPanelHandle>
}

function renderPanel({ kind = 'markdown', content = SEED_CONTENT, onSubmitComments, embedded, connected, connecting, active, ref }: PanelOverrides = {}) {
  const onClose = vi.fn()
  const utils = renderWithProviders(
    <Routes>
      <Route
        path="/"
        element={
          <ArtifactPanel
            ref={ref}
            slug={SLUG}
            kind={kind}
            content={content}
            onClose={onClose}
            onSubmitComments={onSubmitComments}
            embedded={embedded}
            connected={connected}
            connecting={connecting}
            active={active}
          />
        }
      />
      <Route path="/artifacts/:slug" element={<div>full artifact page</div>} />
    </Routes>,
  )
  return { onClose, ...utils }
}

/** Enter fullscreen and hand back the portal dialog. */
async function enterFullscreen() {
  fireEvent.click(screen.getByRole('button', { name: 'Full screen' }))
  return await screen.findByRole('dialog')
}

describe('ArtifactPanel', () => {
  beforeEach(() => {
    // The submit guard schedules a 400ms reset; a real timer would fire after
    // teardown and throw as an unhandled error. `shouldAdvanceTime` keeps the
    // clock moving so findBy*/waitFor behave as they do with real timers.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.clearAllMocks()
    // Sent-to-chat tracking persists per artifact in localStorage; every test
    // reuses SLUG, so a submit in one test must not mark comments sent for the next.
    localStorage.clear()
    layerArgs.length = 0
    composerSubmits.length = 0
    stubComments = []
    stubIframeSelection = null
    stubHasDraft = false
    stubComposerOpen = false
    draftSlotClears.length = 0
    threadCloses.length = 0
    guardCalls = 0
    stubSidebarDraft.stacked = false
    stubSidebarDraft.full = false
    sidebarDiscards.length = 0
    vi.mocked(api.artifact).mockResolvedValue(mkArtifact())
    // The provider tree's own boot query rides along on the automocked client;
    // resolving it keeps React Query's "data cannot be undefined" out of stderr.
    vi.mocked(api.themeBoot).mockResolvedValue({} as Awaited<ReturnType<typeof api.themeBoot>>)
  })

  afterEach(() => {
    vi.clearAllTimers()
    vi.useRealTimers()
  })

  describe('body selection', () => {
    it('renders the live artifact once loaded, flushed against the panel padding', async () => {
      renderPanel()
      expect(await screen.findByText(NAME)).toBeInTheDocument()
      const body = screen.getByTestId('body-native')
      expect(body.getAttribute('data-kind')).toBe('markdown')
      // Non-fullscreen drops the body's card chrome so a markdown artifact
      // matches a markdown FILE in the same panel.
      expect(body.getAttribute('data-flush')).toBe('true')
      // The name switches in the urgent render; the body reads a deferred value
      // (useDeferredValue in ArtifactPanel), so the live text lands one render later.
      await waitFor(() => expect(screen.getByTestId('body-native-content').textContent).toBe(LIVE_CONTENT))
    })

    it('keeps the body read-only — the change handler is a no-op', async () => {
      renderPanel()
      await screen.findByText(NAME)
      // The body shows the live text one deferred render after the name (see above).
      await waitFor(() => expect(screen.getByTestId('body-native-content').textContent).toBe(LIVE_CONTENT))
      fireEvent.click(screen.getByRole('button', { name: 'attempt body edit' }))
      // No writer is wired up, so the content is unchanged and nothing throws.
      expect(screen.getByTestId('body-native-content').textContent).toBe(LIVE_CONTENT)
      expect(api.artifact).toHaveBeenCalledWith(SLUG)
    })

    it('renders the seeded kind and content until the live query resolves', () => {
      vi.mocked(api.artifact).mockReturnValue(new Promise<Artifact>(() => {}))
      renderPanel({ kind: 'text' })
      // Seed renders synchronously; the slug stands in for the not-yet-known name.
      expect(screen.getByText(SLUG)).toBeInTheDocument()
      expect(screen.getByTestId('body-native').getAttribute('data-kind')).toBe('text')
      expect(screen.getByTestId('body-native-content').textContent).toBe(SEED_CONTENT)
    })

    it('shows the hydrating state only when there is no seed content', () => {
      vi.mocked(api.artifact).mockReturnValue(new Promise<Artifact>(() => {}))
      renderPanel({ content: '' })
      expect(screen.getByText('Loading artifact…')).toBeInTheDocument()
      expect(screen.queryByTestId('body-native')).toBeNull()
    })

    it('shows the load-failure message when the fetch rejects with no seed', async () => {
      vi.mocked(api.artifact).mockRejectedValue(new Error('artifact gone'))
      renderPanel({ content: '' })
      expect(await screen.findByText(/Couldn’t load this artifact/)).toBeInTheDocument()
      expect(screen.queryByTestId('body-native')).toBeNull()
    })

    it('renders the image body for an image artifact', async () => {
      vi.mocked(api.artifact).mockResolvedValue(mkArtifact({ kind: 'image', content: '' }))
      renderPanel({ kind: 'image', content: '' })
      const body = await screen.findByTestId('body-image')
      expect(body.getAttribute('data-slug')).toBe(SLUG)
      expect(body.getAttribute('data-kind')).toBe('image')
    })

    it('gives a json body a Copy-only toolbar and no composer, since no anchor resolver can map its selections', async () => {
      // The artifact page allows anchored comments on markdown and text only and
      // the panel draws the same line — but on a pointer device the Copy row
      // the panel shipped before the composer stays.
      vi.mocked(api.artifact).mockResolvedValue(mkArtifact({ kind: 'json', content: '{"a":1}' }))
      renderPanel({ kind: 'json', content: '{"a":1}' })
      await screen.findByTestId('body-native')
      const toolbar = screen.getByTestId('selection-toolbar')
      expect(toolbar.getAttribute('data-has-composer')).toBe('false')
      fireEvent.click(screen.getByRole('button', { name: 'selection copy' }))
      expect(copyToClipboard).toHaveBeenCalledWith(SELECTED_TEXT)
      expect(screen.queryByRole('button', { name: 'composer submit' })).toBeNull()
    })

    describe('on a touch device', () => {
      // The platform draws its own handles and Copy callout around a touch
      // selection, so a copy-only row floated there would take their taps.
      beforeEach(() => {
        vi.spyOn(window, 'matchMedia').mockImplementation((query: string) => ({
          matches: query === '(pointer: coarse)' || query === '(hover: none)',
          media: query, onchange: null,
          addListener: () => {}, removeListener: () => {},
          addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => false,
        }) as MediaQueryList)
      })
      afterEach(() => { vi.mocked(window.matchMedia).mockRestore() })

      it('mounts no copy-only toolbar over a json body, inline or fullscreen', async () => {
        vi.mocked(api.artifact).mockResolvedValue(mkArtifact({ kind: 'json', content: '{"a":1}' }))
        renderPanel({ kind: 'json', content: '{"a":1}' })
        await screen.findByTestId('body-native')
        expect(screen.queryByTestId('selection-toolbar')).toBeNull()
        const dialog = await enterFullscreen()
        expect(within(dialog).getAllByTestId('body-native').length).toBeGreaterThan(0)
        expect(screen.queryByTestId('selection-toolbar')).toBeNull()
      })

      it('keeps the comment toolbar on a markdown body', async () => {
        renderPanel()
        await screen.findByTestId('body-native')
        expect(screen.getByTestId('selection-toolbar').getAttribute('data-has-composer')).toBe('true')
      })
    })

    it('renders the iframe body for a widget and keeps the toolbar for bridge selections', async () => {
      vi.mocked(api.artifact).mockResolvedValue(mkArtifact({ kind: 'widget' }))
      stubIframeSelection = { text: 'from the frame', x: 20, y: 40 }
      toolbarContainers.length = 0
      renderPanel({ kind: 'widget' })
      const body = await screen.findByTestId('body-iframe')
      expect(body.getAttribute('data-slug')).toBe(SLUG)
      // Text selection happens inside the frame and reaches the layer through
      // the bridge; the toolbar stays mounted and is handed that selection so
      // it can open the same composer the native body gets.
      expect(screen.getByTestId('selection-toolbar').getAttribute('data-external-selection')).toBe('from the frame')
      // Both comment layers are told the body is an iframe.
      expect(layerArgs.every((a) => a.usesIframe === true)).toBe(true)
      // The preview ref is never attached on the iframe branch, so the toolbar
      // gets the scroll box instead: the box's placement clamps to that
      // container's right edge, and an unattached ref would let a right-half
      // bridge selection open the box over the comments sidebar.
      const container = toolbarContainers.at(-1)?.current
      expect(container).not.toBeNull()
      expect(container).toContainElement(body)
    })
  })

  describe('comment layers', () => {
    it('gives the panel layer stacked sizing and a collapsed default', async () => {
      renderPanel()
      await screen.findByText(NAME)
      const stacked = layerArgs.find((a) => a.sidebarClassName)
      const full = layerArgs.find((a) => !a.sidebarClassName)
      expect(stacked?.sidebarDefaultOpen).toBe(false)
      expect(stacked?.sidebarClassName).toContain('rounded-xl')
      expect(stacked?.sidebarStyle).toEqual({ maxHeight: 280, minHeight: 0 })
      // The fullscreen layer keeps the full-page default (open, unsized).
      expect(full?.sidebarDefaultOpen).toBeUndefined()
      expect(full?.slug).toBe(SLUG)
    })

    it('toggles the comments sidebar and shows the count pill', async () => {
      stubComments = [mkComment(), mkComment({ id: 'c2', thread_id: 'c2' })]
      renderPanel()
      await screen.findByText(NAME)
      const toggle = screen.getByRole('button', { name: 'Show comments' })
      expect(toggle.textContent).toBe('2')
      expect(toggle.getAttribute('aria-pressed')).toBe('false')
      expect(screen.queryByTestId('sidebar-stacked')).toBeNull()

      fireEvent.click(toggle)
      expect(await screen.findByTestId('sidebar-stacked')).toBeInTheDocument()
      const opened = screen.getByRole('button', { name: 'Hide comments' })
      expect(opened.getAttribute('aria-pressed')).toBe('true')

      fireEvent.click(opened)
      await waitFor(() => expect(screen.queryByTestId('sidebar-stacked')).toBeNull())
    })

    it('omits the count pill when there are no comments', async () => {
      renderPanel()
      await screen.findByText(NAME)
      expect(screen.getByRole('button', { name: 'Show comments' }).textContent).toBe('')
    })

    it('wires the active layer\'s composer into the toolbar, with no Comment action', async () => {
      renderPanel()
      await screen.findByText(NAME)
      // Selecting text opens the composer directly; there is no button to find first.
      expect(screen.queryByRole('button', { name: 'selection comment' })).toBeNull()
      fireEvent.click(screen.getByRole('button', { name: 'composer submit' }))
      expect(composerSubmits).toEqual([{ which: 'stacked', comment: 'a note', text: SELECTED_TEXT }])
    })

    it('closes the panel thread only after full-screen entry proceeds', async () => {
      renderPanel()
      await screen.findByText(NAME)
      await enterFullscreen()
      expect(threadCloses).toEqual(['stacked'])
    })

    it('going full screen over a typed comment draft asks first; cancelling stays put', async () => {
      // Full screen unmounts the docked toolbar, and the draft with it.
      stubHasDraft = true
      renderPanel()
      await screen.findByText(NAME)
      fireEvent.click(screen.getByRole('button', { name: /full screen/i }))
      const dialog = await screen.findByRole('dialog')
      expect(within(dialog).getByText('Discard your unsaved comment?')).toBeInTheDocument()
      fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
      expect(screen.queryByRole('dialog', { name: /full screen artifact preview/i })).toBeNull()

      expect(draftSlotClears).toEqual([])
      expect(threadCloses).toEqual([])

      fireEvent.click(screen.getByRole('button', { name: /full screen/i }))
      const again = await screen.findByRole('dialog')
      fireEvent.click(within(again).getByRole('button', { name: 'Discard comment' }))
      await screen.findByRole('dialog', { name: /full screen artifact preview/i })
      // A confirmed discard drops the persisted copy of that passage's draft.
      expect(draftSlotClears).toEqual(['stacked'])
    })

    it('a host close through the handle asks before a typed draft, running beforePrompt only then', async () => {
      // The side panel's tab-strip × closes through this handle; its
      // beforePrompt brings a background tab forward before the prompt shows.
      stubHasDraft = true
      const ref = createRef<ArtifactPanelHandle>()
      const { onClose } = renderPanel({ ref })
      await screen.findByText(NAME)
      const beforePrompt = vi.fn()
      act(() => { ref.current!.requestClose({ beforePrompt }) })
      const dialog = await screen.findByRole('dialog')
      expect(within(dialog).getByText('Discard your unsaved comment?')).toBeInTheDocument()
      expect(beforePrompt).toHaveBeenCalledTimes(1)
      fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
      expect(onClose).not.toHaveBeenCalled()

      stubHasDraft = false
      const unasked = vi.fn()
      act(() => { ref.current!.requestClose({ beforePrompt: unasked }) })
      expect(onClose).toHaveBeenCalledTimes(1)
      expect(unasked).not.toHaveBeenCalled()
    })

    it('tells a batch-closing host about a comment draft, and discards it when told to', async () => {
      const ref = createRef<ArtifactPanelHandle>()
      renderPanel({ ref })
      await screen.findByText(NAME)
      expect(ref.current!.hasUnsavedComments()).toBe(false)
      stubHasDraft = true
      expect(ref.current!.hasUnsavedComments()).toBe(true)
      act(() => { ref.current!.discardComments() })
      expect(draftSlotClears).toEqual(['stacked:all'])
    })

    it('passes the toolbar no row actions — the composer alone (Add comment, Close) is the row', async () => {
      // A third control beside the box would break the two-per-row cap; copying
      // the selection is the composer's own Cmd/Ctrl+C.
      renderPanel()
      await screen.findByText(NAME)
      expect(screen.queryByRole('button', { name: 'selection copy' })).toBeNull()
      expect(screen.queryByRole('button', { name: /^selection / })).toBeNull()
    })
  })

  describe('header, footer and navigation', () => {
    it('copies the slug from the footer', async () => {
      renderPanel()
      await screen.findByText(NAME)
      fireEvent.click(screen.getByTitle('Click to copy slug'))
      expect(copyToClipboard).toHaveBeenCalledWith(SLUG)
    })

    it('navigates to the full artifact page', async () => {
      renderPanel()
      await screen.findByText(NAME)
      fireEvent.click(screen.getByRole('button', { name: 'Open full artifact page' }))
      expect(await screen.findByText('full artifact page')).toBeInTheDocument()
    })

    it('renders as an embedded tab body without a resize handle', async () => {
      renderPanel({ embedded: true })
      await screen.findByText(NAME)
      expect(screen.queryByRole('separator')).toBeNull()
    })
  })

  describe('escape handling', () => {
    it('closes the panel on Escape', async () => {
      const { onClose } = renderPanel()
      await screen.findByText(NAME)
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(onClose).toHaveBeenCalledTimes(1)
    })

    it('leaves Escape to an open comment box even when the box does not hold focus', async () => {
      // A touch or Shift+Arrow open leaves the caret elsewhere; the toolbar
      // closes its own box on Escape, and the panel must not close underneath.
      stubComposerOpen = true
      const { onClose } = renderPanel()
      await screen.findByText(NAME)
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(onClose).not.toHaveBeenCalled()
      expect(screen.queryByRole('dialog')).toBeNull()
      stubComposerOpen = false
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(onClose).toHaveBeenCalledTimes(1)
    })

    it('a held Escape that closed the comment box does not close the panel on its auto-repeats', async () => {
      stubComposerOpen = true
      const { onClose } = renderPanel()
      await screen.findByText(NAME)
      fireEvent.keyDown(document.body, { key: 'Escape' })
      // The toolbar closed the box on that first keydown; the key is still held.
      stubComposerOpen = false
      fireEvent.keyDown(document.body, { key: 'Escape', repeat: true })
      fireEvent.keyDown(document.body, { key: 'Escape', repeat: true })
      expect(onClose).not.toHaveBeenCalled()
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(onClose).toHaveBeenCalledTimes(1)
    })

    it('leaves Escape to an open discard prompt: only the prompt closes', async () => {
      // The panel's document listener runs before Modal's window listener, so
      // without the guard one Escape re-runs requestClose under the prompt.
      stubHasDraft = true
      const { onClose } = renderPanel()
      await screen.findByText(NAME)
      fireEvent.keyDown(document.body, { key: 'Escape' })
      await screen.findByText('Discard your unsaved comment?')
      expect(guardCalls).toBe(1)

      fireEvent.keyDown(document.body, { key: 'Escape' })
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
      expect(guardCalls).toBe(1)
      expect(onClose).not.toHaveBeenCalled()
      expect(draftSlotClears).toEqual([])
    })

    it('ignores keys other than Escape', async () => {
      const { onClose } = renderPanel()
      await screen.findByText(NAME)
      fireEvent.keyDown(document.body, { key: 'a' })
      expect(onClose).not.toHaveBeenCalled()
    })

    it('consumes the Escape it closes on, so no other page-wide listener also acts (#25202)', async () => {
      // Off the stack, the panel closed from document bubble without consuming
      // the press, so a card or popover answering on document bubble closed on
      // the same press.
      const other = vi.fn()
      document.addEventListener('keydown', other)
      try {
        const { onClose } = renderPanel()
        await screen.findByText(NAME)
        fireEvent.keyDown(document.body, { key: 'Escape' })
        expect(onClose).toHaveBeenCalledTimes(1)
        expect(other).not.toHaveBeenCalled()
      } finally {
        document.removeEventListener('keydown', other)
      }
    })

    it('lets a layer opened over it close first, then closes on the next Escape', async () => {
      const log: string[] = []
      function Flyout() {
        useEscapeLayer(true, () => { log.push('flyout') }, ESCAPE_PRIORITY.flyout)
        return null
      }
      const { onClose } = renderPanel()
      await screen.findByText(NAME)
      const flyout = render(<Flyout />)
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(log).toEqual(['flyout'])
      expect(onClose).not.toHaveBeenCalled()
      flyout.unmount()
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(onClose).toHaveBeenCalledTimes(1)
    })

    it('leaves a press from inside an open menu to the menu, unconsumed', async () => {
      // A Radix menu answers Escape on document capture and skips a
      // defaultPrevented press: the panel taking it would close the panel and
      // leave the menu open.
      const { onClose } = renderPanel()
      await screen.findByText(NAME)
      const menu = document.createElement('div')
      menu.setAttribute('role', 'menu')
      const item = document.createElement('button')
      menu.appendChild(item)
      document.body.appendChild(menu)
      try {
        expect(fireEvent.keyDown(item, { key: 'Escape' })).toBe(true)
        expect(onClose).not.toHaveBeenCalled()
      } finally {
        menu.remove()
      }
    })

    it('exits full screen ahead of a card or popover left open under it', async () => {
      // A lower-ranked layer that yields a press from inside the full-screen
      // dialog would otherwise stop the stack before the panel is asked.
      const log: string[] = []
      function Card() {
        useEscapeLayer(true, () => { log.push('card'); return 'yield' }, ESCAPE_PRIORITY.flyout)
        return null
      }
      const { onClose } = renderPanel()
      await screen.findByText(NAME)
      render(<Card />)
      const overlay = await enterFullscreen()
      fireEvent.keyDown(overlay.querySelector('button') ?? overlay, { key: 'Escape' })
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
      expect(log).toEqual([])
      expect(onClose).not.toHaveBeenCalled()
    })

    it('leaves a press from inside a dialog in front of it to that dialog', async () => {
      const { onClose } = renderPanel()
      await screen.findByText(NAME)
      const dialog = document.createElement('div')
      dialog.setAttribute('role', 'dialog')
      const button = document.createElement('button')
      dialog.appendChild(button)
      document.body.appendChild(dialog)
      try {
        fireEvent.keyDown(button, { key: 'Escape' })
        expect(onClose).not.toHaveBeenCalled()
      } finally {
        dialog.remove()
      }
    })

    it('leaves Escape to the field while the user is typing', async () => {
      const onSubmitComments = vi.fn()
      stubComments = [mkComment()]
      const { onClose } = renderPanel({ onSubmitComments })
      await screen.findByText(NAME)
      fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
      const field = await screen.findByLabelText('Overall instruction')
      fireEvent.keyDown(field, { key: 'Escape' })
      expect(onClose).not.toHaveBeenCalled()
    })

    it('leaves Escape to a contenteditable target', async () => {
      const { onClose } = renderPanel()
      await screen.findByText(NAME)
      const editable = document.createElement('div')
      // happy-dom does not derive isContentEditable from the attribute, so the
      // property is set directly — the component reads exactly that property.
      Object.defineProperty(editable, 'isContentEditable', { value: true })
      document.body.appendChild(editable)
      fireEvent.keyDown(editable, { key: 'Escape' })
      expect(onClose).not.toHaveBeenCalled()
      editable.remove()
    })
  })

  describe('fullscreen overlay', () => {
    it('locks body scroll while open and restores it on exit', async () => {
      renderPanel()
      await screen.findByText(NAME)
      const dialog = await enterFullscreen()
      expect(document.body.style.overflow).toBe('hidden')
      expect(within(dialog).getByText(NAME)).toBeInTheDocument()

      fireEvent.click(within(dialog).getByRole('button', { name: 'Exit full screen' }))
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
      expect(document.body.style.overflow).toBe('')
    })

    it('lets only the frame on top act', async () => {
      vi.mocked(api.artifact).mockResolvedValue(mkArtifact({ kind: 'widget' }))
      renderPanel({ kind: 'widget' })
      const embedded = await screen.findByTestId('body-iframe')
      expect(embedded).toHaveAttribute('data-shown', 'true')
      const dialog = await enterFullscreen()
      expect(embedded).toHaveAttribute('data-shown', 'false')
      expect(within(dialog).getByTestId('body-iframe')).toHaveAttribute('data-shown', 'true')
    })

    it('marks the frame of a hidden tab as not shown', async () => {
      vi.mocked(api.artifact).mockResolvedValue(mkArtifact({ kind: 'widget' }))
      renderPanel({ kind: 'widget', active: false })
      expect(await screen.findByTestId('body-iframe')).toHaveAttribute('data-shown', 'false')
    })

    // #24784: the native caption buttons of a frameless desktop window cover
    // the overlay's top-right corner, so the header drops below that band.
    it('drops the header below the caption band under a Windows host (#24784)', async () => {
      document.documentElement.classList.add('embedded-win-inset')
      try {
        renderPanel()
        await screen.findByText(NAME)
        await enterFullscreen()
        expect(screen.getByTestId('artifact-panel-fullscreen-header').style.marginTop).toBe('42px')
      } finally {
        document.documentElement.classList.remove('embedded-win-inset')
      }
    })

    it('leaves the header at the top in a plain browser tab', async () => {
      renderPanel()
      await screen.findByText(NAME)
      await enterFullscreen()
      expect(screen.getByTestId('artifact-panel-fullscreen-header').style.marginTop).toBe('')
    })

    it('keeps the body card chrome in fullscreen while the panel body stays flush', async () => {
      renderPanel()
      await screen.findByText(NAME)
      await enterFullscreen()
      const flushFlags = screen.getAllByTestId('body-native').map((b) => b.getAttribute('data-flush'))
      expect(flushFlags).toHaveLength(2)
      expect(flushFlags).toContain('true')
      expect(flushFlags).toContain('false')
    })

    it('opens the fullscreen comment sidebar by default and can collapse it', async () => {
      stubComments = [mkComment()]
      renderPanel()
      await screen.findByText(NAME)
      const dialog = await enterFullscreen()
      expect(screen.getByTestId('sidebar-full')).toBeInTheDocument()
      fireEvent.click(within(dialog).getByRole('button', { name: 'Hide comments' }))
      await waitFor(() => expect(screen.queryByTestId('sidebar-full')).toBeNull())
    })

    it('swaps the panel popovers for the fullscreen layer popovers', async () => {
      renderPanel()
      await screen.findByText(NAME)
      expect(screen.getByTestId('popovers-stacked')).toBeInTheDocument()
      await enterFullscreen()
      expect(screen.queryByTestId('popovers-stacked')).toBeNull()
      expect(screen.getByTestId('popovers-full')).toBeInTheDocument()
    })

    it('Exit full screen over a typed draft raises the prompt ABOVE the full-screen shell', async () => {
      // The shell is an opaque body portal at z-[9999]; a prompt on the plain
      // modal layer sits under it, unreachable, and the button looks dead.
      renderPanel()
      await screen.findByText(NAME)
      fireEvent.click(screen.getByRole('button', { name: /full screen/i }))
      await screen.findByRole('dialog', { name: /full screen artifact preview/i })
      stubHasDraft = true
      fireEvent.click(screen.getByRole('button', { name: /exit full screen/i }))
      const prompt = await screen.findByText('Discard your unsaved comment?')
      expect(prompt.closest('.fixed.inset-0.z-\\[10001\\]')).not.toBeNull()
      fireEvent.click(within(prompt.closest('[role="dialog"]') as HTMLElement).getByRole('button', { name: 'Discard comment' }))
      await waitFor(() => expect(screen.queryByRole('dialog', { name: /full screen artifact preview/i })).toBeNull())
      expect(draftSlotClears).toEqual(['full'])
    })

    it('Exit full screen asks about the full-screen sidebar\'s unsent text; Cancel keeps full screen', async () => {
      renderPanel()
      await screen.findByText(NAME)
      await enterFullscreen()
      stubSidebarDraft.full = true
      // The panel's sidebar stays mounted under the layer: not asked about.
      stubSidebarDraft.stacked = true
      fireEvent.click(screen.getByRole('button', { name: /exit full screen/i }))
      const prompt = await screen.findByText('Discard your unsaved comment?')
      fireEvent.click(within(prompt.closest('[role="dialog"]') as HTMLElement).getByRole('button', { name: 'Cancel' }))
      await waitFor(() => expect(screen.queryByText('Discard your unsaved comment?')).toBeNull())
      expect(screen.getByRole('dialog', { name: /full screen artifact preview/i })).toBeInTheDocument()
      expect(sidebarDiscards).toEqual([])

      fireEvent.click(screen.getByRole('button', { name: /exit full screen/i }))
      const again = await screen.findByText('Discard your unsaved comment?')
      fireEvent.click(within(again.closest('[role="dialog"]') as HTMLElement).getByRole('button', { name: 'Discard comment' }))
      await waitFor(() => expect(screen.queryByRole('dialog', { name: /full screen artifact preview/i })).toBeNull())
      expect(sidebarDiscards).toEqual(['full'])
      expect(draftSlotClears).toEqual([])
    })

    it('marks Full screen as a guarded press, so an open thread card waits for its prompt', async () => {
      // The thread card closes on any outside press except one carrying this
      // attribute; entering asks about its reply through the panel's guard.
      renderPanel()
      await screen.findByText(NAME)
      expect(screen.getByRole('button', { name: 'Full screen' })).toHaveAttribute('data-guarded-close')
    })

    it('entering full screen does not ask about the panel sidebar, which stays mounted', async () => {
      renderPanel()
      await screen.findByText(NAME)
      stubSidebarDraft.stacked = true
      await enterFullscreen()
      expect(screen.queryByText('Discard your unsaved comment?')).toBeNull()
      expect(sidebarDiscards).toEqual([])
    })

    it('Escape on the discard prompt in full screen closes only the prompt', async () => {
      const { onClose } = renderPanel()
      await screen.findByText(NAME)
      await enterFullscreen()
      // Entering ran the guard once (no draft yet); count only the Escapes.
      guardCalls = 0
      stubHasDraft = true
      fireEvent.keyDown(document.body, { key: 'Escape' })
      await screen.findByText('Discard your unsaved comment?')
      expect(guardCalls).toBe(1)

      fireEvent.keyDown(document.body, { key: 'Escape' })
      await waitFor(() => expect(screen.queryByText('Discard your unsaved comment?')).toBeNull())
      expect(guardCalls).toBe(1)
      expect(screen.getByRole('dialog', { name: /full screen artifact preview/i })).toBeInTheDocument()
      expect(onClose).not.toHaveBeenCalled()
    })

    it('a held Escape that closed the comment box does not exit full screen on its auto-repeats', async () => {
      renderPanel()
      await screen.findByText(NAME)
      await enterFullscreen()
      stubComposerOpen = true
      fireEvent.keyDown(document.body, { key: 'Escape' })
      stubComposerOpen = false
      fireEvent.keyDown(document.body, { key: 'Escape', repeat: true })
      await act(async () => {})
      expect(screen.getByRole('dialog', { name: /full screen artifact preview/i })).toBeInTheDocument()
    })

    it('exits fullscreen on Escape before closing the panel', async () => {
      const { onClose } = renderPanel()
      await screen.findByText(NAME)
      await enterFullscreen()
      fireEvent.keyDown(document.body, { key: 'Escape' })
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
      expect(onClose).not.toHaveBeenCalled()

      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(onClose).toHaveBeenCalledTimes(1)
    })

    it('hands an Escape from outside an open annotation box to the full-screen toolbar, ahead of a card left under the overlay', async () => {
      // The toolbar's layer rides the Escape stack (#25202) under the panel's
      // full-screen dialog rank: the panel must pass it the press, not end
      // dispatch with a yield, or the box can no longer be closed by Escape.
      const log: string[] = []
      function Probe({ name, priority }: { name: string; priority: number }) {
        useEscapeLayer(true, () => { log.push(name) }, priority)
        return null
      }
      const { onClose } = renderPanel()
      await screen.findByText(NAME)
      const dialog = await enterFullscreen()
      const fsToolbar = within(dialog).queryByTestId('selection-toolbar') ?? screen.getAllByTestId('selection-toolbar').at(-1)!
      const toolbarPriority = Number(fsToolbar.getAttribute('data-escape-priority'))
      expect(toolbarPriority).toBe(ESCAPE_PRIORITY.dialog - 1)
      render(<Probe name="card" priority={ESCAPE_PRIORITY.flyout} />)
      render(<Probe name="toolbar" priority={toolbarPriority} />)
      stubComposerOpen = true
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(log).toEqual(['toolbar'])
      expect(screen.getByRole('dialog', { name: /full screen artifact preview/i })).toBeInTheDocument()
      expect(onClose).not.toHaveBeenCalled()
    })

    it('seeds focus on the first control when the overlay mounts', async () => {
      renderPanel()
      await screen.findByText(NAME)
      const dialog = await enterFullscreen()
      const focusable = dialog.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)
      expect(document.activeElement).toBe(focusable[0])
    })

    it('traps Tab focus inside the overlay in both directions', async () => {
      renderPanel()
      await screen.findByText(NAME)
      const dialog = await enterFullscreen()
      // Same selector the overlay's own trap uses — a narrower one (buttons
      // only) would miss the tabbable footer row and pick the wrong "last".
      const focusable = Array.from(dialog.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR))
      const first = focusable[0]
      const last = focusable[focusable.length - 1]
      expect(focusable.length).toBeGreaterThan(1)

      last.focus()
      fireEvent.keyDown(dialog, { key: 'Tab' })
      expect(document.activeElement).toBe(first)

      first.focus()
      fireEvent.keyDown(dialog, { key: 'Tab', shiftKey: true })
      expect(document.activeElement).toBe(last)

      // Mid-list Tab is left to the browser, and a non-Tab key is ignored.
      focusable[1].focus()
      fireEvent.keyDown(dialog, { key: 'Tab' })
      expect(document.activeElement).toBe(focusable[1])
      fireEvent.keyDown(dialog, { key: 'Enter' })
      expect(document.activeElement).toBe(focusable[1])
    })

    it('declines a boundary Tab that belongs to an IME composition', async () => {
      // On WebKit the keydown that commits a candidate arrives AFTER
      // compositionend with `isComposing` already false — unguarded, the trap
      // would yank focus and abort the composition (issue class of the shared
      // hook's own guard).
      renderPanel()
      await screen.findByText(NAME)
      const dialog = await enterFullscreen()
      const focusable = Array.from(dialog.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR))
      const first = focusable[0]
      const last = focusable[focusable.length - 1]

      last.focus()
      fireEvent.compositionStart(last)
      fireEvent.compositionEnd(last)
      fireEvent.keyDown(dialog, { key: 'Tab' })
      expect(document.activeElement).toBe(last)
      expect(document.activeElement).not.toBe(first)
    })

    it('navigates to the full artifact page from the overlay header', async () => {
      renderPanel()
      await screen.findByText(NAME)
      const dialog = await enterFullscreen()
      fireEvent.click(within(dialog).getByRole('button', { name: 'Open full artifact page' }))
      expect(await screen.findByText('full artifact page')).toBeInTheDocument()
    })

    it('copies the slug from the overlay footer', async () => {
      renderPanel()
      await screen.findByText(NAME)
      const dialog = await enterFullscreen()
      fireEvent.click(within(dialog).getByTitle('Click to copy slug'))
      expect(copyToClipboard).toHaveBeenCalledWith(SLUG)
    })
  })

  describe('submit to chat', () => {
    it('hides the submit bar when no submit channel is supplied', async () => {
      stubComments = [mkComment()]
      renderPanel()
      await screen.findByText(NAME)
      expect(screen.queryByRole('button', { name: 'Submit' })).toBeNull()
    })

    it('a tab close asks before it drops a typed overall instruction, and a discard clears it', async () => {
      const ref = createRef<ArtifactPanelHandle>()
      stubComments = [mkComment()]
      const { onClose } = renderPanel({ ref, onSubmitComments: vi.fn() })
      await screen.findByText(NAME)
      fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
      fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'keep it short' } })
      expect(ref.current!.hasUnsavedComments()).toBe(true)
      act(() => { ref.current!.requestClose() })
      const dialog = await screen.findByRole('dialog')
      expect(within(dialog).getByText('Discard your unsaved comment?')).toBeInTheDocument()
      fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
      expect(onClose).not.toHaveBeenCalled()
      expect(screen.getByLabelText('Overall instruction')).toHaveValue('keep it short')

      act(() => { ref.current!.requestClose() })
      fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Discard comment' }))
      await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
      // The close is asked for before the panel has drawn its cleared draft.
      await waitFor(() => expect(screen.queryByLabelText('Overall instruction')).toBeNull())
      expect(ref.current!.hasUnsavedComments()).toBe(false)
    })

    it('a batch close discards a typed overall instruction when told to', async () => {
      const ref = createRef<ArtifactPanelHandle>()
      stubComments = [mkComment()]
      renderPanel({ ref, onSubmitComments: vi.fn() })
      await screen.findByText(NAME)
      fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
      fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'keep it short' } })
      expect(ref.current!.hasUnsavedComments()).toBe(true)
      act(() => { ref.current!.discardComments() })
      expect(screen.queryByLabelText('Overall instruction')).toBeNull()
      expect(ref.current!.hasUnsavedComments()).toBe(false)
    })

    it('hands no sent-id set to the comment layers without a submit channel', async () => {
      // No Submit bar means nothing for a row marker to answer to.
      stubComments = [mkComment()]
      renderPanel()
      await screen.findByText(NAME)
      expect(layerArgs.length).toBeGreaterThan(0)
      expect(layerArgs.every(a => a.submitSentIds === undefined)).toBe(true)
    })

    it('hands both comment layers the sent-id set the count is filtered by', async () => {
      // The layers mark rows from this set, so after a submit it must carry the
      // batch: a row still marked after its comment went would contradict the bar.
      const onSubmitComments = vi.fn()
      stubComments = [mkComment()]
      renderPanel({ onSubmitComments })
      await screen.findByText(NAME)
      const latest = () => layerArgs.slice(-2)
      expect(latest().map(a => a.sidebarClassName ? 'stacked' : 'full').sort()).toEqual(['full', 'stacked'])
      expect(latest().every(a => a.submitSentIds instanceof Set && a.submitSentIds.size === 0)).toBe(true)
      fireEvent.click(screen.getByRole('button', { name: 'Submit' }))
      await waitFor(() => expect(latest().every(a => a.submitSentIds?.has(mkComment().id))).toBe(true))
    })

    const submitChord = (target: Element = document.body) => fireEvent.keyDown(target, { key: 'Enter', code: 'Enter', ...(IS_MAC ? { metaKey: true } : { ctrlKey: true }) })

    it('sends the batch on the submit chord, from outside the panel', async () => {
      const onSubmitComments = vi.fn()
      stubComments = [mkComment()]
      renderPanel({ onSubmitComments })
      await screen.findByText(NAME)
      await act(async () => { submitChord() })
      expect(onSubmitComments).toHaveBeenCalledTimes(1)
      expect(onSubmitComments.mock.calls[0][0]).toContain('tighten this heading')
    })

    it('a background artifact tab does not answer the submit chord', async () => {
      const onSubmitComments = vi.fn()
      stubComments = [mkComment()]
      renderPanel({ onSubmitComments, active: false })
      await screen.findByText(NAME)
      submitChord()
      expect(onSubmitComments).not.toHaveBeenCalled()
    })

    it('in full screen the submit chord sends the batch once, from the full-screen bar', async () => {
      const onSubmitComments = vi.fn()
      stubComments = [mkComment()]
      renderPanel({ onSubmitComments })
      await screen.findByText(NAME)
      const dialog = await enterFullscreen()
      expect(screen.getAllByRole('button', { name: 'Submit' })).toHaveLength(2)
      await act(async () => { submitChord(dialog) })
      expect(onSubmitComments).toHaveBeenCalledTimes(1)
    })

    it('an empty full-screen comment box sends once without the covered bar instruction', async () => {
      const onSubmitComments = vi.fn()
      stubComments = [mkComment()]
      renderPanel({ onSubmitComments })
      await screen.findByText(NAME)
      fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
      fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'inline-only instruction' } })
      const inlineSubmit = screen.getByRole('button', { name: 'Submit' })
      const dialog = await enterFullscreen()
      // Before the send: a send in flight takes the key off every bar.
      expect(inlineSubmit).not.toHaveAttribute('aria-keyshortcuts')
      const box = document.createElement('textarea')
      box.setAttribute('data-comment-box', '')
      dialog.appendChild(box)
      box.focus()
      await act(async () => { submitChord(box) })
      expect(onSubmitComments).toHaveBeenCalledTimes(1)
      expect(onSubmitComments.mock.calls[0][0]).toContain('tighten this heading')
      expect(onSubmitComments.mock.calls[0][0]).not.toContain('inline-only instruction')
    })

    it('hides the submit bar when every comment is agent-authored', async () => {
      stubComments = [mkComment({ id: 'a1', thread_id: 'a1', is_agent: true, author: 'kiro' })]
      renderPanel({ onSubmitComments: vi.fn() })
      await screen.findByText(NAME)
      expect(screen.queryByRole('button', { name: 'Submit' })).toBeNull()
    })

    it('never submits a comment an app wrote, and hides the bar when only those are open', async () => {
      const onSubmitComments = vi.fn()
      stubComments = [mkComment({ id: 'p1', thread_id: 'p1', author: 'app', body: 'from the app', from_app: true })]
      const { unmount } = renderPanel({ onSubmitComments })
      await screen.findByText(NAME)
      expect(screen.queryByRole('button', { name: 'Submit' })).toBeNull()
      unmount()
      stubComments = [mkComment(), mkComment({ id: 'p1', thread_id: 'p1', author: 'app', body: 'from the app', from_app: true })]
      renderPanel({ onSubmitComments })
      await screen.findByText(NAME)
      expect(screen.getByText('1 comment to send to this chat')).toBeInTheDocument()
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Submit' })) })
      const message = onSubmitComments.mock.calls[0][0] as string
      expect(message).toContain('tighten this heading')
      expect(message).not.toContain('from the app')
      expect(onSubmitComments.mock.calls[0][1]).toBe(1)
    })

    it('submits only the human comments and clears the pending bar after submit', async () => {
      const onSubmitComments = vi.fn()
      stubComments = [
        mkComment(),
        mkComment({ id: 'a1', thread_id: 'a1', is_agent: true, author: 'kiro', body: 'agent note' }),
      ]
      renderPanel({ onSubmitComments })
      await screen.findByText(NAME)
      expect(screen.getByText('1 comment to send to this chat')).toBeInTheDocument()

      const submit = screen.getByRole('button', { name: 'Submit' })
      fireEvent.click(submit)
      expect(onSubmitComments).toHaveBeenCalledTimes(1)
      const message = onSubmitComments.mock.calls[0][0] as string
      expect(message).toContain(`${NAME} (${SLUG})`)
      expect(message).toContain('tighten this heading')
      expect(message).not.toContain('agent note')
      // The count (second arg) is the number of human comments in the batch,
      // so the "N comments sent" info banner can show the right number.
      expect(onSubmitComments.mock.calls[0][1]).toBe(1)

      // The batch is marked sent, so the bar clears instead of re-offering the
      // same comments on the next Submit.
      await waitFor(() => expect(screen.queryByRole('button', { name: 'Submit' })).toBeNull())
      expect(screen.queryByText('1 comment to send to this chat')).toBeNull()
    })

    it('keeps a collapsed instruction after its submitted batch clears', async () => {
      const ref = createRef<ArtifactPanelHandle>()
      const onSubmitComments = vi.fn().mockReturnValue(true)
      stubComments = [mkComment()]
      renderPanel({ ref, onSubmitComments })
      await screen.findByText(NAME)
      fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
      fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'Keep this for the next review' } })
      fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
      fireEvent.click(screen.getByRole('button', { name: 'Submit' }))
      await waitFor(() => expect(screen.queryByRole('button', { name: 'Submit' })).toBeNull())
      expect(ref.current!.hasUnsavedComments()).toBe(true)

      act(() => { ref.current!.requestClose() })
      const prompt = await screen.findByRole('dialog')
      fireEvent.click(within(prompt).getByRole('button', { name: 'Cancel' }))
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

      stubComments = [mkComment(), mkComment({ id: 'c2', thread_id: 'c2', body: 'new feedback' })]
      fireEvent.click(screen.getByRole('button', { name: 'Show comments' }))
      await screen.findByText('1 comment to send to this chat')
      fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
      expect(screen.getByLabelText('Overall instruction')).toHaveValue('Keep this for the next review')
    })

    it('counts and submits only comments added after the previous submission', async () => {
      // Regression guard: durable comments are never deleted by a submit, so
      // without sent-id tracking the bar would stay on the old batch and a
      // later Submit would re-send it alongside the new comments.
      const onSubmitComments = vi.fn()
      stubComments = [mkComment()]
      renderPanel({ onSubmitComments })
      await screen.findByText(NAME)
      fireEvent.click(screen.getByRole('button', { name: 'Submit' }))
      expect(onSubmitComments).toHaveBeenCalledTimes(1)
      await waitFor(() => expect(screen.queryByRole('button', { name: 'Submit' })).toBeNull())
      await act(async () => { vi.advanceTimersByTime(SUBMIT_GUARD_MS) })

      // A new comment lands on the durable store (the stub is read on the next
      // render — toggling fullscreen forces one, mirroring a live refetch).
      stubComments = [mkComment(), mkComment({ id: 'c2', thread_id: 'c2', body: 'new feedback' })]
      const dialog = await enterFullscreen()
      expect(within(dialog).getByText('1 comment to send to this chat')).toBeInTheDocument()

      fireEvent.click(within(dialog).getByRole('button', { name: 'Submit' }))
      expect(onSubmitComments).toHaveBeenCalledTimes(2)
      const second = onSubmitComments.mock.calls[1][0] as string
      expect(second).toContain('new feedback')
      expect(second).not.toContain('tighten this heading')
      expect(second).toContain('1 comment')
      await act(async () => { vi.advanceTimersByTime(SUBMIT_GUARD_MS) })
    })

    it('keeps sent comments cleared across a remount (persisted per artifact)', async () => {
      const onSubmitComments = vi.fn()
      stubComments = [mkComment()]
      const first = renderPanel({ onSubmitComments })
      await screen.findByText(NAME)
      fireEvent.click(screen.getByRole('button', { name: 'Submit' }))
      await waitFor(() => expect(screen.queryByRole('button', { name: 'Submit' })).toBeNull())
      first.unmount()

      // Same artifact, fresh mount (e.g. a chat-slot switch): the sent batch
      // must not be re-offered.
      renderPanel({ onSubmitComments })
      await screen.findByText(NAME)
      expect(screen.queryByRole('button', { name: 'Submit' })).toBeNull()
    })

    it('keeps the batch pending when the host reports a refused delivery', async () => {
      // The host's delivery verdict gates the marking: a refused chat send
      // (resolved `false`) must leave the bar re-offering the same batch,
      // because sent ids are append-only and marking would drop it silently.
      const onSubmitComments = vi.fn().mockResolvedValue(false)
      stubComments = [mkComment()]
      renderPanel({ onSubmitComments })
      await screen.findByText(NAME)
      fireEvent.click(screen.getByRole('button', { name: 'Submit' }))
      expect(onSubmitComments).toHaveBeenCalledTimes(1)
      // Let the verdict chain settle (it schedules the guard reset), THEN
      // advance past the guard window.
      await act(async () => {})
      await act(async () => { vi.advanceTimersByTime(SUBMIT_GUARD_MS) })
      expect(screen.getByText('1 comment to send to this chat')).toBeInTheDocument()

      // Retry delivers: the same batch goes out and only then clears.
      onSubmitComments.mockResolvedValue(undefined)
      fireEvent.click(screen.getByRole('button', { name: 'Submit' }))
      expect(onSubmitComments).toHaveBeenCalledTimes(2)
      expect(onSubmitComments.mock.calls[1][0]).toContain('tighten this heading')
      await waitFor(() => expect(screen.queryByRole('button', { name: 'Submit' })).toBeNull())
    })

    it('keeps the batch pending when the host send rejects', async () => {
      const onSubmitComments = vi.fn().mockRejectedValue(new Error('gateway hiccup'))
      stubComments = [mkComment()]
      renderPanel({ onSubmitComments })
      await screen.findByText(NAME)
      fireEvent.click(screen.getByRole('button', { name: 'Submit' }))
      await act(async () => { vi.advanceTimersByTime(SUBMIT_GUARD_MS) })
      expect(screen.getByText('1 comment to send to this chat')).toBeInTheDocument()
    })

    it('hands back the typed instruction on a refused send, leaving the notice to the chat host', async () => {
      // Before #12320 the typed instruction was cleared with no way back. The
      // chat host reports its own send failure, so the bar adds no second
      // notice that could disagree with it.
      const onSubmitComments = vi.fn().mockResolvedValue(false)
      stubComments = [mkComment()]
      renderPanel({ onSubmitComments })
      await screen.findByText(NAME)
      fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
      fireEvent.change(await screen.findByLabelText('Overall instruction'), { target: { value: 'keep it short' } })
      fireEvent.click(screen.getByRole('button', { name: 'Submit' }))
      await act(async () => {})
      expect(screen.getByLabelText('Overall instruction')).toHaveValue('keep it short')
      expect(screen.queryByRole('alert')).toBeNull()

      // A delivered retry carries the instruction.
      onSubmitComments.mockResolvedValue(undefined)
      await act(async () => { vi.advanceTimersByTime(SUBMIT_GUARD_MS) })
      fireEvent.click(screen.getByRole('button', { name: 'Submit' }))
      expect(onSubmitComments.mock.calls[1][0]).toContain('keep it short')
      await act(async () => { vi.advanceTimersByTime(SUBMIT_GUARD_MS) })
    })

    it('threads an extra instruction through the message and clears it after submit', async () => {
      const onSubmitComments = vi.fn()
      const instruction = 'apply all of these in one pass'
      stubComments = [mkComment()]
      renderPanel({ onSubmitComments })
      await screen.findByText(NAME)

      const toggle = screen.getByRole('button', { name: 'Add overall instruction' })
      expect(toggle.getAttribute('aria-pressed')).toBe('false')
      fireEvent.click(toggle)
      const field = await screen.findByLabelText('Overall instruction')
      expect(field).toHaveFocus()
      fireEvent.change(field, { target: { value: instruction } })

      fireEvent.click(screen.getByRole('button', { name: 'Submit' }))
      const message = onSubmitComments.mock.calls[0][0] as string
      expect(message).toContain('OVERALL INSTRUCTION')
      expect(message).toContain(instruction)
      // Submitting collapses the affordance and drops the note.
      await waitFor(() => expect(screen.queryByLabelText('Overall instruction')).toBeNull())
    })

    it('omits the instruction block when the toggle was never opened', async () => {
      const onSubmitComments = vi.fn()
      stubComments = [mkComment()]
      renderPanel({ onSubmitComments })
      await screen.findByText(NAME)
      fireEvent.click(screen.getByRole('button', { name: 'Submit' }))
      expect(onSubmitComments.mock.calls[0][0]).not.toContain('OVERALL INSTRUCTION')
      await act(async () => { vi.advanceTimersByTime(SUBMIT_GUARD_MS) })
    })

    it('Exit full screen asks before it drops the full-screen instruction, and keeps the panel\'s', async () => {
      stubComments = [mkComment()]
      renderPanel({ onSubmitComments: vi.fn() })
      await screen.findByText(NAME)
      fireEvent.click(screen.getByRole('button', { name: 'Add overall instruction' }))
      fireEvent.change(screen.getByLabelText('Overall instruction'), { target: { value: 'panel note' } })
      // The panel's bar stays mounted under the layer: entering does not ask.
      const dialog = await enterFullscreen()
      expect(screen.queryByText('Discard your unsaved comment?')).toBeNull()
      fireEvent.click(within(dialog).getByRole('button', { name: 'Add overall instruction' }))
      fireEvent.change(within(dialog).getByLabelText('Overall instruction'), { target: { value: 'full note' } })

      fireEvent.click(within(dialog).getByRole('button', { name: /exit full screen/i }))
      const prompt = await screen.findByText('Discard your unsaved comment?')
      fireEvent.click(within(prompt.closest('[role="dialog"]') as HTMLElement).getByRole('button', { name: 'Cancel' }))
      await waitFor(() => expect(screen.queryByText('Discard your unsaved comment?')).toBeNull())
      expect(within(dialog).getByLabelText('Overall instruction')).toHaveValue('full note')

      fireEvent.click(within(dialog).getByRole('button', { name: /exit full screen/i }))
      const again = await screen.findByText('Discard your unsaved comment?')
      fireEvent.click(within(again.closest('[role="dialog"]') as HTMLElement).getByRole('button', { name: 'Discard comment' }))
      await waitFor(() => expect(screen.queryByRole('dialog', { name: /full screen artifact preview/i })).toBeNull())
      expect(screen.getByLabelText('Overall instruction')).toHaveValue('panel note')
    })

    it('renders a submit bar in the fullscreen overlay too', async () => {
      const onSubmitComments = vi.fn()
      stubComments = [mkComment(), mkComment({ id: 'c2', thread_id: 'c2' })]
      renderPanel({ onSubmitComments })
      await screen.findByText(NAME)
      const dialog = await enterFullscreen()
      expect(within(dialog).getByText('2 comments to send to this chat')).toBeInTheDocument()
      fireEvent.click(within(dialog).getByRole('button', { name: 'Submit' }))
      expect(onSubmitComments).toHaveBeenCalledTimes(1)
      // Sent batch clears here too — the overlay bar shares the pending set.
      await waitFor(() => expect(within(dialog).queryByText('2 comments to send to this chat')).toBeNull())
    })
  })

  describe('offline gating (submit-to-chat)', () => {
    // The submit bar must mirror ChatInput's Send gating: while the gateway is
    // disconnected the chat send path silently refuses messages, so an offline
    // Submit would flash the fake "submitting" spinner and drop the batch.
    it('disables Submit with the offline affordance when disconnected', async () => {
      stubComments = [mkComment()]
      renderPanel({ onSubmitComments: vi.fn(), connected: false })
      await screen.findByText(NAME)
      const btn = screen.getByLabelText('Submit disabled — gateway offline')
      expect(btn).toBeDisabled()
      expect(btn).toHaveAttribute('title', 'Gateway offline — reconnect to submit comments')
    })

    it('does not fire onSubmitComments while disconnected', async () => {
      stubComments = [mkComment()]
      const onSubmitComments = vi.fn()
      renderPanel({ onSubmitComments, connected: false })
      await screen.findByText(NAME)
      fireEvent.click(screen.getByLabelText('Submit disabled — gateway offline'))
      expect(onSubmitComments).not.toHaveBeenCalled()
    })

    it('while the first socket opens, Submit says what the top bar says and stays refused (#53269)', async () => {
      stubComments = [mkComment()]
      const onSubmitComments = vi.fn()
      renderPanel({ onSubmitComments, connected: false, connecting: true })
      await screen.findByText(NAME)
      const btn = screen.getByRole('button', { name: 'Submit' })
      expect(btn).toBeDisabled()
      expect(btn).toHaveAttribute('title', 'Connecting to the gateway…')
      fireEvent.click(btn)
      expect(onSubmitComments).not.toHaveBeenCalled()
    })

    it('keeps Submit enabled when connected is omitted (default true)', async () => {
      stubComments = [mkComment()]
      const onSubmitComments = vi.fn()
      renderPanel({ onSubmitComments })
      await screen.findByText(NAME)
      fireEvent.click(screen.getByRole('button', { name: 'Submit' }))
      expect(onSubmitComments).toHaveBeenCalledTimes(1)
      await act(async () => { vi.advanceTimersByTime(SUBMIT_GUARD_MS) })
    })
  })
})
