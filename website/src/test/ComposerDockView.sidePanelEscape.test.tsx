/**
 * The main composer gets the side panel close only while the panel is open on
 * the main chat page (docs/decisions/2026-12-03-a-bare-escape-in-the-message-box-closes-the-open-chat-side-panel.md).
 * The dock is rendered with its children stubbed, as in ChatPage.composerDock.test.tsx.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render } from '@testing-library/react'
import { forwardRef, type ReactNode } from 'react'

type Captured = Record<string, (...args: never[]) => unknown> & Record<string, unknown>
const seen = vi.hoisted(() => ({} as Record<string, Captured | null>))

vi.mock('../components/AgentDropdownList', () => ({
  default: () => null,
  isCrewmateChat: () => true,
  DefaultAgentRow: () => null,
  defaultWriteKind: () => 'agent',
  ManageAgentsFooter: (p: Captured) => { seen.manageAgents = p; return null },
}))
vi.mock('../components/ProjectPicker', () => ({ default: (p: Captured & { footer?: ReactNode }) => { seen.projectPicker = p; return <>{p.footer}</> } }))
vi.mock('../components/ProjectAwsProfile', () => ({ ProjectAwsProfileSection: (p: Captured) => { seen.awsProfile = p; return null } }))
// The model picker's props are captured; a case that sets `realModelPicker.on` also
// draws the real picker, to see which session switches the dock's props give it.
const realModelPicker = vi.hoisted(() => ({ on: false }))
vi.mock('../components/ModelEffortDropdown', async (orig) => {
  const { default: RealModelEffortDropdown } = await orig<typeof import('../components/ModelEffortDropdown')>()
  return {
    default: (p: Captured) => {
      seen.modelDropdown = p
      return realModelPicker.on ? <RealModelEffortDropdown {...(p as unknown as Parameters<typeof RealModelEffortDropdown>[0])} /> : null
    },
  }
})
vi.mock('../components/ChatInput', () => ({ default: (p: Captured) => { seen.chatInput = p; return null } }))
vi.mock('../components/SessionControlHost', () => ({ default: (p: Captured) => { seen.sessionControl = p; return null } }))
vi.mock('../components/ErrorNotice', () => ({ default: () => null }))
vi.mock('../components/KiroSignInPrompt', () => ({ default: () => null }))
vi.mock('../components/FollowUpCard', () => ({ default: (p: Captured) => { seen.followUp = p; return null } }))
vi.mock('../components/PendingQuestionCard', () => ({ default: () => null }))
vi.mock('../components/FlyingQuote', () => ({ default: () => null }))
vi.mock('../components/QueueStack', () => ({ default: () => null, SubagentDeliveryProgress: () => null }))
vi.mock('../components/MemoryModeChip', () => ({ MemoryModeChip: () => null }))
// The dock is driven by props here; the Crew Mode root read is a store/query hook.
vi.mock('../components/crew/useCrewRoot', () => ({ useCrewRoot: () => ({ rootClosed: false, rootTitle: '', workers: undefined, failed: false }) }))
vi.mock('../chat-core/composer/Composer', () => ({ useComposerDraftText: () => null, Composer: forwardRef(({ children }: { children: ReactNode }, _ref) => <>{children}</>) }))
vi.mock('../composerActions/useComposerActionItems', () => ({ useComposerActionItems: () => [] }))
vi.mock('../pages/chat/McpLoadingBar', () => ({ default: () => null }))
vi.mock('../pages/chat/SubagentProgressBar', () => ({ default: () => null }))
vi.mock('../pages/chat/TaskProgressBar', () => ({ default: () => null }))
vi.mock('../pages/chat/TurnClock', () => ({ default: () => null }))
vi.mock('../pages/chat/WorkflowProgressBar', () => ({ default: () => null }))
vi.mock('../pages/chat/KnowledgePicker', () => ({ KnowledgePicker: (p: Captured) => { seen.knowledge = p; return null } }))
vi.mock('../app-sdk/ChatScrollChrome', async (orig) => ({ ...(await orig<typeof import('../app-sdk/ChatScrollChrome')>()), JumpToBottomButton: () => null }))
// The dock reads where the chat runs (a react-query read); here it runs on this machine.
const runsHere = vi.hoisted(() => ({ value: true as boolean | undefined }))
vi.mock('../components/sessionEnvironmentHooks', async (orig) => ({
  ...(await orig<typeof import('../components/sessionEnvironmentHooks')>()),
  useSlotRunsHere: () => runsHere.value,
}))


const closeAsk = vi.hoisted(() => ({ prompt: null as unknown, closed: [] as string[], asked: [] as string[], noAsk: [] as unknown[] }))
vi.mock('../lib/closeConfirmPrompt', async (orig) => ({
  ...(await orig<typeof import('../lib/closeConfirmPrompt')>()),
  closeConfirmPrompt: (_state: unknown, slot: string) => { closeAsk.asked.push(slot); return closeAsk.prompt },
}))
vi.mock('../hooks/useSessionActions', async (orig) => ({
  ...(await orig<typeof import('../hooks/useSessionActions')>()),
  closeSessionAsking: (_d: unknown, slot: string, onNoAsk?: () => void) => { closeAsk.closed.push(slot); closeAsk.noAsk.push(onNoAsk) },
}))

const postOptionNote = vi.hoisted(() => vi.fn())
vi.mock('../api/client', async (orig) => {
  const real = await orig<typeof import('../api/client')>()
  return { ...real, api: { ...real.api, postOptionNote } }
})

import ComposerDockView from '../pages/chat/page/ComposerDockView'

type DockProps = Parameters<typeof ComposerDockView>[0]

function dockProps(over: Partial<DockProps> = {}): DockProps {
  return {
    activeSlot: 'slot-a', currentSlot: { key: 'slot-a', project: '/p', folder_id: 'f1' } as never, dispatch: vi.fn() as never,
    navigate: vi.fn() as never, messages: [], embedded: false, knowledgeFetch: { results: [], loading: false, error: null } as never,
    historySuggestions: [], sessionControls: [], composerAbove: null as never, queuedMessages: [] as never,
    agentDropdown: false, modelDropdown: false, projectPickerOpen: false, openSessionControl: null, followUpOptions: [],
    pasteSlice: {} as never, composerChips: {} as never, chatConfig: {} as never, messageQuote: { pendingQuote: null, clearQuote: vi.fn() } as never,
    dropTargetProps: {} as never, followUpPickedRef: { current: new Set() } as never, effectiveAgents: [] as never,
    hiddenModelsQ: { isError: false, refetch: vi.fn() } as never, modelPickerReturnsFocusRef: { current: false } as never,
    provider: { id: 'acp', capabilities: {}, getContextWindow: () => undefined } as never, refusedPress: null as never,
    ...over,
  } as DockProps
}

const NO_TABS = { tabs: [], activeId: null } as never

beforeEach(() => { for (const k of Object.keys(seen)) seen[k] = null; runsHere.value = true; realModelPicker.on = false })

describe('ComposerDockView: Escape closes the side panel from the message box', () => {
  it('passes the close while the panel is open, and it runs the panel close', async () => {
    const closeSidePanel = vi.fn()
    // The dock's lazy chrome resolves on its first mount: let it land inside act.
    await act(async () => { render(<ComposerDockView {...dockProps({ activityOpen: true, tabsCtl: NO_TABS, closeSidePanel })} />) })
    const close = seen.chatInput!.onCloseSidePanel as (() => void) | undefined
    expect(close).toBeTypeOf('function')
    close!()
    expect(closeSidePanel).toHaveBeenCalledTimes(1)
  })

  it('passes no close while the panel is closed or the chat is embedded', async () => {
    const closeSidePanel = vi.fn()
    let view: ReturnType<typeof render> | undefined
    await act(async () => { view = render(<ComposerDockView {...dockProps({ activityOpen: true, tabsCtl: NO_TABS, closeSidePanel })} />) })
    expect(seen.chatInput!.onCloseSidePanel).toBeTypeOf('function')
    view!.rerender(<ComposerDockView {...dockProps({ activityOpen: false, tabsCtl: NO_TABS, closeSidePanel })} />)
    expect(seen.chatInput!.onCloseSidePanel).toBeUndefined()
    view!.rerender(<ComposerDockView {...dockProps({ activityOpen: true, tabsCtl: NO_TABS, embedded: true, closeSidePanel })} />)
    expect(seen.chatInput!.onCloseSidePanel).toBeUndefined()
  })
})
