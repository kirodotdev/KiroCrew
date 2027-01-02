import { afterEach, describe, expect, it, vi } from 'vitest'
import { forwardRef, isValidElement, useImperativeHandle, type ReactElement } from 'react'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import { queryComposer } from '../../../pages/chat/composerFocus'
import { createConnectedTestStore, renderWithProviders } from '../../../test/helpers'
import { sseDisconnected } from '../../../store/dashboardSlice'

/* The step composer is the main chat's ChatInput with the controls a step
 * session takes. ChatInput is stubbed to record what reaches it: the text, the
 * send, the reply history, the agent label and the model chip (or, for a step
 * that cannot change model, its label) arrive, and every control that acts on
 * a chat session does not. */

const seen = vi.hoisted(() => ({ props: null as Record<string, unknown> | null, slot: undefined as string | null | undefined }))
vi.mock('../../ChatInput', async () => {
  const { useSlotId } = await import('../../../providers/SlotContext')
  // The model dropdown's effort slider reads the effort words through ChatInput's re-export.
  const effort = await import('../../../lib/effort')
  function ChatInputStub(props: Record<string, unknown>) {
    seen.props = props
    seen.slot = useSlotId()
    return <textarea aria-label="Reply" data-testid="chat-input-stub" data-composer-input="" />
  }
  return { ...effort, default: ChatInputStub }
})

const composerRoot = vi.hoisted(() => ({ voice: null as { onAutoSubmit?: () => void } | null, stopMic: vi.fn() }))
vi.mock('../../../chat-core/composer/Composer', async importOriginal => {
  const real = await importOriginal<typeof import('../../../chat-core/composer/Composer')>()
  return {
    ...real,
    Composer: forwardRef((props: Parameters<typeof real.Composer>[0], ref) => {
      composerRoot.voice = props.voice ?? null
      useImperativeHandle(ref, () => ({ voice: () => ({ disarmForSend: composerRoot.stopMic }) }))
      return <real.Composer {...props} />
    }),
  }
})

import { KasStepComposer } from './KasStepComposer'
import { focusKasStepBox, kasStepComposerSlot, resetKasStepDrafts } from './kasStepDrafts'

/** What the main chat's composer passes for its session controls; none reaches a step's. */
const CHAT_SESSION_CONTROLS = [
  'onAgentClick', 'onProjectClick', 'approvalMode', 'onAutomationClick',
  'environmentSlot', 'sessionControls', 'onUploadFiles', 'onScreenshot', 'onFileSelect', 'onStop', 'onSteer',
  'canSteer', 'isRunning', 'onContinue', 'onEditLastRequest', 'followUpOptions', 'knowledgeChip', 'contextPct',
  'terminalCommands', 'collapsible',
] as const

const renderComposer = (over: Partial<Parameters<typeof KasStepComposer>[0]> = {}, store = createConnectedTestStore()) =>
  renderWithProviders(
    <KasStepComposer
      workflowId="wf-1"
      nodeId="review"
      path="loop/iter-1/review"
      canReply
      stepRunning={false}
      step="review"
      run="fix-login"
      agent="reviewer"
      model="claude-sonnet"
      effort="high"
      replies={['red', 'no, blue']}
      {...over}
    />,
    { store },
  )

afterEach(() => {
  vi.restoreAllMocks()
  composerRoot.stopMic.mockClear()
  resetKasStepDrafts()
})

