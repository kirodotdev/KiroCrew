/**
 * Stop and Delete confirms on the run surfaces, and the words Stop shows.
 *
 * Gap 25: a Stop confirm withdraws itself when the run it would stop ends
 * while the dialog is open, and a Delete confirm on the same surface is never
 * withdrawn by that.
 *
 * Gap 22 on the run list: Customize › Workflows orders runs like the chat panel
 * (live first, by creation), not by the last event.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api, type KasRunRow } from '../../../api/client'
import { fmtTimeNumeric } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'
import { renderWithProviders } from '../../../test/helpers'
import { kasControls, kasRow } from '../../../test/kasFixtures'
import { useKasRunControls, type KasRunControlsOptions } from './KasRunControls'
import { KasChatDockView } from './KasChatDock'
import { KasRunCard, KasRunList } from './KasRunView'
import { extractKasWorkflowId, kasWorkflowToolKind } from './kasChatParts'
import type { ChatMessage } from '../../../types'

let control: ReturnType<typeof vi.spyOn>

beforeEach(() => {
  control = vi.spyOn(api, 'kasRunControl').mockResolvedValue({ workflowId: 'wf-1', row: null })
})

afterEach(() => {
  vi.restoreAllMocks()
})

const running = () => kasRow()
const finished = () =>
  kasRow({
    status: 'completed',
    endedAt: '2026-10-16T10:09:00Z',
    activeSteps: [],
    controls: kasControls({ display: 'completed', primary: null, canStop: false, canDelete: true }),
  })

/** The run's Stop button and its confirm's button carry the same words, so the confirm's is looked up inside the dialog. */
const stopButton = () => screen.getByRole('button', { name: i18nT('apps.workflows.kas.stop_run') })
const confirmStop = () => {
  const dialog = screen.queryByRole('dialog')
  return dialog ? within(dialog).queryByRole('button', { name: i18nT('apps.workflows.kas.stop_run') }) : null
}

/** The icon controls as a list row or a card header draws them. */
function IconControls({ row, ...options }: { row: KasRunRow } & KasRunControlsOptions) {
  return <>{useKasRunControls(row, options).controls}</>
}

describe('gap 25 — Stop confirm withdraws when the run ends', () => {
  it('icon controls: the open Stop dialog closes and nothing is cancelled', async () => {
    const { rerender } = renderWithProviders(<IconControls row={running()} />)
    fireEvent.click(stopButton())
    expect(confirmStop()).not.toBeNull()
    rerender(<IconControls row={finished()} />)
    await waitFor(() => expect(confirmStop()).toBeNull())
    expect(control).not.toHaveBeenCalled()
  })

  it('icon controls: a Delete confirm on a finished run stays open', async () => {
    const row = finished()
    const { rerender } = renderWithProviders(<IconControls row={row} withDelete />)
    fireEvent.click(screen.getByRole('button', { name: i18nT('apps.workflows.kas.delete') }))
    const confirmDelete = () => screen.queryByRole('button', { name: i18nT('apps.workflows.kas.delete_run') })
    expect(confirmDelete()).not.toBeNull()
    rerender(<IconControls row={{ ...row, updatedAt: '2026-10-16T10:10:00Z' }} withDelete />)
    await act(async () => {})
    expect(confirmDelete()).not.toBeNull()
  })

  it('icon controls: a run still running keeps the dialog, and a yes cancels it', async () => {
    const { rerender } = renderWithProviders(<IconControls row={running()} />)
    fireEvent.click(stopButton())
    rerender(<IconControls row={{ ...running(), completedSteps: 2 }} />)
    await act(async () => {})
    const yes = confirmStop()
    expect(yes).not.toBeNull()
    fireEvent.click(yes!)
    await waitFor(() => expect(control).toHaveBeenCalledWith('wf-1', 'cancel'))
  })

  it('run card: the open Stop dialog closes when the run ends', async () => {
    const { rerender } = renderWithProviders(<KasRunCard row={running()} approvals={[]} />)
    // Outside its chat the card's one button is Pause, and Stop run sits under More actions.
    fireEvent.pointerDown(screen.getByRole('button', { name: /more actions/i }), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('apps.workflows.kas.stop_run') }))
    await waitFor(() => expect(confirmStop()).not.toBeNull())
    rerender(<KasRunCard row={finished()} approvals={[]} />)
    await waitFor(() => expect(confirmStop()).toBeNull())
    expect(control).not.toHaveBeenCalled()
  })
})

