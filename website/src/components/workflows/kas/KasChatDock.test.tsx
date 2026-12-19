/**
 * The chat dock opens and closes as one element: the card that holds the
 * toggle stays where it is, the hidden runs unfold above it, and under
 * `prefers-reduced-motion` the same end state arrives with no motion.
 *
 * The test DOM has no layout, so "what sits under the pointer after the click"
 * is checked through what decides it: the dock is anchored at its bottom edge,
 * so the toggle keeps its spot when it stays the same node, in the same card,
 * that card stays the dock's last element, and no Stop comes after it.
 *
 * The test DOM cannot run Framer's height animations either (an exit from
 * `height: auto` never settles there), so each motion element is drawn as a
 * plain element that records what it was asked to do: where it starts, where
 * it goes, where it leaves to, and with which transition.
 */
import { forwardRef, type HTMLAttributes } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

vi.mock('framer-motion', async importOriginal => {
  const actual = await importOriginal<typeof import('framer-motion')>()
  const json = (value: unknown) => (value === undefined ? undefined : JSON.stringify(value))
  type Recorded = HTMLAttributes<HTMLDivElement> & { initial?: unknown; animate?: unknown; exit?: unknown; transition?: unknown }
  const RecordingDiv = forwardRef<HTMLDivElement, Recorded>(
    ({ initial, animate, exit, transition, children, ...rest }, ref) => (
      <div
        ref={ref}
        data-motion-initial={json(initial)}
        data-motion-animate={json(animate)}
        data-motion-exit={json(exit)}
        data-motion-transition={json(transition)}
        {...rest}
      >
        {children}
      </div>
    ),
  )
  return { ...actual, motion: { ...actual.motion, div: RecordingDiv } }
})

import { api } from '../../../api/client'
import { i18nT } from '../../../i18n/t'
import { appendMessage, setActiveSlot } from '../../../store/chatSlice'
import { createTestStore, renderHookWithProviders, renderWithProviders } from '../../../test/helpers'
import { kasAwaitingRow, kasIncludeRow, kasRow } from '../../../test/kasFixtures'
import type { ChatMessage } from '../../../types'
import { KasChatDockView, useTranscriptRunCards } from './KasChatDock'

const runs = () => [kasAwaitingRow(), kasIncludeRow(), kasRow({ workflowId: 'wf-3', name: 'Docs pass' })]
const FOLDED = JSON.stringify({ height: 0, opacity: 0 })
const UNFOLDED = JSON.stringify({ height: 'auto', opacity: 1 })

/** Report "reduce motion" to every media query that asks about it. */
function stubReducedMotion(): void {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query.includes('prefers-reduced-motion'),
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }))
}

