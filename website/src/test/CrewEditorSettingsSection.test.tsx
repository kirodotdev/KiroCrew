/**
 * The bot editor's Settings section: the Profile tab's own settings component
 * (CrewProfileSettings), drawn in the editor the pen icon opens.
 *
 * Drives the REAL editor hook and the REAL settings component against one
 * in-memory bot record, so a save the section makes and the footer's Save
 * both land on the same record the test reads back.
 */
import { i18nT } from '../i18n/t'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { useState } from 'react'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import dashboardReducer from '../store/dashboardSlice'
import chatReducer from '../store/chatSlice'
import notificationsReducer from '../store/notificationsSlice'
import type { CapabilityView } from '../api/crewCapabilities'

vi.mock('framer-motion', async () => {
  const React = await import('react')
  const FRAMER_PROPS = new Set([
    'layout', 'layoutId', 'initial', 'animate', 'exit', 'transition',
    'variants', 'whileHover', 'whileTap', 'onAnimationComplete',
  ])
  const make = (tag: string) =>
    React.forwardRef((props: Record<string, unknown>, ref: React.Ref<unknown>) => {
      const clean: Record<string, unknown> = {}
      for (const k of Object.keys(props)) {
        if (k === 'children' || FRAMER_PROPS.has(k)) continue
        clean[k] = props[k]
      }
      return React.createElement(tag, { ...clean, ref }, props.children as React.ReactNode)
    })
  const cache = new Map<string, unknown>()
  return {
    motion: new Proxy({}, { get: (_t, tag: string) => { if (!cache.has(tag)) cache.set(tag, make(tag)); return cache.get(tag) } }),
    AnimatePresence: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
    useReducedMotion: () => false,
  }
})

