/**
 * The crew editor's dismissal guard covers EVERY dirty pane, not just a typed
 * schedule.
 *
 * #5539 added the confirm on the editor's close paths (footer Cancel, Escape,
 * overlay click) but keyed it on the inline schedule draft alone, so the seven
 * other fields `dirtyPanes` tracks were still destroyed silently (#8284). The
 * fix keys `requestClose` on `dirtyPanes.size > 0` and reuses the SAME nested
 * confirm the schedule draft already had, widening its copy instead of adding a
 * second dialog.
 *
 * These tests pin the generalized behavior against the real page: a tracked
 * field edited on any pane raises the confirm before the sheet closes, keeps the
 * edit when the user backs out, and drops it only on an explicit Discard. Three
 * paths deliberately do NOT prompt — a clean sheet, a successful save, and a
 * dismissal with the committing PUT already away (a confirm cannot un-send it).
 * The staging half of that save is the opposite case and still prompts, because
 * nothing is committed there and a silent close would drop the whole save.
 *
 * If `requestClose` were reverted to `if (schedDraft) ... else closeSheet()`,
 * the dirty-Cancel and dirty-Escape cases fail: the sheet vanishes with no
 * confirm at all.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { Route, Routes, useLocation } from 'react-router-dom'
import { i18nT } from '../i18n/t'
import { NavigationLeaveGuardProvider, useMayLeaveForNavigation } from '../components/NavigationLeaveGuard'

globalThis.ResizeObserver = class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as typeof ResizeObserver

const mockApi = vi.hoisted(() => ({
  kirocrewAgents: vi.fn(),
  agentsInstalled: vi.fn(),
  workspaces: vi.fn(),
  kirocrewConfig: vi.fn(),
  createWorkspace: vi.fn(),
  createKirocrewAgent: vi.fn(),
  updateKirocrewAgent: vi.fn(),
  deleteKirocrewAgent: vi.fn(),
  agentResolvedModel: vi.fn(),
  setDefaultAgent: vi.fn(),
  uploadCrewAvatar: vi.fn(),
  models: vi.fn(),
  crons: vi.fn(),
  webhooks: vi.fn(),
  createCron: vi.fn(),
  updateCron: vi.fn(),
  toggleCron: vi.fn(),
  runCron: vi.fn(),
  cancelCron: vi.fn(),
  cronToChat: vi.fn(),
}))

vi.mock('../api/client', () => ({ api: mockApi }))

/**
 * The real avatar builder decodes a picked file through a canvas, which jsdom
 * has no pixel pipeline for. Its whole contract with this page is one callback
 * — `onSave` hands back the draft override — so a stub firing exactly that
 * isolates the page's guard from the builder's cropping. The builder is covered
 * on its own by CrewAvatarBuilder's spec.
 */
vi.mock('../components/CrewAvatarBuilder', async () => {
  const React = await import('react')
  return {
    default: ({ open, onSave }: { open: boolean; onSave: (v: unknown) => void }) =>
      open
        ? React.createElement(
          'button',
          {
            type: 'button',
            onClick: () => onSave({ kind: 'image', pendingData: 'data:image/png;base64,iVBORw0KGgo=' }),
          },
          'stub-pick-picture',
        )
        : null,
  }
})

import KiroCrewAgentsPage from '../pages/KiroCrewAgentsPage'

/** Opening the editor is a lazy `CrewEditorModal` chunk import followed by a
 *  fresh-roster read (`staleTime: 0`) before the dialog renders, which can
 *  outlast RTL's 1s default on a loaded runner. An explicit deadline. */
const EDITOR_OPEN_TIMEOUT_MS = 5000

/** The open edit sheet, once it holds the crew record. An effect copies the
 *  record into the form after the dialog mounts; until it lands the form
 *  differs from the crew and shows the unsaved note, and a dismissal sent then
 *  asks to discard edits nobody made. */
async function seededSheet(): Promise<HTMLElement> {
  const sheet = await screen.findByTestId('crew-editor-next-dialog', {}, { timeout: EDITOR_OPEN_TIMEOUT_MS })
  await waitFor(() => expect(within(sheet).queryByTestId('next-unsaved-note')).toBeNull(), { timeout: EDITOR_OPEN_TIMEOUT_MS })
  return sheet
}

