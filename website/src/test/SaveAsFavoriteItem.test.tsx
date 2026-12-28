/**
 * "Save as favorite" in a session's menu opens Settings ▸ Chat ▸ Favorite sessions
 * with that session named in `favorite_from`, so the editor prefills its form.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import type { ReactNode } from 'react'
import SaveAsFavoriteItem from '../components/SaveAsFavoriteItem'
import * as basePath from '../lib/basePath'
import { FAVORITE_FROM_PARAM, SESSION_FAVORITES_SETTINGS_PATH } from '../lib/sessionFavorites'

function Item({ onSelect, children }: { onSelect?: (event: Event) => void; children?: ReactNode }) {
  return <button type="button" onClick={e => onSelect?.(e.nativeEvent)}>{children}</button>
}

let lastPath = ''
function LocationProbe() {
  const { pathname, search } = useLocation()
  lastPath = `${pathname}${search}`
  return null
}

describe('SaveAsFavoriteItem', () => {
  it('opens the favorites page with the session to copy, its key encoded', () => {
    render(
      <MemoryRouter initialEntries={['/chat']}>
        <SaveAsFavoriteItem Item={Item} slotKey="chat/7 b" />
        <LocationProbe />
      </MemoryRouter>,
    )
    fireEvent.click(screen.getByRole('button', { name: /Save as favorite/ }))
    expect(lastPath).toBe(`${SESSION_FAVORITES_SETTINGS_PATH}&${FAVORITE_FROM_PARAM}=chat%2F7%20b`)
  })

  it('leaves Save as favorite out of a relayed pane', ({ onTestFinished }) => {
    const relay = vi.spyOn(basePath, 'isRelayedPane').mockReturnValue(true)
    onTestFinished(() => relay.mockRestore())
    render(<MemoryRouter><SaveAsFavoriteItem Item={Item} slotKey="s1" /></MemoryRouter>)
    expect(screen.queryByRole('button', { name: /Save as favorite/ })).toBeNull()
  })

  it.each(['/embed/sessions', '/embed/chat/s1', '/popout/chat/s1'])('is left out of a pane that cannot open Settings (%s)', path => {
    render(
      <MemoryRouter initialEntries={[path]}>
        <SaveAsFavoriteItem Item={Item} slotKey="s1" />
      </MemoryRouter>,
    )
    expect(screen.queryByRole('button', { name: /Save as favorite/ })).toBeNull()
  })
})
