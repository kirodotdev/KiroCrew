import { describe, it, expect, vi, beforeAll, beforeEach, afterEach, onTestFinished } from 'vitest'
import { useLayoutEffect } from 'react'
import { render, screen, fireEvent, waitFor, act, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { TipCard, useTipTrigger, loadCuratedTips, __resetCuratedTipsCache, type Tip } from '../components/TipCard'
import { api } from '../api/client'
import { COMPOSER_RADIUS } from '../components/composerRadius'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
// `/all` for the non-English catalogs: `../i18n` registers English only.
import { i18next } from '../i18n/all'
import zh from '../i18n/locales/zh-CN.json'
import enManual from '../i18n/locales/en.manual.json'
import { localizedTip } from '../utils/curatedTips'
import { claimTipSurface } from '../pages/chat/tipSurfaceArbitration'

const mockTip = {
  id: 'test-tip',
  feature: 'Cron Jobs',
  title: 'Schedule recurring tasks',
  body: 'Use cron_add to schedule recurring jobs that run even when you are away.',
  why: 'You work with pipelines daily and could automate status checks.',
  doc: 'cron-and-scheduling.md',
  cta_prompt: 'Schedule a daily pipeline check',
}
const TURN_ID = 'g:1'

vi.mock('../api/client', () => ({
  api: {
    tipsFeedback: vi.fn(async () => ({ ok: true })),
    tipsNext: vi.fn(async () => null),
    tipsStatus: vi.fn(async () => ({ enabled_config: true, opted_out: false, cadence_hours: 6 })),
  },
}))

vi.mock('framer-motion', () => {
  // Animation and layout-animation props are framer-only; drop them so they do
  // not reach the DOM as unknown attributes.
  const motionOnly = new Set(['initial', 'animate', 'exit', 'transition', 'layout', 'layoutDependency'])
  return {
    motion: {
      div: ({ children, ...props }: { children?: React.ReactNode } & Record<string, unknown>) => (
        <div {...Object.fromEntries(Object.entries(props).filter(([name]) => !motionOnly.has(name)))}>{children}</div>
      ),
    },
    AnimatePresence: ({ children }: { children?: React.ReactNode }) => <>{children}</>,
  }
})

// TipCard localizes a curated tip only once its copy has loaded. A direct mount
// does not wait for that load and the hook tests flush only fake timers, so every
// test starts with it loaded.
beforeAll(async () => { await loadCuratedTips() })

function renderWithQuery(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={qc}>{ui}</QueryClientProvider>
    </MemoryRouter>,
  )
}

// A tip first shows as a one-line pill; its title is the button that opens
// the full card. Tests that read the card's body or actions open it first.
function renderOpen(ui: React.ReactElement) {
  const result = renderWithQuery(ui)
  for (const pill of screen.queryAllByRole('button', { expanded: false })) fireEvent.click(pill)
  // Opening counts one 'expanded' reaction; the tests that use this helper are
  // about what the opened card's own controls send.
  vi.mocked(api.tipsFeedback).mockClear()
  return result
}

