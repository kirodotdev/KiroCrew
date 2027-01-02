import { describe, it, expect, vi, beforeEach } from 'vitest'
import { useState } from 'react'
import { screen, fireEvent, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { SlotProvider } from '../providers/SlotContext'

/* The composer's "+" menu holds a chat's "Use workflows" row while the chat's
 * selection-capabilities read carries the option, and no row otherwise. */
const mockApi = vi.hoisted(() => ({
  skills: vi.fn(),
  skillTrust: vi.fn(),
  grantSkillTrust: vi.fn(),
  fileSearch: vi.fn(),
  chatSlotSelectionCapabilities: vi.fn(),
  chatSlotWorkflowLaunch: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))
const device = vi.hoisted(() => ({ touch: false }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => device.touch }))
vi.mock('../utils/isTouchDevice', () => ({ isTouchDevice: () => device.touch }))

import ChatInput from '../components/ChatInput'

beforeEach(() => {
  vi.restoreAllMocks()
  vi.clearAllMocks()
  localStorage.clear()
  device.touch = false
  mockApi.skills.mockResolvedValue([])
  mockApi.skillTrust.mockResolvedValue({ project: '/work/p', project_key: '/work/p' })
  mockApi.grantSkillTrust.mockResolvedValue({ trusted: true })
  mockApi.fileSearch.mockResolvedValue({ results: [] })
  mockApi.chatSlotSelectionCapabilities.mockReset()
  mockApi.chatSlotWorkflowLaunch.mockReset()
})

function Host({ collapsible = false, typedCommandMenus }: { collapsible?: boolean; typedCommandMenus?: boolean }) {
  const [val, setVal] = useState('')
  return (
    <SlotProvider slotId="chat-1">
      <ChatInput value={val} onChange={setVal} onSend={vi.fn()} onUploadFiles={vi.fn()} collapsible={collapsible} typedCommandMenus={typedCommandMenus} />
    </SlotProvider>
  )
}

describe('ChatInput "+" menu, Use workflows row', () => {
  it("holds the row with the chat's value while the chat offers the option", async () => {
    // Given: a chat whose session offers Use workflows on the default
    mockApi.chatSlotSelectionCapabilities.mockResolvedValue({
      known: true,
      workflow_launch: { value: 'when-asked', options: [{ value: 'when-asked', name: 'When asked' }, { value: 'delegate-all', name: 'Delegate all work' }] },
    })
    renderWithProviders(<Host />)

    // When: the person opens the "+" menu
    fireEvent.click(screen.getByLabelText('Add files & options'))

    // Then: the menu holds the row for this chat, below Sketch
    const row = await screen.findByRole('button', { name: /Use workflows/ })
    expect(row).toHaveTextContent('Only when asked')
    expect(mockApi.chatSlotSelectionCapabilities.mock.calls[0][0]).toBe('chat-1')
    expect(screen.getByText('Sketch').compareDocumentPosition(row) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('holds the row on a phone, in the same menu, and sets a pick from there', async () => {
    // Given: the chat page's composer on a phone, for a chat that offers Use workflows
    device.touch = true
    const options = [{ value: 'when-asked', name: 'When asked' }, { value: 'delegate-all', name: 'Delegate all work' }]
    mockApi.chatSlotSelectionCapabilities.mockResolvedValue({ known: true, workflow_launch: { value: 'when-asked', options } })
    mockApi.chatSlotWorkflowLaunch.mockResolvedValue({ ok: true, workflow_launch: { value: 'delegate-all', options } })
    renderWithProviders(<Host collapsible />)

    // When: the person taps "+", opens the row and picks a value
    fireEvent.click(screen.getByLabelText('Add files & options'))
    fireEvent.click(await screen.findByRole('button', { name: /Use workflows/ }))
    fireEvent.click(screen.getByRole('radio', { name: 'As much as possible' }))

    // Then: the pick is sent for this chat and the row shows it
    await waitFor(() => expect(mockApi.chatSlotWorkflowLaunch).toHaveBeenCalledWith('chat-1', 'delegate-all'))
    expect(await screen.findByRole('button', { name: /Use workflows/ })).toHaveTextContent('As much as possible')
  })

  it("holds no row in the Side Chat's box, where a pick would change the chat beside it", async () => {
    // The Side Chat's box sits under its parent chat's slot, with the typed command menus off.
    mockApi.chatSlotSelectionCapabilities.mockResolvedValue({ known: true, workflow_launch: { value: 'when-asked', options: [{ value: 'when-asked', name: 'When asked' }] } })
    renderWithProviders(<Host typedCommandMenus={false} />)
    fireEvent.click(screen.getByLabelText('Add files & options'))
    await screen.findByText('Upload file')
    expect(mockApi.chatSlotSelectionCapabilities).not.toHaveBeenCalled()
    expect(screen.queryByTestId('kas-workflow-launch-row')).not.toBeInTheDocument()
  })

  it('holds no row for a chat that offers no option', async () => {
    // Given: a chat whose session offers no Use workflows option
    mockApi.chatSlotSelectionCapabilities.mockResolvedValue({ known: true })
    const { queryClient } = renderWithProviders(<Host />)

    // When: the person opens the "+" menu and the chat's read answers
    fireEvent.click(screen.getByLabelText('Add files & options'))
    await screen.findByText('Upload file')
    await waitFor(() => expect(queryClient.getQueryData(['slot-selection-capabilities', 'chat-1'])).toEqual({ known: true }))

    // Then: the menu holds its other rows and no Use workflows row
    expect(screen.getByText('Sketch')).toBeInTheDocument()
    expect(screen.queryByTestId('kas-workflow-launch-row')).not.toBeInTheDocument()
    expect(screen.queryByText('Use workflows')).not.toBeInTheDocument()
  })
})