/** Open the seeded crew's edit sheet. */
async function openEditor(): Promise<HTMLElement> {
  renderWithProviders(<KiroCrewAgentsPage />)
  fireEvent.click(await screen.findByTestId('crew-card'))
  return seededSheet()
}

/** Rename the crewmate so `dirtyPanes` is non-empty. The display name lives
 *  on General, a section the dismissal does not have to be on — the guard is
 *  about the crew, not the visible section. */
function makeDirty(sheet: HTMLElement, value = 'Ops desk') {
  fireEvent.click(within(sheet).getByTestId('next-rail-general'))
  fireEvent.change(within(sheet).getByTestId('display-name-input'), { target: { value } })
}

/** Put a TYPED schedule draft on screen. The draft guard keys on typed work,
 *  not on the form merely being open. */
async function openSchedDraft(sheet: HTMLElement) {
  fireEvent.click(within(sheet).getByTestId('next-rail-schedules'))
  fireEvent.click(await screen.findByTestId('crew-wake-add'))
  await screen.findByTestId('crew-wake-create')
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'draft' } })
}

/** Pick a picture, which stages an upload on the next Save. */
async function pickPicture(sheet: HTMLElement) {
  fireEvent.click(within(sheet).getByTestId('next-rail-general'))
  fireEvent.click(within(sheet).getByTestId('next-open-avatar-builder'))
  // The stub renders beside the editor's modal layer, which hides it from the
  // accessibility tree; the real builder is a dialog of its own.
  fireEvent.click(await screen.findByRole('button', { name: 'stub-pick-picture', hidden: true }))
}

/** The confirm is a dialog named by its own title, which disambiguates its
 *  buttons from the editor footer's. */
const GENERIC = 'Discard unsaved changes and close the editor?'
const NARROW = 'Discard the new schedule?'
const confirmBox = (name = GENERIC) => screen.getByRole('dialog', { name })

beforeEach(() => {
  vi.clearAllMocks()
  mockApi.kirocrewAgents.mockResolvedValue({
    agents: [{
      name: 'oncall',
      kiro_agent: 'kirocrew',
      workspace: 'default',
      memory_store: 'default',
      triggers: 'incidents',
      session_color: '',
    }],
    default_agent: 'kirocrew',
  })
  mockApi.agentsInstalled.mockResolvedValue([{ name: 'kirocrew' }])
  mockApi.workspaces.mockResolvedValue({ workspaces: [{ name: 'default', dir: 'workspace' }] })
  mockApi.kirocrewConfig.mockResolvedValue({ memory_stores: { default: {} } })
  mockApi.agentResolvedModel.mockResolvedValue({ model: '' })
  mockApi.models.mockResolvedValue([])
  mockApi.crons.mockResolvedValue({ jobs: [] })
  mockApi.webhooks.mockResolvedValue({ tokens: [] })
  mockApi.createKirocrewAgent.mockResolvedValue({ ok: true })
  mockApi.updateKirocrewAgent.mockResolvedValue({})
  mockApi.deleteKirocrewAgent.mockResolvedValue({})
  mockApi.setDefaultAgent.mockResolvedValue({})
  mockApi.createWorkspace.mockResolvedValue({})
})

function ProfileLocationProbe() {
  const { pathname, search, state } = useLocation()
  return <output data-testid="profile-location">{JSON.stringify({ pathname, search, state })}</output>
}