/** Whether `a` comes before `b` in document order. */
function precedes(a: Element, b: Element): boolean {
  return (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0
}

function stops(dock: HTMLElement): HTMLElement[] {
  return Array.from(dock.querySelectorAll<HTMLElement>('[data-control="stop"]'))
}

/** What the dock draws, in order: each part by its test id and run, and whether it is open. */
function drawn(): string[] {
  const dock = screen.getByTestId('kas-dock')
  const parts = Array.from(dock.querySelectorAll<HTMLElement>('[data-testid]')).map(el =>
    [el.dataset.testid, el.dataset.workflowId].filter(Boolean).join(':'),
  )
  return [`expanded=${dock.dataset.expanded}`, ...parts]
}

/** Open the stacked dock, read what it draws, close it, read again. */
function openAndClose(): { open: string[]; closed: string[]; before: string[] } {
  const view = renderWithProviders(<KasChatDockView runs={runs()} slotKey="chat-abc" mode="stack" />)
  const before = drawn()
  fireEvent.click(screen.getByTestId('kas-dock-toggle'))
  const open = drawn()
  fireEvent.click(screen.getByTestId('kas-dock-toggle'))
  const closed = drawn()
  view.unmount()
  return { open, closed, before }
}

beforeEach(() => {
  vi.spyOn(api, 'kasRunControl').mockResolvedValue({ workflowId: 'wf-1', row: null })
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('stack', () => {
  it('after "+2 more" the toggle is still what sits at its spot, and no Stop takes it', () => {
    // Given: three live runs in the stacked dock, collapsed
    renderWithProviders(<KasChatDockView runs={runs()} slotKey="chat-abc" mode="stack" />)
    const dock = screen.getByTestId('kas-dock')
    const toggle = screen.getByTestId('kas-dock-toggle')
    const holder = screen.getByTestId('kas-dock-holder')
    const frontMore = within(holder).getByTestId('kas-run-more')
    expect(toggle).toHaveTextContent('+2 more')
    // When: the person clicks "+2 more"
    fireEvent.click(toggle)
    // Then: the same toggle, in the same front card, is the dock's last control,
    // the front card's "..." stays where it was, and every unfolded row's Stop comes before it
    expect(screen.getByTestId('kas-dock-toggle')).toBe(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByTestId('kas-dock-holder')).toBe(holder)
    expect(dock.lastElementChild).toBe(holder)
    expect(within(dock).getAllByRole('button').at(-1)).toBe(toggle)
    expect(within(holder).getByTestId('kas-run-more')).toBe(frontMore)
    expect(stops(dock)).toHaveLength(2)
    for (const stop of stops(dock)) expect(precedes(stop, toggle)).toBe(true)
  })

  it('the front card holds two controls, its run\'s "..." and "+2 more", and its run controls open from "..."', async () => {
    // Given: three live runs in the stacked dock, collapsed, the paused one that needs the person in front
    renderWithProviders(<KasChatDockView runs={runs()} slotKey="chat-abc" mode="stack" />)
    const holder = screen.getByTestId('kas-dock-holder')
    const moreLabel = i18nT('apps.workflows.kas.run_more_actions', { name: 'Review and fix' })
    // When: the person opens the front card's "..." menu
    fireEvent.pointerDown(within(holder).getByRole('button', { name: moreLabel }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    const menu = await screen.findByRole('menu')
    // Then: beside the run's own line the card holds "..." and "+2 more", the menu holds Resume and Stop run, and Stop run asks first
    const [line, ...controls] = within(holder).getAllByRole('button', { hidden: true })
    expect(line).toHaveAccessibleName(i18nT('apps.workflows.kas.open_run_in_panel', { name: 'Review and fix' }))
    expect(controls.map(c => c.getAttribute('aria-label'))).toEqual([moreLabel, i18nT('apps.workflows.kas.dock_expand')])
    expect(within(menu).getAllByRole('menuitem').map(item => item.textContent?.trim())).toEqual(['Resume', 'Stop run'])
    fireEvent.click(within(menu).getByRole('menuitem', { name: 'Stop run' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(i18nT('apps.workflows.kas.stop_title'))).toBeInTheDocument()
    expect(api.kasRunControl).not.toHaveBeenCalled()
  })

  it('the toggle keeps both of its faces in one cell, so its width does not change when it flips', () => {
    // Given: the stacked dock, collapsed
    renderWithProviders(<KasChatDockView runs={runs()} slotKey="chat-abc" mode="stack" />)
    const toggle = screen.getByTestId('kas-dock-toggle')
    const faces = Array.from(toggle.children)
    // When: it opens
    fireEvent.click(toggle)
    // Then: the same two faces are drawn, one over the other, and only their opacity changed
    expect(Array.from(toggle.children)).toEqual(faces)
    expect(faces).toHaveLength(2)
    for (const face of faces) expect(face.className).toMatch(/\bcol-start-1\b.*\brow-start-1\b/)
    expect(screen.getByTestId('kas-dock-toggle-more').className).toMatch(/\bopacity-0\b/)
  })

  it('with motion, the runs unfold from folded on the composer spring, and fold back on close', () => {
    // Given: three live runs in the stacked dock, collapsed, motion allowed
    renderWithProviders(<KasChatDockView runs={runs()} slotKey="chat-abc" mode="stack" />)
    expect(screen.getAllByTestId('kas-dock-peek')).toHaveLength(2)
    // When: the person opens it
    fireEvent.click(screen.getByTestId('kas-dock-toggle'))
    // Then: the hidden runs start folded and unfold, and fold away again when they leave
    const unfold = screen.getByTestId('kas-dock-unfold')
    expect(unfold.dataset.motionInitial).toBe(FOLDED)
    expect(unfold.dataset.motionAnimate).toBe(UNFOLDED)
    expect(unfold.dataset.motionExit).toBe(FOLDED)
    expect(JSON.parse(unfold.dataset.motionTransition ?? '{}')).toMatchObject({ type: 'spring' })
    expect(screen.getAllByTestId('kas-dock-row')).toHaveLength(3)
    expect(screen.getByTestId('kas-dock-stack-head')).toHaveTextContent('3 workflows · 1 needs you')
    // When: the person closes it again
    fireEvent.click(screen.getByTestId('kas-dock-toggle'))
    // Then: the card edges come back the same way, from folded
    const edges = screen.getAllByTestId('kas-dock-peek')[0].parentElement as HTMLElement
    expect(edges.dataset.motionInitial).toBe(FOLDED)
    expect(edges.dataset.motionAnimate).toBe(JSON.stringify({ height: 10, opacity: 1 }))
    expect(edges.dataset.motionExit).toBe(FOLDED)
  })

  it('with reduced motion, it opens and closes with no transition, to the same end states', () => {
    // Given: what the dock draws open and closed while motion is allowed
    const moving = openAndClose()
    // When: the system asks for reduced motion and the person opens the dock
    stubReducedMotion()
    const view = renderWithProviders(<KasChatDockView runs={runs()} slotKey="chat-abc" mode="stack" />)
    fireEvent.click(screen.getByTestId('kas-dock-toggle'))
    // Then: the runs are drawn unfolded from the first frame, with nothing to animate
    const unfold = screen.getByTestId('kas-dock-unfold')
    expect(unfold.dataset.motionInitial).toBe('false')
    expect(unfold.dataset.motionExit).toBeUndefined()
    expect(unfold.dataset.motionTransition).toBe(JSON.stringify({ duration: 0 }))
    // When: it closes
    fireEvent.click(screen.getByTestId('kas-dock-toggle'))
    // Then: the card edges are back with no transition either
    const edges = screen.getAllByTestId('kas-dock-peek')[0].parentElement as HTMLElement
    expect(edges.dataset.motionInitial).toBe('false')
    expect(edges.dataset.motionTransition).toBe(JSON.stringify({ duration: 0 }))
    view.unmount()
    // And: open and closed, the dock draws exactly what it draws with motion
    const still = openAndClose()
    expect(still.open).toEqual(moving.open)
    expect(still.closed).toEqual(moving.closed)
    expect(still.closed).toEqual(still.before)
  })
})

describe('combined', () => {
  it('the summary line stays at the bottom and the runs unfold above it, so no Stop lands on the toggle', () => {
    // Given: three live runs in the combined dock, collapsed
    renderWithProviders(<KasChatDockView runs={runs()} slotKey="chat-abc" mode="combined" />)
    const dock = screen.getByTestId('kas-dock')
    const toggle = screen.getByTestId('kas-dock-toggle')
    const holder = screen.getByTestId('kas-dock-holder')
    // When: the person opens it with the chevron
    fireEvent.click(toggle)
    // Then: the rows unfold before the summary line, which keeps the toggle as the dock's last control
    const rows = screen.getByTestId('kas-dock-rows')
    expect(within(rows).getAllByTestId('kas-dock-row')).toHaveLength(3)
    expect(screen.getByTestId('kas-dock-holder')).toBe(holder)
    expect(precedes(rows, holder)).toBe(true)
    expect(within(dock).getAllByRole('button').at(-1)).toBe(toggle)
    expect(stops(dock)).toHaveLength(3)
    for (const stop of stops(dock)) expect(precedes(stop, toggle)).toBe(true)
  })

  it('opened, the run that needs the person most sits nearest the summary line', () => {
    // Given: three live runs, one of which needs the person
    renderWithProviders(<KasChatDockView runs={runs()} slotKey="chat-abc" mode="combined" defaultExpanded />)
    // When: the dock is open
    const rows = screen.getAllByTestId('kas-dock-row')
    // Then: the waiting run is the last row, right above the summary line
    expect(rows.at(-1)).toHaveAttribute('data-workflow-id', 'wf-await')
  })
})

describe('a single live run', () => {
  it.each(['stack', 'combined'] as const)(
    'with no card in the transcript, the %s dock draws it as one card with its line and controls',
    mode => {
      // Given: one live run in the chat, started by /workflow-run, so the transcript holds only its Started row
      renderWithProviders(<KasChatDockView runs={[kasRow({ workflowId: 'wf-3', name: 'Docs pass' })]} slotKey="chat-abc" mode={mode} />)
      // When: the dock is drawn
      const dock = screen.getByTestId('kas-dock')
      // Then: one card holds the run's row, its open target and its controls, with no toggle
      const rows = within(dock).getAllByTestId('kas-dock-row')
      expect(rows.map(r => r.dataset.workflowId)).toEqual(['wf-3'])
      expect(within(rows[0]).getByRole('button', { name: i18nT('apps.workflows.kas.open_run_in_panel', { name: 'Docs pass' }) })).toBeTruthy()
      expect(within(rows[0]).getByTestId('kas-run-more')).toBeTruthy()
      expect(within(dock).queryByTestId('kas-dock-toggle')).toBeNull()
    },
  )

  it('the one card holds two controls, its line and "...", and Stop run from "..." asks, then stops', async () => {
    // Given: one live run in the dock, with no card in the transcript
    renderWithProviders(<KasChatDockView runs={[kasRow({ workflowId: 'wf-3', name: 'Docs pass' })]} slotKey="chat-abc" mode="stack" />)
    const row = screen.getByTestId('kas-dock-row')
    const moreLabel = i18nT('apps.workflows.kas.run_more_actions', { name: 'Docs pass' })
    // When: the person opens "..." and picks Stop run
    expect(within(row).getAllByRole('button').map(b => b.getAttribute('aria-label'))).toEqual([i18nT('apps.workflows.kas.open_run_in_panel', { name: 'Docs pass' }), moreLabel])
    fireEvent.pointerDown(within(row).getByRole('button', { name: moreLabel }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    const menu = await screen.findByRole('menu')
    expect(within(menu).getAllByRole('menuitem').map(item => item.textContent?.trim())).toEqual(['Pause', 'Stop run'])
    fireEvent.click(within(menu).getByRole('menuitem', { name: 'Stop run' }))
    // Then: the confirm asks first, and its Stop run stops the run
    const dialog = await screen.findByRole('dialog')
    expect(api.kasRunControl).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Stop run' }))
    await waitFor(() => expect(api.kasRunControl).toHaveBeenCalledWith('wf-3', 'cancel'))
  })

  it('whose card the transcript draws, draws nothing here', () => {
    // Given: one live run in the chat, started by the chat's model, whose card is in the transcript
    renderWithProviders(
      <KasChatDockView runs={[kasRow({ workflowId: 'wf-3', name: 'Docs pass' })]} slotKey="chat-abc" mode="stack" carded={new Set(['wf-3'])} />,
    )
    // When / Then: the dock draws nothing
    expect(screen.queryByTestId('kas-dock')).toBeNull()
  })
})

describe('useTranscriptRunCards', () => {
  const runWorkflowRow = (id: string): ChatMessage =>
    ({ role: 'tool', content: 'Tool: Run Workflow', meta: { output: `Workflow '${id}' started successfully. Status: running.` } }) as unknown as ChatMessage

  it("names the runs whose card the chat's transcript draws, and none for another chat", () => {
    // Given: the page holds chat-abc's transcript, with a Started row and one run_workflow row
    const store = createTestStore()
    store.dispatch(setActiveSlot('chat-abc'))
    store.dispatch(appendMessage({ role: 'assistant', content: 'Started workflow **Docs pass** (run `wf_00000000000000aa`).' } as ChatMessage))
    store.dispatch(appendMessage(runWorkflowRow('wf_00000000000000bb')))
    // When: the dock of chat-abc, and of another chat, read them
    const own = renderHookWithProviders(() => useTranscriptRunCards('chat-abc'), { store })
    const other = renderHookWithProviders(() => useTranscriptRunCards('chat-xyz'), { store })
    // Then: only the run_workflow row's run counts, and only for the chat the page holds
    expect([...own.result.current]).toEqual(['wf_00000000000000bb'])
    expect([...other.result.current]).toEqual([])
  })
})

describe('a refused control', () => {
  it("names a refused Pause as a failed workflow request, with Kiro Agent's reason", async () => {
    // Given: the combined dock, open, whose Pause comes back refused
    vi.spyOn(api, 'kasRunControl').mockRejectedValue(new Error('The run is not running.'))
    renderWithProviders(<KasChatDockView runs={runs()} slotKey="chat-abc" mode="combined" defaultExpanded />)
    const row = screen.getAllByTestId('kas-dock-row').find(r => r.dataset.workflowId === 'wf-3')
    if (!row) throw new Error('no Docs pass row')
    // When: the person pauses the Docs pass run
    fireEvent.click(within(row).getByRole('button', { name: /^pause$/i }))
    // Then: the row's notice says a workflow request failed, then why
    const notice = await within(row).findByTestId('kas-control-error')
    expect(notice).toHaveTextContent('Workflow request failed')
    expect(notice).toHaveTextContent('The run is not running.')
  })
})
