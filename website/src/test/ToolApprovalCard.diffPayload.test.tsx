/**
 * The chat approval card draws a file edit's unified diff with the diff line
 * styles the other approval cards use; any other input keeps its word boxes.
 */
import { describe, it, expect, vi } from 'vitest'
import { screen } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import ChatInput from '../components/ChatInput'
import { defaultProps, stateWithApproval } from './approvalCardFixtures'

vi.mock("@radix-ui/react-dropdown-menu", async () => await import("./__mocks__/@radix-ui/react-dropdown-menu"))

function renderWithInput(toolInput: string) {
  const state = stateWithApproval()
  Object.assign(state.chat!.messages[1].meta!, { is_shell: '', tool_kind: 'edit', tool_name: 'fs_write', tool_input: toolInput, full_command: undefined, base_command: undefined })
  renderWithProviders(<ChatInput {...defaultProps} />, { store: createTestStore(state) })
  return screen.getByTestId('approval-input').querySelector('pre')!
}

describe('the approval card input', () => {
  it('colours the added and removed lines of an edit diff, keeping every character', () => {
    const diff = '--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,2 @@\n keep\n-old line\n+new line'
    const pre = renderWithInput(diff)
    expect(pre.querySelector('[data-diff-line="add"]')!.textContent).toBe('+new line')
    expect(pre.querySelector('[data-diff-line="del"]')!.textContent).toBe('-old line')
    expect(pre.textContent).toBe(diff)
  })

  it('keeps a diff longer than the word-box limit as plain text', () => {
    const diff = '--- /dev/null\n+++ b/big.txt\n@@ -0,0 +1,8000 @@\n' + Array(8000).fill('+x').join('\n')
    const pre = renderWithInput(diff)
    expect(pre.querySelector('[data-diff-line]')).toBeNull()
    expect(pre.textContent).toBe(diff)
  })

  it('keeps the word boxes for an input that is not a diff', () => {
    const pre = renderWithInput('path=notes.txt mode=append')
    expect(pre.querySelector('[data-diff-line]')).toBeNull()
    expect(pre.querySelectorAll('[data-token]').length).toBe(2)
  })
})
