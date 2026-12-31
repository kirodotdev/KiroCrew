/**
 * Bot harnesses with the pointer picker (a Radix list): the confirmation a pick opens
 * keeps the focus, though the closing list would hand it back to its picker.
 */
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const mockApi = vi.hoisted(() => ({ members: vi.fn(), updateKirocrewAgent: vi.fn() }))
vi.mock('../api/client', () => ({ api: mockApi }))
vi.mock('../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => false }))

import { useToolUseConfirm } from '../components/agentHarness/useToolUseConfirm'
import { BotsHarnessList } from '../pages/developer/BotsHarnessList'

afterEach(cleanup)

function Page() {
  const { accepts, toolUseDialog } = useToolUseConfirm()
  return (
    <>
      {toolUseDialog}
      <BotsHarnessList
        readout={{ harness: 'kas', source: 'settings', settings_harness: 'kas', pins: {}, harnesses: ['claude', 'kas'] }}
        nameOf={id => (id === 'claude' ? 'Claude Code' : 'Kiro Agent')}
        blocked={() => false}
        accepts={accepts}
      />
    </>
  )
}

it('puts the focus in the confirmation, and back on the picker after Cancel', async () => {
  // Radix calls these when it opens; jsdom has neither.
  Element.prototype.scrollIntoView = vi.fn()
  Element.prototype.hasPointerCapture = vi.fn(() => false)
  mockApi.members.mockResolvedValue({ members: [{ name: 'atlas', slug: 'atlas', slot_key: '', running: false, model: '' }] })
  render(<QueryClientProvider client={new QueryClient()}><Page /></QueryClientProvider>)
  const picker = await screen.findByRole('combobox')
  picker.focus()
  const taken = vi.fn()
  fireEvent.keyDown(picker, { key: 'Enter' })
  const option = await screen.findByRole('option', { name: 'Claude Code' })
  picker.addEventListener('focus', taken)
  fireEvent.keyDown(option, { key: 'Enter' })
  const dialog = await screen.findByRole('dialog')
  await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true))
  // The list's own hand-back would land one task after its close.
  await new Promise(resolve => setTimeout(resolve, 0))
  expect(taken).not.toHaveBeenCalled()
  expect(dialog.contains(document.activeElement)).toBe(true)
  fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
  await waitFor(() => expect(picker).toHaveFocus())
  expect(mockApi.updateKirocrewAgent).not.toHaveBeenCalled()
})