describe('KasStepComposer', () => {
  it('hands the shared composer the text, the send, the reply history and the two labels, under its own slot', () => {
    // Given: a step parked for a reply, with two earlier replies, which the person opened
    // When: its composer renders
    renderComposer({ opened: true })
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

  it("is never taken for the chat's own box", () => {
    renderComposer()
    expect(screen.getByTestId('chat-input-stub')).toHaveAttribute('data-composer-input')
    expect(queryComposer()).toBeNull()
  })

  it("names the step, not its agent, in the box's placeholder", () => {
    // Given: a parked list-notes step that runs the wf-design agent
    // When: its composer renders
    renderComposer({ step: 'list-notes', agent: 'wf-design' })
    // Then: the placeholder names the step
    expect(seen.props!.placeholder).toBe('Reply to list-notes…')
  })

  it('never takes the focus when the step parks after the composer opened', () => {
    // Given: a step chat opened while the step runs
    const view = renderComposer({ canReply: false, stepRunning: true, opened: true })
    expect(seen.props!.autoFocusKey).toBeNull()
    // When: the step parks for a reply while the chat stays open
    view.rerender(
      <KasStepComposer workflowId="wf-1" nodeId="review" path="loop/iter-1/review" canReply opened stepRunning={false} step="review" run="fix-login" agent="reviewer" model={null} effort={null} replies={[]} />,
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

  it("puts the step's Mark done and Mark failed in the box's ⋯ menu, not its control row", () => {
    // Given: a step that offers Mark done and Mark failed
    const actions = <span data-testid="decision" />
    // When: its composer renders
    renderComposer({ actions })
    // Then: they reach the shared composer as rows of its ⋯ menu, and nothing is added after the approval-mode chip
    expect(seen.props!.moreMenuRows).toBe(actions)
    expect(seen.props!).not.toHaveProperty('afterApprovalMode')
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

  /** A step session's model reading: Claude Opus at its default level, offered Auto and Opus. */
  const OPUS = {
    model: 'claude-opus-5.5',
    effort: 'medium',
    defaultEffort: 'medium',
    modelOptions: [
      { id: 'auto', name: 'Auto', description: null },
      { id: 'claude-opus-5.5', name: 'Claude Opus 5.5', description: null },
    ],
    effortOptions: ['low', 'medium', 'high'],
  }

  it.each([
    ['a parked step', { canReply: true, stepRunning: false }],
    ['a running step', { canReply: false, stepRunning: true }],
  ])("gives %s the main chat's model chip in place of the label", (_case, state) => {
    // Given: a step whose session reported its models
    // When: its composer renders
    renderComposer({ ...state, modelFields: OPUS })
    // Then: the chip props reach the shared composer, and no label does
    const got = seen.props!
    expect(got).toMatchObject({ modelName: 'claude-opus-5.5', reasoningEffort: 'medium', hasEffort: true, effortIsDefault: true })
    expect(typeof got.onModelClick).toBe('function')
    expect(got.modelBadge).toBeUndefined()
  })

  it('titles a refused reply under the box as a reply that could not be sent, and keeps the draft', async () => {
    // Given: a parked step whose reply the gateway refuses
    vi.spyOn(api, 'kasReplyToStep').mockRejectedValue(new Error('This step is not waiting for a reply.'))
    renderComposer()
    // When: the person types a reply and sends it
    act(() => (seen.props!.onChange as (value: string) => void)('hello'))
    await act(async () => {
      await (seen.props!.onSend as () => Promise<boolean>)()
    })
    // Then: the notice under the box leads with "Could not send the reply.", then the reason, and the draft stays
    const notice = await screen.findByTestId('kas-step-reply-error')
    expect(within(notice).getByText('Could not send the reply.')).toBeInTheDocument()
    expect(notice).toHaveTextContent('This step is not waiting for a reply.')
    expect(seen.props!.value).toBe('hello')
  })

  it('titles a refused model pick under the box as a failed workflow request', async () => {
    // Given: a parked step whose session reported its models, and a gateway that refuses a pick
    vi.spyOn(api, 'kasSetStepModel').mockRejectedValue(new Error('Kiro Agent does not offer that model for this step.'))
    renderComposer({ modelFields: OPUS })
    // When: the person opens the model chip and picks Auto
    act(() => (seen.props!.onModelClick as (r: DOMRect) => void)(new DOMRect(0, 0, 10, 10)))
    fireEvent.click(await screen.findByText('Auto'))
    // Then: the notice under the box leads with "Workflow request failed", then the reason
    const notice = await screen.findByTestId('kas-step-reply-error')
    expect(within(notice).getByText('Workflow request failed')).toBeInTheDocument()
    expect(notice).toHaveTextContent('Kiro Agent does not offer that model for this step.')
  })

  it('shows a refused model pick after a failed send, then the next failed send', async () => {
    // Given: a parked step whose reply failed to send, its text kept, and a gateway that refuses a model pick
    vi.spyOn(api, 'kasReplyToStep').mockRejectedValue(new Error('This step is not waiting for a reply.'))
    vi.spyOn(api, 'kasSetStepModel').mockRejectedValue(new Error('Kiro Agent does not offer that model for this step.'))
    renderComposer({ modelFields: OPUS })
    const send = () => act(async () => { await (seen.props!.onSend as () => Promise<boolean>)() })
    act(() => (seen.props!.onChange as (value: string) => void)('hello'))
    await send()
    // When: the person picks Auto, which is refused too
    act(() => (seen.props!.onModelClick as (r: DOMRect) => void)(new DOMRect(0, 0, 10, 10)))
    fireEvent.click(await screen.findByText('Auto'))
    // Then: the notice says why the pick failed, and the text stays
    await waitFor(() => expect(screen.getByTestId('kas-step-reply-error')).toHaveTextContent('Kiro Agent does not offer that model for this step.'))
    expect(seen.props!.value).toBe('hello')
    // When: the person sends again and that fails too
    await send()
    // Then: the notice is the send's own again
    expect(screen.getByTestId('kas-step-reply-error')).toHaveTextContent('This step is not waiting for a reply.')
  })

  it('sends the reply once "Stop and send" has its last words, and holds it while the box is locked', async () => {
    // Given: a parked step with a dictated reply in its box
    const post = vi.spyOn(api, 'kasReplyToStep').mockResolvedValue({ sent: true })
    const view = renderComposer()
    act(() => (seen.props!.onChange as (value: string) => void)('ship it'))
    // When: the dictation ends as "Stop and send"
    await act(async () => { composerRoot.voice?.onAutoSubmit?.() })
    // Then: the step gets the reply and the box is empty
    await waitFor(() => expect(post).toHaveBeenCalledWith('wf-1', 'review', 'ship it', 'loop/iter-1/review'))
    await waitFor(() => expect(seen.props!.value).toBe(''))
    // When: another one ends after the step stopped waiting
    act(() => (seen.props!.onChange as (value: string) => void)('and tag it'))
    view.rerender(
      <KasStepComposer workflowId="wf-1" nodeId="review" path="loop/iter-1/review" canReply={false} stepRunning step="review" run="fix-login" agent="reviewer" model={null} effort={null} replies={[]} />,
    )
    await act(async () => { composerRoot.voice?.onAutoSubmit?.() })
    // Then: nothing is sent and the words stay
    expect(post).toHaveBeenCalledTimes(1)
    expect(seen.props!.value).toBe('and tag it')
  })

  it('stops the microphone before the reply it dictated goes out, and keeps the words while the gateway is away', async () => {
    // Given: a parked step with a dictated reply in its box, and a gateway that is away
    const post = vi.spyOn(api, 'kasReplyToStep').mockResolvedValue({ sent: true })
    const store = createConnectedTestStore()
    renderComposer({}, store)
    act(() => (seen.props!.onChange as (value: string) => void)('ship it'))
    act(() => { store.dispatch(sseDisconnected()) })
    // When: the dictation sends by itself
    await act(async () => { composerRoot.voice?.onAutoSubmit?.() })
    // Then: the microphone is off, nothing went out and the words stay
    expect(composerRoot.stopMic).toHaveBeenCalledTimes(1)
    expect(post).not.toHaveBeenCalled()
    expect(seen.props!.value).toBe('ship it')
  })

  it('stops the microphone first, then sends', async () => {
    const post = vi.spyOn(api, 'kasReplyToStep').mockResolvedValue({ sent: true })
    renderComposer()
    act(() => (seen.props!.onChange as (value: string) => void)('ship it'))
    await act(async () => { composerRoot.voice?.onAutoSubmit?.() })
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    expect(composerRoot.stopMic.mock.invocationCallOrder[0]).toBeLessThan(post.mock.invocationCallOrder[0])
  })

  it('names the step and the run over the box, for as long as the step waits', () => {
    const view = renderComposer()
    expect(screen.getByTestId('kas-step-reply-target')).toHaveTextContent('Your reply goes to “review” in fix-login.')
    view.rerender(
      <KasStepComposer workflowId="wf-1" nodeId="review" path="loop/iter-1/review" canReply={false} stepRunning step="review" run="fix-login" agent="reviewer" model={null} effort={null} replies={[]} />,
    )
    expect(screen.queryByTestId('kas-step-reply-target')).toBeNull()
  })

  it('takes the caret when "Reply" is pressed for a step that is open already', () => {
    const view = renderComposer()
    expect(screen.getByTestId('chat-input-stub')).not.toHaveFocus()
    act(() => focusKasStepBox(kasStepComposerSlot('wf-1', 'another/step')))
    expect(screen.getByTestId('chat-input-stub')).not.toHaveFocus()
    act(() => focusKasStepBox(kasStepComposerSlot('wf-1', 'loop/iter-1/review')))
    expect(screen.getByTestId('chat-input-stub')).toHaveFocus()
    // and a box that is gone is not asked
    view.unmount()
    expect(() => focusKasStepBox(kasStepComposerSlot('wf-1', 'loop/iter-1/review'))).not.toThrow()
  })

  it('drops the late text of a box the person left once they have written on', () => {
    // Given: a box left while the optimizer rewrites its text, then opened again
    const first = renderComposer()
    act(() => (seen.props!.onChange as (value: string) => void)('fix teh bug'))
    const leftBox = seen.props!.onChange as (value: string) => void
    first.unmount()
    renderComposer()
    expect(seen.props!.value).toBe('fix teh bug')
    // When: the rewrite arrives after the person changed the text
    act(() => (seen.props!.onChange as (value: string) => void)('leave it, close the ticket'))
    act(() => leftBox('Fix the bug.'))
    // Then: their text stays
    expect(seen.props!.value).toBe('leave it, close the ticket')
  })

  it('takes the late text of a box the person left when its text is still the same', () => {
    const first = renderComposer()
    act(() => (seen.props!.onChange as (value: string) => void)('fix teh bug'))
    const leftBox = seen.props!.onChange as (value: string) => void
    first.unmount()
    renderComposer()
    act(() => leftBox('Fix the bug.'))
    expect(seen.props!.value).toBe('Fix the bug.')
  })

  it("shows a finished step's model as a label, the session's reading before the run tree's", () => {
    // Given: a step that no longer runs, whose run tree names another model
    // When: its composer renders
    renderComposer({ canReply: false, stepRunning: false, model: 'claude-sonnet', effort: 'high', modelFields: OPUS })
    // Then: there is no picker, and the label names what the session ran on
    const got = seen.props!
    expect(got).not.toHaveProperty('onModelClick')
    expect((got.modelBadge as ReactElement<{ model: string; effort: string | null }>).props).toEqual({ model: 'claude-opus-5.5', effort: 'medium' })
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