// Every hook resets, not clears: a cleared mock keeps the answer an earlier test
// set, so the next test would read it. A reset goes back to each vi.fn(impl) default.
describe('TipCard (pill that opens into a card)', () => {
  const onDismiss = vi.fn()

  beforeEach(() => {
    vi.resetAllMocks()
  })

  it('starts as a one-line pill: lightbulb, title, close, no body or actions', () => {
    renderWithQuery(<TipCard tip={mockTip} onDismiss={onDismiss} />)
    const pill = screen.getByTestId('tip-card')
    expect(pill.className).toContain('inline-flex')
    const opener = screen.getByRole('button', { name: /Schedule recurring tasks/i })
    expect(opener).toHaveAttribute('aria-expanded', 'false')
    // Lucide lightbulb SVG present. The Glass host also renders a 0x0
    // aria-hidden <svg> for its refraction filter, so match the lucide class.
    expect(pill.querySelector('svg.lucide-lightbulb')).not.toBeNull()
    expect(screen.getByLabelText('Dismiss tip')).toBeInTheDocument()
    expect(screen.queryByTestId('tip-body')).toBeNull()
    expect(screen.queryByRole('button', { name: /turn off tips/i })).toBeNull()
  })

  it('opens into the card with the full body, and collapses back to the pill', () => {
    renderOpen(<TipCard tip={mockTip} onDismiss={onDismiss} />)
    const card = screen.getByTestId('tip-card')
    // The card's content row (tile, text, top-right buttons) is top-aligned.
    expect(card.querySelector('.items-start')).not.toBeNull()
    expect(screen.getByText('Schedule recurring tasks')).toBeInTheDocument()
    expect(screen.getByText(/Use cron_add/)).toBeInTheDocument()
    // body may wrap to multiple lines, never cut off
    const body = screen.getByTestId('tip-body')
    expect(body.className).not.toContain('line-clamp')
    expect(body.className).not.toContain('truncate')
    // Long bodies scroll within a viewport-relative cap instead of pushing
    // the bottom-anchored card off-screen, so the full text stays reachable.
    expect(body.className).toContain('max-h-[30vh]')
    expect(body.className).toContain('overflow-y-auto')
    expect(body.className).toContain('break-words')
    expect(screen.getByRole('button', { name: /turn off tips/i })).toBeInTheDocument()

    const collapse = screen.getByRole('button', { name: 'Collapse tip' })
    expect(collapse).toHaveAttribute('aria-expanded', 'true')
    fireEvent.click(collapse)
    expect(screen.queryByTestId('tip-body')).toBeNull()
    expect(screen.getByRole('button', { name: /Schedule recurring tasks/i })).toHaveAttribute('aria-expanded', 'false')
  })

  it('opening from the pill moves focus to the card\'s collapse button', () => {
    renderWithQuery(<TipCard tip={mockTip} onDismiss={onDismiss} />)
    const opener = screen.getByRole('button', { name: /Schedule recurring tasks/i })
    opener.focus()
    fireEvent.click(opener)
    expect(screen.getByTestId('tip-body')).toBeInTheDocument()
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Collapse tip' }))
  })

  it('collapsing the card moves focus back to the pill\'s title button', () => {
    renderOpen(<TipCard tip={mockTip} onDismiss={onDismiss} />)
    const collapse = screen.getByRole('button', { name: 'Collapse tip' })
    collapse.focus()
    fireEvent.click(collapse)
    expect(screen.queryByTestId('tip-body')).toBeNull()
    expect(document.activeElement).toBe(screen.getByRole('button', { name: /Schedule recurring tasks/i }))
  })

  it('opens into a card as round as the composer it sits on', () => {
    renderOpen(<TipCard tip={mockTip} onDismiss={onDismiss} />)
    expect(screen.getByTestId('tip-card').style.borderRadius).toBe(`${COMPOSER_RADIUS}px`)
  })

  it('keeps the same pane element when the pill opens into the card', () => {
    renderWithQuery(<TipCard tip={mockTip} onDismiss={onDismiss} />)
    const paneParent = screen.getByTestId('tip-card').parentElement
    fireEvent.click(screen.getByRole('button', { name: /Schedule recurring tasks/i }))
    expect(screen.getByTestId('tip-card').parentElement).toBe(paneParent)
  })

  it('a new tip does not take focus', async () => {
    const outside = document.createElement('button')
    document.body.appendChild(outside)
    try {
      outside.focus()
      const { rerender } = renderOpen(<TipCard tip={mockTip} onDismiss={onDismiss} />)
      // renderOpen clicked the pill, which moves focus to the card; put it back
      // outside to model the user typing in the composer when the tip changes.
      const qc = new QueryClient()
      await act(async () => {
        outside.focus()
        rerender(
          <MemoryRouter>
            <QueryClientProvider client={qc}>
              <TipCard tip={{ ...mockTip, id: 'next-tip', title: 'Another tip' }} onDismiss={onDismiss} />
            </QueryClientProvider>
          </MemoryRouter>,
        )
        await Promise.resolve()
      })
      await waitFor(() => {
        expect(screen.getByRole('button', { name: /Another tip/i })).toBeInTheDocument()
        expect(document.activeElement).toBe(outside)
      })
    } finally {
      outside.remove()
    }
  })

  it('does not take focus on first render', () => {
    const outside = document.createElement('button')
    document.body.appendChild(outside)
    try {
      outside.focus()
      renderWithQuery(<TipCard tip={mockTip} onDismiss={onDismiss} />)
      expect(screen.getByTestId('tip-card')).toBeInTheDocument()
      expect(document.activeElement).toBe(outside)
    } finally {
      outside.remove()
    }
  })

  it('a new tip starts closed even after the previous one was opened', () => {
    const { rerender } = renderOpen(<TipCard tip={mockTip} onDismiss={onDismiss} />)
    expect(screen.getByTestId('tip-body')).toBeInTheDocument()
    const qc = new QueryClient()
    rerender(
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <TipCard tip={{ ...mockTip, id: 'next-tip', title: 'Another tip' }} onDismiss={onDismiss} />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    expect(screen.queryByTestId('tip-body')).toBeNull()
    expect(screen.getByRole('button', { name: /Another tip/i })).toHaveAttribute('aria-expanded', 'false')
  })

  it('renders inline markdown in the body (code + bold) instead of literal syntax', () => {
    renderOpen(
      <TipCard
        tip={{ ...mockTip, body: 'The `auto-research` app uses a **grill tree** to clarify scope.' }}
        onDismiss={onDismiss}
      />,
    )
    const body = screen.getByTestId('tip-body')
    const code = body.querySelector('code')
    expect(code?.textContent).toBe('auto-research')
    const strong = body.querySelector('strong')
    expect(strong?.textContent).toBe('grill tree')
    // Raw markdown syntax must not leak through as literal text
    expect(body.textContent).not.toContain('`')
    expect(body.textContent).not.toContain('**')
  })

  it('renders a Learn more link to the doc on GitHub', () => {
    renderOpen(
      <TipCard tip={mockTip} onDismiss={onDismiss} />,
    )
    const link = screen.getByRole('link', { name: /learn more/i }) as HTMLAnchorElement
    expect(link.href).toBe(
      'https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/cron-and-scheduling.md',
    )
    expect(link.target).toBe('_blank')
    expect(link.rel).toContain('noopener')
    expect(link.rel).toContain('noreferrer')
  })

  it('omits the Learn more link when doc is empty or not a plain .md filename', () => {
    // Path traversal / invented values must not produce a URL
    for (const doc of ['', '../secrets/keys.md', 'https://evil.example/x.md']) {
      const { unmount } = renderOpen(
        <TipCard tip={{ ...mockTip, doc }} onDismiss={onDismiss} />,
      )
      expect(screen.queryByRole('link', { name: /learn more/i })).toBeNull()
      unmount()
    }
  })

  it('renders the Learn more link from doc_link when doc is empty (dismissal-identity split)', () => {
    // A curated tip links a doc it does not own for dismissal purposes:
    // doc="" keeps the dismissal path inert, doc_link restores the link.
    renderOpen(
      <TipCard
        tip={{ ...mockTip, doc: '', doc_link: 'dynamic-subagent-sizing.md' }}
        onDismiss={onDismiss}
      />,
    )
    const link = screen.getByRole('link', { name: /learn more/i }) as HTMLAnchorElement
    expect(link.href).toBe(
      'https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/dynamic-subagent-sizing.md',
    )
  })

  it('prefers doc_link over doc and applies the same filename validation to it', () => {
    // When both are set, the rendering-only field wins.
    renderOpen(
      <TipCard
        tip={{ ...mockTip, doc: 'cron-and-scheduling.md', doc_link: 'skills.md' }}
        onDismiss={onDismiss}
      />,
    )
    const preferred = screen.getByRole('link', { name: /learn more/i }) as HTMLAnchorElement
    expect(preferred.href).toBe(
      'https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/skills.md',
    )
  })

  it('renders an http(s) doc_link as a Learn more link that opens in a new tab', () => {
    renderOpen(
      <TipCard
        tip={{ ...mockTip, doc: '', doc_link: 'https://example.com/guide', docLinkUrlAllowed: true }}
        onDismiss={onDismiss}
      />,
    )
    const link = screen.getByRole('link', { name: /learn more/i }) as HTMLAnchorElement
    expect(link.href).toBe('https://example.com/guide')
    expect(link.target).toBe('_blank')
    expect(link.rel).toContain('noopener')
    expect(link.rel).toContain('noreferrer')
  })

  it('renders no URL link when the gateway did not vouch for doc_link URLs (older gateway)', () => {
    const { unmount } = renderOpen(
      <TipCard tip={{ ...mockTip, doc: '', doc_link: 'https://example.com/guide' }} onDismiss={onDismiss} />,
    )
    expect(screen.queryByRole('link', { name: /learn more/i })).toBeNull()
    unmount()
    renderOpen(<TipCard tip={{ ...mockTip, doc: '', doc_link: 'skills.md' }} onDismiss={onDismiss} />)
    const link = screen.getByRole('link', { name: /learn more/i }) as HTMLAnchorElement
    expect(link.href).toMatch(/\/skills\.md$/)
  })

  it('keeps doc a filename only: a URL in doc renders no link', () => {
    renderOpen(<TipCard tip={{ ...mockTip, doc: 'https://example.com/guide' }} onDismiss={onDismiss} />)
    expect(screen.queryByRole('link', { name: /learn more/i })).toBeNull()
  })

  it('omits the Learn more link when doc_link is present but invalid (no silent doc fallback)', () => {
    for (const doc_link of [
      '../secrets/keys.md',
      'javascript:alert(1)',
      'data:text/html,<script>alert(1)</script>',
      'ftp://example.com/x.md',
      '//evil.example/x.md',
      'https://user:pw@evil.example/x',
    ]) {
      const { unmount } = renderOpen(
        <TipCard tip={{ ...mockTip, doc: '', doc_link, docLinkUrlAllowed: true }} onDismiss={onDismiss} />,
      )
      expect(screen.queryByRole('link', { name: /learn more/i })).toBeNull()
      unmount()
    }
  })

  it('"Turn off tips" opts out permanently (same action as the Settings toggle) and hides the card', async () => {
    const { api: mockApi } = await import('../api/client')
    renderOpen(
      <TipCard tip={mockTip} onDismiss={onDismiss} />,
    )
    fireEvent.click(screen.getByRole('button', { name: /turn off tips/i }))
    await waitFor(() => {
      expect(mockApi.tipsFeedback).toHaveBeenCalledWith('', 'optout')
    })
    await waitFor(() => {
      expect(onDismiss).toHaveBeenCalled()
    })
  })

  it('dismiss calls tipsFeedback(id, "dismiss") and hides on success', async () => {
    const { api: mockApi } = await import('../api/client')
    renderWithQuery(
      <TipCard tip={mockTip} onDismiss={onDismiss} />,
    )
    fireEvent.click(screen.getByLabelText('Dismiss tip'))
    // onDismiss is NOT called synchronously -- only after mutation succeeds
    expect(onDismiss).not.toHaveBeenCalled()
    await waitFor(() => {
      expect(mockApi.tipsFeedback).toHaveBeenCalledWith('test-tip', 'dismiss')
    })
    await waitFor(() => {
      expect(onDismiss).toHaveBeenCalled()
    })
  })

  it('dismiss failure keeps card visible (onDismiss not called)', async () => {
    const { api: mockApi } = await import('../api/client')
    ;(mockApi.tipsFeedback as ReturnType<typeof vi.fn>).mockRejectedValueOnce(new Error('network'))
    renderWithQuery(
      <TipCard tip={mockTip} onDismiss={onDismiss} />,
    )
    fireEvent.click(screen.getByLabelText('Dismiss tip'))
    await waitFor(() => {
      expect(mockApi.tipsFeedback).toHaveBeenCalledWith('test-tip', 'dismiss')
    })
    // Wait a tick for mutation to settle as error
    await new Promise(r => setTimeout(r, 50))
    expect(onDismiss).not.toHaveBeenCalled()
  })

  it('double-click while in-flight does not duplicate mutation', async () => {
    const { api: mockApi } = await import('../api/client')
    let resolveFn: (v: unknown) => void
    ;(mockApi.tipsFeedback as ReturnType<typeof vi.fn>).mockImplementation(
      () => new Promise(resolve => { resolveFn = resolve })
    )
    renderWithQuery(
      <TipCard tip={mockTip} onDismiss={onDismiss} />,
    )
    const btn = screen.getByLabelText('Dismiss tip')
    fireEvent.click(btn)
    // Wait for the mutation to be in-flight
    await waitFor(() => {
      expect(mockApi.tipsFeedback).toHaveBeenCalledTimes(1)
    })
    fireEvent.click(btn) // second click while pending -- button is disabled
    expect(mockApi.tipsFeedback).toHaveBeenCalledTimes(1) // still 1
    // Resolve and verify onDismiss fires once
    resolveFn!({ ok: true })
    await waitFor(() => {
      expect(onDismiss).toHaveBeenCalledTimes(1)
    })
  })
})

describe('useTipTrigger', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    localStorage.clear()
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  function Harness({ isRunning, suppressed }: { isRunning: boolean; suppressed: boolean }) {
    const { tip } = useTipTrigger(isRunning, suppressed, 'slot-a', false, TURN_ID)
    return <div data-testid="tip-out">{tip ? tip.title : 'none'}</div>
  }

  function BlockedHarness({ blocked }: { blocked: boolean }) {
    const { tip } = useTipTrigger(true, false, 'slot-a', blocked, TURN_ID)
    return <div data-testid="tip-out">{tip ? tip.title : 'none'}</div>
  }

  it('hook blocked=true (temporary session) never fetches or shows a tip', async () => {
    const { api: mockApi } = await import('../api/client')
    ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockResolvedValue({ tip: mockTip, glow: true })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <BlockedHarness blocked={true} />
      </QueryClientProvider>,
    )
    await act(async () => {
      vi.advanceTimersByTime(12000)
      await Promise.resolve()
    })
    expect(screen.getByTestId('tip-out').textContent).toBe('none')
    expect(mockApi.tipsNext).not.toHaveBeenCalled()
  })

  it('flipping blocked=true hides a visible tip on the SAME render (no flash)', async () => {
    const { api: mockApi } = await import('../api/client')
    ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockResolvedValue({ tip: mockTip, glow: true })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { rerender } = render(
      <QueryClientProvider client={qc}>
        <BlockedHarness blocked={false} />
      </QueryClientProvider>,
    )
    await act(async () => {
      vi.advanceTimersByTime(11000)
    })
    await act(async () => {
      await vi.runOnlyPendingTimersAsync()
    })
    expect(screen.getByTestId('tip-out').textContent).toBe(mockTip.title)
    rerender(
      <QueryClientProvider client={qc}>
        <BlockedHarness blocked={true} />
      </QueryClientProvider>,
    )
    expect(screen.getByTestId('tip-out').textContent).toBe('none')
  })

  function FlagHarness() {
    const { tip } = useTipTrigger(true, false, 'slot-a', false, TURN_ID)
    return <div data-testid="tip-out">{tip ? `${tip.title}|${String(tip.docLinkUrlAllowed)}` : 'none'}</div>
  }

  for (const [label, response, expected] of [
    ['doc_link_urls=true marks the tip docLinkUrlAllowed', { tip: mockTip, glow: true, doc_link_urls: true }, 'true'],
    ['a response without doc_link_urls (older gateway) does not', { tip: mockTip, glow: true }, 'false'],
  ] as const) {
    it(label, async () => {
      const { api: mockApi } = await import('../api/client')
      ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockResolvedValue(response)
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      render(
        <QueryClientProvider client={qc}>
          <FlagHarness />
        </QueryClientProvider>,
      )
      await act(async () => {
        vi.advanceTimersByTime(11000)
      })
      await act(async () => {
        await vi.runOnlyPendingTimersAsync()
      })
      expect(screen.getByTestId('tip-out').textContent).toBe(`${mockTip.title}|${expected}`)
    })
  }

  it('hook suppressed=true hides tip (never fetches)', async () => {
    const { api: mockApi } = await import('../api/client')
    ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockResolvedValue({ tip: mockTip, glow: true })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <Harness isRunning={true} suppressed={true} />
      </QueryClientProvider>,
    )
    await act(async () => {
      vi.advanceTimersByTime(11000)
    })
    expect(mockApi.tipsNext).not.toHaveBeenCalled()
    expect(screen.getByTestId('tip-out').textContent).toBe('none')
    expect(localStorage.getItem('kirocrew.tips.lastShownAt')).toBeNull()
  })

  function ErrorHarness() {
    const { tip, error } = useTipTrigger(true, false, 'slot-a', false, TURN_ID)
    return <div data-testid="tip-out">{tip ? tip.title : 'none'}|{error ?? 'no-error'}</div>
  }

  it('names a failed tips read instead of showing nothing', async () => {
    const { api: mockApi } = await import('../api/client')
    ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockRejectedValue(Object.assign(new Error('tips are down'), { status: 500 }))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <ErrorHarness />
      </QueryClientProvider>,
    )
    await act(async () => {
      vi.advanceTimersByTime(11000)
    })
    await act(async () => {
      await vi.runOnlyPendingTimersAsync()
    })
    expect(screen.getByTestId('tip-out').textContent).toBe('none|tips are down')
  })

  it('does not name a 404, a gateway that predates the route', async () => {
    const { api: mockApi } = await import('../api/client')
    ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockRejectedValue(Object.assign(new Error('not found'), { status: 404 }))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <ErrorHarness />
      </QueryClientProvider>,
    )
    await act(async () => {
      vi.advanceTimersByTime(11000)
    })
    await act(async () => {
      await vi.runOnlyPendingTimersAsync()
    })
    expect(screen.getByTestId('tip-out').textContent).toBe('none|no-error')
  })

  it('10s running gate before fetching', async () => {
    const { api: mockApi } = await import('../api/client')
    ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockResolvedValue({ tip: mockTip, glow: true })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <Harness isRunning={true} suppressed={false} />
      </QueryClientProvider>,
    )
    // Before 10s: no fetch
    await act(async () => {
      vi.advanceTimersByTime(5000)
    })
    expect(mockApi.tipsNext).not.toHaveBeenCalled()

    // After 10s: fetch triggers
    await act(async () => {
      vi.advanceTimersByTime(6000)
    })
    await act(async () => {
      await vi.runOnlyPendingTimersAsync()
    })
    expect(screen.getByTestId('tip-out').textContent).toBe('Schedule recurring tasks')
  })

  it('20-min localStorage cap prevents re-show', async () => {
    const { api: mockApi } = await import('../api/client')
    ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockResolvedValue({ tip: mockTip, glow: true })
    // Set lastShownAt to 5 minutes ago (within 20-min window)
    localStorage.setItem('kirocrew.tips.lastShownAt', String(Date.now() - 5 * 60 * 1000))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <Harness isRunning={true} suppressed={false} />
      </QueryClientProvider>,
    )
    await act(async () => {
      vi.advanceTimersByTime(11000)
    })
    // Should not enable fetching due to localStorage cap
    expect(mockApi.tipsNext).not.toHaveBeenCalled()
    expect(screen.getByTestId('tip-out').textContent).toBe('none')
  })

  it('sub-20-minute server cadence overrides the client floor (Codex round-10)', async () => {
    const { api: mockApi } = await import('../api/client')
    ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockResolvedValue({ tip: mockTip, glow: true })
    // Server cadence configured to 1 minute — client gate becomes min(20min, 1min)
    ;(mockApi.tipsStatus as ReturnType<typeof vi.fn>).mockResolvedValue({ enabled_config: true, opted_out: false, cadence_hours: 1 / 60 })
    // Last shown 5 minutes ago: blocked by the 20-min floor, allowed by 1-min cadence
    localStorage.setItem('kirocrew.tips.lastShownAt', String(Date.now() - 5 * 60 * 1000))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <Harness isRunning={true} suppressed={false} />
      </QueryClientProvider>,
    )
    await act(async () => {
      await vi.runOnlyPendingTimersAsync() // let tipsStatus resolve
    })
    await act(async () => {
      vi.advanceTimersByTime(11000)
    })
    await act(async () => {
      await vi.runOnlyPendingTimersAsync()
    })
    expect(mockApi.tipsNext).toHaveBeenCalled()
    expect(screen.getByTestId('tip-out').textContent).toBe('Schedule recurring tasks')
  })

  it('display reports shown feedback (starts server cadence, not a dismiss)', async () => {
    const { api: mockApi } = await import('../api/client')
    ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockResolvedValue({ tip: mockTip, glow: true })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <Harness isRunning={true} suppressed={false} />
      </QueryClientProvider>,
    )
    await act(async () => {
      vi.advanceTimersByTime(11000)
    })
    await act(async () => {
      await vi.runOnlyPendingTimersAsync()
    })
    expect(screen.getByTestId('tip-out').textContent).toBe('Schedule recurring tasks')
    // Exactly one 'shown' report for the displayed tip; no dismiss sent
    const calls = (mockApi.tipsFeedback as ReturnType<typeof vi.fn>).mock.calls
    expect(calls.filter((c: unknown[]) => c[0] === 'test-tip' && c[1] === 'shown')).toHaveLength(1)
    expect(calls.filter((c: unknown[]) => c[1] === 'dismiss')).toHaveLength(0)
  })

  it('shown report failure does not block display (fire-and-forget)', async () => {
    const { api: mockApi } = await import('../api/client')
    ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockResolvedValue({ tip: mockTip, glow: true })
    ;(mockApi.tipsFeedback as ReturnType<typeof vi.fn>).mockRejectedValue(new Error('boom'))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <Harness isRunning={true} suppressed={false} />
      </QueryClientProvider>,
    )
    await act(async () => {
      vi.advanceTimersByTime(11000)
    })
    await act(async () => {
      await vi.runOnlyPendingTimersAsync()
    })
    // Tip still displayed despite the failed shown report
    expect(screen.getByTestId('tip-out').textContent).toBe('Schedule recurring tasks')
  })

  it('pre-cached tip does not display before the 10s enabled gate (remount case)', async () => {
    // A tip cached from a previous mount must not bypass the
    // enabled gate — the display effect requires `enabled`, not just data.
    const { api: mockApi } = await import('../api/client')
    ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockResolvedValue({ tip: mockTip, glow: true })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    // Simulate a stale cached response from a previous mount
    qc.setQueryData(['tips-next'], { tip: mockTip, glow: true })
    render(
      <QueryClientProvider client={qc}>
        <Harness isRunning={true} suppressed={false} />
      </QueryClientProvider>,
    )
    // Before the 10s gate: cached data exists but nothing must display or be reported
    await act(async () => {
      vi.advanceTimersByTime(5000)
    })
    expect(screen.getByTestId('tip-out').textContent).toBe('none')
    expect(mockApi.tipsFeedback).not.toHaveBeenCalled()
  })

  it('unmount removes the cached tips-next query', async () => {
    const { api: mockApi } = await import('../api/client')
    ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockResolvedValue({ tip: mockTip, glow: true })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { unmount } = render(
      <QueryClientProvider client={qc}>
        <Harness isRunning={true} suppressed={false} />
      </QueryClientProvider>,
    )
    await act(async () => {
      vi.advanceTimersByTime(11000)
    })
    await act(async () => {
      await vi.runOnlyPendingTimersAsync()
    })
    expect(qc.getQueryData(['tips-next'])).toBeTruthy()
    unmount()
    // Cached tip must not survive the hook unmount (navigation away from Chat)
    expect(qc.getQueryData(['tips-next'])).toBeUndefined()
  })

  it('switching slots with the same raw id cannot reuse the old scope before the new 10s gate', async () => {
    const { api: mockApi } = await import('../api/client')
    ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockResolvedValue({ tip: mockTip, glow: true })
    function SlotHarness({ slotKey }: { slotKey: string }) {
      const { tip } = useTipTrigger(true, false, slotKey, false, TURN_ID)
      return <div data-testid="tip-out">{tip ? tip.title : 'none'}</div>
    }
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { rerender } = render(
      <QueryClientProvider client={qc}>
        <SlotHarness slotKey="slot-a" />
      </QueryClientProvider>,
    )
    // Tip becomes visible in slot A after the 10s gate
    await act(async () => {
      vi.advanceTimersByTime(11000)
    })
    await act(async () => {
      await vi.runOnlyPendingTimersAsync()
    })
    expect(screen.getByTestId('tip-out').textContent).toBe('Schedule recurring tasks')

    // Switch to slot B (still running): tip must disappear immediately …
    localStorage.clear() // expose an erroneous early B display instead of cadence suppressing it
    vi.mocked(api.tipsFeedback).mockClear()
    rerender(
      <QueryClientProvider client={qc}>
        <SlotHarness slotKey="slot-b" />
      </QueryClientProvider>,
    )
    expect(screen.getByTestId('tip-out').textContent).toBe('none')
    expect(localStorage.getItem('kirocrew.tips.lastShownAt')).toBeNull()
    expect(mockApi.tipsFeedback).not.toHaveBeenCalled()
    // … and must NOT reappear before slot B's own 10s gate elapses
    await act(async () => {
      vi.advanceTimersByTime(5000)
    })
    expect(screen.getByTestId('tip-out').textContent).toBe('none')
    expect(localStorage.getItem('kirocrew.tips.lastShownAt')).toBeNull()
    expect(mockApi.tipsFeedback).not.toHaveBeenCalled()
  })

  it('a provisional null scope cannot flash a cached tip after suppression', async () => {
    const { api: mockApi } = await import('../api/client')
    ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockResolvedValue({ tip: mockTip, glow: true })
    const committedTips: Array<string | null> = []
    function SlotHarness({
      slotKey,
      turnId,
      suppressed,
    }: {
      slotKey: string
      turnId: string | null
      suppressed: boolean
    }) {
      const { tip } = useTipTrigger(true, suppressed, slotKey, false, turnId)
      useLayoutEffect(() => {
        committedTips.push(tip?.title ?? null)
      }, [tip, slotKey, turnId])
      return <div data-testid="tip-out">{tip ? tip.title : 'none'}</div>
    }
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { rerender } = render(
      <QueryClientProvider client={qc}>
        <SlotHarness slotKey="slot-a" turnId={TURN_ID} suppressed={false} />
      </QueryClientProvider>,
    )
    await act(async () => { await vi.advanceTimersByTimeAsync(11000) })
    await act(async () => { await vi.runOnlyPendingTimersAsync() })
    expect(screen.getByTestId('tip-out').textContent).toBe(mockTip.title)

    rerender(
      <QueryClientProvider client={qc}>
        <SlotHarness slotKey="slot-a" turnId={TURN_ID} suppressed />
      </QueryClientProvider>,
    )
    expect(screen.getByTestId('tip-out').textContent).toBe('none')
    expect(qc.getQueryData(['tips-next'])).toBeTruthy()

    committedTips.length = 0
    rerender(
      <QueryClientProvider client={qc}>
        <SlotHarness slotKey="slot-b" turnId={null} suppressed={false} />
      </QueryClientProvider>,
    )
    expect(committedTips).not.toContain(mockTip.title)
    expect(screen.getByTestId('tip-out').textContent).toBe('none')
  })

  it('a losing response writes neither local cadence nor shown feedback', async () => {
    const { api: mockApi } = await import('../api/client')
    let resolveNext: (value: { tip: typeof mockTip; glow: boolean }) => void = () => {}
    ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockReturnValue(new Promise(resolve => { resolveNext = resolve }))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <Harness isRunning suppressed={false} />
      </QueryClientProvider>,
    )
    await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
    expect(mockApi.tipsNext).toHaveBeenCalledTimes(1)
    expect(claimTipSurface(TURN_ID)).toBe(true)
    await act(async () => { resolveNext({ tip: mockTip, glow: true }); await Promise.resolve() })
    await act(async () => { await vi.runOnlyPendingTimersAsync() })

    expect(screen.getByTestId('tip-out').textContent).toBe('none')
    expect(localStorage.getItem('kirocrew.tips.lastShownAt')).toBeNull()
    expect(mockApi.tipsFeedback).not.toHaveBeenCalled()
  })

  it('does not let an old 10s timer cross into a changed raw turn', async () => {
    const { api: mockApi } = await import('../api/client')
    ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockResolvedValue(null)
    function TurnHarness({ turnId }: { turnId: string }) {
      useTipTrigger(true, false, 'slot-a', false, turnId)
      return null
    }
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { rerender } = render(
      <QueryClientProvider client={qc}><TurnHarness turnId="g:1" /></QueryClientProvider>,
    )
    await act(async () => { await vi.advanceTimersByTimeAsync(9000) })
    rerender(<QueryClientProvider client={qc}><TurnHarness turnId="g:2" /></QueryClientProvider>)
    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    expect(mockApi.tipsNext).not.toHaveBeenCalled()
    await act(async () => { await vi.advanceTimersByTimeAsync(9000) })
    expect(mockApi.tipsNext).toHaveBeenCalledTimes(1)
  })

  it('re-arms on a new raw turn even while running stays true', async () => {
    const { api: mockApi } = await import('../api/client')
    ;(mockApi.tipsNext as ReturnType<typeof vi.fn>).mockResolvedValue({ tip: mockTip, glow: true })
    function TurnHarness({ turnId }: { turnId: string }) {
      const { tip } = useTipTrigger(true, false, 'slot-a', false, turnId)
      return <div data-testid="turn-tip">{tip?.title ?? 'none'}</div>
    }
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { rerender } = render(
      <QueryClientProvider client={qc}><TurnHarness turnId="g:1" /></QueryClientProvider>,
    )
    await act(async () => { await vi.advanceTimersByTimeAsync(11000) })
    await act(async () => { await vi.runOnlyPendingTimersAsync() })
    expect(screen.getByTestId('turn-tip').textContent).toBe(mockTip.title)
    localStorage.clear()
    rerender(<QueryClientProvider client={qc}><TurnHarness turnId="g:2" /></QueryClientProvider>)
    expect(screen.getByTestId('turn-tip').textContent).toBe('none')
    await act(async () => { await vi.advanceTimersByTimeAsync(11000) })
    await act(async () => { await vi.runOnlyPendingTimersAsync() })
    expect(screen.getByTestId('turn-tip').textContent).toBe(mockTip.title)
    expect(mockApi.tipsNext).toHaveBeenCalledTimes(2)
  })
})

