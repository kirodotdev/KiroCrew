/**
 * The session menu's two file-export rows (JSON for import, Markdown to read).
 *
 * Cheap outcome tests use a plain Item stub. Keyboard tests use a live Radix
 * dropdown because the contract under test is its roving focus and documented
 * `onSelect` behavior.
 *
 * Four contracts are locked:
 *   (1) an incognito or temporary session cannot be exported, and the row SAYS
 *       so instead of offering a click the backend only ever refuses;
 *   (2) the menu stays open and the outcome lands on the row, because a
 *       download's only visible effect is in the browser's own download surface;
 *   (3) a refusal surfaces the endpoint's own message rather than a generic one;
 *   (4) the hand-off is its own menu item, while the export row keeps its action.
 */
import * as React from 'react'
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, render, screen, waitFor, fireEvent } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'

const mocks = vi.hoisted(() => ({ exportSession: vi.fn() }))
vi.mock('../api/client', () => ({
  api: new Proxy(mocks as Record<string, unknown>, {
    get: (t, p: string) => (p in t ? t[p] : vi.fn().mockResolvedValue([])),
  }),
}))

import ExportSessionItem from '../components/ExportSessionItem'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
} from '../components/ui/dropdown-menu'
import {
  consumeChatHandoff,
  installSoftNavigate,
  __resetErrorJournalForTests,
  __resetNavSeamForTests,
} from '../utils/errorReport'
import { store } from '../store'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import { createTestStore } from './helpers'
import { i18nT } from '../i18n/t'

/** A plain stand-in for the Radix menu-item primitive. */
function StubItem({ title, disabled, onSelect, children, ...rest }: {
  title?: string
  disabled?: boolean
  onSelect?: (event: Event) => void
  children?: React.ReactNode
  'aria-disabled'?: boolean
  'aria-label'?: string
}) {
  return (
    <button
      type="button"
      {...rest}
      title={title}
      disabled={disabled}
      data-testid="row"
      onClick={() => onSelect?.(new Event('select'))}
    >
      {children}
    </button>
  )
}

function queryClient() {
  return new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
}

function renderRow(
  memoryMode?: 'persistent' | 'incognito' | 'temporary',
  format?: 'json' | 'md',
) {
  store.dispatch(sseConnected())
  return render(
    <QueryClientProvider client={queryClient()}>
      <Provider store={store}>
        <ExportSessionItem slotKey="slot-1" Item={StubItem} memoryMode={memoryMode} format={format} />
      </Provider>
    </QueryClientProvider>,
  )
}

function renderMenu() {
  store.dispatch(sseConnected())
  return render(
    <QueryClientProvider client={queryClient()}>
      <Provider store={store}>
        <DropdownMenu defaultOpen>
          <DropdownMenuContent>
            <ExportSessionItem slotKey="slot-1" Item={DropdownMenuItem} memoryMode="persistent" />
          </DropdownMenuContent>
        </DropdownMenu>
      </Provider>
    </QueryClientProvider>,
  )
}

function row() {
  return screen.getByTestId('row') as HTMLButtonElement
}

function menuRow() {
  return screen.getByRole('menuitem', { name: /export for import/i })
}

