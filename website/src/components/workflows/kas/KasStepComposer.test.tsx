import { describe, expect, it, vi } from 'vitest'
import { isValidElement } from 'react'

import { renderWithProviders } from '../../../test/helpers'

/* The step composer is the main chat's ChatInput with the controls a step
 * session takes. ChatInput is stubbed to record what reaches it: the text, the
 * send, the reply history and the two shelf labels arrive, and every control
 * that acts on a chat session does not. */

const seen = vi.hoisted(() => ({ props: null as Record<string, unknown> | null, slot: undefined as string | null | undefined }))
vi.mock('../../ChatInput', async () => {
  const { useSlotId } = await import('../../../providers/SlotContext')
  function ChatInputStub(props: Record<string, unknown>) {
    seen.props = props
    seen.slot = useSlotId()
    return <div data-testid="chat-input-stub" />
  }
  return { default: ChatInputStub }
})

import { KasStepComposer, kasStepComposerSlot } from './KasStepComposer'

/** What the main chat's composer passes for its session controls; none reaches a step's. */
const CHAT_SESSION_CONTROLS = [
  'onAgentClick', 'onModelClick', 'onProjectClick', 'approvalMode', 'onAutomationClick', 'afterApprovalMode',
  'environmentSlot', 'sessionControls', 'onUploadFiles', 'onScreenshot', 'onFileSelect', 'onStop', 'onSteer',
  'canSteer', 'isRunning', 'onContinue', 'onEditLastRequest', 'followUpOptions', 'knowledgeChip', 'contextPct',
  'terminalCommands', 'collapsible',
] as const

const renderComposer = (over: Partial<Parameters<typeof KasStepComposer>[0]> = {}) =>
  renderWithProviders(
    <KasStepComposer
      workflowId="wf-1"
      nodeId="review"
      path="loop/iter-1/review"
      canReply
      stepRunning={false}
      agent="reviewer"
      model="claude-sonnet"
      effort="high"
      replies={['red', 'no, blue']}
      {...over}
    />,
  )

describe('KasStepComposer', () => {
  it('hands the shared composer the text, the send, the reply history and the two labels, under its own slot', () => {
    // Given: a step parked for a reply, with two earlier replies
    // When: its composer renders
    renderComposer()
    // Then: the shared composer gets them, bound to a slot no chat carries
    const got = seen.props!
    expect(got.value).toBe('')
    expect(typeof got.onSend).toBe('function')
    expect(got.disabled).toBe(false)
    expect(got.sentMessages).toEqual([{ text: 'red' }, { text: 'no, blue' }])
    expect(got.inputAriaLabel).toBe('Reply to this step')
    expect(isValidElement(got.agentBadge)).toBe(true)
    expect(isValidElement(got.modelBadge)).toBe(true)
    expect(seen.slot).toBe(kasStepComposerSlot('wf-1', 'loop/iter-1/review'))
    expect(seen.slot?.startsWith('kas-step:')).toBe(true)
    expect(got.autoFocusKey).toBe(seen.slot)
    expect(typeof got.connected).toBe('boolean')
  })

  it('never takes the focus when the step parks after the composer opened', () => {
    // Given: a step chat opened while the step runs
    const view = renderComposer({ canReply: false, stepRunning: true })
    expect(seen.props!.autoFocusKey).toBeNull()
    // When: the step parks for a reply while the chat stays open
    view.rerender(
      <KasStepComposer workflowId="wf-1" nodeId="review" path="loop/iter-1/review" canReply stepRunning={false} agent="reviewer" model={null} effort={null} replies={[]} />,
    )
    // Then: the box takes replies but its focus key stays unset, so it does not focus itself
    expect(seen.props!.disabled).toBe(false)
    expect(seen.props!.autoFocusKey).toBeNull()
  })

  it("passes none of the chat session's controls, nor its slash menus or approval band", () => {
    // Given: any step
    // When: its composer renders
    renderComposer()
    // Then: no session control reaches the shared composer, and the chat-only chrome is off
    const got = seen.props!
    for (const key of CHAT_SESSION_CONTROLS) expect(got).not.toHaveProperty(key)
    expect(got.typedCommandMenus).toBe(false)
    expect(got.slotApprovalChrome).toBe(false)
  })

  it('locks the box with the reason while the step is not waiting for a reply', () => {
    // Given: a running step, then an idle one
    // When: each composer renders
    renderComposer({ canReply: false, stepRunning: true })
    const running = seen.props!
    renderComposer({ canReply: false, stepRunning: false })
    const idle = seen.props!
    // Then: both are locked, each saying why
    expect(running.disabled).toBe(true)
    expect(running.lockedPlaceholder).toBe('You can reply once this step asks for your input.')
    expect(idle.disabled).toBe(true)
    expect(idle.lockedPlaceholder).toBe("This step isn't waiting for a reply.")
  })

  it('draws no shelf label for a step that names no agent or model', () => {
    // Given: a step with neither an agent nor a model
    // When: its composer renders
    renderComposer({ agent: null, model: null })
    // Then: neither label is passed
    expect(seen.props!.agentBadge).toBeUndefined()
    expect(seen.props!.modelBadge).toBeUndefined()
  })
})