describe("a confirm a run's ⋯ menu opens", () => {
  const ended = (): KasRunRow => ({ ...finished(), actions: ['restart', 'delete'] })
  /** Runs the timers already queued, such as a closing menu's return of focus to its trigger. */
  const settleQueuedTimers = () => act(async () => { await new Promise(r => setTimeout(r, 0)) })

  it.each([
    ['Stop run', running, 'apps.workflows.kas.stop_run'],
    ['Delete', ended, 'apps.workflows.kas.delete'],
    ['Run again', ended, 'apps.workflows.kas.run_again'],
  ] as const)('%s: focus is inside the confirm while it is open, and Cancel puts it back on the ⋯', async (_name, row, item) => {
    // Given: a run's controls with every control under its ⋯ menu, opened from the keyboard
    renderWithProviders(<IconControls row={row()} buttons={0} withDelete />)
    const trigger = screen.getByTestId('kas-run-more')
    act(() => trigger.focus())
    fireEvent.keyDown(trigger, { key: 'Enter' })
    // When: the person picks the control, then cancels its confirm
    fireEvent.click(within(screen.getByRole('menu')).getByRole('menuitem', { name: i18nT(item) }))
    const dialog = await screen.findByRole('dialog')
    await settleQueuedTimers()
    const insideWhileOpen = dialog.contains(document.activeElement)
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    // Then: focus was in the confirm, and is back on the ⋯ that opened the menu
    expect(insideWhileOpen).toBe(true)
    await waitFor(() => expect(document.activeElement).toBe(trigger))
    expect(control).not.toHaveBeenCalled()
  })
})