describe('TipCard expanded reaction', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    vi.mocked(api.tipsFeedback).mockResolvedValue({ ok: true })
  })

  it('counts one expanded when the pill opens, and not again on collapse and reopen', () => {
    renderWithQuery(<TipCard tip={mockTip} onDismiss={vi.fn()} />)
    expect(api.tipsFeedback).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: /Schedule recurring tasks/i }))
    expect(api.tipsFeedback).toHaveBeenCalledTimes(1)
    expect(api.tipsFeedback).toHaveBeenCalledWith('test-tip', 'expanded')
    fireEvent.click(screen.getByRole('button', { name: /collapse/i }))
    fireEvent.click(screen.getByRole('button', { name: /Schedule recurring tasks/i }))
    expect(api.tipsFeedback).toHaveBeenCalledTimes(1)
  })

  it('counts the next expand when the first request failed', async () => {
    vi.mocked(api.tipsFeedback).mockRejectedValueOnce(new Error('offline'))
    renderWithQuery(<TipCard tip={mockTip} onDismiss={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: /Schedule recurring tasks/i }))
    await new Promise((r) => setTimeout(r, 0))
    fireEvent.click(screen.getByRole('button', { name: /collapse/i }))
    fireEvent.click(screen.getByRole('button', { name: /Schedule recurring tasks/i }))
    expect(api.tipsFeedback).toHaveBeenCalledTimes(2)
    expect(api.tipsFeedback).toHaveBeenLastCalledWith('test-tip', 'expanded')
  })

  it('opens the card even when the request fails', async () => {
    vi.mocked(api.tipsFeedback).mockRejectedValue(new Error('network'))
    renderWithQuery(<TipCard tip={mockTip} onDismiss={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: /Schedule recurring tasks/i }))
    expect(screen.getByTestId('tip-body')).toBeInTheDocument()
    await new Promise((r) => setTimeout(r, 0))
  })
})

