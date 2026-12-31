import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent } from '@testing-library/react'
import ChatInput from '../../components/ChatInput'
import { defaultProps, stateWithApproval } from '../../test/approvalCardFixtures'
import { createTestStore, renderWithProviders } from '../../test/helpers'
import CrewComposer from './CrewComposer'

/* A Bot's chat composer (the real one, not a stub) follows Settings -> Chat ->
 * Show Pasted Text in Full as the Sessions chat does. Its host, ChatPane,
 * passes no `showFullPastes` prop, so the composer's own read of the stored
 * choice is the only thing that can keep a long paste as text here. */

const pasteText = (textarea: HTMLElement, text: string) =>
  fireEvent.paste(textarea, { clipboardData: { types: ['text/plain'], items: [], getData: () => text } })

// Over both collapse thresholds (4 lines, >200 chars): only the setting decides.
const big = `${'x'.repeat(250)}\nsecond\nthird\nfourth`

beforeEach(() => {
  ;(document as unknown as { execCommand: (...a: unknown[]) => boolean }).execCommand = vi.fn(() => false)
})

describe("a Bot's chat composer and Show Pasted Text in Full", () => {
  it('collapses a large paste into a chip with the setting off (the default)', () => {
    const onChange = vi.fn()
    const onPasteBlocksChange = vi.fn()
    renderWithProviders(<CrewComposer value="" onChange={onChange} onSend={vi.fn()} onPasteBlocksChange={onPasteBlocksChange} />)
    pasteText(screen.getByRole('textbox'), big)
    expect(onPasteBlocksChange).toHaveBeenCalledWith([expect.objectContaining({ seq: 1, lines: 4, content: big })])
  })

  it('keeps a large paste as full text with the setting on', () => {
    localStorage.setItem('mc-chat-config', JSON.stringify({ showFullPastes: true }))
    const onChange = vi.fn()
    const onPasteBlocksChange = vi.fn()
    renderWithProviders(<CrewComposer value="" onChange={onChange} onSend={vi.fn()} onPasteBlocksChange={onPasteBlocksChange} />)
    // Trailing blank lines make the paste handler insert the cleaned text itself,
    // so the full text is observable here rather than left to the browser.
    pasteText(screen.getByRole('textbox'), `${big}\n\n`)
    expect(onChange).toHaveBeenCalledWith(big)
    expect(onPasteBlocksChange).not.toHaveBeenCalled()
  })
})

describe('the approval card for a call the safety check flagged', () => {
  const flagged = () => {
    const state = stateWithApproval()
    const card = state.chat!.messages[1]
    card.meta = { ...card.meta, safety_flagged: '1', safety_flag_reason: 'It sends a message.' }
    return { store: createTestStore(state) }
  }

  it("says why in a Bot's chat, which draws no row above it", () => {
    renderWithProviders(<CrewComposer {...defaultProps} />, flagged())
    expect(screen.getByTestId('approval-card')).toContainElement(screen.getByTestId('safety-flag'))
    expect(screen.getByTestId('safety-flag')).toHaveTextContent('It sends a message.')
  })

  it.each([
    ['says in the main chat only that it was flagged, as the row above the card says why', "Kiro's safety check flagged this: It sends a message.", true, "Kiro's safety check flagged this step."],
    ['says why in the main chat too when the loaded page starts at the card', 'Another notice.', true, 'Flagged: It sends a message.'],
    ['says why in a split pane, which does not draw that row', "Kiro's safety check flagged this: It sends a message.", false, 'Flagged: It sends a message.'],
  ])('%s', (_, content, safetyReasonAbove, says) => {
    const given = flagged()
    const { messages } = given.store.getState().chat
    const row = { ...messages[1], role: 'system', content, meta: undefined }
    const state = stateWithApproval()
    state.chat!.messages = [messages[0], row, messages[1]] as never
    renderWithProviders(<ChatInput {...defaultProps} safetyReasonAbove={safetyReasonAbove} />, { store: createTestStore(state) })
    expect(screen.getByTestId('approval-card')).toContainElement(screen.getByTestId('safety-flag'))
    expect(screen.getByTestId('safety-flag').textContent).toBe(says)
  })

  it.each([
    ['the main chat', <ChatInput {...defaultProps} safetyReasonAbove />],
    ["a Bot's chat", <CrewComposer {...defaultProps} />],
  ])("says in %s that a sub-agent's call was flagged, which comes with no reason", (_, view) => {
    const state = stateWithApproval()
    const card = state.chat!.messages[1]
    card.meta = { ...card.meta, safety_flagged: '1' }
    renderWithProviders(view, { store: createTestStore(state) })
    expect(screen.getByTestId('approval-card')).toContainElement(screen.getByTestId('safety-flag'))
    expect(screen.getByTestId('safety-flag').textContent).toBe("Kiro's safety check flagged this step.")
  })

  it('says why in the main chat too when the card is older than the loaded page', () => {
    const state = stateWithApproval()
    const { tool_input } = state.chat!.messages[1].meta!
    state.chat!.messages.splice(1)
    state.dashboard!.slots[0].pending_approval_info = {
      tool: 'Running: ls /tmp', request_id: 'ap-123', request_mid: 'mid-123', outlives_turn: '1',
      card: { tool_input, safety_flagged: '1', safety_flag_reason: 'It sends a message.' },
    } as never
    renderWithProviders(<ChatInput {...defaultProps} safetyReasonAbove />, { store: createTestStore(state) })
    expect(screen.getByTestId('approval-card')).toContainElement(screen.getByTestId('safety-flag'))
  })
})