describe('ExportSessionItem', () => {
  beforeEach(() => {
    mocks.exportSession.mockReset()
    mocks.exportSession.mockResolvedValue(undefined)
    __resetErrorJournalForTests()
    __resetNavSeamForTests()
    sessionStorage.clear()
    installSoftNavigate(() => {})
  })

  afterEach(() => {
    __resetNavSeamForTests()
    vi.restoreAllMocks()
  })

  it('offers the export for a persistent session', () => {
    renderRow('persistent')
    expect(row().disabled).toBe(false)
    expect(screen.getByText('Export for import (JSON)')).toBeTruthy()
  })

  it('names the outcome, because only one of the two formats installs back', () => {
    // Two rows that both read "Export to a file", told apart only by a muted
    // format suffix, make the user already know which file the Import row can
    // read -- and a user who guesses Markdown to move a session finds out at
    // import time. Each label names what the file is FOR, so neither row has a
    // suffix that could shift when the trailing "Exported" note mounts.
    renderRow('persistent')
    expect(screen.getByText('Export for import (JSON)')).toBeTruthy()
    expect(screen.queryByText('JSON')).toBeNull()
    renderRow('persistent', 'md')
    expect(screen.getByText('Export as readable Markdown')).toBeTruthy()
    expect(screen.queryByText('Markdown')).toBeNull()
  })

  it('defaults to the JSON bundle when no format is given', async () => {
    renderRow('persistent')
    fireEvent.click(row())
    await waitFor(() => expect(mocks.exportSession).toHaveBeenCalledWith('slot-1', 'json'))
  })

  it('asks the endpoint for Markdown when that is the row clicked', async () => {
    renderRow('persistent', 'md')
    fireEvent.click(row())
    await waitFor(() => expect(mocks.exportSession).toHaveBeenCalledWith('slot-1', 'md'))
    await waitFor(() => expect(screen.getByText('Exported')).toBeTruthy())
  })

  it('refuses an incognito session in either format', () => {
    // The backend refuses a restricted transcript whatever the format, so neither
    // row may offer a click that only ever 400s.
    renderRow('incognito', 'md')
    expect(row().disabled).toBe(true)
    fireEvent.click(row())
    expect(mocks.exportSession).not.toHaveBeenCalled()
  })

  it('refuses an incognito session on the row, with the reason', () => {
    renderRow('incognito')
    expect(row().disabled).toBe(true)
    expect(screen.getByText('session not saved to disk')).toBeTruthy()
  })

  it('refuses a temporary session the same way', () => {
    renderRow('temporary')
    expect(row().disabled).toBe(true)
    expect(screen.getByText('session not saved to disk')).toBeTruthy()
  })

  it('does not call the endpoint for a session it will not export', () => {
    renderRow('incognito')
    fireEvent.click(row())
    expect(mocks.exportSession).not.toHaveBeenCalled()
  })

  it('exports the slot it was given and reports the outcome on the row', async () => {
    renderRow('persistent')
    fireEvent.click(row())
    await waitFor(() => expect(mocks.exportSession).toHaveBeenCalledWith('slot-1', 'json'))
    await waitFor(() => expect(screen.getByText('Exported')).toBeTruthy())
  })

  it('refuses while the gateway is offline, since the gateway reads the transcript', () => {
    store.dispatch(sseDisconnected())
    const qc = new QueryClient({ defaultOptions: { mutations: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <Provider store={store}>
          <ExportSessionItem slotKey="slot-1" Item={StubItem} memoryMode="persistent" />
        </Provider>
      </QueryClientProvider>,
    )
    expect(row().disabled).toBe(false)
    expect(row().getAttribute('aria-disabled')).toBe('true')
  })

  it('while the first socket opens, keeps its name, says what the top bar says, and refuses (#53269)', () => {
    // A store of its own: the shared one has seen a socket open, which ends that phase.
    render(
      <QueryClientProvider client={queryClient()}>
        <Provider store={createTestStore()}>
          <ExportSessionItem slotKey="slot-1" Item={StubItem} memoryMode="persistent" />
        </Provider>
      </QueryClientProvider>,
    )
    expect(row().getAttribute('aria-disabled')).toBe('true')
    expect(row().title).toBe(i18nT('app.gateway_connecting'))
    expect(row()).toHaveAccessibleName(i18nT('components.exportSessionItem.export_json'))
    fireEvent.click(row())
    expect(mocks.exportSession).not.toHaveBeenCalled()
  })

  it('keeps the menu open on select, so the row can report at all', async () => {
    // preventDefault on the select event is what holds a Radix menu open. Without
    // it the menu closes and a refusal has nowhere left to render.
    const seen: Event[] = []
    function Recorder({ onSelect }: { onSelect?: (e: Event) => void }) {
      return (
        <button type="button" aria-label="export" data-testid="row" onClick={() => {
          const e = new Event('select', { cancelable: true })
          seen.push(e)
          onSelect?.(e)
        }} />
      )
    }
    store.dispatch(sseConnected())
    render(
      <QueryClientProvider client={queryClient()}>
        <Provider store={store}>
          <ExportSessionItem slotKey="slot-1" Item={Recorder} memoryMode="persistent" />
        </Provider>
      </QueryClientProvider>,
    )
    fireEvent.click(row())
    expect(seen).toHaveLength(1)
    expect(seen[0].defaultPrevented).toBe(true)
    // The export the select started settles before the test ends.
    await waitFor(() => expect(mocks.exportSession).toHaveBeenCalledWith('slot-1', 'json'))
  })

  it("surfaces the endpoint's own refusal message as readable text", async () => {
    // Not in a `title=` attribute: the failure has to be reachable by a keyboard
    // or touch user, which is what the shared ErrorNotice guarantees.
    mocks.exportSession.mockRejectedValue(new Error('this session has no messages to export'))
    renderRow('persistent')
    fireEvent.click(row())
    await waitFor(() => expect(screen.getByText('Failed')).toBeTruthy())
    expect(screen.getByText('this session has no messages to export')).toBeTruthy()
    expect(screen.getByRole('alert')).toBeTruthy()
  })

  it('falls back to a readable message when the failure carries none', async () => {
    mocks.exportSession.mockRejectedValue(new Error(''))
    renderRow('persistent')
    fireEvent.click(row())
    await waitFor(() => expect(screen.getByText('The export failed')).toBeTruthy())
  })

  it('does not re-fire the export when the error surface is clicked', async () => {
    // The notice lives INSIDE a menu item, so a click on it would otherwise bubble
    // to the item and activate it -- replacing the error with a fresh spinner.
    mocks.exportSession.mockRejectedValue(new Error('this session has no messages to export'))
    renderRow('persistent')
    fireEvent.click(row())
    await waitFor(() => expect(screen.getByRole('alert')).toBeTruthy())
    expect(mocks.exportSession).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByRole('alert'))
    expect(mocks.exportSession).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['Enter', '{Enter}'],
    ['Space', ' '],
  ])('moves from the export row to its hand-off item and activates it with %s', async (_label, key) => {
    const user = userEvent.setup()
    mocks.exportSession.mockRejectedValue(new Error('this session has no messages to export'))
    renderMenu()

    act(() => menuRow().focus())
    await user.keyboard('{Enter}')
    await screen.findByRole('alert')
    expect(mocks.exportSession).toHaveBeenCalledTimes(1)

    expect(screen.getAllByRole('menuitem')).toHaveLength(2)
    await user.keyboard('{ArrowDown}')
    const handoff = screen.getByRole('menuitem', { name: /^ask the agent$/i })
    expect(handoff).toHaveFocus()
    await user.keyboard(key)

    expect(consumeChatHandoff()).toContain('this session has no messages to export')
    expect(mocks.exportSession).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  })

  it('keeps Enter and pointer activation on the export row while the notice shows', async () => {
    const user = userEvent.setup()
    mocks.exportSession.mockRejectedValue(new Error('this session has no messages to export'))
    renderMenu()

    act(() => menuRow().focus())
    await user.keyboard('{Enter}')
    await screen.findByRole('alert')

    act(() => menuRow().focus())
    await user.keyboard('{Enter}')
    await waitFor(() => expect(mocks.exportSession).toHaveBeenCalledTimes(2))
    await screen.findByRole('alert')

    await user.click(menuRow())
    await waitFor(() => expect(mocks.exportSession).toHaveBeenCalledTimes(3))
    expect(consumeChatHandoff()).toBeNull()
  })

  it('keeps the menu and hand-off visible when hand-off staging fails', async () => {
    const user = userEvent.setup()
    mocks.exportSession.mockRejectedValue(new Error('this session has no messages to export'))
    renderMenu()

    act(() => menuRow().focus())
    await user.keyboard('{Enter}')
    await screen.findByRole('alert')
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota')
    })

    expect(screen.getAllByRole('menuitem')).toHaveLength(2)
    await user.keyboard('{ArrowDown}')
    const handoff = screen.getByRole('menuitem', { name: /^ask the agent$/i })
    expect(handoff).toHaveFocus()
    await user.keyboard('{Enter}')

    expect(consumeChatHandoff()).toBeNull()
    expect(screen.getByRole('menu')).toBeInTheDocument()
    expect(handoff).toBeInTheDocument()
  })

  it('offers the export when the memory mode is not known yet', () => {
    // An undefined mode means the slot has not loaded, not that it is restricted;
    // hiding the action there would make the feature look missing.
    renderRow(undefined)
    expect(row().disabled).toBe(false)
  })
})

