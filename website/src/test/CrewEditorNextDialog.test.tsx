/**
 * CrewEditorNextDialog + CrewApprovalsEditor + CrewEditorModal — the crewmate
 * editor (the single, "New" editing experience).
 *
 * CrewEditorModal is the lazy-split wrapper that mounts CrewEditorNextDialog
 * against the CrewEditorController. These tests drive the REAL hook through a
 * tiny Host and exercise the dialog's own surfaces:
 *   - the section rail (general / builtFrom / behavior / memory / danger) and
 *     each pane's body;
 *   - the read-only Built From inspectors (details stats, Tools / MCP / Skills),
 *     including that an MCP row expands to env/header NAMES only (never a value)
 *     and the capability loading / error states;
 *   - the Approvals editor's toggle → review → save path and the
 *     ceiling-expansion warning;
 *   - the instant template switch and its refusal (templateSwitchError) surface;
 *   - the Save/dirty footer, the discard guard, and the two-step danger delete;
 *   - that the modal mounts the New dialog directly with no classic dialog or
 *     experience toggle;
 *   - that the Schedules pane receives hideKindBadge (redundant-chip removal) and
 *     the crew slug as member_id.
 *
 * i18nT resolves against the real English catalog (generated ⊕ en.manual, which
 * is runtime-merged), so assertions use the real English strings or testids.
 */
import { i18nT } from '../i18n/t'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { useState } from 'react'
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import dashboardReducer from '../store/dashboardSlice'
import chatReducer from '../store/chatSlice'
import notificationsReducer from '../store/notificationsSlice'
import type { CapabilityRow, CapabilityView, CapabilityPreview } from '../api/crewCapabilities'
import { ApiError } from '../api/apiError'

/* Render framer-motion elements as plain DOM (same rationale as the sibling
   editor test: the dialog is an AnimatePresence child). */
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
  createWorkspace: vi.fn(),
  updateKirocrewAgent: vi.fn(),
  deleteKirocrewAgent: vi.fn(),
  uploadCrewAvatar: vi.fn(),
  agentResolvedModel: vi.fn(),
  crons: vi.fn(),
  webhooks: vi.fn(),
  models: vi.fn(),
  // Memory doc reads the Memory → Profile pane fires once memoryStore is set.
  memoryPreferences: vi.fn(),
  memoryProjects: vi.fn(),
  saveMemoryPreferences: vi.fn(),
  saveMemoryProjects: vi.fn(),
  // The Soul section: the Bots roster gives the slug, then the Soul read/write.
  members: vi.fn(),
  memberSoul: vi.fn(),
  saveMemberSoul: vi.fn(),
  // The Writing style section, read and written by the same roster slug.
  memberWritingStyle: vi.fn(),
  saveMemberWritingStyle: vi.fn(),
  deleteMemberWritingStyle: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))
const sendErrorToChat = vi.hoisted(() => vi.fn((_prompt: string, _opts?: unknown) => true))
vi.mock('../utils/errorReport', async (orig) => ({
  ...(await orig<typeof import('../utils/errorReport')>()),
  sendErrorToChat,
}))
// Off except in the one test that opens the editor in a relayed pane.
const relay = vi.hoisted(() => ({ on: false }))
vi.mock('../lib/basePath', async (orig) => ({
  ...(await orig<typeof import('../lib/basePath')>()),
  isRelayedPane: () => relay.on,
}))
// Empty, as for the owner, except in the one test that opens the editor as a teammate.
const ownerOnly = vi.hoisted(() => ({ held: new Set<string>() }))
vi.mock('../hooks/sharedCrew/useOwnerOnlyAction', () => ({
  useOwnerOnlyAction: (action: string) => ownerOnly.held.has(action),
}))

/* The capabilities API drives both the Built From inspectors and the Approvals
   editor. Mock the module so we hand back a realistic view. */
const mockCaps = vi.hoisted(() => ({
  get: vi.fn(),
  preview: vi.fn(),
  save: vi.fn(),
}))
const mockKit = vi.hoisted(() => ({
  get: vi.fn(),
  preview: vi.fn(),
  apply: vi.fn(),
}))
vi.mock('../api/crewCapabilities', async (orig) => {
  const real = await orig<typeof import('../api/crewCapabilities')>()
  return { ...real, crewCapabilitiesApi: mockCaps, crewWorkerKitApi: mockKit }
})

/* Plain-DOM stand-in for SimpleSelect (same as the sibling test). */
vi.mock('../components/SimpleSelect', () => ({
  default: ({ options, value, onChange, 'aria-label': ariaLabel }: {
    options: string[]; value: string; onChange: (v: string) => void; 'aria-label'?: string
  }) => {
    const listboxId = `zzq-listbox-${(ariaLabel ?? 'unlabelled').replace(/\W+/g, '-')}`
    return (
      <div>
        <button type="button" role="combobox" aria-label={ariaLabel} aria-expanded={false} aria-controls={listboxId}>{value}</button>
        <div role="listbox" id={listboxId}>
          {options.map((o) => (
            <button key={o} type="button" role="option" aria-selected={o === value} onClick={() => onChange(o)}>{o}</button>
          ))}
        </div>
      </div>
    )
  },
}))

/* Service-backed sub-panels reach live endpoints and are not this test's
   subject; stub them to plain markers so the dialog mounts. CrewWakeSection
   records its props so we can assert hideKindBadge + member_id threading. */
const wakeProps = vi.hoisted(() => ({ last: null as null | { crew?: string; memberId?: string; hideKindBadge?: boolean } }))
vi.mock('../components/CrewWakeSection', () => ({
  default: (props: { crew?: string; memberId?: string; hideKindBadge?: boolean }) => {
    wakeProps.last = { crew: props.crew, memberId: props.memberId, hideKindBadge: props.hideKindBadge }
    return <div data-testid="stub-wake" data-member-id={props.memberId} data-hide-kind-badge={String(props.hideKindBadge)} />
  },
}))
vi.mock('../components/CrewWebhookSection', () => ({ default: () => <div data-testid="stub-webhook" /> }))
// Holds a local draft and reports it dirty like the real card, so an unmount
// visibly loses the text.
vi.mock('../pages/overview/MemoryDocCard', async () => {
  const { useState } = await import('react')
  function StubMemoryDocCard({ title, onDirtyChange }: { title: string; onDirtyChange?: (dirty: boolean) => void }) {
    const [draft, setDraft] = useState('')
    return <textarea data-testid="stub-memory-doc" aria-label={title} value={draft} onChange={e => { setDraft(e.target.value); onDirtyChange?.(e.target.value !== '') }} />
  }
  return { default: StubMemoryDocCard }
})
vi.mock('../pages/overview/MemoryRecordsEditor', () => ({ default: () => <div data-testid="stub-memory-records" /> }))
vi.mock('../pages/overview/MemoryBackupsCard', () => ({ default: () => <div data-testid="stub-memory-backups" /> }))
vi.mock('../pages/overview/MemoryRetiredCard', () => ({ default: () => <div data-testid="stub-memory-retired" /> }))
vi.mock('../pages/overview/MemoryCarveCard', () => ({ default: () => <div data-testid="stub-memory-carve" /> }))
vi.mock('../components/CrewAvatarBuilder', () => ({
  default: ({ open }: { open?: boolean }) => (open ? <div data-testid="stub-avatar-builder" /> : null),
}))

import CrewEditorModal from '../components/crew/CrewEditorModal'
import { useCrewEditor } from '../components/crew/useCrewEditor'
import { NavigationLeaveGuardProvider, useGuardedLeave, useRegisterNavigationLeaveGuard } from '../components/NavigationLeaveGuard'
import type { KiroCrewAgent } from '../components/AgentSelector'
import { acpBackendName } from '../api/acpBackend'

const DEFAULT_CREW = { name: 'kirocrew', kiro_agent: 'kirocrew', workspace: 'core-ws', memory_store: 'core-mem' }
const OTHER_CREW = { name: 'oncall', kiro_agent: 'oncall-agent', workspace: 'oncall', memory_store: 'oncall-mem' }
const AGENTS_RESPONSE = { agents: [DEFAULT_CREW, OTHER_CREW], default_agent: 'kirocrew' }

/* A capability view the inspectors + approvals editor render against:
   two built-in tools (one read-only, one not), two MCP servers (HTTP with a
   header NAME + stdio with an env NAME — values must never surface), one skill,
   and two auto-approve grants (a tool + an MCP verb). */
const CAPS_VIEW: CapabilityView = {
  schema_version: 1,
  member: 'oncall',
  mode: 'inherited',
  revision: 'rev-1',
  template: { name: 'oncall-agent', source: 'builtin', scope: 'global', available: true },
  rows: [
    { section: 'tools', id: 'fs_read', label: 'fs_read', state: 'inherited', present: true, value: null },
    { section: 'tools', id: 'fs_write', label: 'fs_write', state: 'inherited', present: true, value: null },
    {
      section: 'mcpServers', id: 'github', label: 'github', state: 'inherited', present: true, managed: true,
      value: { url: 'https://api.githubcopilot.com/mcp', headers: { Authorization: 'SECRET-TOKEN' } },
    },
    {
      section: 'mcpServers', id: 'local-fs', label: 'local-fs', state: 'inherited', present: true, managed: true,
      value: { command: '/usr/bin/node', args: ['server.js'], env: { API_KEY: 'SECRET-VALUE' } },
    },
    { section: 'skills', id: 'kirocrew-core/writing-tests', label: '', state: 'inherited', present: true, value: null, shared_reference: true },
    { section: 'allowedTools', id: 'fs_read', label: 'fs_read', state: 'inherited', present: true, value: null },
    // An MCP server-allow parent (`@github`) with auto-approved verb children.
    // The nesting + cascade regression test below drives these.
    { section: 'allowedTools', id: '@github', label: '@github', state: 'inherited', present: true, value: null },
    { section: 'autoApprove', id: '@github/create_issue', label: 'create_issue', state: 'inherited', present: true, value: null },
    { section: 'autoApprove', id: '@github/list_issues', label: 'list_issues', state: 'inherited', present: true, value: null },
    // An allowed server with NO auto-approved verbs → renders a non-expandable
    // "No tools auto-approved" row, never "0 of 0".
    { section: 'allowedTools', id: '@builder-mcp', label: '@builder-mcp', state: 'inherited', present: true, value: null },
  ],
  connections: [],
  skills: [],
  parent_changes: [],
  runtime: { status: 'applied', saved_revision: 'rev-1', sessions: [] },
}

beforeEach(() => {
  vi.clearAllMocks()
  mockApi.kirocrewAgents.mockResolvedValue(AGENTS_RESPONSE)
  mockApi.agentsInstalled.mockResolvedValue([{ name: 'kirocrew' }, { name: 'oncall-agent' }])
  mockApi.workspaces.mockResolvedValue({ workspaces: [{ name: 'default' }, { name: 'core-ws' }, { name: 'oncall' }] })
  mockApi.kirocrewConfig.mockResolvedValue({ memory_stores: { default: {}, 'core-mem': {}, 'oncall-mem': { memory_version: 2, owner_member: 'oncall' } } })
  mockApi.agentResolvedModel.mockResolvedValue({ model: '', pinned: false, kiro_agent: 'oncall-agent' })
  mockApi.crons.mockResolvedValue({ jobs: [] })
  mockApi.webhooks.mockResolvedValue({ tokens: [], switch_on: true })
  mockApi.models.mockResolvedValue([])
  mockApi.updateKirocrewAgent.mockResolvedValue({})
  mockApi.deleteKirocrewAgent.mockResolvedValue({})
  mockApi.uploadCrewAvatar.mockResolvedValue({ ok: true, token: 'staged-token' })
  mockApi.createWorkspace.mockResolvedValue({ name: 'staging' })
  mockApi.memoryPreferences.mockResolvedValue({ content: '' })
  mockApi.memoryProjects.mockResolvedValue({ content: '' })
  mockApi.members.mockResolvedValue({ members: [{ name: 'oncall', slug: 'oncall-x1' }] })
  mockApi.memberSoul.mockResolvedValue({ soul: '', voice: false, max_chars: 4000 })
  mockApi.saveMemberSoul.mockResolvedValue({ ok: true })
  mockApi.memberWritingStyle.mockResolvedValue({
    slug: 'oncall-x1', enabled: false, profile: '', examples: [], shared: false,
    limits: { profile_max_chars: 2000, examples_max: 3, example_min_chars: 40, example_max_chars: 280 },
  })
  mockApi.saveMemberWritingStyle.mockResolvedValue({ ok: true })
  mockApi.deleteMemberWritingStyle.mockResolvedValue({ ok: true, removed: true })
  // Reset, not clear: clearAllMocks keeps a queued ...Once refusal, so a test that
  // stops before its preview or Save consumes it would hand it to the next test.
  mockCaps.get.mockReset()
  mockCaps.preview.mockReset()
  mockCaps.save.mockReset()
  mockCaps.get.mockResolvedValue(CAPS_VIEW)
  mockCaps.preview.mockResolvedValue({ ...CAPS_VIEW, preview_token: 'tok-1', impact: [] } as CapabilityPreview)
  mockCaps.save.mockResolvedValue(CAPS_VIEW)
})

const leaveSpy = vi.fn((perform: () => void | Promise<void>) => { void perform() })

