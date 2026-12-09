/**
 * The connections card's warning bubble answers Escape through the Escape
 * stack (issue #25202). It used to close from a document BUBBLE listener,
 * which runs after the stack's document capture listener: with a lower layer
 * open (the sidebar flyout, a list menu), one Escape closed that layer and
 * left the bubble open. Now the bubble is the newest layer: one Escape closes
 * only it, and the next one reaches the layer below.
 * The channel page's listen-mode menu has its case beside the mocks it needs
 * (ChannelPage.menuKeyboard.test.tsx).
 */
import { describe, it, expect } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { PrerequisiteTip } from '../pages/connections/ConnectionsPageCard'

/** A lower layer, as the sidebar flyout or a list menu registers one. It is
 *  rendered before the bubble, so it registers first, as a layer open
 *  before the bubble. */
function Below({ log, priority }: { log: string[]; priority: number }) {
  useEscapeLayer(true, () => { log.push('below'); return 'take' }, priority)
  return null
}

const press = () =>
  act(async () => { fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' }) })

describe('one Escape closes only the connections warning bubble', () => {
  it.each([
    { name: 'flyout', priority: ESCAPE_PRIORITY.flyout },
    { name: 'list menu', priority: ESCAPE_PRIORITY.menu },
  ])('the bubble closes first, then the $name below hears Escape', async ({ priority }) => {
    const log: string[] = []
    render(<><Below log={log} priority={priority} /><PrerequisiteTip label="Before you connect" heading="Before you connect" text="Turn on the API first." /></>)
    fireEvent.click(screen.getByRole('button', { name: 'Before you connect' }))
    expect(screen.getByRole('tooltip')).toBeInTheDocument()

    await press()
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(log).toEqual([])

    await press()
    expect(log).toEqual(['below'])
  })

  it('hands focus back to the icon when Escape is pressed inside an open bubble', async () => {
    render(<PrerequisiteTip label="Before you connect" heading="Before you connect" text="Turn on the API first." link={{ href: 'https://example.com/docs', label: 'Read the docs' }} />)
    const icon = screen.getByRole('button', { name: 'Before you connect' })
    fireEvent.click(icon)
    const link = screen.getByRole('link', { name: 'Read the docs' })
    link.focus()

    await press()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(icon).toHaveFocus()
  })
})
