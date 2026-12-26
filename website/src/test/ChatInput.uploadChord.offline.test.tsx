/**
 * In an embedded pane that is offline the Add button is held, and the
 * Cmd/Ctrl+Shift+U upload chord follows the same rule: no file chooser opens.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { SlotProvider } from '../providers/SlotContext'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))
const mockApi = vi.hoisted(() => ({ skills: vi.fn(), skillTrust: vi.fn(), grantSkillTrust: vi.fn(), fileSearch: vi.fn() }))
vi.mock('../api/client', () => ({ api: mockApi }))

import ChatInput from '../components/ChatInput'

const CHORD = { key: 'U', code: 'KeyU', ctrlKey: true, shiftKey: true }
let pickerOpens: HTMLInputElement[] = []
beforeEach(() => {
  vi.restoreAllMocks()
  mockApi.skills.mockResolvedValue([])
  mockApi.skillTrust.mockResolvedValue({ project: '/work/p', project_key: '/work/p' })
  mockApi.grantSkillTrust.mockResolvedValue({ trusted: true })
  mockApi.fileSearch.mockResolvedValue({ results: [] })
  pickerOpens = []
  vi.spyOn(HTMLInputElement.prototype, 'click').mockImplementation(function (this: HTMLInputElement) { pickerOpens.push(this) })
})

describe('ChatInput upload chord offline', () => {
  it('opens no file chooser while the pane is offline, and opens one once it is back', () => {
    const { store } = renderWithProviders(<SlotProvider slotId="chat-1"><ChatInput value="draft" onChange={vi.fn()} onSend={vi.fn()} onUploadFiles={vi.fn()} /></SlotProvider>)
    const textarea = () => document.querySelector('textarea[data-composer-input]') as HTMLTextAreaElement
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    fireEvent.keyDown(textarea(), CHORD)
    expect(pickerOpens).toHaveLength(0)
    act(() => { store.dispatch(sseConnected()) })
    fireEvent.keyDown(textarea(), CHORD)
    expect(pickerOpens).toHaveLength(1)
  })

  it('closes an Add files menu left open when the pane goes offline', () => {
    const { store } = renderWithProviders(<SlotProvider slotId="chat-1"><ChatInput value="" onChange={vi.fn()} onSend={vi.fn()} onUploadFiles={vi.fn()} onScreenshot={vi.fn()} /></SlotProvider>)
    act(() => { store.dispatch(sseConnected()) })
    fireEvent.click(document.querySelector('[data-ui-location="composer.add-menu"]')!)
    expect(document.querySelector('[data-ui-location="composer.add-menu.upload"]')).not.toBeNull()
    act(() => { store.dispatch(sseDisconnected()) })
    expect(document.querySelector('[data-ui-location="composer.add-menu.upload"]')).toBeNull()
  })
})