describe('ExportSessionItem \u2013 the gated row reads as gated', () => {
  beforeEach(() => {
    mocks.exportSession.mockReset()
  })

  // offlineProps() carries aria/title only, no class, so without an explicit
  // one the row stayed inert while still rendering at full weight.
  it('dims while offline', () => {
    store.dispatch(sseDisconnected())
    render(
      <QueryClientProvider client={queryClient()}>
        <Provider store={store}>
          <DropdownMenu defaultOpen>
            <DropdownMenuContent>
              <ExportSessionItem slotKey="slot-1" Item={DropdownMenuItem} memoryMode="persistent" />
            </DropdownMenuContent>
          </DropdownMenu>
        </Provider>
      </QueryClientProvider>,
    )
    const el = screen.getByRole('menuitem')
    expect(el.className).toContain('opacity-40')
    expect(el.className).toContain('text-muted')
  })

  it('refuses offline WITHOUT the native disabled its siblings avoid', () => {
    store.dispatch(sseDisconnected())
    render(
      <QueryClientProvider client={queryClient()}>
        <Provider store={store}>
          <ExportSessionItem slotKey="slot-1" Item={StubItem} memoryMode="persistent" />
        </Provider>
      </QueryClientProvider>,
    )
    // The menu primitive answers `disabled` with pointer-events-none, which puts
    // the reason tooltip out of reach and drops the row from roving focus.
    expect(row()).not.toBeDisabled()
    expect(row()).toHaveAttribute('aria-disabled', 'true')
    expect(row().title).toBeTruthy()
    fireEvent.click(row())
    expect(mocks.exportSession).not.toHaveBeenCalled()
  })

  it('does not dim while connected', () => {
    renderRow('persistent')
    expect(row().className || '').not.toContain('opacity-40')
  })
})