function Host({ memberId, openCrew, onOpenProfile }: { memberId?: string; openCrew?: string; onOpenProfile?: (name: string) => void } = {}) {
  const [editingCrew, setEditingCrew] = useState('')
  const crewAgentsQuery = useQuery({
    queryKey: ['kirocrew-agents'],
    queryFn: () => mockApi.kirocrewAgents(),
    enabled: !!editingCrew,
  })
  const crewAgents = (crewAgentsQuery.data?.agents || []) as KiroCrewAgent[]
  const ctl = useCrewEditor({
    editingName: editingCrew,
    memberId,
    agents: crewAgents,
    agentsLoaded: crewAgentsQuery.data !== undefined || crewAgentsQuery.isError,
    defaultAgent: crewAgentsQuery.data?.default_agent || '',
    refetchAgents: () => {},
    onClose: () => setEditingCrew(''),
    onDeleted: () => {},
    leave: leaveSpy,
  })
  return (
    <>
      <button data-testid="open-editor" onClick={() => setEditingCrew(openCrew ?? 'oncall')}>edit</button>
      {/* Direct controller drives for handlers the modal UI does not surface
          (save flow) and a readout of a computed value, so the hook's
          save/collision paths are exercised. */}
      <button data-testid="ctl-save" onClick={() => ctl.save()}>save</button>
      <div data-testid="ctl-colliding">{ctl.collidingCrews.join(',')}</div>
      <CrewEditorModal ctl={ctl} onOpenProfile={onOpenProfile} />
    </>
  )
}

let lastQc: QueryClient | undefined
function renderHost(opts?: { memberId?: string; openCrew?: string; onOpenProfile?: (name: string) => void }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  lastQc = qc
  const store = configureStore({ reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer } })
  return render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <MemoryRouter><Host memberId={opts?.memberId} openCrew={opts?.openCrew} onOpenProfile={opts?.onOpenProfile} /></MemoryRouter>
      </Provider>
    </QueryClientProvider>,
  )
}

/** Render the host and open the editor. The New experience is the default, so
 *  the New dialog mounts directly; wait for the options read then return it. */
async function openNew(opts?: { memberId?: string; openCrew?: string; onOpenProfile?: (name: string) => void }) {
  renderHost(opts)
  fireEvent.click(screen.getByTestId('open-editor'))
  // New dialog is the default experience — it mounts directly, no toggle flip.
  const dialog = await screen.findByTestId('crew-editor-next-dialog')
  await waitFor(() => expect(mockApi.agentsInstalled).toHaveBeenCalled())
  return dialog
}

describe('CrewEditorModal — single editing experience', () => {
  it('mounts the New dialog directly, with no Classic dialog or experience toggle', async () => {
    renderHost()
    fireEvent.click(screen.getByTestId('open-editor'))
    // The New dialog is the only experience — it mounts straight from the modal.
    const next = await screen.findByTestId('crew-editor-next-dialog')
    await waitFor(() => expect(mockApi.agentsInstalled).toHaveBeenCalled())
    // No classic dialog, and the retired Classic/New toggle is gone. The one
    // dialog is the New editor, named for the crewmate it edits.
    expect(screen.getAllByRole('dialog', { name: /Edit bot/ })).toEqual([next])
    expect(within(next).queryByTestId('crew-editor-experience-toggle')).toBeNull()
    expect(within(next).queryByTestId('crew-editor-exp-classic')).toBeNull()
    expect(within(next).queryByTestId('crew-editor-exp-next')).toBeNull()
  })
})

describe('CrewEditorNextDialog — the way to the profile card', () => {
  it('names what the profile holds and opens it through the leave guard', async () => {
    const onOpenProfile = vi.fn()
    const dialog = await openNew({ onOpenProfile })
    const row = await within(dialog).findByTestId('next-open-profile-row')
    expect(row).toHaveTextContent("oncall's sessions, goals and permission are on its profile.")
    expect(within(row).getByText("oncall's sessions, goals and permission are on its profile.")).toHaveClass('min-w-0', 'flex-1', 'break-words')
    expect(within(row).getByTestId('next-open-profile')).toHaveClass('shrink-0')
    fireEvent.click(within(row).getByRole('button', { name: 'Open profile' }))
    expect(leaveSpy).toHaveBeenCalledTimes(1)
    expect(onOpenProfile).toHaveBeenCalledWith('oncall')
  })

  it('draws no such row for a host that has no profile card to open', async () => {
    const dialog = await openNew()
    await within(dialog).findByTestId('next-general-model')
    expect(within(dialog).queryByTestId('next-open-profile-row')).toBeNull()
  })
})

