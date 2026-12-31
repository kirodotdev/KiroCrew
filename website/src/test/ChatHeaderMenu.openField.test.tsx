/**
 * Rename and Search in the session menu each open a field that takes the focus.
 * The closing menu gave the focus back to its own button, so what a person typed
 * was lost, and the letters could pick a row of a menu that opened again.
 */
import { useState } from 'react'
import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createTestStore, renderWithProviders } from './helpers'
import { sseConnected } from '../store/dashboardSlice'

vi.mock('../api/client')

import { ChatHeaderMenu } from '../pages/chat/ChatHeaderMenu'

function Host() {
  const [field, setField] = useState('')
  return (
    <>
      <ChatHeaderMenu activeSlot="chat-1-100" agent="default" triggerLabel="My chat"
        onRename={() => setField('name')} onOpenSearch={() => setField('search')} />
      {field && <input aria-label={field} autoFocus onBlur={() => setField('')} />}
    </>
  )
}

describe('ChatHeaderMenu rows that open a field', () => {
  it.each([
    ['Rename', () => screen.findByRole('menuitem', { name: /^Rename/ }), 'name'],
    ['Search', () => screen.findByTestId('chat-header-search'), 'search'],
  ])('%s leaves the focus in its field, and takes what is typed', async (_row, item, name) => {
    const user = userEvent.setup()
    const store = createTestStore()
    store.dispatch(sseConnected())
    renderWithProviders(<Host />, { store })
    fireEvent.keyDown(screen.getByTestId('session-title-menu'), { key: 'Enter' })
    await user.click(await item())
    await waitFor(() => expect(screen.getByLabelText(name)).toHaveFocus())
    // The menu gives the focus back one task after it is gone.
    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull())
    await act(() => new Promise(done => setTimeout(done, 0)))
    await user.keyboard('Delivery')
    expect(screen.getByLabelText(name)).toHaveValue('Delivery')
  })
})
