/**
 * A host's own rows in the composer's ⋯ menu (`moreMenuRows`): given, the menu
 * mounts on a composer that would draw none, and lists them.
 */
import { describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, within } from '@testing-library/react'

// A pointer host: "+" is a menu, so the stash and Optimize rows stay in it.
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))
vi.mock('../utils/isTouchDevice', () => ({ isTouchDevice: () => false }))

import ChatInput from '../components/ChatInput'
import { DropdownMenuItem } from '../components/ui/dropdown-menu'
import { renderWithProviders } from './helpers'

const base = { value: '', onChange: vi.fn(), onSend: vi.fn(), onUploadFiles: vi.fn() }

describe("a host's rows in the composer's ⋯ menu", () => {
  it('mount the menu on a composer that draws none, and are listed in it', () => {
    // Given: a pointer composer with uploads, which draws no ⋯ menu
    const { unmount } = renderWithProviders(<ChatInput {...base} />)
    expect(screen.queryByTestId('composer-more-trigger')).toBeNull()
    unmount()
    // When: its host gives it a row of its own and the person opens the menu
    renderWithProviders(<ChatInput {...base} moreMenuRows={<DropdownMenuItem data-testid="host-row">Host row</DropdownMenuItem>} />)
    fireEvent.keyDown(screen.getByTestId('composer-more-trigger'), { key: 'Enter' })
    // Then: the menu lists the host's row
    expect(within(screen.getByRole('menu')).getByTestId('host-row')).toHaveTextContent('Host row')
  })
})