describe('CrewEditorNextDialog — section rail', () => {
  it('shows the identity header and walks every section rail entry', async () => {
    const dialog = await openNew()
    // Header carries the mate's identity (display name falls back to the slug).
    // Scope to the heading so it does not collide with the Workspace select,
    // which also offers an "oncall" option.
    expect(within(dialog).getByRole('heading', { name: 'oncall' })).toBeInTheDocument()

    for (const [key, pane] of [
      ['general', null],
      ['soul', 'next-pane-soul'],
      ['writingStyle', 'next-pane-writing-style'],
      ['builtFrom', 'next-pane-builtFrom'],
      ['approvals', 'next-pane-approvals'],
      ['schedules', 'next-pane-schedules'],
      ['webhooks', 'next-pane-webhooks'],
      ['memory', 'next-pane-memory'],
      ['danger', 'next-pane-danger'],
    ] as const) {
      fireEvent.click(within(dialog).getByTestId(`next-rail-${key}`))
      await waitFor(() => expect(within(dialog).getByTestId(`next-rail-${key}`)).toHaveAttribute('aria-selected', 'true'))
      if (pane) expect(await within(dialog).findByTestId(pane)).toBeInTheDocument()
    }
  })

  it('lists no Writing style section in a relayed pane, whose relay refuses its routes', async () => {
    relay.on = true
    try {
      const dialog = await openNew()
      expect(await within(dialog).findByTestId('next-rail-soul')).toBeInTheDocument()
      expect(within(dialog).queryByTestId('next-rail-writingStyle')).toBeNull()
      expect(mockApi.memberWritingStyle).not.toHaveBeenCalled()
    } finally {
      relay.on = false
    }
  })

  it('lists no Writing style section to a teammate, whose owner-only actions hold it', async () => {
    ownerOnly.held.add('members.writing_style')
    try {
      const dialog = await openNew()
      expect(await within(dialog).findByTestId('next-rail-soul')).toBeInTheDocument()
      expect(within(dialog).queryByTestId('next-rail-writingStyle')).toBeNull()
      expect(mockApi.memberWritingStyle).not.toHaveBeenCalled()
    } finally {
      ownerOnly.held.clear()
    }
  })

  it('offers no Add-abilities pane to a crewmate that does not own its config', async () => {
    const dialog = await openNew()
    await waitFor(() => expect(mockCaps.get).toHaveBeenCalled())
    await waitFor(() => expect(within(dialog).getByTestId('next-rail-builtFrom')).toBeInTheDocument())
    // There is no separate Advanced rail entry; Add abilities lives on the
    // Abilities page, and only for a crewmate that owns its file.
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    // The capabilities query determines whether Add abilities is available.
    await within(dialog).findByTestId('next-builtfrom-details', {}, { timeout: 2000 })
    await waitFor(() => expect(within(dialog).queryByTestId('next-pane-advanced')).toBeNull(), { timeout: 2000 })
  })

  it('shows the Add-abilities flow on the Abilities page for a crewmate that owns its config', async () => {
    mockCaps.get.mockResolvedValue({ ...CAPS_VIEW, mode: 'mate', template: { ...CAPS_VIEW.template, scope: 'mate' } })
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    const dialog = await openNew()
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))
    // Add abilities is on the same page as the bands, not a separate tab.
    expect(await within(dialog).findByTestId('next-pane-advanced')).toBeInTheDocument()
    // The picker waits for WorkerKitPane's separate worker-kit query.
    expect(await within(dialog).findByRole('combobox', { name: /copy abilities from/i }, { timeout: 2000 })).toBeInTheDocument()
  })

  it('gives a crewmate that owns its config no Built from switcher, only the way to Abilities', async () => {
    mockCaps.get.mockResolvedValue({ ...CAPS_VIEW, mode: 'mate', template: { ...CAPS_VIEW.template, name: 'c0ffee12', scope: 'mate' } })
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    const dialog = await openNew()
    const owned = await within(dialog).findByTestId('next-built-from-owned')
    // The switcher would repoint the binding away from the crewmate's own file.
    expect(within(dialog).queryByRole('combobox', { name: /built from/i })).toBeNull()
    // A generic mate label, never the file's id and never a template provenance.
    expect(owned).toHaveTextContent('Bot')
    expect(owned).not.toHaveTextContent('c0ffee12')
    fireEvent.click(within(dialog).getByTestId('next-open-advanced'))
    expect(await within(dialog).findByTestId('next-pane-builtFrom')).toBeInTheDocument()
  })

  it("names the capabilities view and the Added band by the crewmate's display name, not the file id", async () => {
    mockApi.kirocrewAgents.mockResolvedValue({
      ...AGENTS_RESPONSE, agents: [DEFAULT_CREW, { ...OTHER_CREW, display_name: 'On-Call Pager' }],
    })
    mockCaps.get.mockResolvedValue({ ...CAPS_VIEW, mode: 'mate', template: { ...CAPS_VIEW.template, name: 'c0ffee12', scope: 'mate' } })
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    const dialog = await openNew()
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))
    const name = await within(dialog).findByTestId('next-builtfrom-name')
    expect(name).toHaveTextContent('What On-Call Pager can do')
    expect(name).not.toHaveTextContent('c0ffee12')
    const added = within(dialog).getByTestId('next-band-added')
    expect(added).toHaveTextContent('Added to On-Call Pager')
    expect(added).not.toHaveTextContent('Added to bot')
  })

  it("splits what the owned config's worker carries into Comes-with and Added bands", async () => {
    const row = (section: CapabilityRow['section'], id: string, state: CapabilityRow['state']): CapabilityRow => ({
      section, id, label: section === 'skills' ? '' : id, state, present: true, value: true, managed: false, shared_reference: section === 'skills',
      remove: state === 'local' ? { section, id } : null,
    })
    mockCaps.get.mockResolvedValue({
      ...CAPS_VIEW, mode: 'mate', template: { ...CAPS_VIEW.template, name: 'c0ffee12', scope: 'mate' },
      worker: {
        rows: [
          // Comes with (source base): inherited.
          row('tools', 'fs_read', 'inherited'),
          row('mcpServers', 'platform', 'inherited'),
          // Added (the file's own additions): local.
          row('mcpServers', 'github', 'local'),
          row('skills', 'release-notes', 'local'),
        ],
      },
    })
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    const dialog = await openNew()
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))

    const comesWith = await within(dialog).findByTestId('next-band-comes-with')
    // Tools starts collapsed (it's the long group); expand to read a tool row.
    fireEvent.click(within(comesWith).getByTestId('next-band-comes-with-group-tools'))
    expect(within(comesWith).getByText('fs_read')).toBeInTheDocument()
    // MCP servers are open by default; a comes-with row is never removable.
    expect(within(comesWith).getByText('platform')).toBeInTheDocument()
    expect(within(comesWith).queryByTestId('next-band-remove-mcpServers-platform')).toBeNull()

    const added = within(dialog).getByTestId('next-band-added')
    expect(within(added).getByText('github')).toBeInTheDocument()
    expect(within(added).getByText('Release Notes')).toBeInTheDocument()
    // An added item is removable; a comes-with item never is.
    expect(within(added).getByTestId('next-band-remove-mcpServers-github')).toBeInTheDocument()
  })

  it('hides the Comes-with band entirely when the file carries everything (no inherited rows)', async () => {
    const row = (section: CapabilityRow['section'], id: string, state: CapabilityRow['state']): CapabilityRow => ({
      section, id, label: section === 'skills' ? '' : id, state, present: true, value: true, managed: false, shared_reference: section === 'skills',
    })
    mockCaps.get.mockResolvedValue({
      ...CAPS_VIEW, mode: 'mate', template: { ...CAPS_VIEW.template, name: 'c0ffee12', scope: 'mate' },
      // A full-copy mate: every row is in its own file -> local, nothing inherited.
      worker: { rows: [row('mcpServers', 'github', 'local'), row('tools', '@github', 'local')] },
    })
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    const dialog = await openNew()
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))
    // Added renders; Comes-with is absent (a dead "None" box reads as broken).
    expect(await within(dialog).findByTestId('next-band-added')).toBeInTheDocument()
    expect(within(dialog).queryByTestId('next-band-comes-with')).toBeNull()
  })

  it.each([
    { section: 'skills' as const, id: 'kirocrew-worktree-dev', secondary: '' },
    { section: 'mcpServers' as const, id: 'long-named-local-development-server', secondary: 'long-development-server.example.com' },
  ])('truncates the long local $section band label while keeping Remove rendered', async ({ section, id, secondary }) => {
    const row: CapabilityRow = {
      section, id, label: id, state: 'local', present: true,
      value: secondary ? { url: `https://${secondary}/mcp` } : null,
      managed: false, shared_reference: section === 'skills', remove: { section, id },
    }
    mockCaps.get.mockResolvedValue({
      ...CAPS_VIEW, mode: 'mate', template: { ...CAPS_VIEW.template, name: 'c0ffee12', scope: 'mate' },
      worker: { rows: [row] },
    })
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    const dialog = await openNew()
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))
    const added = await within(dialog).findByTestId('next-band-added')
    const bandRow = within(added).getByTestId('next-band-added-row')
    const label = within(bandRow).getByText(id)
    const remove = within(bandRow).getByRole('button', { name: 'Remove' })
    expect(remove).toBeInTheDocument()
    expect(remove).toHaveClass('shrink-0')
    expect(label).toHaveTextContent(id)
    expect(label).toHaveClass('truncate', 'min-w-0', 'flex-1')
    expect(label).not.toHaveClass('shrink-0')
    expect(label.parentElement).toHaveClass('flex', 'min-w-0', 'flex-1')
    expect(bandRow).toHaveClass('flex', 'min-w-0')
    if (secondary) {
      expect(within(bandRow).getByText(secondary)).toHaveClass('truncate', 'min-w-0', 'flex-1')
    }
  })

  it.each([
    { command: 'C:\\tools\\mcp-server.exe', shown: 'mcp-server.exe' },
    { command: '/usr/local/bin/mcp-server', shown: 'mcp-server' },
  ])('shows only the file name of an MCP server command $command', async ({ command, shown }) => {
    const row: CapabilityRow = {
      section: 'mcpServers', id: 'local-tool', label: 'local-tool', state: 'local', present: true,
      value: { command }, managed: false, shared_reference: false, remove: { section: 'mcpServers', id: 'local-tool' },
    }
    mockCaps.get.mockResolvedValue({
      ...CAPS_VIEW, mode: 'mate', template: { ...CAPS_VIEW.template, name: 'c0ffee12', scope: 'mate' },
      worker: { rows: [row] },
    })
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    const dialog = await openNew()
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))
    const bandRow = within(await within(dialog).findByTestId('next-band-added')).getByTestId('next-band-added-row')
    expect(within(bandRow).getByText(shown)).toBeInTheDocument()
    expect(bandRow).not.toHaveTextContent(command)
  })

  it('removes an added capability through the capabilities remove op', async () => {
    const row = (section: CapabilityRow['section'], id: string, state: CapabilityRow['state']): CapabilityRow => ({
      section, id, label: id, state, present: true, value: true, managed: false, shared_reference: false,
      remove: state === 'local' ? { section, id } : null,
    })
    mockCaps.get.mockResolvedValue({
      ...CAPS_VIEW, mode: 'mate', template: { ...CAPS_VIEW.template, name: 'c0ffee12', scope: 'mate' },
      worker: { rows: [row('mcpServers', 'github', 'local')] },
    })
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    const dialog = await openNew()
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))
    const added = await within(dialog).findByTestId('next-band-added')
    fireEvent.click(within(added).getByTestId('next-band-remove-mcpServers-github'))
    const ask = await screen.findByRole('dialog', { name: 'Remove “github”?' })
    fireEvent.click(within(ask).getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(mockCaps.preview).toHaveBeenCalled())
    await waitFor(() => expect(mockCaps.save).toHaveBeenCalled())
    const draft = mockCaps.preview.mock.calls[0][1]
    expect(draft.operations).toEqual([{ section: 'mcpServers', id: 'github', action: 'remove' }])
  })

  it("lists a tool's carried settings under Tool settings and removes them on confirm", async () => {
    mockCaps.get.mockResolvedValue({
      ...CAPS_VIEW, mode: 'mate', template: { ...CAPS_VIEW.template, name: 'c0ffee12', scope: 'mate' },
      worker: { rows: [{
        section: 'toolsSettings', id: 'shell', label: 'shell', state: 'local', present: true,
        value: { deniedCommands: ['(touch|mkdir).*'] }, managed: false, shared_reference: false,
        remove: { section: 'toolsSettings', id: 'shell' },
      }] },
    })
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1', unenforced_denies: ['(touch|mkdir).*'] })
    const dialog = await openNew()
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))
    const added = await within(dialog).findByTestId('next-band-added')
    expect(await within(dialog).findByTestId('worker-kit-unenforced-current')).toBeInTheDocument()
    expect(within(added).getByTestId('next-band-added-group-toolsSettings')).toHaveTextContent('Tool settings')
    // The row and its confirm name what goes in words, never the file's keys.
    // The tool's id is only the name's description, a `hidden` copy that is
    // not shown, so the row's shown words are read without it.
    const row = within(added).getByTestId('next-band-added-row')
    const shown = row.cloneNode(true) as HTMLElement
    shown.querySelectorAll('[hidden]').forEach(n => n.remove())
    expect(shown).toHaveTextContent('Terminal')
    expect(shown).toHaveTextContent('blocked commands')
    expect(shown).not.toHaveTextContent('deniedCommands')
    expect(shown).not.toHaveTextContent('shell')
    expect(within(row).getByText('Terminal')).toHaveAccessibleDescription('shell')
    fireEvent.click(within(added).getByTestId('next-band-remove-toolsSettings-shell'))
    const ask = await screen.findByRole('dialog', { name: 'Remove “Terminal: blocked commands”?' })
    expect(ask).toHaveTextContent("This bot stops applying these settings and every limit that comes from them, such as blocked terminal commands. Anything they allow goes through this bot's approvals again. This is saved right away.")
    expect(ask).not.toHaveTextContent('deniedCommands')
    expect(ask).not.toHaveTextContent('shell')
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r2', unenforced_denies: [] })
    fireEvent.click(within(ask).getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(mockCaps.save).toHaveBeenCalled())
    expect(mockCaps.preview.mock.calls[0][1].operations).toEqual([{ section: 'toolsSettings', id: 'shell', action: 'remove' }])
    // The notice it lifted goes with it, without reopening the editor.
    await waitFor(() => expect(within(dialog).queryByTestId('worker-kit-unenforced-current')).toBeNull())
  })

  it('removes against the revision shown when Remove was pressed, not a fresh read', async () => {
    const view: CapabilityView = {
      ...CAPS_VIEW, mode: 'mate', revision: 'r1',
      worker: { rows: [{
        section: 'mcpServers', id: 'github', label: 'github', state: 'local', present: true, value: true,
        remove: { section: 'mcpServers', id: 'github' },
      }] },
    }
    mockCaps.get.mockResolvedValue(view)
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    const dialog = await openNew()
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))
    fireEvent.click(await within(dialog).findByTestId('next-band-remove-mcpServers-github'))
    const ask = await screen.findByRole('dialog', { name: 'Remove “github”?' })
    mockCaps.get.mockResolvedValue({ ...view, revision: 'r2' })
    fireEvent.click(within(ask).getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(mockCaps.save).toHaveBeenCalled())
    expect(mockCaps.preview.mock.calls[0][1].revision).toBe('r1')
  })

  it('refuses a stale remove, refreshes the view and asks to confirm again', async () => {
    const view: CapabilityView = {
      ...CAPS_VIEW, mode: 'mate', revision: 'r1',
      worker: { rows: [{
        section: 'mcpServers', id: 'github', label: 'github', state: 'local', present: true, value: true,
        remove: { section: 'mcpServers', id: 'github' },
      }] },
    }
    mockCaps.get.mockResolvedValue(view)
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    mockCaps.preview.mockRejectedValueOnce(new ApiError(409, 'stale_revision', '{"code":"stale_revision"}'))
    const dialog = await openNew()
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))
    fireEvent.click(await within(dialog).findByTestId('next-band-remove-mcpServers-github'))
    const ask = await screen.findByRole('dialog', { name: 'Remove “github”?' })
    const getsBefore = mockCaps.get.mock.calls.length
    mockCaps.get.mockResolvedValue({ ...view, revision: 'r2' })
    fireEvent.click(within(ask).getByRole('button', { name: 'Remove' }))
    expect(await within(dialog).findByTestId('next-builtfrom-remove-error')).toHaveTextContent(
      "This bot's abilities changed since you opened this. Nothing was removed; check the list and press Remove again.",
    )
    expect(mockCaps.save).not.toHaveBeenCalled()
    expect(mockCaps.get.mock.calls.length).toBeGreaterThan(getsBefore)
    expect(mockCaps.preview).toHaveBeenCalledTimes(1)
    fireEvent.click(within(dialog).getByTestId('next-band-remove-mcpServers-github'))
    const retryAsk = await screen.findByRole('dialog', { name: 'Remove “github”?' })
    expect(mockCaps.preview).toHaveBeenCalledTimes(1)
    fireEvent.click(within(retryAsk).getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(mockCaps.save).toHaveBeenCalledTimes(1))
    expect(mockCaps.preview.mock.calls[1][1].revision).toBe('r2')
  })

  it('says a Remove refused for an unreadable Bot file in words, never as the code', async () => {
    mockCaps.get.mockResolvedValue({
      ...CAPS_VIEW, mode: 'mate', revision: 'r1',
      worker: { rows: [{
        section: 'mcpServers', id: 'github', label: 'github', state: 'local', present: true, value: true,
        remove: { section: 'mcpServers', id: 'github' },
      }] },
    })
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    mockCaps.preview.mockRejectedValueOnce(new ApiError(409, 'invalid_spec', '{"error":"invalid_spec","code":"invalid_spec"}'))
    const dialog = await openNew()
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))
    fireEvent.click(await within(dialog).findByTestId('next-band-remove-mcpServers-github'))
    const ask = await screen.findByRole('dialog', { name: 'Remove “github”?' })
    fireEvent.click(within(ask).getByRole('button', { name: 'Remove' }))
    const notice = await within(dialog).findByTestId('next-builtfrom-remove-error')
    expect(notice).toHaveTextContent("This bot's config file can't be read. Fix or restore the file, then try again.")
    expect(notice).not.toHaveTextContent(/invalid_spec/)
    expect(mockCaps.save).not.toHaveBeenCalled()
  })

  it('asks before removing an added capability, naming it, and sends nothing on cancel', async () => {
    const row = (section: CapabilityRow['section'], id: string, state: CapabilityRow['state']): CapabilityRow => ({
      section, id, label: id, state, present: true, value: true, managed: false, shared_reference: false,
      remove: state === 'local' ? { section, id } : null,
    })
    mockCaps.get.mockResolvedValue({
      ...CAPS_VIEW, mode: 'mate', template: { ...CAPS_VIEW.template, name: 'c0ffee12', scope: 'mate' },
      worker: { rows: [row('mcpServers', 'github', 'local')] },
    })
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    const dialog = await openNew()
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))
    const added = await within(dialog).findByTestId('next-band-added')
    const getsBefore = mockCaps.get.mock.calls.length
    fireEvent.click(within(added).getByTestId('next-band-remove-mcpServers-github'))
    const ask = await screen.findByRole('dialog', { name: 'Remove “github”?' })
    expect(ask).toHaveTextContent('It stops being available to this bot. You can add it back with Add abilities.')
    fireEvent.click(within(ask).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Remove “github”?' })).toBeNull())
    expect(mockCaps.preview).not.toHaveBeenCalled()
    expect(mockCaps.save).not.toHaveBeenCalled()
    // Cancel does not even read a fresh revision for the remove draft.
    expect(mockCaps.get.mock.calls.length).toBe(getsBefore)
    expect(within(added).getByText('github')).toBeInTheDocument()
  })

  it('keeps the editor open through the Remove confirm: real pointer, focus and Escape', async () => {
    const user = userEvent.setup()
    const row = (section: CapabilityRow['section'], id: string): CapabilityRow => ({
      section, id, label: id, state: 'local', present: true, value: true, managed: false, shared_reference: false,
      remove: { section, id },
    })
    mockCaps.get.mockResolvedValue({
      ...CAPS_VIEW, mode: 'mate', template: { ...CAPS_VIEW.template, name: 'c0ffee12', scope: 'mate' },
      worker: { rows: [row('mcpServers', 'github')] },
    })
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    const dialog = await openNew()
    await user.click(await within(dialog).findByTestId('next-rail-builtFrom'))
    const added = await within(dialog).findByTestId('next-band-added')
    // Escape closes only the confirm.
    await user.click(within(added).getByTestId('next-band-remove-mcpServers-github'))
    await screen.findByRole('dialog', { name: 'Remove “github”?' })
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Remove “github”?' })).toBeNull())
    expect(screen.getByTestId('crew-editor-next-dialog')).toBeInTheDocument()
    // Confirming removes, and the editor stays.
    await user.click(within(added).getByTestId('next-band-remove-mcpServers-github'))
    const ask = await screen.findByRole('dialog', { name: 'Remove “github”?' })
    await user.click(within(ask).getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(mockCaps.save).toHaveBeenCalled())
    expect(screen.getByTestId('crew-editor-next-dialog')).toBeInTheDocument()
  })

  it('removes a skill under the stored row the server names, not the displayed section', async () => {
    const uri = 'skill:///home/x/skills/release-notes/SKILL.md'
    mockCaps.get.mockResolvedValue({
      ...CAPS_VIEW, mode: 'mate', template: { ...CAPS_VIEW.template, name: 'c0ffee12', scope: 'mate' },
      worker: {
        rows: [{
          section: 'skills', id: uri, label: '', state: 'local', present: true, value: uri,
          managed: false, shared_reference: true, remove: { section: 'resources', id: uri },
        }],
      },
    })
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    const dialog = await openNew()
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))
    const added = await within(dialog).findByTestId('next-band-added')
    fireEvent.click(within(added).getByTestId(`next-band-remove-skills-${uri}`))
    const ask = await screen.findByRole('dialog', { name: 'Remove “release-notes”?' })
    fireEvent.click(within(ask).getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(mockCaps.preview).toHaveBeenCalled())
    const draft = mockCaps.preview.mock.calls[0][1]
    expect(draft.operations).toEqual([{ section: 'resources', id: uri, action: 'remove' }])
  })

  it('lists the file resources the worker loads under Resources, and removes an added one', async () => {
    const notes = 'file:///home/x/kit/kit-notes.md'
    const steering = 'file://.kiro/steering/**/*.md'
    const row = (id: string, state: CapabilityRow['state']): CapabilityRow => ({
      section: 'resources', id, label: id, state, present: true, value: id, managed: false, shared_reference: true,
      remove: state === 'local' ? { section: 'resources', id } : null,
    })
    mockCaps.get.mockResolvedValue({
      ...CAPS_VIEW, mode: 'mate', template: { ...CAPS_VIEW.template, name: 'c0ffee12', scope: 'mate' },
      worker: { rows: [row(steering, 'inherited'), row(notes, 'local')] },
    })
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    const dialog = await openNew()
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))

    const comesWith = await within(dialog).findByTestId('next-band-comes-with')
    expect(within(comesWith).getByTestId('next-band-comes-with-group-resources')).toHaveTextContent('Resources')
    expect(within(comesWith).getByText('.kiro/steering/**/*.md')).toHaveAccessibleDescription(steering)
    expect(within(comesWith).queryByTestId(`next-band-remove-resources-${steering}`)).toBeNull()

    const added = within(dialog).getByTestId('next-band-added')
    expect(within(added).getByTestId('next-band-added-group-resources')).toHaveTextContent('Resources')
    expect(within(added).getByText('/home/x/kit/kit-notes.md')).toHaveAccessibleDescription(notes)
    fireEvent.click(within(added).getByTestId(`next-band-remove-resources-${notes}`))
    const ask = await screen.findByRole('dialog', { name: 'Remove “/home/x/kit/kit-notes.md”?' })
    fireEvent.click(within(ask).getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(mockCaps.save).toHaveBeenCalled())
    expect(mockCaps.preview.mock.calls[0][1].operations).toEqual([{ section: 'resources', id: notes, action: 'remove' }])
  })

  it("shows a cut-off band row's whole name and its id in the tip on keyboard focus, never in a native title", async () => {
    const id = 'file:///home/x/projects/payments-service/docs/runbooks/oncall/**/*.md'
    mockCaps.get.mockResolvedValue({
      ...CAPS_VIEW, mode: 'mate', template: { ...CAPS_VIEW.template, name: 'c0ffee12', scope: 'mate' },
      worker: {
        rows: [{
          section: 'resources', id, label: id, state: 'local', present: true, value: id,
          managed: false, shared_reference: true, remove: { section: 'resources', id },
        }],
      },
    })
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    const dialog = await openNew()
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))
    const bandRow = within(await within(dialog).findByTestId('next-band-added')).getByTestId('next-band-added-row')
    const label = within(bandRow).getByText('/home/x/projects/payments-service/docs/runbooks/oncall/**/*.md')
    expect(label.getAttribute('title')).toBe('')
    expect(label.getAttribute('tabindex')).toBe('0')
    expect(label).toHaveClass('truncate')
    fireEvent.focus(label)
    // The bubble leads with the name the row shows, then the id the Bot's file names it by.
    expect(screen.getByRole('tooltip').textContent).toBe(`/home/x/projects/payments-service/docs/runbooks/oncall/**/*.md${id}`)
    fireEvent.blur(label)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('offers no Remove for an added row that names no stored row', async () => {
    mockCaps.get.mockResolvedValue({
      ...CAPS_VIEW, mode: 'mate', template: { ...CAPS_VIEW.template, name: 'c0ffee12', scope: 'mate' },
      worker: {
        rows: [{
          section: 'mcpServers', id: 'jira', label: 'jira', state: 'local', present: true, value: true,
          managed: false, shared_reference: false, remove: null,
        }],
      },
    })
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    const dialog = await openNew()
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))
    const added = await within(dialog).findByTestId('next-band-added')
    expect(within(added).getByText('jira')).toBeInTheDocument()
    expect(within(added).queryByTestId('next-band-remove-mcpServers-jira')).toBeNull()
  })

  it('renders the General pane fields (name, built-from, workspace, color)', async () => {
    const dialog = await openNew()
    // General is the default section.
    expect(within(dialog).getByTestId('display-name-input')).toBeInTheDocument()
    expect(within(dialog).getByTestId('next-avatar-button')).toBeInTheDocument()
    // The built-from SimpleSelect (stub) shows the current template.
    expect(within(dialog).getByRole('combobox', { name: /built from/i })).toHaveTextContent('oncall-agent')
  })
})

