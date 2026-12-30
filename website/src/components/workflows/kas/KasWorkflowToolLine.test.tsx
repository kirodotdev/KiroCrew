import { afterEach, describe, expect, it } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'

import { SlotProvider } from '../../../providers/SlotContext'
import { switchSlot } from '../../../store/chatSlice'
import { createTestStore, renderWithProviders } from '../../../test/helpers'
import type { ChatMessage } from '../../../types'
import type { KasWorkflowToolKind } from './kasChatParts'
import { getKasSelection, resetKasSelections } from './kasSelection'
import { KasWorkflowToolLine } from './KasWorkflowToolLine'

afterEach(resetKasSelections)

/** The line of one workflow tool call in the open chat `chat-1`, or in a split
 *  pane of it, whose recorded output is `output`. */
function draw(kind: KasWorkflowToolKind, output: unknown, { pane = false } = {}) {
  const store = createTestStore()
  store.dispatch(switchSlot('chat-1'))
  const message = { role: 'tool', content: 'workflow tool', meta: { output: typeof output === 'string' ? output : JSON.stringify(output) } } as unknown as ChatMessage
  const line = <KasWorkflowToolLine message={message} kind={kind} fallback={<p>the plain tool line</p>} />
  renderWithProviders(pane ? <SlotProvider slotId="chat-1">{line}</SlotProvider> : line, { store })
  return store
}

describe('KasWorkflowToolLine', () => {
  it.each([
    ['inspect', 'Checked workflow'],
    ['update', 'Revised workflow plan'],
    ['save', 'Saved workflow definition'],
    ['report', 'Reported to workflow'],
  ] as const)('names what a %s call did, and opens the run it acted on', (kind, label) => {
    const store = draw(kind, { workflowId: 'wf_1a2b' })
    expect(screen.getByTestId('kas-tool-row')).toHaveTextContent(label)
    fireEvent.click(screen.getByRole('button', { name: 'Open run' }))
    expect(getKasSelection('chat-1')).toEqual({ workflowId: 'wf_1a2b' })
    expect(store.getState().chat.activityOpen).toBe(true)
  })

  it('offers no Open run in a split pane, whose side panel shows the main chat', () => {
    draw('update', { workflowId: 'wf_1a2b' }, { pane: true })
    expect(screen.queryByRole('button', { name: 'Open run' })).toBeNull()
  })

  it('says a workflow that validated is valid', () => {
    draw('validate', { valid: true })
    expect(screen.getByTestId('kas-tool-valid')).toHaveTextContent('valid')
    expect(screen.queryByTestId('kas-tool-invalid')).toBeNull()
  })

  it.each([
    ['text that is not JSON', 'Validation finished.'],
    ['JSON that was cut short', '{"valid": tr'],
    ['JSON with no verdict', { checked: 3 }],
  ])('keeps the plain tool line for a validate call that answered with %s', (_what, output) => {
    draw('validate', output)
    expect(screen.getByText('the plain tool line')).toBeInTheDocument()
    expect(screen.queryByTestId('kas-workflow-tool-line')).toBeNull()
  })
})
