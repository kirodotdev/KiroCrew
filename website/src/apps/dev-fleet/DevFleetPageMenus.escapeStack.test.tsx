/**
 * The Dev Fleet row menu answers Escape through the Escape stack (issue
 * #25202). It used to close from a document BUBBLE listener, which runs after
 * the stack's document capture listener: with a lower layer open (the sidebar
 * flyout, a list menu), one Escape closed that layer and left the menu open.
 * Now the menu is the newest layer, so one Escape closes only it, and the next
 * one reaches the layer below.
 */
import { describe, it, expect } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'
import { MenuBtn } from './DevFleetPageMenus'

/** A lower layer, registered before the menu opens. */
function Below({ log, priority }: { log: string[]; priority: number }) {
  useEscapeLayer(true, () => { log.push('below'); return 'take' }, priority)
  return null
}

const press = () =>
  act(async () => { fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' }) })

describe('one Escape closes only the Dev Fleet row menu', () => {
  it.each([
    { name: 'flyout', priority: ESCAPE_PRIORITY.flyout },
    { name: 'list menu', priority: ESCAPE_PRIORITY.menu },
  ])('the row menu closes first, then the $name below hears Escape', async ({ priority }) => {
    const log: string[] = []
    render(<><Below log={log} priority={priority} /><MenuBtn items={[{ label: 'Stop', onClick: () => {} }]} /></>)
    fireEvent.click(screen.getByRole('button'))
    expect(screen.getByRole('menu')).toBeInTheDocument()

    await press()
    expect(screen.queryByRole('menu')).toBeNull()
    expect(log).toEqual([])

    await press()
    expect(log).toEqual(['below'])
  })
})