describe('CrewEditorNextDialog — Capabilities view (read-only two bands)', () => {
  it('shows loading then the bands once capabilities resolve', async () => {
    let resolveCaps: (v: CapabilityView) => void = () => {}
    mockCaps.get.mockReturnValue(new Promise((res) => { resolveCaps = res }))
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    expect(await within(dialog).findByText(/loading/i)).toBeInTheDocument()
    resolveCaps(CAPS_VIEW)
    // The non-mate CAPS_VIEW rows are all inherited → the Comes-with band.
    const comesWith = await within(dialog).findByTestId('next-band-comes-with')
    fireEvent.click(within(comesWith).getByTestId('next-band-comes-with-group-tools'))
    expect(within(comesWith).getByText('fs_read')).toBeInTheDocument()
  })

  it('surfaces an error when the capabilities read fails', async () => {
    mockCaps.get.mockRejectedValue(new Error('caps boom'))
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    expect(await within(dialog).findByTestId('next-builtfrom-error')).toBeInTheDocument()
  })

  it.each([
    ['the gateway gave up on it', new ApiError(503, 'capabilities_unavailable', '{"error":"capabilities_unavailable","code":"capabilities_unavailable"}')],
    ['the dashboard deadline ended it', Object.assign(new Error('deadline exceeded'), { name: 'TimeoutError' })],
  ])('names a stalled capabilities read as the load error when %s, never its raw text', async (_case, error) => {
    mockCaps.get.mockRejectedValue(error)
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const notice = await within(dialog).findByTestId('next-builtfrom-error')
    expect(notice).toHaveTextContent(/load this bot.s capabilities/)
    expect(notice).not.toHaveTextContent(/capabilities_unavailable|deadline exceeded/)
  })

  it.each([
    ['the gateway timed it out', new ApiError(503, 'capabilities_unavailable', '{"error":"capabilities_unavailable","code":"capabilities_unavailable","reason":"timed_out"}')],
    ['the dashboard deadline ended it', Object.assign(new Error('deadline exceeded'), { name: 'TimeoutError' })],
  ])('says why a read that ran out of time failed when %s, and where the log is', async (_case, error) => {
    mockCaps.get.mockRejectedValue(error)
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const notice = await within(dialog).findByTestId('next-builtfrom-error')
    expect(notice).toHaveTextContent(/did not finish loading in time/)
    expect(notice).toHaveTextContent(/many added abilities/)
    expect(notice).toHaveTextContent(/gateway log names the bot/)
  })

  it('points any other unavailable read at the gateway log', async () => {
    mockCaps.get.mockRejectedValue(new ApiError(503, 'capabilities_unavailable', '{"error":"capabilities_unavailable","code":"capabilities_unavailable"}'))
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const notice = await within(dialog).findByTestId('next-builtfrom-error')
    expect(notice).toHaveTextContent('The gateway log has the details.')
    expect(notice).not.toHaveTextContent(/in time/)
  })

  it('says a Bot file that no longer parses can be fixed or restored, never as the code', async () => {
    mockCaps.get.mockRejectedValue(new ApiError(409, 'invalid_spec', '{"error":"invalid_spec","code":"invalid_spec"}'))
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const notice = await within(dialog).findByTestId('next-builtfrom-error')
    expect(notice).toHaveTextContent(/load this bot.s capabilities/)
    expect(notice).toHaveTextContent("This bot's config file can't be read. Fix or restore the file, then try again.")
    expect(notice).not.toHaveTextContent(/invalid_spec/)
  })

  it('reads the capabilities again on Try again and shows them once they load', async () => {
    mockCaps.get.mockRejectedValue(new ApiError(503, 'capabilities_unavailable', '{"error":"capabilities_unavailable","code":"capabilities_unavailable","reason":"timed_out"}'))
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const retry = await within(dialog).findByTestId('next-builtfrom-retry')
    const readsBefore = mockCaps.get.mock.calls.length
    mockCaps.get.mockResolvedValue(CAPS_VIEW)
    fireEvent.click(retry)
    expect(await within(dialog).findByTestId('next-band-comes-with')).toBeInTheDocument()
    expect(within(dialog).queryByTestId('next-builtfrom-error')).toBeNull()
    expect(mockCaps.get.mock.calls.length).toBeGreaterThan(readsBefore)
  })

  it('hands the load error to the agent only through the editor leave guard', async () => {
    mockCaps.get.mockRejectedValue(new ApiError(503, 'capabilities_unavailable', '{"error":"capabilities_unavailable","code":"capabilities_unavailable","reason":"timed_out"}'))
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const notice = await within(dialog).findByTestId('next-builtfrom-error')
    // The guard vetoes, as it does when the user keeps an unsaved draft.
    leaveSpy.mockImplementationOnce(() => {})
    fireEvent.click(within(notice).getByRole('button', { name: /ask the agent/i }))
    expect(leaveSpy).toHaveBeenCalledTimes(1)
    // A vetoed hand-off leaves the editor and its notice where they were.
    expect(within(dialog).getByTestId('next-builtfrom-error')).toBeInTheDocument()
  })

  // The Bots page's own wiring: its registered guard refuses a leave over
  // unsaved panes and only raises the editor's discard confirm, so the
  // hand-off must ride that confirm instead of the page guard.
  function PageHost({ pendingWrite = false }: { pendingWrite?: boolean }) {
    const [editingCrew, setEditingCrew] = useState('oncall')
    const crewAgentsQuery = useQuery({ queryKey: ['kirocrew-agents'], queryFn: () => mockApi.kirocrewAgents() })
    const leave = useGuardedLeave()
    const ctl = useCrewEditor({
      editingName: editingCrew,
      agents: (crewAgentsQuery.data?.agents || []) as KiroCrewAgent[],
      agentsLoaded: crewAgentsQuery.data !== undefined,
      defaultAgent: crewAgentsQuery.data?.default_agent || '',
      refetchAgents: () => {},
      onClose: () => setEditingCrew(''),
      leave,
    })
    const { dirtyPanes, requestClose } = ctl
    useRegisterNavigationLeaveGuard(() => {
      // A write of the page's own (a Heartbeat save) still in flight refuses.
      if (pendingWrite) return false
      if (!editingCrew || dirtyPanes.size === 0) return true
      requestClose()
      return false
    })
    return <CrewEditorModal ctl={ctl} />
  }

  async function openOnBotsPage(pendingWrite = false) {
    mockCaps.get.mockRejectedValue(new ApiError(503, 'capabilities_unavailable', '{"error":"capabilities_unavailable","code":"capabilities_unavailable","reason":"timed_out"}'))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = configureStore({ reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer } })
    render(
      <QueryClientProvider client={qc}><Provider store={store}><MemoryRouter>
        <NavigationLeaveGuardProvider><PageHost pendingWrite={pendingWrite} /></NavigationLeaveGuardProvider>
      </MemoryRouter></Provider></QueryClientProvider>,
    )
    return screen.findByTestId('crew-editor-next-dialog')
  }

  it('on the Bots page, hands off at once when nothing is unsaved', async () => {
    const dialog = await openOnBotsPage()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const notice = await within(dialog).findByTestId('next-builtfrom-error')
    fireEvent.click(within(notice).getByRole('button', { name: /ask the agent/i }))
    expect(sendErrorToChat).toHaveBeenCalledTimes(1)
  })

  it('on the Bots page, hands off over unsaved edits only after the discard is confirmed', async () => {
    const dialog = await openOnBotsPage()
    fireEvent.change(within(dialog).getByTestId('display-name-input'), { target: { value: 'Renamed' } })
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const notice = await within(dialog).findByTestId('next-builtfrom-error')
    fireEvent.click(within(notice).getByRole('button', { name: /ask the agent/i }))
    expect(sendErrorToChat).not.toHaveBeenCalled()
    // Keep editing: nothing is handed off, and a later close does not hand off either.
    fireEvent.click(await screen.findByTestId('crew-sched-discard-keep'))
    expect(sendErrorToChat).not.toHaveBeenCalled()
    fireEvent.click(within(notice).getByRole('button', { name: /ask the agent/i }))
    fireEvent.click(await screen.findByTestId('crew-sched-discard-confirm'))
    expect(sendErrorToChat).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(screen.queryByTestId('crew-editor-next-dialog')).toBeNull())
  })

  it('on the Bots page, still asks the page guard after the editor discard is confirmed', async () => {
    const dialog = await openOnBotsPage(true)
    fireEvent.change(within(dialog).getByTestId('display-name-input'), { target: { value: 'Renamed' } })
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const notice = await within(dialog).findByTestId('next-builtfrom-error')
    fireEvent.click(within(notice).getByRole('button', { name: /ask the agent/i }))
    fireEvent.click(await screen.findByTestId('crew-sched-discard-confirm'))
    await waitFor(() => expect(screen.queryByTestId('crew-editor-next-dialog')).toBeNull())
    // Discarding the editor's edits does not waive the page's pending write.
    expect(sendErrorToChat).not.toHaveBeenCalled()
  })

  it('lists comes-with tools, MCP servers and skills in collapsible kind groups, none removable', async () => {
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const comesWith = await within(dialog).findByTestId('next-band-comes-with')
    // MCP servers and skills are open by default.
    expect(within(comesWith).getByText('github')).toBeInTheDocument()
    expect(within(comesWith).getByText('Writing Tests')).toBeInTheDocument()
    // Tools starts collapsed; expand to see them.
    fireEvent.click(within(comesWith).getByTestId('next-band-comes-with-group-tools'))
    expect(within(comesWith).getByText('fs_read')).toBeInTheDocument()
    expect(within(comesWith).getByText('fs_write')).toBeInTheDocument()
    // No remove control anywhere in the comes-with band.
    expect(comesWith.querySelector('[data-testid^="next-band-remove-"]')).toBeNull()
  })

  it('shows the Added band empty-state when the file adds nothing', async () => {
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const added = await within(dialog).findByTestId('next-band-added')
    expect(within(added).getByTestId('next-band-added-empty')).toBeInTheDocument()
  })

  it('points a mate that owns its file at the Add abilities button it shows', async () => {
    mockCaps.get.mockResolvedValue({ ...CAPS_VIEW, mode: 'mate', template: { ...CAPS_VIEW.template, scope: 'mate' } })
    mockKit.get.mockResolvedValue({ member: 'oncall', revision: 'r1' })
    const dialog = await openNew()
    fireEvent.click(await within(dialog).findByTestId('next-rail-builtFrom'))
    const added = await within(dialog).findByTestId('next-band-added')
    expect(added).toHaveTextContent('removed ones can be added back with Add abilities')
    expect(within(added).getByTestId('next-band-added-empty')).toHaveTextContent('Nothing added yet. Use Add abilities to copy some in.')
    expect(await within(dialog).findByTestId('next-pane-advanced')).toBeInTheDocument()
  })

  it('tells a built-in agent its abilities are fixed, never naming the hidden Add abilities button', async () => {
    mockCaps.get.mockResolvedValue({ ...CAPS_VIEW, mode: 'shared' })
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const added = await within(dialog).findByTestId('next-band-added')
    expect(within(added).getByTestId('next-band-added-empty')).toHaveTextContent('oncall is a built-in agent. Nothing can be added to it here.')
    expect(added).not.toHaveTextContent('Add abilities')
    expect(within(dialog).queryByTestId('next-pane-advanced')).toBeNull()
  })

  it.each([
    ['a shared custom agent', { mode: 'shared' as const, source: 'custom' as const }],
    ['a forked copy of a built-in agent', { mode: 'inherited' as const, source: 'builtin' as const }],
    ['a legacy forked copy', { mode: 'legacy_snapshot' as const, source: 'unknown' as const }],
  ])('tells a crewmate on %s that nothing can be added here, never naming the hidden button', async (_label, { mode, source }) => {
    mockCaps.get.mockResolvedValue({ ...CAPS_VIEW, mode, template: { ...CAPS_VIEW.template, source } })
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const added = await within(dialog).findByTestId('next-band-added')
    expect(within(added).getByTestId('next-band-added-empty')).toHaveTextContent('Nothing can be added to oncall here.')
    expect(added).not.toHaveTextContent('built-in')
    expect(added).not.toHaveTextContent('Add abilities')
  })
})

