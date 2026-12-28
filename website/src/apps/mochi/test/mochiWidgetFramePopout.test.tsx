/**
 * The Mochi panel's "Open in browser" button. The pop-out mints the widget
 * document before it opens a tab (mochiApi `openWidgetExternal`), so a refused
 * mint opens nothing; the panel says so through ErrorNotice next to the
 * widget's title, and the next click that opens clears it.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'

import { api } from '../src/mochiApi'
import { WidgetFrame } from '../src/renderer/WidgetFrame'

afterEach(() => {
  vi.restoreAllMocks()
})

describe('mochi WidgetFrame pop-out', () => {
  it('pops out the built widget document, and says so when it could not', async () => {
    const open = vi.spyOn(api, 'openWidgetExternal').mockResolvedValueOnce(false).mockResolvedValueOnce(true)
    render(<WidgetFrame html="<p>pop</p>" title="Chart" />)
    const button = screen.getByRole('button', { name: 'Open in browser' })

    fireEvent.click(button)
    expect(open).toHaveBeenCalledWith(expect.stringContaining('<p>pop</p>'), 'Chart')
    expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't open this widget in a new tab. Try again.")

    fireEvent.click(button)
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
    expect(open).toHaveBeenCalledTimes(2)
  })
})