describe('TipCard action button', () => {
  const onDismiss = vi.fn()

  beforeEach(() => {
    vi.resetAllMocks()
  })

  function LocationProbe() {
    const loc = useLocation()
    return <div data-testid="loc">{loc.pathname + loc.search}</div>
  }

  const actionTip = {
    ...mockTip,
    id: 'split-view',
    action: {
      kind: 'route' as const,
      label: 'Open Split View setting',
      route: '/settings?tab=chat&highlight=chat.split-view-session-grid',
    },
  }

  it('renders no action button when tip.action is absent', () => {
    renderOpen(<TipCard tip={mockTip} onDismiss={onDismiss} />)
    expect(
      screen.queryByRole('button', { name: /Open Split View/i }),
    ).not.toBeInTheDocument()
  })

  it('renders the action button and navigates + acks on click', async () => {
    renderOpen(
      <>
        <TipCard tip={actionTip} onDismiss={onDismiss} />
        <LocationProbe />
      </>,
    )
    const btn = screen.getByRole('button', { name: /Open Split View setting/i })
    expect(btn).toBeInTheDocument()
    fireEvent.click(btn)
    await waitFor(() => {
      expect(screen.getByTestId('loc').textContent).toBe(
        '/settings?tab=chat&highlight=chat.split-view-session-grid',
      )
    })
    expect(api.tipsFeedback).toHaveBeenCalledWith('split-view', 'ack')
    expect(onDismiss).toHaveBeenCalled()
  })

  it('acks once when the Learn more link of a doc-only tip is clicked', () => {
    renderOpen(<TipCard tip={{ ...mockTip, doc: '', doc_link: 'skills.md' }} onDismiss={onDismiss} />)
    const link = screen.getByRole('link', { name: /learn more/i })
    fireEvent.click(link)
    fireEvent.click(link)
    expect(api.tipsFeedback).toHaveBeenCalledTimes(1)
    expect(api.tipsFeedback).toHaveBeenCalledWith('test-tip', 'ack')
    // The link opens a new tab; the card stays.
    expect(onDismiss).not.toHaveBeenCalled()
  })

  it('retries the ack on the next click when the first request failed', async () => {
    ;(api.tipsFeedback as ReturnType<typeof vi.fn>).mockResolvedValue({ ok: true })
    renderOpen(<TipCard tip={{ ...mockTip, doc: '', doc_link: 'skills.md' }} onDismiss={onDismiss} />)
    ;(api.tipsFeedback as ReturnType<typeof vi.fn>).mockRejectedValueOnce(new Error('network'))
    const link = screen.getByRole('link', { name: /learn more/i })
    fireEvent.click(link)
    await waitFor(() => expect(api.tipsFeedback).toHaveBeenCalledTimes(1))
    // Let the rejection settle so the marker is cleared.
    await new Promise((r) => setTimeout(r, 0))
    fireEvent.click(link)
    expect(api.tipsFeedback).toHaveBeenCalledTimes(2)
    expect(api.tipsFeedback).toHaveBeenLastCalledWith('test-tip', 'ack')
    // Now that one succeeded, a further click sends nothing.
    await new Promise((r) => setTimeout(r, 0))
    fireEvent.click(link)
    expect(api.tipsFeedback).toHaveBeenCalledTimes(2)
  })

  it('counts a Learn more click then the action button as one ack', async () => {
    renderOpen(
      <>
        <TipCard tip={actionTip} onDismiss={onDismiss} />
        <LocationProbe />
      </>,
    )
    fireEvent.click(screen.getByRole('link', { name: /learn more/i }))
    fireEvent.click(screen.getByRole('button', { name: /Open Split View setting/i }))
    await waitFor(() => {
      expect(screen.getByTestId('loc').textContent).toBe(
        '/settings?tab=chat&highlight=chat.split-view-session-grid',
      )
    })
    expect(api.tipsFeedback).toHaveBeenCalledTimes(1)
    expect(api.tipsFeedback).toHaveBeenCalledWith('split-view', 'ack')
  })

  it('a tip with neither a button nor a link has nothing that acks', () => {
    renderOpen(<TipCard tip={{ ...mockTip, doc: '', doc_link: '' }} onDismiss={onDismiss} />)
    expect(screen.queryByRole('link', { name: /learn more/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Open Split View/i })).not.toBeInTheDocument()
    expect(api.tipsFeedback).not.toHaveBeenCalled()
  })

  it('renders no button when the action route is off-origin (open-redirect guard)', () => {
    const evil = {
      ...mockTip,
      action: { kind: 'route' as const, label: 'Evil', route: 'https://evil.com' },
    }
    renderOpen(<TipCard tip={evil} onDismiss={onDismiss} />)
    expect(screen.queryByRole('button', { name: /Evil/i })).not.toBeInTheDocument()
  })
})