describe('CrewEditorNextDialog — Parent updates waiting for the owner', () => {
  const change = (c: Partial<CapabilityView['parent_changes'][number]> & Pick<CapabilityView['parent_changes'][number], 'section' | 'id'>) => ({
    kind: 'changed' as const, conflict: false, requires_approval: true, before: null, after: null, ...c,
  })
  // An env value change reads the same on both sides once masked; github's and
  // local-fs's own rows (CAPS_VIEW) already run the url and command the
  // template has now, as Crew's refresh leaves them; the last two do not wait
  // (an override covers one, the other applies on its own).
  const PARENT_VIEW: CapabilityView = {
    ...CAPS_VIEW,
    parent_changes: [
      change({ section: 'mcpServers', id: 'notes', before: { command: 'node', env: { API_KEY: '[REDACTED]' } }, after: { command: 'node', env: { API_KEY: '[REDACTED]' } } }),
      change({ section: 'mcpServers', id: 'jira', kind: 'added', after: { url: 'https://jira.example.com/mcp' } }),
      change({ section: 'mcpServers', id: 'github', before: { url: 'https://a' }, after: { url: 'https://api.githubcopilot.com/mcp' } }),
      change({ section: 'mcpServers', id: 'local-fs', before: { command: 'a' }, after: { command: '/usr/bin/node' } }),
      change({ section: 'allowedTools', id: '@jira', kind: 'added', conflict: true, after: true }),
      change({ section: 'tools', id: 'fs_write', kind: 'removed', requires_approval: false, before: true }),
    ],
  }

  it('lists only the updates that wait for the owner, naming what changed but never a value', async () => {
    mockCaps.get.mockResolvedValue(PARENT_VIEW)
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const band = await within(dialog).findByTestId('next-band-parent-updates')
    expect(band).toHaveTextContent('Updates from oncall-agent')
    const rows = within(band).getAllByTestId('next-band-parent-updates-row')
    expect(rows.map(r => r.textContent)).toEqual([
      'notesSettings changed: a hidden value in envnodeAccept',
      'jiraNewjira.example.comAccept',
    ])
    expect(band).not.toHaveTextContent('REDACTED')
  })

  it('lists a change to a server Kiro Crew keeps current that the bot\'s copy does not run yet, or that a masked value may hide', async () => {
    // The copy still keeps the old disabled tools; it runs the new args, but its env is masked.
    const core: CapabilityRow = { section: 'mcpServers', id: 'kirocrew-core', label: 'kirocrew-core', state: 'inherited', present: true, managed: true, value: { command: 'kirocrew', disabledTools: ['spawn_run'] } }
    const search: CapabilityRow = { section: 'mcpServers', id: 'kirocrew-search', label: 'kirocrew-search', state: 'inherited', present: true, managed: true, value: { command: 'kirocrew', args: ['b'], env: { API_KEY: '[REDACTED]' } } }
    mockCaps.get.mockResolvedValue({
      ...PARENT_VIEW,
      rows: [...CAPS_VIEW.rows, core, search],
      parent_changes: [
        // github and local-fs stay hidden: their own rows already run the new url and command.
        ...PARENT_VIEW.parent_changes.filter(c => c.id === 'github' || c.id === 'local-fs'),
        change({ section: 'mcpServers', id: 'kirocrew-core', before: { command: 'kirocrew', disabledTools: ['spawn_run'] }, after: { command: 'kirocrew', disabledTools: [] } }),
        // Its args changed, and its env is masked alike on both sides: that may have changed too.
        change({ section: 'mcpServers', id: 'kirocrew-search', before: { command: 'kirocrew', args: ['a'], env: { API_KEY: '[REDACTED]' } }, after: { command: 'kirocrew', args: ['b'], env: { API_KEY: '[REDACTED]' } } }),
      ],
    })
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const band = await within(dialog).findByTestId('next-band-parent-updates')
    expect(within(band).getAllByTestId('next-band-parent-updates-row').map(r => r.textContent)).toEqual([
      'kirocrew-coreSettings changed: disabledToolskirocrewAccept',
      'kirocrew-searchSettings changed: args, maybe also a hidden value in envkirocrewAccept',
    ])
  })

  it('leaves out a server whose copy already runs the template\'s new command and args, an app\'s server too', async () => {
    const refreshed: CapabilityRow = { section: 'mcpServers', id: 'kirocrew-core', label: 'kirocrew-core', state: 'inherited', present: true, managed: true, value: { command: 'kirocrew2', args: ['mcp', 'v2'] } }
    const app: CapabilityRow = { section: 'mcpServers', id: 'notes-app:notes', label: 'notes', state: 'inherited', present: true, value: { command: 'node', args: ['app-v2.js'] } }
    mockCaps.get.mockResolvedValue({
      ...PARENT_VIEW,
      rows: [...CAPS_VIEW.rows, refreshed, app],
      parent_changes: [
        change({ section: 'mcpServers', id: 'kirocrew-core', before: { command: 'kirocrew', args: ['mcp'] }, after: { command: 'kirocrew2', args: ['mcp', 'v2'] } }),
        change({ section: 'mcpServers', id: 'notes-app:notes', before: { command: 'node', args: ['app.js'] }, after: { command: 'node', args: ['app-v2.js'] } }),
        change({ section: 'mcpServers', id: 'jira', kind: 'added', after: { url: 'https://jira.example.com/mcp' } }),
      ],
    })
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const band = await within(dialog).findByTestId('next-band-parent-updates')
    expect(within(band).getAllByTestId('next-band-parent-updates-row').map(r => r.textContent)).toEqual([
      'jiraNewjira.example.comAccept',
    ])
  })

  it('lists a managed-name server a template changed while the bot\'s copy still runs the old command', async () => {
    // A custom template's kirocrew-core: Kiro Crew does not refresh it, so the copy keeps the old command and args.
    const stale: CapabilityRow = { section: 'mcpServers', id: 'kirocrew-core', label: 'kirocrew-core', state: 'inherited', present: true, managed: true, value: { command: 'kirocrew', args: ['mcp'] } }
    mockCaps.get.mockResolvedValue({
      ...PARENT_VIEW,
      rows: [...CAPS_VIEW.rows, stale],
      parent_changes: [
        change({ section: 'mcpServers', id: 'kirocrew-core', before: { command: 'kirocrew', args: ['mcp'] }, after: { command: 'kirocrew2', args: ['mcp', 'v2'] } }),
      ],
    })
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const band = await within(dialog).findByTestId('next-band-parent-updates')
    expect(within(band).getAllByTestId('next-band-parent-updates-row').map(r => r.textContent)).toEqual([
      'kirocrew-coreSettings changed: command and argskirocrew2Accept',
    ])
    expect(within(band).getByTestId('next-parent-accept-mcpServers-kirocrew-core')).toBeEnabled()
  })

  it('keeps every Accept off while the footer Save runs', async () => {
    let finishSave: (v: unknown) => void = () => {}
    mockApi.updateKirocrewAgent.mockReturnValue(new Promise((res) => { finishSave = res }))
    mockCaps.get.mockResolvedValue(PARENT_VIEW)
    const dialog = await openNew()
    fireEvent.change(within(dialog).getByTestId('display-name-input'), { target: { value: 'On-Call Bot' } })
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const band = await within(dialog).findByTestId('next-band-parent-updates')
    const accepts = () => within(band).getAllByRole('button', { name: 'Accept' })
    expect(accepts()).toHaveLength(2)
    accepts().forEach(b => expect(b).toBeEnabled())
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalled())
    await waitFor(() => accepts().forEach(b => expect(b).toBeDisabled()))
    finishSave({})
    await waitFor(() => expect(screen.queryByTestId('crew-editor-next-dialog')).toBeNull())
  })

  it('accepts one update alone after a confirm, and re-reads the binding the save moves', async () => {
    mockCaps.get.mockResolvedValue(PARENT_VIEW)
    const notes: CapabilityRow = { section: 'mcpServers', id: 'notes', label: 'notes', state: 'inherited', present: true, value: { command: 'node' } }
    mockCaps.preview.mockResolvedValue({ ...CAPS_VIEW, rows: [...CAPS_VIEW.rows, notes], preview_token: 'tok-1', impact: [] } as CapabilityPreview)
    // The saved spec carries the accepted server, so no note follows.
    mockCaps.save.mockResolvedValue({ ...PARENT_VIEW, rows: [...CAPS_VIEW.rows, notes] })
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    fireEvent.click(await within(dialog).findByTestId('next-parent-accept-mcpServers-notes'))
    const cancel = await screen.findByRole('dialog', { name: 'Accept the update to “notes”?' })
    fireEvent.click(within(cancel).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Accept the update to “notes”?' })).toBeNull())
    expect(mockCaps.preview).not.toHaveBeenCalled()

    const agentReads = mockApi.kirocrewAgents.mock.calls.length
    fireEvent.click(within(dialog).getByTestId('next-parent-accept-mcpServers-notes'))
    const ask = await screen.findByRole('dialog', { name: 'Accept the update to “notes”?' })
    expect(ask).toHaveTextContent('This bot then uses the current “notes” from its template, “oncall-agent”. This is saved right away.')
    // Accepting is not a destructive act, so the confirm is not styled as one.
    const yes = within(ask).getByRole('button', { name: 'Accept' })
    expect(yes.className).not.toContain('text-danger')
    fireEvent.click(yes)
    await waitFor(() => expect(mockCaps.save).toHaveBeenCalled())
    expect(mockCaps.preview.mock.calls[0][1]).toEqual({
      revision: 'rev-1', enroll: false, operations: [], accept_parent: [{ section: 'mcpServers', id: 'notes' }], accept_members: [],
    })
    expect(mockCaps.save.mock.calls[0][1]).toMatchObject({ preview_token: 'tok-1' })
    await waitFor(() => expect(mockApi.kirocrewAgents.mock.calls.length).toBeGreaterThan(agentReads))
    // The button comes back only once the accept has finished, note included.
    await waitFor(() => expect(within(dialog).getByTestId('next-parent-accept-mcpServers-notes')).toBeEnabled())
    expect(within(dialog).queryByTestId('next-builtfrom-accept-note')).toBeNull()
  })

  it('says so when the saved spec does not carry the accepted approval, and waits while an Approvals draft is open', async () => {
    const approval = change({ section: 'autoApprove', id: '@github/close_issue', kind: 'added', after: true })
    mockCaps.get.mockResolvedValue({ ...PARENT_VIEW, parent_changes: [approval] })
    // The preview projects the row, but the saved view (beforeEach's CAPS_VIEW) has no
    // such row: a governance filter or an off server dropped it.
    const projected: CapabilityRow = { section: 'autoApprove', id: '@github/close_issue', label: 'close_issue', state: 'local', present: true, value: null }
    mockCaps.preview.mockResolvedValue({ ...CAPS_VIEW, rows: [...CAPS_VIEW.rows, projected], preview_token: 'tok-1', impact: [] } as CapabilityPreview)
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-approvals'))
    fireEvent.click(await within(dialog).findByTestId('next-approval-toggle-fs_read'))
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    expect(await within(dialog).findByTestId('next-parent-accept-autoApprove-@github/close_issue')).toBeDisabled()
    // The band says why Accept is off; the row, under Auto-run, that the approval then runs without asking.
    expect(within(dialog).getByTestId('next-band-parent-updates-wait')).toHaveTextContent('Save or discard your Approvals change first.')
    expect(within(dialog).getByTestId('next-band-parent-updates')).toHaveTextContent('Auto-run')
    expect(within(dialog).getByTestId('next-band-parent-updates-row')).toHaveTextContent('New: runs without asking you')

    fireEvent.click(within(dialog).getByTestId('next-rail-approvals'))
    fireEvent.click(await within(dialog).findByTestId('next-approval-toggle-fs_read'))
    fireEvent.click(within(dialog).getByTestId('next-rail-builtFrom'))
    const accept = await within(dialog).findByTestId('next-parent-accept-autoApprove-@github/close_issue')
    expect(accept).toBeEnabled()
    expect(within(dialog).queryByTestId('next-band-parent-updates-wait')).toBeNull()
    fireEvent.click(accept)
    const ask = await screen.findByRole('dialog', { name: 'Accept the update to “@github/close_issue”?' })
    expect(ask).toHaveTextContent('This bot then runs “@github/close_issue” without asking you first. This is saved right away.')
    fireEvent.click(within(ask).getByRole('button', { name: 'Accept' }))
    expect(await within(dialog).findByTestId('next-builtfrom-accept-note')).toHaveTextContent(
      'To turn on “@github/close_issue”, add its server to this bot or allow it in your security settings. The update was accepted.',
    )
  })

  it('drops the note when the editor closes, so a reopened editor does not repeat it', async () => {
    const user = userEvent.setup()
    const approval = change({ section: 'autoApprove', id: '@github/close_issue', kind: 'added', after: true })
    mockCaps.get.mockResolvedValue({ ...PARENT_VIEW, parent_changes: [approval] })
    mockCaps.save.mockResolvedValue({ ...PARENT_VIEW, parent_changes: [approval] })
    const dialog = await openNew()
    await user.click(within(dialog).getByTestId('next-rail-builtFrom'))
    await user.click(await within(dialog).findByTestId('next-parent-accept-autoApprove-@github/close_issue'))
    await user.click(within(await screen.findByRole('dialog', { name: 'Accept the update to “@github/close_issue”?' })).getByRole('button', { name: 'Accept' }))
    await within(dialog).findByTestId('next-builtfrom-accept-note')
    await waitFor(() => expect(within(dialog).getByTestId('next-parent-accept-autoApprove-@github/close_issue')).toBeEnabled())

    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByTestId('crew-editor-next-dialog')).toBeNull())
    await user.click(screen.getByTestId('open-editor'))
    const again = await screen.findByTestId('crew-editor-next-dialog')
    await user.click(within(again).getByTestId('next-rail-builtFrom'))
    await within(again).findByTestId('next-parent-accept-autoApprove-@github/close_issue')
    expect(within(again).queryByTestId('next-builtfrom-accept-note')).toBeNull()
  })
})