const mockApi = vi.hoisted(() => ({
  kirocrewAgents: vi.fn(),
  agentsInstalled: vi.fn(),
  workspaces: vi.fn(),
  kirocrewConfig: vi.fn(),
  updateKirocrewAgent: vi.fn(),
  agentResolvedModel: vi.fn(),
  harnessModels: vi.fn(),
  chatSlotModel: vi.fn(),
  chatSlotReasoningEffort: vi.fn(),
  chatSlotAutocompact: vi.fn(),
  setChatSlotAutocompact: vi.fn(),
  crons: vi.fn(),
  webhooks: vi.fn(),
  models: vi.fn(),
  members: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))
vi.mock('../hooks/useAvailableModels', () => ({
  useAvailableModelsQuery: () => ({ data: [{ name: 'auto' }, { name: 'model-a' }], isDegraded: false, error: null }),
}))
const mockCaps = vi.hoisted(() => ({ get: vi.fn(), preview: vi.fn(), save: vi.fn() }))
vi.mock('../api/crewCapabilities', async (orig) => {
  const real = await orig<typeof import('../api/crewCapabilities')>()
  return { ...real, crewCapabilitiesApi: mockCaps }
})
vi.mock('../components/CrewWakeSection', () => ({ default: () => <div data-testid="stub-wake" /> }))
vi.mock('../components/CrewWebhookSection', () => ({ default: () => <div data-testid="stub-webhook" /> }))
vi.mock('../components/CrewAvatarBuilder', () => ({ default: () => null }))

import CrewEditorModal from '../components/crew/CrewEditorModal'
import { useCrewEditor } from '../components/crew/useCrewEditor'
import type { KiroCrewAgent } from '../components/AgentSelector'
import { acpBackendName } from '../api/acpBackend'

const CAPS_VIEW: CapabilityView = {
  schema_version: 1, member: 'oncall', mode: 'inherited', revision: 'rev-1',
  template: { name: 'oncall-agent', source: 'builtin', scope: 'global', available: true },
  rows: [], connections: [], skills: [], parent_changes: [],
  runtime: { status: 'applied', saved_revision: 'rev-1', sessions: [] },
}

/** The bot's one stored record: every write lands here, every read reads it. */
let record: Record<string, unknown>
const leave = vi.fn((perform: () => void | Promise<void>) => { void perform() })

beforeEach(() => {
  vi.clearAllMocks()
  record = {
    name: 'oncall', slug: 'oncall', kiro_agent: 'oncall-agent', workspace: 'oncall', memory_store: 'oncall-mem',
    approval_mode: 'trust', model: '', reasoning_effort: '', starters: [],
  }
  mockApi.kirocrewAgents.mockImplementation(async () => ({ agents: [{ ...record }], default_agent: 'kirocrew' }))
  mockApi.members.mockImplementation(async () => ({ members: [{ ...record }] }))
  mockApi.updateKirocrewAgent.mockImplementation(async (_name: string, body: Record<string, unknown>) => {
    const { expected_approval_mode: _e, ...fields } = body
    Object.assign(record, fields)
    return { ok: true }
  })
  mockApi.agentsInstalled.mockResolvedValue([{ name: 'oncall-agent' }])
  mockApi.workspaces.mockResolvedValue({ workspaces: [{ name: 'default' }, { name: 'oncall' }] })
  mockApi.kirocrewConfig.mockResolvedValue({ memory_stores: { default: {}, 'oncall-mem': { memory_version: 2, owner_member: 'oncall' } } })
  mockApi.agentResolvedModel.mockResolvedValue({ model: 'model-a', pinned: false, kiro_agent: 'oncall-agent', harnesses: ['claude'] })
  mockApi.harnessModels.mockResolvedValue([{ model_name: 'auto' }, { model_name: 'model-c' }])
  mockApi.chatSlotAutocompact.mockResolvedValue({ pct: null, global_pct: 70, min: 5, max: 90 })
  mockApi.crons.mockResolvedValue({ jobs: [] })
  mockApi.webhooks.mockResolvedValue({ tokens: [], switch_on: true })
  mockApi.models.mockResolvedValue([])
  mockCaps.get.mockResolvedValue(CAPS_VIEW)
})

function Host({ slotKey }: { slotKey?: string | null }) {
  const [editingCrew, setEditingCrew] = useState('')
  const agentsQuery = useQuery({ queryKey: ['kirocrew-agents'], queryFn: () => mockApi.kirocrewAgents(), enabled: !!editingCrew })
  const ctl = useCrewEditor({
    editingName: editingCrew,
    agents: (agentsQuery.data?.agents || []) as KiroCrewAgent[],
    agentsLoaded: agentsQuery.data !== undefined,
    defaultAgent: 'kirocrew',
    refetchAgents: () => {},
    onClose: () => setEditingCrew(''),
    onDeleted: () => {},
    leave,
  })
  return (
    <>
      <button data-testid="open-editor" onClick={() => setEditingCrew('oncall')}>edit</button>
      <CrewEditorModal ctl={ctl} settingsSlotKey={slotKey} />
    </>
  )
}

async function openSettings(slotKey?: string | null) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = configureStore({ reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer } })
  render(
    <QueryClientProvider client={qc}>
      <Provider store={store}><MemoryRouter><Host slotKey={slotKey} /></MemoryRouter></Provider>
    </QueryClientProvider>,
  )
  fireEvent.click(screen.getByTestId('open-editor'))
  const dialog = await screen.findByTestId('crew-editor-next-dialog')
  await within(dialog).findByTestId('next-general-model')
  fireEvent.click(within(dialog).getByTestId('next-rail-settings'))
  await within(dialog).findByTestId('crew-profile-settings')
  return dialog
}

const modeLabel = (k: 'normal' | 'trust') => i18nT(k === 'normal' ? 'components.approvalModePicker.normal_label' : 'components.approvalModePicker.trust_label')

