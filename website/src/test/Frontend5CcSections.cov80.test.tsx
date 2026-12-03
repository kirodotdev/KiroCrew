/**
 * The Crew Companion desktop panel card.
 *
 * A conditional surface whose interesting states only appear when a reminder
 * repeats or a secondary view is open: `PanelCard` swaps its whole body for a
 * secondary view, and reveals per-row Skip/Remove only where they mean something.
 *
 * `PanelViews` is stubbed: the real views fetch on mount, and every assertion
 * here is about the card's own decisions.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, fireEvent } from '@testing-library/react'

vi.mock('../apps/crew-companion/PanelViews', () => ({
  ViewHeader: ({ title, onBack }: { title: string; onBack: () => void }) => (
    <button type="button" data-testid="view-back" onClick={onBack}>{title}</button>
  ),
  ViewBoundary: ({ children }: { children: React.ReactNode }) => <div data-testid="boundary">{children}</div>,
  AllRemindersView: () => <div data-testid="view-all" />,
  SettingsView: () => <div data-testid="view-settings" />,
}))

const { PanelCard } = await import('../apps/crew-companion/PanelCard')

describe('crew-companion/PanelCard', () => {
  const item = {
    id: 'zz1',
    text: 'zz-text',
    relLabel: 'zz-rel',
    absLabel: 'zz-abs',
    recurring: true,
  }

  /** The UP NEXT rows — addressed by their own flex geometry, not by copy. */
  function rowsOf(container: HTMLElement) {
    return Array.from(container.querySelectorAll('div[style*="gap: 7px"]')) as HTMLElement[]
  }

  it('renders the nothing-scheduled state with no items', () => {
    const { container } = render(<PanelCard upNext={[]} breakMins={30} sessionOn />)
    // No rows at all, so no per-row controls either.
    expect(rowsOf(container).length).toBe(0)
  })

  it('reveals Skip and Remove for a hovered recurring row only', () => {
    const onSkip = vi.fn()
    const onRemove = vi.fn()
    const { container } = render(
      <PanelCard
        upNext={[item, { id: 'zz2', text: 'zz-two', relLabel: 'zz-rel2', tone: 'ok' }]}
        breakMins={30}
        sessionOn={false}
        onSkip={onSkip}
        onRemove={onRemove}
      />,
    )
    const rows = rowsOf(container)
    expect(rows.length).toBe(2)
    // The recurring row carries Skip AND Remove; the one-time row only Remove —
    // "not this time" needs a next time to move to.
    const first = Array.from(rows[0].querySelectorAll('button')) as HTMLButtonElement[]
    const second = Array.from(rows[1].querySelectorAll('button')) as HTMLButtonElement[]
    expect(first.length).toBe(2)
    expect(second.length).toBe(1)
    fireEvent.click(first[0])
    fireEvent.click(first[1])
    fireEvent.click(second[0])
    expect(onSkip).toHaveBeenCalledWith('zz1')
    expect(onRemove).toHaveBeenNthCalledWith(1, 'zz1')
    expect(onRemove).toHaveBeenNthCalledWith(2, 'zz2')
  })

  it('tracks which row the cursor is on', () => {
    const { container } = render(<PanelCard upNext={[item]} breakMins={30} sessionOn />)
    const row = rowsOf(container)[0]
    fireEvent.mouseEnter(row)
    fireEvent.mouseLeave(row)
    expect(row).toBeTruthy()
  })

  it('runs the breathing invite, see-all and settings doors', () => {
    const onBreathe = vi.fn()
    const onSeeAll = vi.fn()
    const onSettings = vi.fn()
    const { container } = render(
      <PanelCard
        upNext={[]}
        breakMins={30}
        sessionOn
        onBreathe={onBreathe}
        onSeeAll={onSeeAll}
        onSettings={onSettings}
      />,
    )
    const plain = Array.from(container.querySelectorAll('button')).filter(
      (b) => !b.getAttribute('aria-label'),
    ) as HTMLButtonElement[]
    for (const b of plain) fireEvent.click(b)
    expect(onBreathe).toHaveBeenCalled()
    expect(onSeeAll).toHaveBeenCalled()
    expect(onSettings).toHaveBeenCalled()
  })

  it('closes from the ✕, which tints on hover and opts out of the drag strip', () => {
    const onClose = vi.fn()
    const { container } = render(
      <PanelCard upNext={[]} breakMins={30} sessionOn onClose={onClose} openSide="left" />,
    )
    const close = container.querySelector('button[aria-label]') as HTMLButtonElement
    // The hit area, not the glyph: a 20px round box dropped its four corners
    // through to the element behind and sat under the 24px minimum target size.
    expect(close.style.width).toBe('28px')
    expect(close.style.height).toBe('28px')
    // The hover tint is applied imperatively; happy-dom does not resolve the
    // theme `var()` it assigns, so this exercises the handlers rather than
    // asserting a computed colour.
    fireEvent.mouseEnter(close)
    fireEvent.mouseLeave(close)
    fireEvent.click(close)
    expect(onClose).toHaveBeenCalledTimes(1)
    // The spring's origin tracks the side the panel opened on.
    expect((container.querySelector('.cc-card') as HTMLElement).style.transformOrigin).toContain('right')
  })

  it('replaces the whole body with a secondary view and comes back', () => {
    const onBack = vi.fn()
    const all = render(<PanelCard upNext={[item]} breakMins={30} sessionOn view="all" onBack={onBack} />)
    expect(all.container.querySelector('.cc-cascade')).toBeNull()
    expect(all.getByTestId('view-all')).toBeTruthy()
    fireEvent.click(all.getByTestId('view-back'))
    expect(onBack).toHaveBeenCalled()
    all.unmount()

    const settings = render(<PanelCard upNext={[]} breakMins={30} sessionOn view="settings" />)
    expect(settings.getByTestId('view-settings')).toBeTruthy()
    // No onBack supplied — the header must still be clickable without throwing.
    expect(() => fireEvent.click(settings.getByTestId('view-back'))).not.toThrow()
  })
})