describe('CrewEditorNextDialog — Behavior / Approvals', () => {
  it('renders the approvals editor and runs toggle → review → save', async () => {
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-approvals'))
    // Approvals is now its own top-level rail section.
    const approvals = await within(dialog).findByTestId('next-approvals')

    // Toggle the fs_read grant on-mate: this dirties the editor and reveals Save.
    fireEvent.click(within(approvals).getByTestId('next-approval-toggle-fs_read'))
    const save = await within(approvals).findByTestId('next-approvals-save')
    // First click reviews (preview), second click saves.
    fireEvent.click(save)
    await waitFor(() => expect(mockCaps.preview).toHaveBeenCalled())
    fireEvent.click(within(approvals).getByTestId('next-approvals-save'))
    await waitFor(() => expect(mockCaps.save).toHaveBeenCalled())
  })

  it('a dirty approval draft does not enable footer Save, and survives section nav', async () => {
    // Footer Save runs the roster-only save and closes, so a child draft
    // (approvals) it cannot persist must NOT enable it — otherwise saving
    // silently drops the draft. And navigation is now ALLOWED while an approvals
    // draft is live, because the draft state is lifted to the dialog and
    // survives the pane unmounting (matching the classic always-mounted pane).
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-approvals'))
    const approvals = await within(dialog).findByTestId('next-approvals')
    fireEvent.click(within(approvals).getByTestId('next-approval-toggle-fs_read'))
    expect(await within(dialog).findByTestId('next-unsaved-note')).toBeInTheDocument()
    // Footer Save is NOT enabled by the child draft alone.
    expect(within(dialog).getByRole('button', { name: 'Save changes' })).toBeDisabled()
    // Because the footer Save is disabled when only a child pane is dirty, the
    // note must point the user at the pane's own Save, not show the generic
    // "Unsaved changes" next to a dead button.
    expect(within(dialog).getByTestId('next-unsaved-note')).toHaveTextContent('Not saved — use Save in this section')
    // Navigation is NO LONGER blocked: switching to General works (the approvals
    // pane unmounts), and the dirty note persists because the draft lives in the
    // dialog, not the pane.
    fireEvent.click(within(dialog).getByTestId('next-rail-general'))
    expect(within(dialog).queryByTestId('next-approvals')).not.toBeInTheDocument()
    expect(within(dialog).getByTestId('next-unsaved-note')).toBeInTheDocument()
    // Returning to Approvals shows the draft preserved: fs_read is still toggled
    // on-mate (its row carries the "changed" marker).
    fireEvent.click(within(dialog).getByTestId('next-rail-approvals'))
    const approvals2 = await within(dialog).findByTestId('next-approvals')
    expect(within(approvals2).getByTestId('next-approval-toggle-fs_read')).toHaveAttribute('aria-checked', 'false')
  })

  it('keeps footer Save disabled when a roster field AND a child draft are both dirty', async () => {
    // GPT F2: a `.every(p => capabilities||schedules)` guard re-enabled Save
    // once ANY roster pane was dirty alongside a live capability draft, so the
    // roster-only save would close and silently drop the child draft. Save must
    // stay disabled while a capability draft is live, regardless of roster dirt.
    const dialog = await openNew()
    // Make a roster field dirty (display name) — on its own this enables Save.
    fireEvent.change(within(dialog).getByTestId('display-name-input'), { target: { value: 'Renamed' } })
    expect(within(dialog).getByRole('button', { name: 'Save changes' })).toBeEnabled()
    // Now also dirty a child pane (an approval toggle).
    fireEvent.click(within(dialog).getByTestId('next-rail-approvals'))
    const approvals = await within(dialog).findByTestId('next-approvals')
    fireEvent.click(within(approvals).getByTestId('next-approval-toggle-fs_read'))
    await within(dialog).findByTestId('next-unsaved-note')
    // Footer Save must be disabled again — the child draft cannot be persisted
    // by the roster-only save, so closing would lose it.
    expect(within(dialog).getByRole('button', { name: 'Save changes' })).toBeDisabled()
  })

  it('surfaces a runtime-failed saved spec through an inline notice', async () => {
    // GPT guard-removal: a saved spec with runtime.status==='failed' returns 200
    // with an available template, so without this the approvals editor shows
    // normal toggles over a mate that cannot start. The classic pane surfaced it.
    mockCaps.get.mockResolvedValue({
      ...CAPS_VIEW,
      runtime: { status: 'failed', saved_revision: 'rev-1', sessions: [], error_code: 'materialization_changed' },
    } as CapabilityView)
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-approvals'))
    const approvals = await within(dialog).findByTestId('next-approvals')
    expect(await within(approvals).findByTestId('next-approvals-runtime-failed')).toBeInTheDocument()
  })

  it('points a saved spec that fails validation at a page reload, since the section has no reload control', async () => {
    mockCaps.get.mockResolvedValue({
      ...CAPS_VIEW,
      runtime: { status: 'failed', saved_revision: 'rev-1', sessions: [], error_code: 'materialization_pending' },
    } as CapabilityView)
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-approvals'))
    const approvals = await within(dialog).findByTestId('next-approvals')
    const notice = await within(approvals).findByTestId('next-approvals-runtime-failed')
    expect(notice).toHaveTextContent("Couldn't validate the saved configuration. Reload this page to retry.")
    expect(notice).not.toHaveTextContent(/server/i)
  })

  it('names the drifted agent file and says to reload when Save refuses the drift', async () => {
    // A second Save meets the same refusal until the file is put back, so the
    // notice carries the refusal's file instead of the generic "Try again".
    mockCaps.get.mockResolvedValue({
      ...CAPS_VIEW,
      runtime: { status: 'failed', saved_revision: 'rev-1', sessions: [], error_code: 'materialization_changed' },
    } as CapabilityView)
    mockCaps.save.mockRejectedValueOnce(new ApiError(409, 'unreviewable_drift', '{"error":"unreviewable_drift","code":"unreviewable_drift","file":"crew-3f9a1c2e7b4d.json"}'))
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-approvals'))
    const approvals = await within(dialog).findByTestId('next-approvals')
    fireEvent.click(await within(approvals).findByTestId('next-approvals-save'))
    await within(approvals).findByRole('button', { name: 'Save approvals' })
    fireEvent.click(within(approvals).getByTestId('next-approvals-save'))
    const refusal = await within(approvals).findByTestId('next-approvals-op-error')
    expect(refusal).toHaveTextContent("oncall's agent file crew-3f9a1c2e7b4d.json was edited outside this page in a setting this page cannot show.")
    expect(refusal).toHaveTextContent('Undo that outside edit in crew-3f9a1c2e7b4d.json, then reload this page.')
    // The agents folder depends on KIRO_HOME, a pod, or the file's scope, and the 409 names only the file.
    expect(refusal).not.toHaveTextContent('~/.kiro')
    expect(refusal).not.toHaveTextContent('Try again')
  })

  it('keeps the generic save failure for a refusal that names no drifted file', async () => {
    mockCaps.save.mockRejectedValueOnce(new ApiError(409, 'stale_preview', '{"error":"stale_preview","code":"stale_preview"}'))
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-approvals'))
    const approvals = await within(dialog).findByTestId('next-approvals')
    fireEvent.click(within(approvals).getByTestId('next-approval-toggle-fs_read'))
    fireEvent.click(await within(approvals).findByTestId('next-approvals-save'))
    await within(approvals).findByRole('button', { name: 'Save approvals' })
    fireEvent.click(within(approvals).getByTestId('next-approvals-save'))
    expect(await within(approvals).findByTestId('next-approvals-op-error')).toHaveTextContent('That change couldn’t be saved. Try again.')
  })

  it('cascades: turning an MCP server off removes the server AND its auto-approved verbs', async () => {
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-approvals'))
    const approvals = await within(dialog).findByTestId('next-approvals')

    // The @github server renders as a collapsible parent (not a flat verb row).
    const serverToggle = within(approvals).getByTestId('next-approvals-server-toggle-github')
    expect(serverToggle).toHaveAttribute('aria-checked', 'true')

    // Turn the server OFF — this must cascade to its verbs so the draft is
    // coherent (backend 409s approval_exclusion_overlaps otherwise).
    fireEvent.click(serverToggle)

    // Review → the draft handed to preview carries the server remove plus a
    // remove for every present verb, all in one operations list.
    const save = await within(approvals).findByTestId('next-approvals-save')
    fireEvent.click(save)
    await waitFor(() => expect(mockCaps.preview).toHaveBeenCalled())
    const draft = mockCaps.preview.mock.calls.at(-1)![1] as { operations: { section: string; id: string; action: string }[] }
    const removes = draft.operations.filter(o => o.action === 'remove')
    expect(removes).toEqual(expect.arrayContaining([
      { section: 'allowedTools', id: '@github', action: 'remove' },
      { section: 'autoApprove', id: '@github/create_issue', action: 'remove' },
      { section: 'autoApprove', id: '@github/list_issues', action: 'remove' },
    ]))
    // No stray set/keep of a verb whose server is being removed.
    expect(draft.operations.some(o => o.id.startsWith('@github') && o.action !== 'remove')).toBe(false)
  })

  it('server toggle off→on is a clean round-trip (no stranded verb removes)', async () => {
    // Regression: the on-path cascaded only the glob, leaving the off-step's
    // verb removes stranded in pending → the next Review sent `set @github`
    // alongside orphan verb removes → approval_exclusion_overlaps 409. Off then
    // on must net to no change (dirty clears), so no illegal draft is built.
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-approvals'))
    const approvals = await within(dialog).findByTestId('next-approvals')
    const serverToggle = within(approvals).getByTestId('next-approvals-server-toggle-github')

    fireEvent.click(serverToggle)   // off → remove glob + all verbs
    await within(dialog).findByTestId('next-unsaved-note')
    fireEvent.click(within(approvals).getByTestId('next-approvals-server-toggle-github'))  // on → restore all

    // Net no-op: the dirty indicator is gone, so there is nothing to Review and
    // no draft (illegal or otherwise) can be sent.
    await waitFor(() =>
      expect(within(dialog).queryByTestId('next-unsaved-note')).not.toBeInTheDocument(),
    )
    expect(within(approvals).queryByTestId('next-approvals-save')).not.toBeInTheDocument()
    expect(serverToggle).toHaveAttribute('aria-checked', 'true')
  })

  it('renders glob-covered server verbs read-only (no per-verb toggle, cannot 409)', async () => {
    // @github has an `@github` allowedTools glob AND per-verb autoApprove rows.
    // The backend treats glob + per-verb as mutually overlapping, so carving one
    // verb out 409s (approval_exclusion_overlaps). The editor must not offer a
    // per-verb toggle for this shape — only the whole-server toggle is legal.
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-approvals'))
    const approvals = await within(dialog).findByTestId('next-approvals')

    // Expand the glob-covered server.
    fireEvent.click(within(approvals).getByTestId('next-approvals-server-expand-github'))

    // The verbs appear read-only: a static row, NOT an interactive toggle.
    expect(await within(approvals).findByTestId('next-approval-readonly-@github/create_issue')).toBeInTheDocument()
    expect(within(approvals).getByTestId('next-approval-readonly-@github/list_issues')).toBeInTheDocument()
    // No per-verb toggle is rendered for a glob-covered verb.
    expect(within(approvals).queryByTestId('next-approval-toggle-@github/create_issue')).not.toBeInTheDocument()
    // The whole-server toggle is still the one legal control.
    expect(within(approvals).getByTestId('next-approvals-server-toggle-github')).toBeEnabled()
  })

  it('renders a verb-less allowed MCP server as a non-expandable "whole server" row', async () => {
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-approvals'))
    const approvals = await within(dialog).findByTestId('next-approvals')

    // builder-mcp has an `@builder-mcp` parent grant (allowedTools) and no listed
    // verbs: the whole server is auto-approved. Its row exists and its allow-
    // toggle works, but there is no expand control and no "0 of 0". The subtitle
    // must say the whole server is auto-approved — NOT "No tools auto-approved",
    // which would contradict the on switch and understate the grant.
    const builderRow = within(approvals).getByTestId('next-approvals-server-builder-mcp')
    expect(builderRow).toBeInTheDocument()
    expect(within(approvals).getByTestId('next-approvals-server-toggle-builder-mcp')).toBeInTheDocument()
    expect(within(approvals).queryByTestId('next-approvals-server-expand-builder-mcp')).not.toBeInTheDocument()
    expect(within(builderRow).getByText('Auto-approved as a whole — turn off the server to choose tools one by one')).toBeInTheDocument()
    expect(within(builderRow).queryByText('No tools auto-approved')).not.toBeInTheDocument()
  })

  it('shows the ceiling-expansion warning when the preview flags it', async () => {
    mockCaps.preview.mockResolvedValue({
      ...CAPS_VIEW, preview_token: 'tok-1',
      impact: [{ section: 'allowedTools', id: 'fs_read', member: 'oncall', change: 'added', approval_expanded: true }],
    } as CapabilityPreview)
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-approvals'))
    const approvals = await within(dialog).findByTestId('next-approvals')
    fireEvent.click(within(approvals).getByTestId('next-approval-toggle-fs_read'))
    fireEvent.click(await within(approvals).findByTestId('next-approvals-save'))
    expect(await within(dialog).findByTestId('next-approvals-expanded')).toBeInTheDocument()
  })

  it('says before Save when the save restarts the shared MCP servers for every chat', async () => {
    mockCaps.preview.mockResolvedValue({
      ...CAPS_VIEW, preview_token: 'tok-1', impact: [],
      restarts: [
        { field: 'restarts_part', part: 'mcp_broker', label: 'Restarts', after: 'the shared MCP servers' },
        { field: 'restart_interrupts', part: 'mcp_broker', label: 'Interrupts', after: '...' },
        { field: 'restart_scope', part: 'mcp_broker', label: 'Affects', after: 'Every chat on this gateway, not only this Bot' },
      ],
    } as CapabilityPreview)
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-approvals'))
    const approvals = await within(dialog).findByTestId('next-approvals')
    fireEvent.click(within(approvals).getByTestId('next-approval-toggle-fs_read'))
    fireEvent.click(await within(approvals).findByTestId('next-approvals-save'))
    const note = await within(dialog).findByTestId('next-approvals-restart')
    expect(note.textContent).toContain('Changing this restarts the shared MCP servers')
    expect(within(dialog).getByTestId('next-approvals-restart-scope')).toBeInTheDocument()
  })

  it('threads hideKindBadge and the slug member_id to the Schedules pane', async () => {
    wakeProps.last = null
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-schedules'))
    await within(dialog).findByTestId('stub-wake')
    // The redundant "schedule" chip is suppressed inside the schedules-only tab.
    expect(wakeProps.last?.hideKindBadge).toBe(true)
    // member_id defaults to the editing name when no slug is supplied.
    expect(wakeProps.last?.memberId).toBe('oncall')
  })

  it('renders the model readout on the General page', async () => {
    mockApi.agentResolvedModel.mockResolvedValue({ model: 'claude-opus-5', pinned: true, kiro_agent: 'oncall-agent', reasoning_effort: '', effort_pinned: false })
    const dialog = await openNew()
    // Model moved from the Behavior/Model tab onto the General page.
    expect(await within(dialog).findByTestId('next-general-model')).toBeInTheDocument()
    await waitFor(() => expect(mockApi.agentResolvedModel).toHaveBeenCalled())
  })

  it('names the resolved fallback when a foreign pin is unserved', async () => {
    mockApi.kirocrewAgents.mockResolvedValue({
      agents: [DEFAULT_CREW, { ...OTHER_CREW, model: 'claude-fable-5' }], default_agent: 'kirocrew',
    })
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'openai.gpt-5.6-terra', pinned: true, kiro_agent: 'oncall-agent', reasoning_effort: '', effort_pinned: false,
      models_backend: 'codex', pin_served_as: '',
    })
    const dialog = await openNew()
    const readout = await within(dialog).findByTestId('next-model-runs-instead')
    expect(within(dialog).queryByTestId('next-model-pin-unserved')).toBeNull()
    // It says why the pick is not the model in use: which harness lacks it.
    expect(readout).toHaveTextContent(
      `${acpBackendName({ id: 'codex' })} does not offer claude-fable-5. This bot runs on openai.gpt-5.6-terra.`,
    )
    expect(within(dialog).queryByTestId('next-model-uses-line')).toBeNull()
  })

  it('says the pick is not offered when a foreign pin resolves to nothing', async () => {
    // The mate's saved model is in another harness's namespace, every lower
    // tier defers, and no session has advertised a list yet: the resolver
    // answers pinned with an empty model and no pin_served_as. The picker
    // still shows the saved model, so the readout names it as not offered
    // rather than reading as if the pick were honoured.
    mockApi.kirocrewAgents.mockResolvedValue({
      agents: [DEFAULT_CREW, { ...OTHER_CREW, model: 'claude-fable-5' }], default_agent: 'kirocrew',
    })
    mockApi.agentResolvedModel.mockResolvedValue({
      model: '', pinned: true, kiro_agent: 'oncall-agent', reasoning_effort: '', effort_pinned: false,
      models_backend: 'codex',
    })
    const dialog = await openNew()
    const line = await within(dialog).findByTestId('next-model-auto-instead')
    expect(line).toHaveTextContent("Codex does not offer claude-fable-5. A model is picked automatically.")
    expect(within(dialog).queryByTestId('next-model-uses-line')).toBeNull()
    expect(within(dialog).queryByTestId('next-model-runs-instead')).toBeNull()
  })

  it('does not claim a stored pin is in use when its harness serves it under no id', async () => {
    mockApi.kirocrewAgents.mockResolvedValue({
      agents: [DEFAULT_CREW, { ...OTHER_CREW, model: 'claude-opus-5.5' }], default_agent: 'kirocrew',
    })
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'claude-opus-5.5', pinned: true, kiro_agent: 'oncall-agent', reasoning_effort: '', effort_pinned: false,
      models_backend: 'codex', pin_served_as: '',
    })
    const dialog = await openNew()
    const readout = await within(dialog).findByTestId('next-model-pin-unserved')
    // The session leaves the pin unsent and stays on the harness's default model.
    expect(readout.textContent).toMatch(/doesn't offer claude-opus-5\.5, so this bot's sessions run on .+'s default model instead/)
    expect(within(dialog).queryByTestId('next-model-runs-instead')).toBeNull()
  })
})