describe('crew editor — Customize opens the Bot profile', () => {
  it.each([
    { name: 'oncall', dirty: false, search: '?member=oncall' },
    { name: 'ops & support', dirty: true, search: '?member=ops%20%26%20support' },
  ])('opens $name on its Profile tab after leaving the editor (dirty: $dirty)', async ({ name, dirty, search }) => {
    mockApi.kirocrewAgents.mockResolvedValue({
      agents: [{ name, kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default' }],
      default_agent: 'kirocrew',
    })
    renderWithProviders(
      <NavigationLeaveGuardProvider>
        <Routes>
          <Route path="/capabilities" element={<KiroCrewAgentsPage embedded />} />
          <Route path="/members" element={<ProfileLocationProbe />} />
        </Routes>
      </NavigationLeaveGuardProvider>,
      { route: '/capabilities?tab=crews' },
    )
    fireEvent.click(await screen.findByTestId('crew-card'))
    // Wait for the lazy CrewEditorModal chunk and its fresh roster read.
    const sheet = await seededSheet()
    if (dirty) makeDirty(sheet)
    fireEvent.click(await within(sheet).findByRole('button', { name: 'Open profile' }))
    if (dirty) {
      await waitFor(() => expect(confirmBox()).toBeInTheDocument())
      expect(screen.queryByTestId('profile-location')).not.toBeInTheDocument()
      fireEvent.click(within(confirmBox()).getByTestId('crew-sched-discard-confirm'))
    }
    const location = await screen.findByTestId('profile-location')
    expect(JSON.parse(location.textContent!)).toEqual({
      pathname: '/members',
      search,
      state: { openMateSessions: true, tab: 'profile', leaveGranted: true },
    })
    expect(screen.queryByTestId('crew-editor-next-dialog')).not.toBeInTheDocument()
    expect(mockApi.updateKirocrewAgent).not.toHaveBeenCalled()
  })
})

describe('crew editor — dirty dismissal is guarded on every pane', () => {
  it('footer Cancel while dirty prompts, and backing out keeps the sheet and the edit', async () => {
    const sheet = await openEditor()
    makeDirty(sheet)

    fireEvent.click(within(sheet).getByRole('button', { name: 'Cancel' }))

    // The confirm is raised rather than the sheet silently closing, and its
    // body names the member the edits belong to, not the whole crew.
    await waitFor(() => expect(confirmBox()).toBeInTheDocument())
    expect(within(confirmBox()).getByText(
      '“oncall” has edits that were never saved. Closing now throws them away. No other member is affected.',
    )).toBeInTheDocument()

    // Back out: the sheet stays and the edited value survives.
    fireEvent.click(within(confirmBox()).getByTestId('crew-sched-discard-keep'))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: GENERIC })).not.toBeInTheDocument())
    expect(screen.getByTestId('crew-editor-next-dialog')).toBeInTheDocument()
    expect(within(sheet).getByTestId('display-name-input')).toHaveValue('Ops desk')
  })

  it('confirming Discard closes the sheet without saving', async () => {
    const sheet = await openEditor()
    makeDirty(sheet)

    fireEvent.click(within(sheet).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(confirmBox()).toBeInTheDocument())
    expect(within(confirmBox()).getByTestId('crew-sched-discard-confirm')).toHaveTextContent('Discard changes')

    fireEvent.click(within(confirmBox()).getByTestId('crew-sched-discard-confirm'))

    await waitFor(() =>
      expect(screen.queryByTestId('crew-editor-next-dialog')).not.toBeInTheDocument())
    // A dismissal, never a save.
    expect(mockApi.updateKirocrewAgent).not.toHaveBeenCalled()
  })

  it('Escape while dirty also prompts instead of dropping the edit', async () => {
    const sheet = await openEditor()
    makeDirty(sheet)

    fireEvent.keyDown(sheet, { key: 'Escape', code: 'Escape' })

    await waitFor(() => expect(confirmBox()).toBeInTheDocument())
    // The editor is still mounted behind the confirm. Queried by test id, not
    // by role: Radix drops the outer dialog from the ACCESSIBILITY tree while a
    // nested one is open, which is the correct layering — the confirm is the
    // active layer — and is exactly the property a body-portal confirm outside
    // this DialogContent would have to fake by releasing the focus scope.
    expect(sheet).toBeInTheDocument()
    expect(screen.getByTestId('next-rail-general')).toBeInTheDocument()
  })

  it('a clean sheet closes immediately with no discard prompt', async () => {
    const sheet = await openEditor()
    // No edits: dirtyPanes is empty, so there is nothing to ask about.
    fireEvent.click(within(sheet).getByRole('button', { name: 'Cancel' }))

    await waitFor(() =>
      expect(screen.queryByTestId('crew-editor-next-dialog')).not.toBeInTheDocument())
    expect(screen.queryByRole('dialog', { name: GENERIC })).not.toBeInTheDocument()
  })

  it('a whitespace-padded display_name from a hand-edited config opens clean', async () => {
    // The server trims on save, but a hand-edited config can hold "  Ops  ".
    // The dirty compare must trim BOTH operands, or the sheet opens with Save
    // enabled and closing prompts to discard changes the user never made.
    mockApi.kirocrewAgents.mockResolvedValue({
      agents: [{
        name: 'oncall',
        kiro_agent: 'kirocrew',
        workspace: 'default',
        memory_store: 'default',
        triggers: 'incidents',
        session_color: '',
        display_name: '  Ops  ',
      }],
      default_agent: 'kirocrew',
    })
    renderWithProviders(<KiroCrewAgentsPage />)
    fireEvent.click(await screen.findByTestId('crew-card'))
    const sheet = await seededSheet()
    fireEvent.click(within(sheet).getByRole('button', { name: 'Cancel' }))

    await waitFor(() =>
      expect(screen.queryByTestId('crew-editor-next-dialog')).not.toBeInTheDocument())
    expect(screen.queryByRole('dialog', { name: GENERIC })).not.toBeInTheDocument()
  })

  it('a rail section switch while dirty stays unprompted', async () => {
    // The guard is scoped to DISMISSAL on purpose. Every crew field lives in the
    // controller's state and survives a section switch, so prompting there
    // would be a warning about a loss that cannot happen — and those are what
    // train people to click through the ones that matter.
    const sheet = await openEditor()
    makeDirty(sheet)

    fireEvent.click(within(sheet).getByTestId('next-rail-webhooks'))

    expect(screen.queryByRole('dialog', { name: GENERIC })).not.toBeInTheDocument()
    expect(screen.queryByRole('dialog', { name: NARROW })).not.toBeInTheDocument()
    // The switch landed, and coming back shows the edit intact.
    fireEvent.click(within(sheet).getByTestId('next-rail-general'))
    expect(within(sheet).getByTestId('display-name-input')).toHaveValue('Ops desk')
  })

  it('a dismissal while the committing PUT is away neither closes nor promises a discard', async () => {
    // Once the PUT is gone the confirm cannot honor "Discard changes": the
    // request is not cancellable, so the backend keeps the edits whatever the
    // user answers. Closing is wrong too: the save's own settlement owns the
    // outcome, and a close would make a refusal land on no editor, silently
    // dropping edits the user believes are saved. So the dismissal waits.
    mockApi.updateKirocrewAgent.mockImplementation(() => new Promise(() => {}))
    const sheet = await openEditor()
    makeDirty(sheet)

    fireEvent.click(within(sheet).getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalled())

    fireEvent.keyDown(sheet, { key: 'Escape', code: 'Escape' })

    expect(screen.getByTestId('crew-editor-next-dialog')).toBeInTheDocument()
    expect(screen.queryByRole('dialog', { name: GENERIC })).not.toBeInTheDocument()
  })

  it('a dismissal while the avatar upload is only STAGING still prompts', async () => {
    // The skip above must read the COMMITTING write, not `sheetBusy`. saveEdit's
    // picture leg holds sheetBusy while it stages the upload, and its own epoch
    // check abandons the PUT if the sheet closes underneath it — so nothing is
    // committed yet and every edit is still genuinely discardable. Skipping the
    // confirm there closes the editor and drops the WHOLE save silently, which
    // is worse than the false promise the skip exists to remove.
    mockApi.uploadCrewAvatar.mockImplementation(() => new Promise(() => {}))
    const sheet = await openEditor()
    makeDirty(sheet)
    await pickPicture(sheet)

    fireEvent.click(within(sheet).getByRole('button', { name: 'Save changes' }))
    // Staging has started; the committing PUT has not been fired.
    await waitFor(() => expect(mockApi.uploadCrewAvatar).toHaveBeenCalled())
    expect(mockApi.updateKirocrewAgent).not.toHaveBeenCalled()

    fireEvent.keyDown(sheet, { key: 'Escape', code: 'Escape' })

    await waitFor(() => expect(confirmBox()).toBeInTheDocument())
    expect(sheet).toBeInTheDocument()

    // Discarding here is honest: the staged picture is never promoted and the
    // abandoned save never reaches the crew record.
    fireEvent.click(within(confirmBox()).getByTestId('crew-sched-discard-confirm'))
    await waitFor(() =>
      expect(screen.queryByTestId('crew-editor-next-dialog')).not.toBeInTheDocument())
    expect(mockApi.updateKirocrewAgent).not.toHaveBeenCalled()
  })

  it('Discard answered while a staged upload lands still abandons the save', async () => {
    // The confirm and the staging save race. The upload can finish WHILE the
    // question is on screen, and saveEdit's epoch check cannot see an answer
    // that has not arrived — so without the discardAnswer interlock the PUT
    // fires mid-question and Discard closes the editor over edits the server has
    // already been told to keep.
    let releaseUpload: (v: { ok: boolean; token: string }) => void = () => {}
    mockApi.uploadCrewAvatar.mockImplementation(() => new Promise(res => { releaseUpload = res }))
    const sheet = await openEditor()
    makeDirty(sheet)
    await pickPicture(sheet)

    fireEvent.click(within(sheet).getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(mockApi.uploadCrewAvatar).toHaveBeenCalled())
    fireEvent.keyDown(sheet, { key: 'Escape', code: 'Escape' })
    await waitFor(() => expect(confirmBox()).toBeInTheDocument())

    // The staging completes while the user is still deciding.
    await act(async () => { releaseUpload({ ok: true, token: 'tok_1' }) })
    expect(mockApi.updateKirocrewAgent).not.toHaveBeenCalled()

    fireEvent.click(within(confirmBox()).getByTestId('crew-sched-discard-confirm'))
    await waitFor(() =>
      expect(screen.queryByTestId('crew-editor-next-dialog')).not.toBeInTheDocument())
    await act(async () => {})
    expect(mockApi.updateKirocrewAgent).not.toHaveBeenCalled()
  })

  it('backing out of that confirm lets the staged save finish', async () => {
    // The other half of the interlock: holding the PUT must not KILL it. The
    // user pressed Save and then chose to keep editing, so the save they asked
    // for completes and promotes the picture it staged.
    let releaseUpload: (v: { ok: boolean; token: string }) => void = () => {}
    mockApi.uploadCrewAvatar.mockImplementation(() => new Promise(res => { releaseUpload = res }))
    const sheet = await openEditor()
    makeDirty(sheet)
    await pickPicture(sheet)

    fireEvent.click(within(sheet).getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(mockApi.uploadCrewAvatar).toHaveBeenCalled())
    fireEvent.keyDown(sheet, { key: 'Escape', code: 'Escape' })
    await waitFor(() => expect(confirmBox()).toBeInTheDocument())

    await act(async () => { releaseUpload({ ok: true, token: 'tok_1' }) })
    fireEvent.click(within(confirmBox()).getByTestId('crew-sched-discard-keep'))

    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalled())
    expect(mockApi.updateKirocrewAgent.mock.calls[0][1]).toMatchObject({
      avatar: { kind: 'image', promote: true, token: 'tok_1' },
    })
  })

  it('the schedule confirm names the crew edits it also destroys', async () => {
    // An open schedule draft keeps its OWN confirm — only that one can lock
    // Discard while the draft's create POST is in flight — and that confirm
    // closes the WHOLE sheet. Asking only about "the schedule you typed" while
    // Discard also throws away a Model or name edit is the same silent loss
    // this guard exists to end, except behind a dialog, which is worse than no
    // dialog at all.
    const sheet = await openEditor()
    makeDirty(sheet)
    await openSchedDraft(sheet)

    fireEvent.keyDown(sheet, { key: 'Escape', code: 'Escape' })

    const ask = await screen.findByRole('dialog', { name: GENERIC })
    expect(within(ask).getByText(
      'The schedule you typed has not been saved and will be lost.',
    )).toBeInTheDocument()
    expect(within(ask).getByTestId('next-sched-discard-also-crew')).toBeInTheDocument()
    expect(within(ask).getByTestId('crew-sched-discard-confirm')).toHaveTextContent('Discard changes')
  })

  it('a schedule draft alone keeps the narrow schedule question', async () => {
    // The widening must be conditional: over a pristine crew the only thing at
    // stake IS the typed schedule, and a dialog claiming otherwise is the false
    // warning that trains people to click through the ones that matter.
    const sheet = await openEditor()
    await openSchedDraft(sheet)

    fireEvent.keyDown(sheet, { key: 'Escape', code: 'Escape' })

    const ask = await screen.findByRole('dialog', { name: NARROW })
    expect(within(ask).queryByTestId('next-sched-discard-also-crew')).not.toBeInTheDocument()
    expect(within(ask).getByTestId('crew-sched-discard-confirm')).toHaveTextContent('Discard schedule')
  })

  it('a successful save closes without a discard prompt', async () => {
    const sheet = await openEditor()
    makeDirty(sheet)

    fireEvent.click(within(sheet).getByRole('button', { name: 'Save changes' }))

    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalled())
    // The save path routes through settleFor/closeSheet, never the guard.
    expect(screen.queryByRole('dialog', { name: GENERIC })).not.toBeInTheDocument()
    await waitFor(() =>
      expect(screen.queryByTestId('crew-editor-next-dialog')).not.toBeInTheDocument())
  })
})