describe('which run a confirm is about', () => {
  const ended = (): KasRunRow => ({ ...finished(), actions: ['restart', 'delete'] })

  it.each([
    ['Stop run', running, 'apps.workflows.kas.stop_run'],
    ['Delete', ended, 'apps.workflows.kas.delete'],
    ['Run again', ended, 'apps.workflows.kas.run_again'],
  ] as const)('%s names the run and when it began', async (_name, row, item) => {
    renderWithProviders(<IconControls row={row()} buttons={0} withDelete />)
    fireEvent.pointerDown(screen.getByTestId('kas-run-more'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
    fireEvent.click(within(await screen.findByRole('menu')).getByRole('menuitem', { name: i18nT(item) }))
    expect(within(await screen.findByRole('dialog')).getByTestId('kas-confirm-run')).toHaveTextContent(`Review and fixStarted ${fmtTimeNumeric('2026-10-16T10:00:00Z')}`)
  })
})

describe("Stop's look", () => {
  it.each(['icon', 'labeled'] as const)('%s controls: Stop is plain at rest, red only under the pointer, and never animates', look => {
    // Given: a running run's controls as a card header or the dock (icon) or a run list row (labeled) draws them
    renderWithProviders(<IconControls row={running()} look={look} />)
    // When: the person looks at Stop without pointing at it
    const stop = stopButton()
    const classes = stop.className.split(/\s+/)
    // Then: it reads in the widget's text colour with a grey outline, turns red only on hover, and nothing animates
    expect(classes).toEqual(expect.arrayContaining(['text-text', 'border-border', 'hover:text-danger-text', 'hover:border-danger', 'hover:bg-danger-subtle']))
    expect(classes.filter(c => c.includes('danger') && !c.startsWith('hover:'))).toEqual([])
    expect(stop.querySelector('svg')?.getAttribute('class') ?? '').not.toMatch(/danger/)
    expect(classes.filter(c => /animate|pulse/.test(c))).toEqual([])
  })
})

describe("Stop's words", () => {
  it.each(['icon', 'labeled'] as const)('%s controls: Stop reads "Stop run", and its confirm keeps its title, body and buttons', async look => {
    // Given: a running run's controls as a card header or the dock (icon) or a run list row (labeled) draws them
    renderWithProviders(<IconControls row={running()} look={look} />)
    // When: the person reads Stop and presses it
    const stop = stopButton()
    expect(stop).toHaveTextContent(/^\s*Stop run$/)
    fireEvent.click(stop)
    // Then: the confirm asks "Stop this run?" with its warning, Cancel and Stop run, and nothing is sent yet
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Stop this run?')).toBeInTheDocument()
    expect(within(dialog).getByText(i18nT('apps.workflows.kas.stop_body_warn'))).toBeInTheDocument()
    // A stopped run's card offers Retry stopped steps, so the warning says so instead of calling the stop final.
    expect(dialog).toHaveTextContent(/you can retry the stopped steps later/)
    expect(dialog).not.toHaveTextContent(/cannot be resumed/)
    expect(within(dialog).getAllByRole('button').map(b => b.textContent?.trim())).toEqual(expect.arrayContaining(['Cancel', 'Stop run']))
    expect(control).not.toHaveBeenCalled()
  })

  it('each row of the open dock has its own Stop run, under its "..."', async () => {
    // Given: two live runs in one chat's dock
    renderWithProviders(
      <KasChatDockView runs={[kasRow(), kasRow({ workflowId: 'wf-2', name: 'Docs pass' })]} slotKey="chat-abc" mode="combined" />,
    )
    // When: the person opens the dock
    fireEvent.click(screen.getByTestId('kas-dock-toggle'))
    // Then: every row's menu carries a Stop that reads "Stop run"
    const rows = screen.getAllByTestId('kas-dock-row')
    expect(rows).toHaveLength(2)
    for (const row of rows) {
      fireEvent.pointerDown(within(row).getByTestId('kas-run-more'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
      const menu = await screen.findByRole('menu')
      expect(within(menu).getByRole('menuitem', { name: 'Stop run' })).toHaveTextContent(/^\s*Stop run$/)
      fireEvent.keyDown(menu, { key: 'Escape' })
      await waitFor(() => expect(screen.queryByRole('menu')).toBeNull())
    }
  })
})

describe('gap 22 — the run list keeps the chat panel order', () => {
  it('a live run stays above a finished one that saw a later event, and an event does not move it', () => {
    const live = kasRow({ workflowId: 'live', name: 'Live run', createdAt: '2026-10-16T08:00:00Z', updatedAt: '2026-10-16T08:01:00Z' })
    const done = kasRow({
      workflowId: 'done',
      name: 'Done run',
      status: 'completed',
      createdAt: '2026-10-16T09:00:00Z',
      endedAt: '2026-10-16T09:30:00Z',
      updatedAt: '2026-10-16T11:00:00Z',
      activeSteps: [],
      controls: kasControls({ display: 'completed', primary: null, canStop: false, canDelete: true }),
    })
    renderWithProviders(<KasRunList runs={[done, live]} approvals={[]} emptyText="none" />)
    const list = screen.getByRole('list', { name: i18nT('apps.workflows.kas.runs') })
    const titles = Array.from(list.children).map(li => li.textContent ?? '')
    expect(titles[0]).toContain('Live run')
    expect(titles[1]).toContain('Done run')
  })
})

describe('gap 26 — an MCP-served lookalike is never drawn as a KAS workflow tool', () => {
  const tool = (over: Partial<ChatMessage>): ChatMessage => ({ role: 'tool', content: '', cls: '', ...over }) as ChatMessage
  it('a GitHub-style "Check Workflow" or "Run Workflow" MCP call keeps the generic line', () => {
    const output = JSON.stringify({ workflowId: 'wf_0123abcd', status: 'running' })
    expect(kasWorkflowToolKind(tool({ content: '🔧 Check Workflow Status', meta: { mcp_server: 'github' } }))).toBeNull()
    expect(extractKasWorkflowId(tool({ content: '🔧 Run Workflow', meta: { mcp_server: 'github', output } }))).toBeNull()
  })
  it('the same rows with no MCP identity still classify as KAS tools', () => {
    const output = JSON.stringify({ workflowId: 'wf_0123abcd', status: 'running' })
    expect(kasWorkflowToolKind(tool({ content: '🔧 Check Workflow Status', meta: {} }))).toBe('inspect')
    expect(extractKasWorkflowId(tool({ content: '🔧 Run Workflow', meta: { output } }))).toBe('wf_0123abcd')
  })
})
