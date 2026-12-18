/**
 * Small popovers answer page-wide Escape through the Escape stack (issue
 * #25202). Each one used to close from its own document listener, which ran
 * after the stack's document capture listener: with a lower layer open (the
 * sidebar flyout, a hover card), one Escape closed that layer and left the
 * popover open. Now the popover is the top layer, so one Escape closes only it,
 * and the next one reaches the layer below.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import SwatchPicker from '../components/canvas/SwatchPicker'
import TextSizeMenu from '../components/canvas/TextSizeMenu'
import { Menu } from '../components/canvas/ShapeToolbar'
import { MemoryModeChip } from '../components/MemoryModeChip'
import MicSourceMenu from '../components/MicSourceMenu'
import McpInfoButton from '../pages/chat/McpInfoButton'

vi.mock('../api/client', () => ({
  api: {
    mcpActive: vi.fn().mockResolvedValue([]),
    kirocrewConfig: vi.fn().mockResolvedValue({ agent: { tool_search: true } }),
  },
}))

/** A lower layer, as the sidebar flyout registers one, under a host that also
 *  answers Escape from its own onKeyDown, as the canvas editor does. */
function Below({ log, children }: { log: string[]; children: ReactNode }) {
  useEscapeLayer(true, () => { log.push('flyout'); return 'take' }, ESCAPE_PRIORITY.flyout)
  // eslint-disable-next-line jsx-a11y/no-static-element-interactions -- test harness listener only
  return <div onKeyDown={e => { if (e.key === 'Escape') log.push('host') }}>{children}</div>
}

function withQuery(ui: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <QueryClientProvider client={qc}>{ui}</QueryClientProvider>
}

/** Open state from the trigger's aria-expanded, or from `shown` for a trigger without one. */
const CASES: { name: string; ui: ReactNode; trigger: () => HTMLElement; shown?: () => boolean }[] = [
  { name: 'canvas swatch picker', ui: <SwatchPicker label="Colour" onPick={() => {}} />, trigger: () => screen.getByRole('button', { name: 'Colour' }) },
  { name: 'canvas text size menu', ui: <TextSizeMenu size={16} onSize={() => {}} />, trigger: () => screen.getAllByRole('button').find(b => b.hasAttribute('aria-expanded'))! },
  { name: 'canvas toolbar menu', ui: <Menu label="Align" icon={null}>{() => <button type="button">Left</button>}</Menu>, trigger: () => screen.getByRole('button', { name: 'Align' }) },
  { name: 'memory mode chip', ui: <MemoryModeChip onSwitchMode={() => {}} />, trigger: () => screen.getByTestId('memory-mode-chip'), shown: () => screen.queryByTestId('memory-mode-popover') !== null },
  { name: 'microphone menu', ui: <MicSourceMenu onSelect={() => {}} />, trigger: () => screen.getByRole('button') },
  { name: 'session MCP popover', ui: withQuery(<McpInfoButton />), trigger: () => screen.getByRole('button') },
]

describe('one Escape closes only the top popover', () => {
  beforeEach(() => {
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { enumerateDevices: vi.fn().mockResolvedValue([]) },
    })
  })
  afterEach(() => { vi.restoreAllMocks() })

  it.each(CASES)('$name closes first, then the layer below', async ({ ui, trigger, shown }) => {
    const log: string[] = []
    render(<Below log={log}>{ui}</Below>)
    const button = trigger()
    const isOpen = shown ?? (() => button.getAttribute('aria-expanded') === 'true')
    await act(async () => { fireEvent.click(button) })
    expect(isOpen()).toBe(true)

    await act(async () => { fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' }) })
    expect(isOpen()).toBe(false)
    expect(log).toEqual([])

    await act(async () => { fireEvent.keyDown(document.body, { key: 'Escape' }) })
    expect(log).toEqual(['flyout'])
  })

  it('leaves an Escape that ends IME composition with the text size field', async () => {
    const log: string[] = []
    render(<Below log={log}><TextSizeMenu size={16} onSize={() => {}} /></Below>)
    const button = screen.getAllByRole('button').find(b => b.hasAttribute('aria-expanded'))!
    await act(async () => { fireEvent.click(button) })
    const field = screen.getByRole('menu').querySelector('input')!
    await act(async () => { fireEvent.keyDown(field, { key: 'Escape', isComposing: true }) })
    expect(button).toHaveAttribute('aria-expanded', 'true')
    expect(log).toEqual([])
  })
})
