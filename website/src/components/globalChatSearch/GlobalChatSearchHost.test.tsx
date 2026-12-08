import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'

import { renderWithProviders } from '../../test/helpers'
import GlobalChatSearchHost from './GlobalChatSearchHost'
import { closeGlobalChatSearch, openGlobalChatSearch } from './globalChatSearchStore'

// Each open awaits the real React.lazy import of GlobalChatSearchDialog, whose transform
// and module graph can take longer than Testing Library's 1 s default on a loaded worker.
const LAZY_IMPORT_MS = 15_000

afterEach(() => { act(() => closeGlobalChatSearch()) })

describe('GlobalChatSearchHost', () => {
  it('mounts nothing until Search all chats is first opened, then shows the dialog', async () => {
    renderWithProviders(<GlobalChatSearchHost />, { route: '/settings' })
    expect(screen.queryByRole('textbox', { name: 'Search all chats' })).not.toBeInTheDocument()

    act(() => openGlobalChatSearch())

    expect(await screen.findByRole('textbox', { name: 'Search all chats' }, { timeout: LAZY_IMPORT_MS })).toBeInTheDocument()
  })

  it('leaves Escape to the loaded dialog, which closes', async () => {
    renderWithProviders(<GlobalChatSearchHost />, { route: '/settings' })
    act(() => openGlobalChatSearch())
    const input = await screen.findByRole('textbox', { name: 'Search all chats' }, { timeout: LAZY_IMPORT_MS })

    fireEvent.keyDown(input, { key: 'Escape' })

    await waitFor(() => expect(screen.queryByRole('textbox', { name: 'Search all chats' })).not.toBeInTheDocument())
  })

  it('keeps the dialog mounted after it closes, so a later open shows it again', async () => {
    renderWithProviders(<GlobalChatSearchHost />, { route: '/settings' })
    act(() => openGlobalChatSearch())
    await screen.findByRole('textbox', { name: 'Search all chats' }, { timeout: LAZY_IMPORT_MS })
    act(() => closeGlobalChatSearch())
    act(() => openGlobalChatSearch())

    expect(await screen.findByRole('textbox', { name: 'Search all chats' }, { timeout: LAZY_IMPORT_MS })).toBeInTheDocument()
  })
})