describe('curated tips in the dashboard language', () => {
  // The server keeps each curated tip's English here; the catalog holds the same
  // English under components.tipCard.curated, plus its translations.
  const curated: Tip[] = JSON.parse(
    readFileSync(join(__dirname, '../../../src/kiro_crew/data/tips_curated.json'), 'utf-8'),
  ).tips
  const browser = curated.find(t => t.id === 'agent-browsing') as Tip
  const copy = zh.components.tipCard.curated

  // Unmount first: a language change repaints every mounted tip outside act().
  afterEach(async () => { cleanup(); await i18next.changeLanguage('en') })

  it('renders a curated tip, its body and its button in the dashboard language', async () => {
    await i18next.changeLanguage('zh-CN')
    renderOpen(<TipCard tip={browser} onDismiss={vi.fn()} />)
    expect(screen.getByText(copy.agent_browsing_title)).toBeInTheDocument()
    expect(screen.getByTestId('tip-body')).toHaveTextContent(copy.agent_browsing_body.replaceAll('**', ''))
    expect(screen.getByRole('button', { name: copy.agent_browsing_action })).toBeInTheDocument()
  })

  it('has a translation for every curated tip, from English that matches the server copy', async () => {
    await i18next.changeLanguage('zh-CN')
    const english = curated.filter((tip) => {
      const shown = localizedTip(tip)
      return shown.title === tip.title || shown.body === tip.body
        || (tip.action != null && shown.action?.label === tip.action.label)
    })
    // A tip listed here has no catalog copy, or its catalog English differs from
    // tips_curated.json: keep the two byte-identical and translate the change.
    expect(english.map(t => t.id)).toEqual([])
  })

  it('holds catalog copy for the curated tips only', () => {
    const expected = curated.flatMap((tip) => {
      const key = tip.id.replaceAll('-', '_')
      return [`${key}_title`, `${key}_body`, ...(tip.action ? [`${key}_action`] : [])]
    })
    expect(Object.keys(enManual.components.tipCard.curated).sort()).toEqual(expected.sort())
  })

  it('keeps the served text of a tip that reuses a curated id with other English', async () => {
    await i18next.changeLanguage('zh-CN')
    // Only the body differs: the whole tip stays as served, never half translated.
    const other = { ...browser, body: 'An edition tip with its own body.' }
    expect(localizedTip(other)).toEqual(other)
  })

  it('shows a fetched curated tip in the dashboard language: the fetch loads its copy', async () => {
    __resetCuratedTipsCache()
    localStorage.clear()
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    await i18next.changeLanguage('zh-CN')
    const tipsNext = api.tipsNext as ReturnType<typeof vi.fn>
    tipsNext.mockClear()
    tipsNext.mockResolvedValue({ tip: browser, glow: true })
    function ShownTip() {
      const { tip, dismiss } = useTipTrigger(true, false, 'slot-a', false, TURN_ID)
      return tip ? <TipCard tip={tip} onDismiss={dismiss} /> : null
    }
    renderWithQuery(<ShownTip />)
    await act(async () => {
      vi.advanceTimersByTime(11000)
    })
    await act(async () => {
      await vi.runOnlyPendingTimersAsync()
    })
    expect(tipsNext).toHaveBeenCalled()
    // Settle the load the fetch started: a tip already shown without its copy
    // does not repaint when the copy arrives, so it would stay in English.
    await act(async () => {
      await loadCuratedTips()
    })
    await act(async () => {
      await vi.runOnlyPendingTimersAsync()
    })
    expect(screen.getByText(copy.agent_browsing_title)).toBeInTheDocument()
  })
})