describe('CrewEditorNextDialog — General edits, footer, danger', () => {
  it('edits the display name and saves through the update mutation', async () => {
    const dialog = await openNew()
    fireEvent.change(within(dialog).getByTestId('display-name-input'), { target: { value: 'On-Call Bot' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalled())
  })

  it('shows the stored session colour on General and saves a changed one', async () => {
    mockApi.kirocrewAgents.mockResolvedValue({ ...AGENTS_RESPONSE, agents: [DEFAULT_CREW, { ...OTHER_CREW, session_color: '#ef4444' }] })
    const dialog = await openNew()
    const hex = within(dialog).getByRole('textbox', { name: 'Session color hex value' })
    await waitFor(() => expect(hex).toHaveValue('#ef4444'))
    fireEvent.change(hex, { target: { value: '#14b8a6' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save changes' }))
    await waitFor(() =>
      expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', expect.objectContaining({ session_color: '#14b8a6' })),
    )
  })

  it('shows the stored triggers on General and saves changed ones', async () => {
    mockApi.kirocrewAgents.mockResolvedValue({ ...AGENTS_RESPONSE, agents: [DEFAULT_CREW, { ...OTHER_CREW, triggers: 'incidents, outages' }] })
    const dialog = await openNew()
    const input = within(dialog).getByRole('textbox', { name: 'Triggers' })
    await waitFor(() => expect(input).toHaveValue('incidents, outages'))
    fireEvent.change(input, { target: { value: 'incidents, pager escalations' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save changes' }))
    await waitFor(() =>
      expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', expect.objectContaining({ triggers: 'incidents, pager escalations' })),
    )
  })

  it('shows the stored description under About on General and saves a changed one', async () => {
    mockApi.kirocrewAgents.mockResolvedValue({ ...AGENTS_RESPONSE, agents: [DEFAULT_CREW, { ...OTHER_CREW, description: 'Watches the queue.' }] })
    const dialog = await openNew()
    const input = within(dialog).getByRole('textbox', { name: 'About' })
    await waitFor(() => expect(input).toHaveValue('Watches the queue.'))
    fireEvent.change(input, { target: { value: 'Watches the on-call queue and files what it finds.' } })
    expect(within(dialog).getByRole('button', { name: 'Save changes' })).toBeEnabled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save changes' }))
    await waitFor(() =>
      expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', expect.objectContaining({ description: 'Watches the on-call queue and files what it finds.' })),
    )
  })

  it('clears the stored session colour and saves the empty value', async () => {
    mockApi.kirocrewAgents.mockResolvedValue({ ...AGENTS_RESPONSE, agents: [DEFAULT_CREW, { ...OTHER_CREW, session_color: '#ef4444' }] })
    const dialog = await openNew()
    const hex = within(dialog).getByRole('textbox', { name: 'Session color hex value' })
    await waitFor(() => expect(hex).toHaveValue('#ef4444'))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Clear' }))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save changes' }))
    await waitFor(() =>
      expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', expect.objectContaining({ session_color: '' })),
    )
  })

  it('shows the unsaved-changes note when a pane is dirty', async () => {
    const dialog = await openNew()
    fireEvent.change(within(dialog).getByTestId('display-name-input'), { target: { value: 'Renamed' } })
    expect(await within(dialog).findByTestId('next-unsaved-note')).toBeInTheDocument()
  })

  it('persists a template switch immediately when a different template is picked', async () => {
    const dialog = await openNew()
    const kirocrewOption = within(dialog).getAllByRole('option').find(o => o.textContent === 'kirocrew')
    expect(kirocrewOption).toBeTruthy()
    fireEvent.click(kirocrewOption!)
    await waitFor(() =>
      expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('oncall', expect.objectContaining({ kiro_agent: 'kirocrew' })),
    )
  })

  it('surfaces templateSwitchError inline when the repoint is refused', async () => {
    mockApi.updateKirocrewAgent.mockRejectedValue(new Error("Template 'kirocrew' is crew 'other's private copy; it cannot be bound to another crew."))
    const dialog = await openNew()
    const kirocrewOption = within(dialog).getAllByRole('option').find(o => o.textContent === 'kirocrew')
    fireEvent.click(kirocrewOption!)
    const err = await within(dialog).findByTestId('next-template-switch-error')
    expect(err).toHaveTextContent(/private copy/i)
  })

  it('runs the two-step danger delete', async () => {
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-danger'))
    fireEvent.click(await within(dialog).findByTestId('next-delete-crew'))
    fireEvent.click(await within(dialog).findByTestId('next-confirm-delete-crew'))
    await waitFor(() => expect(mockApi.deleteKirocrewAgent).toHaveBeenCalled())
  })

  it('says the deleted bot\u2019s memory is kept and a new bot can take it over', async () => {
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-danger'))
    const pane = await within(dialog).findByTestId('next-pane-danger')
    expect(pane).toHaveTextContent('memory and past chats are kept. A new bot can take that memory over')
    fireEvent.click(within(dialog).getByTestId('next-delete-crew'))
    expect(pane).toHaveTextContent('A new bot can start from its memory.')
  })

  it('gives the danger delete buttons a resting fill and a strong edge on its tint', async () => {
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-danger'))
    const expectFilled = (button: HTMLElement) => {
      expect(button).toHaveClass('bg-bg-elevated', 'border-border-strong')
      expect(button).not.toHaveClass('bg-transparent')
      expect(button).not.toHaveClass('border-border')
    }
    const del = await within(dialog).findByTestId('next-delete-crew')
    expectFilled(del)
    fireEvent.click(del)
    expectFilled(await within(dialog).findByTestId('next-confirm-delete-crew'))
    expectFilled(within(dialog).getByTestId('next-cancel-delete-crew'))
  })

  it('cancels the armed danger delete', async () => {
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-danger'))
    fireEvent.click(await within(dialog).findByTestId('next-delete-crew'))
    fireEvent.click(await within(dialog).findByTestId('next-cancel-delete-crew'))
    expect(within(dialog).queryByTestId('next-confirm-delete-crew')).toBeNull()
  })

  it('hides the Danger Zone for the default mate (the backend 409s its delete)', async () => {
    // GPT guard-removal: the classic editor excluded the Danger Zone for the
    // default crew because DELETE /api/agents/{default} always 409s. Opening the
    // default crew must show no Danger Zone rail entry or panel.
    const dialog = await openNew({ openCrew: 'kirocrew' })
    expect(within(dialog).queryByTestId('next-rail-danger')).toBeNull()
    expect(within(dialog).queryByTestId('next-pane-danger')).toBeNull()
  })

  it('raises the discard prompt when closing with unsaved edits', async () => {
    const dialog = await openNew()
    fireEvent.change(within(dialog).getByTestId('display-name-input'), { target: { value: 'Renamed' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(await screen.findByTestId('crew-sched-discard-confirm')).toBeInTheDocument()
  })

  it.each(['Cancel', 'Escape'] as const)(
    'raises the discard prompt when %s closes an unsaved Writing style draft',
    async (action) => {
      const user = userEvent.setup()
      const dialog = await openNew()
      await user.click(within(dialog).getByTestId('next-rail-writingStyle'))
      const profile = await within(dialog).findByTestId('next-writing-style-profile')
      await waitFor(() => expect(profile).toBeEnabled())
      await user.type(profile, 'Short and direct.')

      if (action === 'Cancel') {
        await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
      } else {
        await user.keyboard('{Escape}')
      }

      expect(await screen.findByTestId('crew-sched-discard-confirm')).toBeInTheDocument()
    },
  )

  it('keeps the Writing style section open while its Delete is in flight', async () => {
    mockApi.memberWritingStyle.mockResolvedValue({
      slug: 'oncall-x1', enabled: false, profile: 'Short and direct.', examples: [], shared: false,
      limits: { profile_max_chars: 2000, examples_max: 3, example_min_chars: 40, example_max_chars: 280 },
    })
    let refuse: (error: Error) => void = () => {}
    mockApi.deleteMemberWritingStyle.mockReturnValue(new Promise((_resolve, reject) => { refuse = reject }))
    const user = userEvent.setup()
    const dialog = await openNew()
    await user.click(within(dialog).getByTestId('next-rail-writingStyle'))
    const profile = await within(dialog).findByTestId('next-writing-style-profile')
    await waitFor(() => expect(profile).toBeEnabled())
    await user.click(within(dialog).getByTestId('next-writing-style-delete'))
    await user.click(await screen.findByRole('button', { name: i18nT('crewEditorNext.writing_style_delete') }))
    await waitFor(() => expect(mockApi.deleteMemberWritingStyle).toHaveBeenCalled())

    // Neither another section nor Cancel unmounts the pane, and its notice, mid-Delete.
    await user.click(within(dialog).getByTestId('next-rail-soul'))
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(within(dialog).getByTestId('next-pane-writing-style')).toBeInTheDocument()
    expect(screen.queryByTestId('crew-sched-discard-confirm')).toBeNull()

    refuse(new Error('synthetic delete refusal'))
    expect(await within(dialog).findByTestId('next-writing-style-save-error')).toHaveTextContent('synthetic delete refusal')
  })
})

describe('CrewEditorNextDialog — Memory', () => {
  it('renders the private-store empty state for a crew with no V2 store', async () => {
    // kirocrew's memory_store is core-mem (not a V2 private store) — memoryStore
    // resolves empty, so the Memory pane shows its empty state.
    mockApi.kirocrewAgents.mockResolvedValue({ agents: [DEFAULT_CREW, { ...OTHER_CREW, memory_store: '' }], default_agent: 'kirocrew' })
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-memory'))
    expect(await within(dialog).findByTestId('next-pane-memory')).toBeInTheDocument()
  })

  it('renders the Profile memory tab for a crew with a private V2 store', async () => {
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-memory'))
    // oncall-mem is a private V2 store owned by oncall, so Profile renders.
    expect(await within(dialog).findByTestId('next-memory-profile')).toBeInTheDocument()
  })

  it('names a private V2 store in the status line', async () => {
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-memory'))
    expect(await within(dialog).findByTestId('next-memory-status')).toHaveTextContent('This bot has its own memory.')
  })

  it('says Global memory for a bot that uses the default store', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ memory_stores: { default: {} } })
    mockApi.kirocrewAgents.mockResolvedValue({ agents: [DEFAULT_CREW, { ...OTHER_CREW, memory_store: 'default' }], default_agent: 'kirocrew' })
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-memory'))
    expect(await within(dialog).findByTestId('next-memory-status')).toHaveTextContent(i18nT('pages.kiroCrewAgentsPage.uses_global_memory_v1'))
  })

  it('names the hand-declared store a bot uses', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ memory_stores: { default: {}, 'team-notes': {} } })
    mockApi.kirocrewAgents.mockResolvedValue({ agents: [DEFAULT_CREW, { ...OTHER_CREW, memory_store: 'team-notes' }], default_agent: 'kirocrew' })
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-memory'))
    expect(await within(dialog).findByTestId('next-memory-status')).toHaveTextContent('team-notes')
  })

  it('shows only the diagnostic for a store another member owns', async () => {
    mockApi.kirocrewConfig.mockResolvedValue({ memory_stores: { default: {}, 'oncall-mem': { memory_version: 2, owner_member: 'someone-else' } } })
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-memory'))
    expect(await within(dialog).findByTestId('next-memory-status')).toHaveTextContent(
      'This bot’s configured memory store belongs to another bot. It cannot be used here. To see why, run kirocrew doctor on the gateway host. The gateway owner can open a terminal there from the Terminal panel when it is on.',
    )
    expect(within(dialog).queryByTestId('next-memory-tab-memories')).toBeNull()
    expect(within(dialog).queryByTestId('next-memory-profile')).toBeNull()
  })

  it('keeps an unsaved Profile draft, read-only, when the binding breaks mid-edit', async () => {
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-memory'))
    const prefs = await within(dialog).findByRole('textbox', { name: 'Preferences' })
    fireEvent.change(prefs, { target: { value: 'typed but not saved' } })
    // Another session re-owns the store; the editor's config read refetches.
    mockApi.kirocrewConfig.mockResolvedValue({ memory_stores: { default: {}, 'oncall-mem': { memory_version: 2, owner_member: 'someone-else' } } })
    await act(async () => { await lastQc!.refetchQueries({ queryKey: ['kirocrewConfig'] }) })
    expect(await within(dialog).findByText(/belongs to another bot/)).toBeInTheDocument()
    const kept = within(dialog).getByRole('textbox', { name: 'Preferences' })
    expect(kept).toHaveValue('typed but not saved')
    expect(kept).toBeDisabled()
  })
})

describe('CrewEditorNextDialog — save, chat hand-off, and sharing collisions', () => {
  it('footer Save persists the crew-level fields with the edited values', async () => {
    const dialog = await openNew()
    // Dirty a crew-level field so the roster-only save has something to persist.
    fireEvent.change(within(dialog).getByTestId('display-name-input'), { target: { value: 'On-Call Pager' } })
    fireEvent.click(screen.getByTestId('ctl-save'))
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalled())
    const call = mockApi.updateKirocrewAgent.mock.calls.at(-1)
    expect(call?.[0]).toBe('oncall')
    expect(call?.[1]?.display_name).toBe('On-Call Pager')
  })

  it('reports mates sharing the edited crew\u2019s workspace or memory store', async () => {
    // A third crew shares oncall's workspace AND a fourth shares its store, so
    // collidingCrews is their de-duplicated union.
    mockApi.kirocrewAgents.mockResolvedValue({
      agents: [
        DEFAULT_CREW,
        OTHER_CREW,
        { name: 'pager', kiro_agent: 'oncall-agent', workspace: 'oncall', memory_store: 'pager-mem' },
        { name: 'relay', kiro_agent: 'oncall-agent', workspace: 'relay-ws', memory_store: 'oncall-mem' },
      ],
      default_agent: 'kirocrew',
    })
    await openNew()
    await waitFor(() => {
      const text = screen.getByTestId('ctl-colliding').textContent ?? ''
      expect(text.split(',').filter(Boolean).sort()).toEqual(['pager', 'relay'])
    })
  })
})

describe('CrewEditorNextDialog — Soul', () => {
  it("reads the Bot's own Soul by its roster slug and saves text and voice", async () => {
    mockApi.memberSoul.mockResolvedValue({ soul: 'Calm and dry.', voice: false, max_chars: 4000 })
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-soul'))
    const text = await within(dialog).findByTestId('next-soul-text')
    await waitFor(() => expect(text).toHaveValue('Calm and dry.'))
    expect(mockApi.memberSoul).toHaveBeenCalledWith('oncall-x1', 'oncall')
    const voice = within(dialog).getByRole('switch', { name: i18nT('crewEditorNext.soul_voice_label') })
    expect(voice).toHaveAttribute('aria-checked', 'false')
    fireEvent.change(text, { target: { value: 'Warm and playful.' } })
    fireEvent.click(voice)
    // An unsaved Soul draft blocks leaving the section, like a memory draft.
    expect(within(dialog).getByTestId('next-rail-general')).toBeDisabled()
    fireEvent.click(within(dialog).getByTestId('next-soul-save'))
    await waitFor(() => expect(mockApi.saveMemberSoul).toHaveBeenCalledWith('oncall-x1', 'oncall', 'Warm and playful.', true))
  })

  it('counts an emoji as one code point at the Soul limit', async () => {
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-soul'))
    const text = await within(dialog).findByTestId('next-soul-text')
    await waitFor(() => expect(text).not.toBeDisabled())
    fireEvent.change(text, { target: { value: 'a'.repeat(3999) + '😀' } })
    expect(within(dialog).getByTestId('next-soul-count')).toHaveTextContent(i18nT('crewEditorNext.soul_count', { used: 4000, max: 4000 }))
    expect(within(dialog).getByTestId('next-soul-save')).not.toBeDisabled()
    fireEvent.change(text, { target: { value: 'a'.repeat(4000) + '😀' } })
    expect(within(dialog).getByTestId('next-soul-save')).toBeDisabled()
  })

  it('starts a Bot with no Soul yet with its voice switch on', async () => {
    const dialog = await openNew()
    fireEvent.click(within(dialog).getByTestId('next-rail-soul'))
    const text = await within(dialog).findByTestId('next-soul-text')
    await waitFor(() => expect(text).not.toBeDisabled())
    fireEvent.change(text, { target: { value: 'Brief.' } })
    const voice = within(dialog).getByRole('switch', { name: i18nT('crewEditorNext.soul_voice_label') })
    expect(voice).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(within(dialog).getByTestId('next-soul-save'))
    await waitFor(() => expect(mockApi.saveMemberSoul).toHaveBeenCalledWith('oncall-x1', 'oncall', 'Brief.', true))
  })
})