/** The app shell's question: may the page on screen be left? */
let mayLeave: () => boolean = () => true
/** The router's current path, so a test can tell a navigation happened. */
let pathname = ''
function ShellProbe() {
  mayLeave = useMayLeaveForNavigation()
  pathname = useLocation().pathname
  return null
}

/** Open the editor under the app shell's leave-guard channel. */
async function openEditorUnderShell(): Promise<HTMLElement> {
  renderWithProviders(
    <NavigationLeaveGuardProvider>
      <ShellProbe />
      <KiroCrewAgentsPage />
    </NavigationLeaveGuardProvider>,
  )
  fireEvent.click(await screen.findByTestId('crew-card'))
  return seededSheet()
}

/** Dispatch a cancelable `beforeunload`; true when a listener asked the
 *  browser to prompt. */
function reloadPrompts(): boolean {
  const ev = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(ev)
  return ev.defaultPrevented
}

// The modal guards its own close; leaving the route, Back and a reload are
// the page's exits, and before the page registered guards a draft there was
// discarded with no prompt.
describe('crew editor — the page exits guard unsaved work', () => {
  it('a clean editor lets the route go and arms no reload prompt', async () => {
    await openEditorUnderShell()
    expect(mayLeave()).toBe(true)
    expect(screen.queryByRole('dialog', { name: GENERIC })).not.toBeInTheDocument()
    expect(reloadPrompts()).toBe(false)
  })

  it('a dirty editor refuses a route leave, raises its discard confirm and arms the reload prompt', async () => {
    const sheet = await openEditorUnderShell()
    makeDirty(sheet)

    let allowed = true
    act(() => { allowed = mayLeave() })
    expect(allowed).toBe(false)
    await waitFor(() => expect(confirmBox()).toBeInTheDocument())
    expect(screen.getByTestId('crew-editor-next-dialog')).toBe(sheet)
    expect(reloadPrompts()).toBe(true)
  })

  it('after the discard is confirmed, the repeated leave goes through', async () => {
    const sheet = await openEditorUnderShell()
    makeDirty(sheet)
    act(() => { mayLeave() })
    await waitFor(() => expect(confirmBox()).toBeInTheDocument())
    fireEvent.click(within(confirmBox()).getByTestId('crew-sched-discard-confirm'))
    await waitFor(() =>
      expect(screen.queryByTestId('crew-editor-next-dialog')).not.toBeInTheDocument())
    expect(mayLeave()).toBe(true)
    expect(reloadPrompts()).toBe(false)
  })

  it('a link inside the dirty editor asks the same guard instead of navigating', async () => {
    // The editor's own links (Webhooks → Open webhooks) navigate in-app; the
    // page must hand `useCrewEditor` a guarded `leave`, or the click skips the
    // registered guard and unmounts the editor with the draft.
    const sheet = await openEditorUnderShell()
    makeDirty(sheet)
    fireEvent.click(within(sheet).getByTestId('next-rail-webhooks'))
    fireEvent.click(await within(sheet).findByRole('button', {
      name: i18nT('components.crewWebhookSection.open_webhooks'),
    }))

    await waitFor(() => expect(confirmBox()).toBeInTheDocument())
    expect(pathname).not.toBe('/webhooks')
    expect(screen.getByTestId('crew-editor-next-dialog')).toBe(sheet)
    fireEvent.click(within(sheet).getByTestId('next-rail-general'))
    expect(within(sheet).getByTestId('display-name-input')).toHaveValue('Ops desk')
  })
})