describe('the bot editor\'s Settings section', () => {
  it('sits after General, under the Profile tab\'s own name, and draws its settings in place', async () => {
    const dialog = await openSettings()
    const rail = within(dialog).getAllByTestId(/^next-rail-/).map(b => b.getAttribute('data-testid'))
    expect(rail.slice(0, 2)).toEqual(['next-rail-general', 'next-rail-settings'])
    expect(within(dialog).getByTestId('next-panel-title')).toHaveTextContent(i18nT('pages.membersPage.profile_settings'))
    for (const key of ['approval_mode', 'acp_backend', 'worker_model', 'max_workers', 'autocompact_pct']) {
      expect(within(dialog).getByTestId(`crew-profile-setting-${key}`)).toBeInTheDocument()
    }
    expect(within(dialog).getByTestId('crew-profile-worker-conducts')).toBeInTheDocument()
    expect(within(dialog).getByTestId('crew-profile-dashboard-card-send')).toBeInTheDocument()
    expect(within(dialog).getByTestId('crew-profile-dynamic-capabilities')).toBeInTheDocument()
    expect(within(dialog).getByTestId('crew-profile-starters')).toBeInTheDocument()
    // On a phone the value drops under the label and its line: both sit in
    // one stacking column, which turns into a row only from the sm width up
    // (jsdom has no layout, so the classes are the measure).
    const stack = within(dialog).getByTestId('crew-profile-setting-acp_backend-stack')
    expect(stack).toHaveClass('flex-col', 'sm:flex-row')
    expect(stack).toContainElement(within(dialog).getByTestId('crew-profile-setting-acp_backend-value'))
    expect(within(stack).getByText(i18nT('pages.membersPage.profile_harness'))).toHaveClass('break-words', 'sm:truncate')
    // No door row: the group is the pane.
    expect(within(dialog).queryByTestId('crew-profile-settings-row')).toBeNull()
  })

  it('leaves the model and effort to General, the one model control in the dialog', async () => {
    const dialog = await openSettings()
    expect(within(dialog).queryByTestId('crew-profile-setting-model')).toBeNull()
    expect(within(dialog).queryByTestId('crew-profile-setting-reasoning_effort')).toBeNull()
    fireEvent.click(within(dialog).getByTestId('next-rail-general'))
    expect(await within(dialog).findByTestId('next-general-model')).toBeInTheDocument()
    expect(within(dialog).queryByTestId('crew-profile-setting-model')).toBeNull()
  })

  it('opens a picker in place, saves the pick at once, and goes back to the row', async () => {
    const dialog = await openSettings()
    fireEvent.click(within(dialog).getByTestId('crew-profile-setting-approval_mode'))
    const back = within(dialog).getByTestId('crew-profile-settings-inline-back')
    expect(back).toHaveTextContent(i18nT('pages.membersPage.profile_settings'))
    expect(back).toHaveFocus()
    expect(within(dialog).getByTestId('crew-profile-settings-inline-title')).toHaveTextContent(i18nT('pages.membersPage.profile_permissions'))
    fireEvent.click(within(dialog).getByRole('radio', { name: new RegExp(`^${modeLabel('normal')}`) }))
    await waitFor(() => expect(record.approval_mode).toBe('normal'))
    expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', { approval_mode: 'normal', expected_approval_mode: 'trust' })
    fireEvent.click(back)
    const row = within(dialog).getByTestId('crew-profile-setting-approval_mode')
    expect(row).toHaveFocus()
    await waitFor(() => expect(row).toHaveTextContent(modeLabel('normal')))
  })

  it('steps back to the group on Escape, leaving the editor open', async () => {
    const dialog = await openSettings()
    fireEvent.click(within(dialog).getByTestId('crew-profile-setting-max_workers'))
    fireEvent.keyDown(within(dialog).getByTestId('crew-profile-settings-inline-back'), { key: 'Escape' })
    expect(within(dialog).queryByTestId('crew-profile-settings-inline-page')).toBeNull()
    expect(within(dialog).getByTestId('crew-profile-setting-max_workers')).toHaveFocus()
    expect(screen.getByTestId('crew-editor-next-dialog')).toBeInTheDocument()
  })

  it('keeps a pick made here when the footer Save writes General\'s fields', async () => {
    const dialog = await openSettings()
    fireEvent.click(within(dialog).getByTestId('crew-profile-setting-approval_mode'))
    fireEvent.click(within(dialog).getByRole('radio', { name: new RegExp(`^${modeLabel('normal')}`) }))
    await waitFor(() => expect(record.approval_mode).toBe('normal'))
    fireEvent.click(within(dialog).getByTestId('crew-profile-settings-inline-back'))
    fireEvent.click(within(dialog).getByTestId('next-rail-general'))
    fireEvent.change(await within(dialog).findByLabelText(i18nT('pages.kiroCrewAgentsPage.display_name')), { target: { value: 'On call' } })
    fireEvent.click(within(dialog).getByRole('button', { name: i18nT('pages.kiroCrewAgentsPage.save_changes') }))
    await waitFor(() => expect(record.display_name).toBe('On call'))
    expect(record.approval_mode).toBe('normal')
    const footerBody = mockApi.updateKirocrewAgent.mock.calls.at(-1)?.[1] as Record<string, unknown>
    expect(footerBody).not.toHaveProperty('approval_mode')
  })

  it('moves General\'s model draft with the record when a harness pick clears the pin', async () => {
    record.model = 'model-a'
    const dialog = await openSettings()
    fireEvent.click(within(dialog).getByTestId('crew-profile-setting-acp_backend'))
    fireEvent.click(await within(dialog).findByRole('radio', { name: new RegExp(`^${acpBackendName({ id: 'claude' })}`) }))
    await waitFor(() => expect(record).toMatchObject({ acp_backend: 'claude', model: '' }))
    fireEvent.click(within(dialog).getByTestId('crew-profile-settings-inline-back'))
    fireEvent.click(within(dialog).getByTestId('next-rail-general'))
    fireEvent.change(await within(dialog).findByLabelText(i18nT('pages.kiroCrewAgentsPage.display_name')), { target: { value: 'On call' } })
    fireEvent.click(within(dialog).getByRole('button', { name: i18nT('pages.kiroCrewAgentsPage.save_changes') }))
    await waitFor(() => expect(record.display_name).toBe('On call'))
    // The cleared pin stays cleared: Save sent no model back.
    expect(record.model).toBe('')
    expect(mockApi.updateKirocrewAgent.mock.calls.at(-1)?.[1]).not.toHaveProperty('model')
  })

  it('holds the section switch and the footer Save while a starters draft is unsaved', async () => {
    const dialog = await openSettings()
    fireEvent.change(within(dialog).getByTestId('crew-profile-starters-input'), { target: { value: 'Check the build' } })
    await waitFor(() => expect(within(dialog).getByTestId('next-rail-general')).toBeDisabled())
    expect(within(dialog).getByTestId('next-unsaved-note')).toHaveTextContent(i18nT('components.crewEditor.unsaved_in_pane'))
    expect(within(dialog).getByRole('button', { name: i18nT('pages.kiroCrewAgentsPage.save_changes') })).toBeDisabled()
  })

  it('keeps an unsaved starters draft while a picker is open', async () => {
    const dialog = await openSettings()
    fireEvent.change(within(dialog).getByTestId('crew-profile-starters-input'), { target: { value: 'Check the build' } })
    fireEvent.click(within(dialog).getByTestId('crew-profile-setting-max_workers'))
    expect(within(dialog).getByTestId('crew-profile-settings-inline-page')).toBeInTheDocument()
    // Still guarded while the group is hidden under the page.
    expect(within(dialog).getByTestId('next-rail-general')).toBeDisabled()
    fireEvent.click(within(dialog).getByTestId('crew-profile-settings-inline-back'))
    expect(within(dialog).getByTestId('crew-profile-starters-input')).toHaveValue('Check the build')
  })

  it('reads the bot\'s own chat only when the host passes one', async () => {
    await openSettings('member-oncall')
    await waitFor(() => expect(mockApi.chatSlotAutocompact).toHaveBeenCalledWith('member-oncall'))
  })

  it('writes the record only on a host with no chat', async () => {
    const dialog = await openSettings(null)
    fireEvent.click(within(dialog).getByTestId('crew-profile-setting-max_workers'))
    fireEvent.click(within(dialog).getByRole('radio', { name: /^4/ }))
    await waitFor(() => expect(record.max_workers).toBe(4))
    expect(mockApi.chatSlotAutocompact).not.toHaveBeenCalled()
    expect(mockApi.chatSlotModel).not.toHaveBeenCalled()
    expect(mockApi.chatSlotReasoningEffort).not.toHaveBeenCalled()
  })
})
