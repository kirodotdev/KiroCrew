import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import FolderConfigModal from '../components/FolderConfigModal'
import { ApiError } from '../api/apiError'
import { ChatFolder } from '../types'
import { pressMouse } from './mousePress'

vi.mock('../api/client', () => ({
  api: {
    // ProjectPicker fetches these on open; the modal itself never calls them.
    recentProjects: vi.fn().mockResolvedValue({ dirs: [] }),
    favoriteProjects: vi.fn().mockResolvedValue({ dirs: [] }),
    browseDirs: vi.fn().mockResolvedValue({ path: '/', parent: '', dirs: [] }),
  },
}))

const folder = (id: string, extra: Partial<ChatFolder> = {}): ChatFolder =>
  ({ id, name: id, order: 0, ...extra }) as ChatFolder

const AGENTS = [{ name: 'kirocrew' }, { name: 'kirocrew-dev' }]

function open(props: Partial<React.ComponentProps<typeof FolderConfigModal>> = {}) {
  const onSubmit = vi.fn().mockResolvedValue(undefined)
  const onClose = vi.fn()
  const utils = render(
    <FolderConfigModal
      open={true}
      mode="create"
      parentId=""
      folders={[]}
      installedAgents={AGENTS}
      onClose={onClose}
      onSubmit={onSubmit}
      onRetryTags={vi.fn()}
      {...props}
    />
  )
  return { onSubmit, onClose, ...utils }
}

/* The agent picker is a SearchableSelect (Radix Popover), not a native
 * <select>, so it is addressed by its accessible name — the `aria-label` that
 * carries the "Default agent" heading's key, since a <button> cannot be reached
 * by an external <label htmlFor>. Its options live in a portal that only exists
 * while the popup is open, so any assertion about them has to open it first.
 *
 * `Modal` is hand-rolled (createPortal + framer-motion), so there is no Radix
 * layer above the picker and the real component is driven directly. Keep it
 * that way — a stub here would stop testing the shipped dropdown. */
function agentTrigger() {
  return screen.getByRole('button', { name: 'Default agent' })
}

/** Open the agent popup and return its filter box. The modal focuses its name
 *  field one animation frame after opening, and that focus move dismisses a
 *  popup already open, so wait it out first: a user cannot click inside it. */
async function openAgentPopup(): Promise<HTMLElement> {
  // Queued after the modal's own rAF, so this resolves once that focus has run.
  await new Promise(resolve => requestAnimationFrame(resolve))
  fireEvent.click(agentTrigger())
  return screen.findByPlaceholderText('Type to filter…')
}

/** Open the agent popup and return its option labels in render order. */
async function openAgents(): Promise<string[]> {
  await openAgentPopup()
  // findAllByRole, not findByRole: the latter throws on more than one match, and
  // every case here has at least the inherit/None row plus an agent.
  const opts = await screen.findAllByRole('option')
  return opts.map(o => o.textContent ?? '')
}

/** Pick an agent by its visible label, then wait for the popup to unmount. */
async function pickAgent(label: string | RegExp) {
  await openAgentPopup()
  fireEvent.click(await screen.findByRole('option', { name: label }))
  await waitFor(() => expect(screen.queryByRole('option')).toBeNull())
}

describe('FolderConfigModal', () => {
  beforeEach(() => vi.clearAllMocks())

  it('offers no parent-folder input — the destination is fixed by the entry point', () => {
    open({ parentId: '' })
    // A picker for the parent would let the user contradict where they clicked.
    // The only dropdown in the modal is the agent picker.
    expect(document.querySelectorAll('[aria-haspopup="listbox"]')).toHaveLength(1)
    expect(agentTrigger()).toBeTruthy()
  })

  it('restates the destination as a read-only breadcrumb', () => {
    const folders = [folder('a', { name: 'Kiro' }), folder('b', { name: 'Backend', parent_id: 'a' })]
    open({ folders, parentId: 'b' })
    const dest = screen.getByTestId('folder-config-destination')
    expect(dest.textContent).toContain('Kiro')
    expect(dest.textContent).toContain('Backend')
    // Read-only: no editable control inside it.
    expect(dest.querySelector('input,select,button')).toBeNull()
  })

  it('blocks submit until a name is entered', () => {
    const { onSubmit } = open()
    const submit = screen.getByTestId('folder-config-submit') as HTMLButtonElement
    expect(submit.disabled).toBe(true)
    fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Payments' } })
    expect(submit.disabled).toBe(false)
    fireEvent.click(submit)
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ name: 'Payments' }))
  })

  it('trims the name before submitting', () => {
    const { onSubmit } = open()
    fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: '  Spaced  ' } })
    fireEvent.click(screen.getByTestId('folder-config-submit'))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ name: 'Spaced' }))
  })

  it('treats a whitespace-only name as empty', () => {
    open()
    fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: '   ' } })
    expect((screen.getByTestId('folder-config-submit') as HTMLButtonElement).disabled).toBe(true)
  })

  it('submits with no color by default', () => {
    const { onSubmit } = open()
    fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Plain' } })
    fireEvent.click(screen.getByTestId('folder-config-submit'))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ color: '' }))
  })

  it('picks a color from the palette', () => {
    const { onSubmit } = open()
    fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Redteam' } })
    // The palette is always visible — no trigger to click first.
    fireEvent.click(screen.getByLabelText('Set color to Red'))
    fireEvent.click(screen.getByTestId('folder-config-submit'))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ color: '#ef4444' }))
  })

  it('renders the icon controls with the default glyph preview', () => {
    open()
    // Preview shows the default folder glyph until an emoji is typed; the
    // input is empty (empty = keep the default glyph, no generation).
    expect(screen.getByTestId('folder-config-icon-preview')).toBeTruthy()
    expect((screen.getByTestId('folder-config-icon') as HTMLInputElement).value).toBe('')
    // Auto-generate is an edit-mode affordance; the create modal has no
    // generation path — an empty icon keeps the default glyph.
    expect(screen.queryByTestId('folder-config-icon-regenerate')).toBeNull()
    expect(screen.getByTestId('folder-config-color-reset')).toBeTruthy()
  })

  it('submits a typed emoji as the icon', () => {
    const { onSubmit } = open()
    fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Rockets' } })
    fireEvent.change(screen.getByTestId('folder-config-icon'), { target: { value: '🚀' } })
    fireEvent.click(screen.getByTestId('folder-config-submit'))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ icon: '🚀', regenerateIcon: false }))
  })

  it('previews the typed emoji in place of the default glyph', () => {
    open()
    fireEvent.change(screen.getByTestId('folder-config-icon'), { target: { value: '🚀' } })
    expect(screen.getByTestId('folder-config-icon-preview').textContent).toBe('🚀')
  })




  it('keeps an uninstalled agent selectable so Save cannot wipe it', async () => {
    // Found by looking at the built UI: a folder set to an agent that is not in
    // installedAgents had no matching option, so the picker displayed "None"
    // and Save wrote default_agent:'' — silently destroying the folder's config.
    // Happens in production whenever an agent is uninstalled or renamed.
    const f = folder('f1', { name: 'Payments', default_agent: 'retired-agent' })
    const { onSubmit } = open({ mode: 'edit', folder: f, folders: [f] })
    expect(agentTrigger()).toHaveTextContent(/retired-agent.*not installed/i)
    // ...and it is a real row in the popup, flagged, so the user can see why it
    // is not running. Ordered right after the inherit/None row, where its
    // <option> used to sit.
    expect(await openAgents()).toEqual(['None', 'retired-agent (not installed)', 'kirocrew', 'kirocrew-dev'])
    // Escape dismisses the popup alone; the modal beneath must survive it.
    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('option')).toBeNull())
    fireEvent.click(screen.getByTestId('folder-config-submit'))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ defaultAgent: 'retired-agent' }))
  })

  it('does not flag an installed agent as uninstalled', async () => {
    const f = folder('f1', { name: 'Payments', default_agent: 'kirocrew-dev' })
    open({ mode: 'edit', folder: f, folders: [f] })
    expect(agentTrigger()).toHaveTextContent('kirocrew-dev')
    // Open the popup before the negative assertion: the rows only exist while
    // it is up, so asserting the absence of the flag on a closed picker would
    // pass vacuously.
    expect(await openAgents()).toEqual(['None', 'kirocrew', 'kirocrew-dev'])
    expect(screen.queryByText(/not installed/i)).toBeNull()
  })

  it.each(['typed', 'inherited'])('lists the agents of the %s project directory', async how => {
    // #10106: the picker listed the active chat's roster, so the agents in the
    // folder's own `<project>/.kiro/agents` were never offered.
    const loadProjectAgents = vi.fn().mockResolvedValue([{ name: 'kirocrew' }, { name: 'repo-helper' }])
    const folders = [folder('a', { name: 'Repo', project_dir: '/repo' })]
    open({ loadProjectAgents, ...(how === 'inherited' ? { folders, parentId: 'a' } : {}) })
    if (how === 'typed') {
      fireEvent.change(screen.getByTestId('folder-config-project-dir'), { target: { value: ' /repo ' } })
    }
    await waitFor(() => expect(loadProjectAgents).toHaveBeenCalledWith('/repo'))
    await openAgentPopup()
    await screen.findByRole('option', { name: 'repo-helper' })
    expect(screen.queryByRole('option', { name: 'kirocrew-dev' })).toBeNull()
  })

  it('says when the project directory roster fails to load, and retries it', async () => {
    const loadProjectAgents = vi.fn()
      .mockRejectedValueOnce(new Error('gateway restarting'))
      .mockResolvedValue([{ name: 'repo-helper' }])
    open({ loadProjectAgents })
    fireEvent.change(screen.getByTestId('folder-config-project-dir'), { target: { value: '/repo' } })
    fireEvent.click(await screen.findByTestId('folder-config-agents-retry'))
    await waitFor(() => expect(screen.queryByTestId('folder-config-agents-error')).toBeNull())
    expect(loadProjectAgents).toHaveBeenCalledTimes(2)
    await openAgentPopup()
    await screen.findByRole('option', { name: 'repo-helper' })
  })

  it('drops a directory load error once that directory loads', async () => {
    const loadProjectAgents = vi.fn()
      .mockRejectedValueOnce(new Error('gateway restarting'))
      .mockResolvedValue([{ name: 'repo-helper' }])
    open({ loadProjectAgents })
    const dir = screen.getByTestId('folder-config-project-dir')
    fireEvent.change(dir, { target: { value: '/repo' } })
    await screen.findByTestId('folder-config-agents-error')
    fireEvent.change(dir, { target: { value: '/other' } })
    await waitFor(() => expect(loadProjectAgents).toHaveBeenCalledWith('/other'))
    fireEvent.change(dir, { target: { value: '/repo' } })
    await waitFor(() => expect(loadProjectAgents).toHaveBeenCalledTimes(3))
    await openAgentPopup()
    await screen.findByRole('option', { name: 'repo-helper' })
    expect(screen.queryByTestId('folder-config-agents-error')).toBeNull()
  })

  describe('orphan agent notice', () => {
    // Item 1: a disabled/misconfigured control that does not say why IS the
    // defect. An orphan selection is round-tripped (Save is NOT blocked — that
    // would let a folder rename wipe a temporarily-uninstalled agent), so the
    // notice explains why the SELECTED AGENT will not run and is bound to the
    // control with aria-describedby so a screen reader reaches it.

    it('shows a field-bound notice while an orphan agent is selected', () => {
      const f = folder('f1', { name: 'Payments', default_agent: 'retired-agent' })
      open({ mode: 'edit', folder: f, folders: [f] })
      const notice = screen.getByTestId('folder-config-agent-notice')
      expect(notice.textContent).toMatch(/isn.t installed/i)
      // The reason is programmatically associated with the control, not merely
      // placed near it: the combobox's aria-describedby names the notice's id.
      expect(agentTrigger().getAttribute('aria-describedby')).toBe(notice.id)
    })

    it('does not disable Save for an orphan — the orphan round-trips instead', () => {
      const f = folder('f1', { name: 'Payments', default_agent: 'retired-agent' })
      open({ mode: 'edit', folder: f, folders: [f] })
      // A folder whose agent is temporarily uninstalled must still be renamable.
      expect((screen.getByTestId('folder-config-submit') as HTMLButtonElement).disabled).toBe(false)
    })

    it('shows the hint and no notice, unassociated, when the agent is installed', () => {
      const f = folder('f1', { name: 'Payments', default_agent: 'kirocrew-dev' })
      open({ mode: 'edit', folder: f, folders: [f] })
      expect(screen.queryByTestId('folder-config-agent-notice')).toBeNull()
      expect(agentTrigger().getAttribute('aria-describedby')).toBeNull()
      expect(screen.getByText(/Pre-selected for new chats/i)).toBeTruthy()
    })
  })

  it('clearing the agent back to inherit submits an empty string', async () => {
    // '' is a real instruction here — it restores the fall-back to the global
    // default — so it has to survive the round trip rather than arriving as
    // undefined.
    const f = folder('f1', { name: 'Payments', default_agent: 'kirocrew-dev' })
    const { onSubmit } = open({ mode: 'edit', folder: f, folders: [f], globalDefaultAgent: 'kirocrew' })
    // With a global default the top row names it, so the user can see what
    // "inherit" actually resolves to.
    expect(await openAgents()).toEqual(['Inherit (kirocrew)', 'kirocrew', 'kirocrew-dev'])
    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('option')).toBeNull())
    await pickAgent('Inherit (kirocrew)')
    expect(agentTrigger()).toHaveTextContent('Inherit (kirocrew)')
    fireEvent.click(screen.getByTestId('folder-config-submit'))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({
      defaultAgent: '', touched: ['defaultAgent'],
    }))
  })

  it('names the nearest ANCESTOR agent in the inherit row, not the global default', async () => {
    // `default_agent: ''` inherits from the nearest ancestor that pins one, the
    // same way `project_dir` does. A row hardcoded to the global default reads
    // "Inherit (kirocrew)" over a subfolder whose chats will in fact run
    // kirocrew-dev — the label contradicting the behaviour it describes.
    const folders = [
      folder('a', { name: 'Kiro', default_agent: 'kirocrew-dev' }),
      folder('b', { name: 'Backend', parent_id: 'a' }),
    ]
    open({ folders, parentId: 'b', globalDefaultAgent: 'kirocrew' })
    expect(await openAgents()).toEqual(['Inherit (kirocrew-dev)', 'kirocrew', 'kirocrew-dev'])
  })

  it('names what clearing WOULD inherit in edit mode, ignoring the folder own pin', async () => {
    // Clearing removes this folder's own value, so the row must name the parent's
    // agent — never the value the picker is about to drop.
    const parent = folder('a', { name: 'Kiro', default_agent: 'kirocrew-dev' })
    const self = folder('b', { name: 'Backend', parent_id: 'a', default_agent: 'kirocrew' })
    open({ mode: 'edit', folder: self, folders: [parent, self], globalDefaultAgent: 'kirocrew' })
    expect(await openAgents()).toEqual(['Inherit (kirocrew-dev)', 'kirocrew', 'kirocrew-dev'])
  })

  describe('agent filter box', () => {
    // A long agent roster is unscannable in a plain list, so the popup carries the
    // same "Type to filter…" box as the composer's agent picker.
    const MANY = [
      { name: 'kirocrew' },
      { name: 'kirocrew-dev' },
      { name: 'gpu-autosde-analyzer' },
    ]

    it('narrows the list to the agents matching the typed text', async () => {
      open({ installedAgents: MANY })
      fireEvent.change(await openAgentPopup(), { target: { value: 'dev' } })
      const names = screen.getAllByRole('option').map(o => o.textContent)
      expect(names).toEqual(['kirocrew-dev'])
    })

    it('commits the top match on Enter and submits it', async () => {
      const { onSubmit } = open({ installedAgents: MANY })
      const box = await openAgentPopup()
      fireEvent.change(box, { target: { value: 'gpu' } })
      fireEvent.keyDown(box, { key: 'Enter' })
      await waitFor(() => expect(screen.queryByRole('option')).toBeNull())
      expect(agentTrigger()).toHaveTextContent('gpu-autosde-analyzer')
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Payments' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ defaultAgent: 'gpu-autosde-analyzer' }))
    })
  })

  describe('member and template rows', () => {
    // A crewmate keyed `Jira ticket` reads as `jira-ticket` everywhere, and a
    // custom agent is also called `jira-ticket`. The folder must store the
    // crewmate's KEY when the crewmate row is picked: the create route binds a
    // stored name as a key or a template name, never as a label.
    const PAIR = [
      { name: 'Jira ticket', display_name: 'jira-ticket', selection_kind: 'member' as const },
      { name: 'jira-ticket', selection_kind: 'template' as const },
    ]

    async function pick(sublabel: string) {
      await openAgentPopup()
      const row = screen.getAllByRole('option').find(o => o.textContent?.includes(sublabel))
      expect(row).toBeDefined()
      fireEvent.click(row!)
      await waitFor(() => expect(screen.queryByRole('option')).toBeNull())
    }

    function submit(onSubmit: ReturnType<typeof vi.fn>) {
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Jira Tickets' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      return onSubmit
    }

    it('shows a mate under its label and says which row is which', async () => {
      open({ installedAgents: PAIR })
      await openAgentPopup()
      const rows = screen.getAllByRole('option').map(o => o.textContent)
      expect(rows).toContain('jira-ticket · Bots')
      expect(rows).toContain('jira-ticket · Custom agents')
      expect(rows.join('|')).not.toContain('Jira ticket')
    })

    it('picks the custom agent on Enter for its exact name, and the closed picker says so', async () => {
      const { onSubmit } = open({ installedAgents: PAIR })
      const box = await openAgentPopup()
      fireEvent.change(box, { target: { value: 'jira-ticket' } })
      fireEvent.keyDown(box, { key: 'Enter' })
      await waitFor(() => expect(screen.queryByRole('option')).toBeNull())
      expect(agentTrigger()).toHaveTextContent('jira-ticket · Custom agents')
      expect(submit(onSubmit)).toHaveBeenCalledWith(expect.objectContaining({ defaultAgent: 'jira-ticket' }))
    })

    it('names the mate in the closed picker after it is picked', async () => {
      open({ installedAgents: PAIR })
      await pick('Bots')
      expect(agentTrigger()).toHaveTextContent('jira-ticket · Bots')
    })

    it('saves the mate key when the mate row is picked', async () => {
      const { onSubmit } = open({ installedAgents: PAIR })
      await pick('Bots')
      expect(submit(onSubmit)).toHaveBeenCalledWith(expect.objectContaining({ defaultAgent: 'Jira ticket' }))
    })

    it('saves the template name when the custom agent row is picked', async () => {
      const { onSubmit } = open({ installedAgents: PAIR })
      await pick('Custom agents')
      expect(submit(onSubmit)).toHaveBeenCalledWith(expect.objectContaining({ defaultAgent: 'jira-ticket' }))
    })

    it('finds a mate by its key in the filter', async () => {
      open({ installedAgents: [{ name: 'crew-7', display_name: 'Reviewer', selection_kind: 'member' as const }, { name: 'kirocrew', selection_kind: 'template' as const }] })
      fireEvent.change(await openAgentPopup(), { target: { value: 'crew-7' } })
      expect(screen.getAllByRole('option').map(o => o.textContent)).toEqual(['Reviewer'])
    })

    it('adds no kind line when no two rows read the same', async () => {
      open({ installedAgents: [{ name: 'pr-review', display_name: 'PR review', selection_kind: 'member' as const }, { name: 'kirocrew', selection_kind: 'template' as const }] })
      await openAgentPopup()
      const rows = screen.getAllByRole('option').map(o => o.textContent)
      expect(rows).toContain('PR review')
      expect(rows).toContain('kirocrew')
    })
  })

  it('Enter on a typed agent name picks that agent, not the inherit row naming it', async () => {
    // "Inherit (kirocrew)" sits first and contains "kirocrew", so a top-row
    // commit would save '' (inherit) when the user typed the agent to pin.
    const { onSubmit } = open({ globalDefaultAgent: 'kirocrew' })
    const box = await openAgentPopup()
    fireEvent.change(box, { target: { value: 'kirocrew' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(screen.queryByRole('option')).toBeNull())
    fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Payments' } })
    fireEvent.click(screen.getByTestId('folder-config-submit'))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ defaultAgent: 'kirocrew' }))
  })

  it('labels the inherited directory as inherited, not as a value', () => {
    // A bare inherited path renders identically to a real value, so the field
    // read as "already set" when it was actually empty.
    const folders = [folder('a', { name: 'Kiro', project_dir: '/projects/root' })]
    open({ folders, parentId: 'a' })
    const dir = screen.getByTestId('folder-config-project-dir') as HTMLInputElement
    expect(dir.value).toBe('')
    expect(dir.placeholder).toContain('/projects/root')
    expect(dir.placeholder).toMatch(/inherited/i)
  })

  describe('failed save keeps the draft', () => {
    // GPT (blocking), Design and UX all converged on this: submit was
    // fire-and-forget, so a 400 from the backend closed the modal and threw the
    // whole draft away with no feedback. The backend rejects a free-typed
    // project_dir (not absolute / not an existing directory / sensitive),
    // which this modal can produce.
    const reject = () => vi.fn().mockRejectedValue(new Error('project_dir must be an existing directory'))

    it('stays open and keeps every field when the save is rejected', async () => {
      const onSubmit = reject()
      const onClose = vi.fn()
      render(
        <FolderConfigModal open={true} mode="create" parentId="" folders={[]}
          installedAgents={AGENTS} onClose={onClose} onSubmit={onSubmit} />
      )
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Payments' } })
      fireEvent.change(screen.getByTestId('folder-config-project-dir'), { target: { value: 'relative/path' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))

      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      // Never auto-closes on failure...
      expect(onClose).not.toHaveBeenCalled()
      // ...and the draft survives so the user can correct the one bad field.
      await waitFor(() => {
        expect((screen.getByTestId('folder-config-name') as HTMLInputElement).value).toBe('Payments')
        expect((screen.getByTestId('folder-config-project-dir') as HTMLInputElement).value).toBe('relative/path')
      })
    })

    it("surfaces the backend's reason verbatim", async () => {
      render(
        <FolderConfigModal open={true} mode="create" parentId="" folders={[]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={reject()} />
      )
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'X' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      const err = await screen.findByTestId('folder-config-error')
      // friendlyErrText already unwraps {"error": …} into ApiError.message.
      expect(err.textContent).toContain('must be an existing directory')
      expect(err.getAttribute('role')).toBe('alert')
    })

    it('closes only after the save resolves', async () => {
      const onSubmit = vi.fn().mockResolvedValue(undefined)
      const onClose = vi.fn()
      render(
        <FolderConfigModal open={true} mode="create" parentId="" folders={[]}
          installedAgents={AGENTS} onClose={onClose} onSubmit={onSubmit} />
      )
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Good' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      // The parent owns closing on success; the modal must not have errored.
      expect(screen.queryByTestId('folder-config-error')).toBeNull()
    })

    it('does not double-submit while a save is in flight', async () => {
      let release: (() => void) | undefined
      const onSubmit = vi.fn(() => new Promise<void>(res => { release = res }))
      render(
        <FolderConfigModal open={true} mode="create" parentId="" folders={[]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Once' } })
      const btn = screen.getByTestId('folder-config-submit') as HTMLButtonElement
      fireEvent.click(btn)
      await waitFor(() => expect(btn.disabled).toBe(true))
      fireEvent.click(btn)
      expect(onSubmit).toHaveBeenCalledTimes(1)
      release?.()
    })

    it('clears a previous error when the retry succeeds', async () => {
      const onSubmit = vi.fn()
        .mockRejectedValueOnce(new Error('project_dir must be an existing directory'))
        .mockResolvedValueOnce(undefined)
      render(
        <FolderConfigModal open={true} mode="create" parentId="" folders={[]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Retry' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await screen.findByTestId('folder-config-error')
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(screen.queryByTestId('folder-config-error')).toBeNull())
    })
  })

  describe('icon rejection is field-anchored (issue #7992)', () => {
    // The server 400s a non-single-emoji icon with code `icon_invalid`. That
    // used to render as the raw English server text in the modal's TOP alert,
    // naming no field. It now renders localized, AT the Icon field.
    const iconReject = () => vi.fn().mockRejectedValue(
      new ApiError(400, 'icon must be a single emoji',
        '{"error": "icon must be a single emoji", "code": "icon_invalid"}'))

    it('renders the localized error at the Icon field, not the top alert', async () => {
      render(
        <FolderConfigModal open={true} mode="create" parentId="" folders={[]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={iconReject()} />
      )
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Payments' } })
      fireEvent.change(screen.getByTestId('folder-config-icon'), { target: { value: 'abc' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      const fieldErr = await screen.findByTestId('folder-config-icon-error')
      // The localized catalog string, not the server's raw body text.
      expect(fieldErr.textContent).toContain('Use a single emoji, or leave the field empty for the default folder icon.')
      // The generic top alert stays down: this failure has a field to point at.
      expect(screen.queryByTestId('folder-config-error')).toBeNull()
    })

    it('clears the field error as soon as the user edits the icon', async () => {
      render(
        <FolderConfigModal open={true} mode="create" parentId="" folders={[]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={iconReject()} />
      )
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Payments' } })
      fireEvent.change(screen.getByTestId('folder-config-icon'), { target: { value: 'abc' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await screen.findByTestId('folder-config-icon-error')
      fireEvent.change(screen.getByTestId('folder-config-icon'), { target: { value: '🚀' } })
      expect(screen.queryByTestId('folder-config-icon-error')).toBeNull()
    })

    it('routes regenerate_icon_invalid to the top alert, not the field', async () => {
      // A request-shape error (non-boolean `regenerate_icon`) the modal can
      // never produce — but if it ever arrives, the field hint "must be a
      // single emoji" would misdescribe an empty field the user never typed
      // in. It stays in the generic top alert.
      const onSubmit = vi.fn().mockRejectedValue(
        new ApiError(400, 'regenerate_icon must be a boolean',
          '{"error": "regenerate_icon must be a boolean", "code": "regenerate_icon_invalid"}'))
      const f = folder('f1', { name: 'Payments' })
      render(
        <FolderConfigModal open={true} mode="edit" folder={f} folders={[f]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      fireEvent.click(screen.getByTestId('folder-config-icon-regenerate'))
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await screen.findByTestId('folder-config-error')
      expect(screen.queryByTestId('folder-config-icon-error')).toBeNull()
    })

    it('keeps every other failure in the top alert with no field error', async () => {
      const onSubmit = vi.fn().mockRejectedValue(
        new ApiError(400, 'project_dir must be an existing directory',
          '{"error": "project_dir must be an existing directory", "code": "project_dir_invalid"}'))
      render(
        <FolderConfigModal open={true} mode="create" parentId="" folders={[]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Payments' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await screen.findByTestId('folder-config-error')
      expect(screen.queryByTestId('folder-config-icon-error')).toBeNull()
    })
  })

  describe('round-2 review findings', () => {
    it('does not re-seed when the folder object identity changes mid-failure', async () => {
      // GPT blocking: the re-seed effect was keyed on the `folder` OBJECT. A
      // rejected edit produces three cache changes in a row (optimistic write ->
      // rollback -> invalidate), each handing down a fresh object, so the effect
      // re-ran and restored the persisted fields — erasing the very draft the
      // keep-open-on-error fix exists to preserve.
      const f = () => folder('f1', { name: 'Payments', project_dir: '/repo/pay' })
      const first = f()
      const { rerender } = render(
        <FolderConfigModal open={true} mode="edit" folder={first} folders={[first]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={vi.fn().mockResolvedValue(undefined)} />
      )
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Payments v2' } })
      // Same id, brand-new object — exactly what the cache churn hands down.
      const churned = f()
      rerender(
        <FolderConfigModal open={true} mode="edit" folder={churned} folders={[churned]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={vi.fn().mockResolvedValue(undefined)} />
      )
      await waitFor(() =>
        expect((screen.getByTestId('folder-config-name') as HTMLInputElement).value).toBe('Payments v2'))
    })

    it('still re-seeds when it retargets to a different folder', async () => {
      const a = folder('a', { name: 'Alpha' })
      const b = folder('b', { name: 'Beta' })
      const { rerender } = render(
        <FolderConfigModal open={true} mode="edit" folder={a} folders={[a, b]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={vi.fn().mockResolvedValue(undefined)} />
      )
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'edited' } })
      rerender(
        <FolderConfigModal open={true} mode="edit" folder={b} folders={[a, b]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={vi.fn().mockResolvedValue(undefined)} />
      )
      await waitFor(() =>
        expect((screen.getByTestId('folder-config-name') as HTMLInputElement).value).toBe('Beta'))
    })



    it('ignores backdrop and Escape once the draft is dirty', () => {
      // UX: four fields of work behind a click-anywhere backdrop.
      const { onClose } = open()
      fireEvent.keyDown(window, { key: 'Escape' })
      expect(onClose).toHaveBeenCalledTimes(1)   // clean draft still dismisses

      onClose.mockClear()
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Typed' } })
      fireEvent.keyDown(window, { key: 'Escape' })
      expect(onClose).not.toHaveBeenCalled()
    })

    it('a color-only pick also arms the dismiss guard', () => {
      // Regression: the dirty check once omitted `color`, so a draft whose
      // ONLY change was a swatch pick was silently discarded by Escape.
      const { onClose } = open()
      fireEvent.click(screen.getByLabelText('Set color to Red'))
      fireEvent.keyDown(window, { key: 'Escape' })
      expect(onClose).not.toHaveBeenCalled()
    })

    it('always closes from the explicit Cancel button, even when dirty', () => {
      const { onClose } = open()
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Typed' } })
      fireEvent.click(screen.getByText(/^Cancel$/))
      expect(onClose).toHaveBeenCalledTimes(1)
    })

    it('shows the typed name as the breadcrumb leaf in create mode', () => {
      open({ parentId: '' })
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Payments rewrite' } })
      expect(screen.getByTestId('folder-config-destination').textContent).toContain('Payments rewrite')
    })
  })


  describe('reports only user-edited fields (touched)', () => {
    // The caller builds its PATCH from `touched` (measured against what the
    // modal opened with), never from a diff against live cache — a field
    // another client changed while the modal was open differs from the draft
    // without the user having touched it, and re-sending the stale value
    // would silently revert it. Only the modal knows the open-time seed, so
    // it is the only place that can say what the *user* changed.
    const seedFolder = folder('f1', { name: 'Payments', project_dir: '/repo/pay' })

    it('a name-only edit reports name alone', async () => {
      const onSubmit = vi.fn().mockResolvedValue(undefined)
      render(
        <FolderConfigModal open={true} mode="edit" folder={seedFolder} folders={[seedFolder]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Payments v2' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      const draft = onSubmit.mock.calls[0][0]
      expect(draft.touched).toEqual(['name'])
    })

    it('reports nothing when the user opens and saves without editing', async () => {
      const onSubmit = vi.fn().mockResolvedValue(undefined)
      render(
        <FolderConfigModal open={true} mode="edit" folder={seedFolder} folders={[seedFolder]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      expect(onSubmit.mock.calls[0][0].touched).toEqual([])
    })

    it('reports each field the user actually edited', async () => {
      const onSubmit = vi.fn().mockResolvedValue(undefined)
      render(
        <FolderConfigModal open={true} mode="edit" folder={seedFolder} folders={[seedFolder]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      fireEvent.change(screen.getByTestId('folder-config-project-dir'), { target: { value: '/repo/new' } })
      await pickAgent('kirocrew-dev')
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      const t = onSubmit.mock.calls[0][0].touched
      expect(t).toContain('projectDir')
      expect(t).toContain('defaultAgent')
      expect(t).not.toContain('name')
    })

    it('seeds the default first prompt and reports an edit of it, line breaks kept', async () => {
      const promptFolder = folder('f3', { name: 'Acme', default_prompt: 'Read the open tickets.' })
      const onSubmit = vi.fn().mockResolvedValue(undefined)
      render(
        <FolderConfigModal open={true} mode="edit" folder={promptFolder} folders={[promptFolder]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      const box = screen.getByRole('textbox', { name: 'Default first prompt' })
      expect(box).toHaveValue('Read the open tickets.')
      fireEvent.change(box, { target: { value: 'Read the open tickets.\nThen list the urgent ones.' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      expect(onSubmit.mock.calls[0][0]).toMatchObject({
        defaultPrompt: 'Read the open tickets.\nThen list the urgent ones.', touched: ['defaultPrompt'],
      })
    })

    it('seeds the chat expiry time, reports an edit, and holds Save on hours the server refuses', async () => {
      const cronFolder = folder('f4', { name: 'Cron runs', chat_expiry_hours: 24 })
      const onSubmit = vi.fn().mockResolvedValue(undefined)
      render(
        <FolderConfigModal open={true} mode="edit" folder={cronFolder} folders={[cronFolder]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      const hours = screen.getByRole('spinbutton', { name: 'Chat expiry time (hours)' })
      expect(hours).toHaveValue(24)
      const save = screen.getByTestId('folder-config-submit')
      for (const bad of ['0', '1.5', '87601']) {
        fireEvent.change(hours, { target: { value: bad } })
        expect(save).toBeDisabled()
      }
      fireEvent.change(hours, { target: { value: '12' } })
      expect(save).not.toBeDisabled()
      fireEvent.click(save)
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      expect(onSubmit.mock.calls[0][0]).toMatchObject({ chatExpiryHours: '12', touched: ['chatExpiryHours'] })
    })

    it('seeds the icon from the folder and reports an icon edit', async () => {
      const iconFolder = folder('f2', { name: 'Rockets', icon: '🚀' })
      const onSubmit = vi.fn().mockResolvedValue(undefined)
      render(
        <FolderConfigModal open={true} mode="edit" folder={iconFolder} folders={[iconFolder]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      expect((screen.getByTestId('folder-config-icon') as HTMLInputElement).value).toBe('🚀')
      // Clearing falls back to the default glyph — '' is a real instruction.
      fireEvent.change(screen.getByTestId('folder-config-icon'), { target: { value: '' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      const draft = onSubmit.mock.calls[0][0]
      expect(draft.touched).toEqual(['icon'])
      expect(draft.icon).toBe('')
      expect(draft.regenerateIcon).toBe(false)
    })

    it('Auto-generate arms regenerateIcon and restores the seeded icon value', async () => {
      // The backend rejects icon + regenerate_icon in one request, so arming
      // regenerate must also discard a manual edit — and vice versa.
      const iconFolder = folder('f2', { name: 'Rockets', icon: '🚀' })
      const onSubmit = vi.fn().mockResolvedValue(undefined)
      render(
        <FolderConfigModal open={true} mode="edit" folder={iconFolder} folders={[iconFolder]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      fireEvent.change(screen.getByTestId('folder-config-icon'), { target: { value: '🧪' } })
      fireEvent.click(screen.getByTestId('folder-config-icon-regenerate'))
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      const draft = onSubmit.mock.calls[0][0]
      expect(draft.regenerateIcon).toBe(true)
      // The manual edit was discarded, so a caller keying on touched cannot
      // accidentally send both icon and regenerate_icon.
      expect(draft.icon).toBe('🚀')
      expect(draft.touched).toContain('icon')
    })

    it('typing after Auto-generate disarms the pending regenerate', async () => {
      const iconFolder = folder('f2', { name: 'Rockets', icon: '🚀' })
      const onSubmit = vi.fn().mockResolvedValue(undefined)
      render(
        <FolderConfigModal open={true} mode="edit" folder={iconFolder} folders={[iconFolder]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      fireEvent.click(screen.getByTestId('folder-config-icon-regenerate'))
      fireEvent.change(screen.getByTestId('folder-config-icon'), { target: { value: '🧪' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      const draft = onSubmit.mock.calls[0][0]
      expect(draft.regenerateIcon).toBe(false)
      expect(draft.icon).toBe('🧪')
    })

    it('an armed regenerate renders an empty input, matching the default-glyph preview', () => {
      // While armed, the preview falls back to the default glyph; if the input
      // kept showing the old emoji the preview would stop previewing the input.
      const iconFolder = folder('f2', { name: 'Rockets', icon: '🚀' })
      render(
        <FolderConfigModal open={true} mode="edit" folder={iconFolder} folders={[iconFolder]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={vi.fn()} />
      )
      fireEvent.click(screen.getByTestId('folder-config-icon-regenerate'))
      expect((screen.getByTestId('folder-config-icon') as HTMLInputElement).value).toBe('')
    })

    it('edit mode shows the cleared-state hint only when the field is emptied', () => {
      // Empty means the default glyph in both modes; the edit-mode cleared
      // state keeps its own hint so clearing an existing icon is visibly
      // acknowledged rather than silently reverting.
      const iconFolder = folder('f2', { name: 'Rockets', icon: '🚀' })
      render(
        <FolderConfigModal open={true} mode="edit" folder={iconFolder} folders={[iconFolder]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={vi.fn()} />
      )
      expect(screen.queryByText(/Empty keeps the default folder icon/)).toBeNull()
      fireEvent.change(screen.getByTestId('folder-config-icon'), { target: { value: '' } })
      expect(screen.getByText(/Empty keeps the default folder icon/)).toBeTruthy()
    })

  })

  it('associates every label with its control', () => {
    // eslint's jsx-a11y/label-has-for cannot see through the `Input` wrapper to
    // confirm nesting, so it warns even when the association is correct. Assert
    // the runtime truth instead of silencing the rule.
    open()
    expect(screen.getByLabelText(/^Name$/)).toBe(screen.getByTestId('folder-config-name'))
    // The agent picker renders a <button>, so its name comes from an aria-label
    // carrying the same "Default agent" key its visible heading uses — an
    // external <label htmlFor> would dangle.
    expect(screen.getByLabelText(/Default agent/)).toBe(agentTrigger())
  })

  it('does not submit while an IME composition is in flight', () => {
    // Regression guard: the first cut of this modal used a bare
    // `if (e.key === 'Enter') submit()`, so the Enter that COMMITS a Chinese /
    // Japanese / Korean composition also created the folder — named after a
    // half-typed word. The inline input this modal replaced guarded it; so must this.
    const { onSubmit } = open()
    const name = screen.getByTestId('folder-config-name')
    fireEvent.change(name, { target: { value: '支付' } })
    fireEvent.compositionStart(name)
    fireEvent.keyDown(name, { key: 'Enter', keyCode: 13 })
    expect(onSubmit).not.toHaveBeenCalled()
    // After the composition ends the same key submits normally.
    fireEvent.compositionEnd(name)
    fireEvent.keyDown(name, { key: 'Enter', keyCode: 229 })   // still IME-processing
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it('does not submit from the project-dir field mid-composition', () => {
    const { onSubmit } = open()
    fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Named' } })
    const dir = screen.getByTestId('folder-config-project-dir')
    fireEvent.compositionStart(dir)
    fireEvent.keyDown(dir, { key: 'Enter', keyCode: 13 })
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it('shows the inherited project dir as a placeholder, never a value', () => {
    const folders = [folder('a', { name: 'Kiro', project_dir: '/projects/root' })]
    open({ folders, parentId: 'a' })
    const dir = screen.getByTestId('folder-config-project-dir') as HTMLInputElement
    // Pre-filling would write a duplicate explicit value and sever the
    // inheritance link that resolveFolderProjectDir provides.
    expect(dir.value).toBe('')
    expect(dir.placeholder).toContain('/projects/root')
  })

  it('shows the chat expiry time a subfolder would inherit as a placeholder, never a value', () => {
    const folders = [
      folder('a', { name: 'Cron runs', chat_expiry_hours: 12 }),
      folder('b', { name: 'Nightly', parent_id: 'a' }),
    ]
    open({ folders, parentId: 'b' })
    const hours = screen.getByTestId('folder-config-chat-expiry') as HTMLInputElement
    expect(hours.value).toBe('')
    expect(hours.placeholder).toBe('12')
  })

  it('inherits through a grandparent', () => {
    const folders = [
      folder('a', { name: 'Kiro', project_dir: '/projects/root' }),
      folder('b', { name: 'Backend', parent_id: 'a' }),
    ]
    open({ folders, parentId: 'b' })
    expect((screen.getByTestId('folder-config-project-dir') as HTMLInputElement).placeholder)
      .toContain('/projects/root')
  })

  describe('edit mode', () => {
    const existing = folder('f1', {
      name: 'Payments', project_dir: '/repo/pay', default_agent: 'kirocrew-dev',
    })

    it('prefills every field from the folder', () => {
      open({ mode: 'edit', folder: existing, folders: [existing], parentId: undefined })
      expect((screen.getByTestId('folder-config-name') as HTMLInputElement).value).toBe('Payments')
      expect((screen.getByTestId('folder-config-project-dir') as HTMLInputElement).value).toBe('/repo/pay')
      expect(agentTrigger()).toHaveTextContent('kirocrew-dev')
    })

    it('reset clears the color back to default', () => {
      const withColor = { ...existing, color: '#3b82f6' }
      const { onSubmit } = open({ mode: 'edit', folder: withColor, folders: [withColor] })
      // "No color" is the leading swatch in the always-visible palette row.
      fireEvent.click(screen.getByTestId('folder-config-color-reset'))
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      // '' is a real instruction on the color pipe: PATCH color:'' clears it.
      expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ color: '', touched: expect.arrayContaining(['color']) }))
    })

    it('clearing the project dir submits an empty string, restoring inheritance', () => {
      const { onSubmit } = open({ mode: 'edit', folder: existing, folders: [existing] })
      fireEvent.change(screen.getByTestId('folder-config-project-dir'), { target: { value: '' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ projectDir: '' }))
    })
  })

  it('does not leak a draft between openings', async () => {
    const a = folder('a', { name: 'Alpha' })
    const b = folder('b', { name: 'Beta' })
    const { rerender } = render(
      <FolderConfigModal open={true} mode="edit" folder={a} folders={[a, b]}
        installedAgents={AGENTS} onClose={vi.fn()} onSubmit={vi.fn()} />
    )
    expect((screen.getByTestId('folder-config-name') as HTMLInputElement).value).toBe('Alpha')
    rerender(
      <FolderConfigModal open={true} mode="edit" folder={b} folders={[a, b]}
        installedAgents={AGENTS} onClose={vi.fn()} onSubmit={vi.fn()} />
    )
    await waitFor(() =>
      expect((screen.getByTestId('folder-config-name') as HTMLInputElement).value).toBe('Beta'))
  })

  it('opens the project picker from Browse', async () => {
    open()
    fireEvent.click(screen.getByTestId('folder-config-browse'))
    const { api } = await import('../api/client')
    await waitFor(() => expect(api.recentProjects).toHaveBeenCalled())
  })

  it('routes a Browse pick to projectDir even after a steering pick armed the target', async () => {
    // Regression (GPT review F2): the steering "Add directory" button sets the
    // shared picker target to 'steering'; if Project Browse does not reset it,
    // the project selection is appended to steeringDirs and projectDir stays
    // empty. Open steering first, then Project Browse, and assert the pick
    // lands in projectDir with steeringDirs untouched.
    const { onSubmit } = open()
    fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Payments' } })
    // Arm the steering target, then close the picker without selecting.
    fireEvent.click(screen.getByTestId('folder-config-steering-add'))
    const { api } = await import('../api/client')
    await waitFor(() => expect(api.browseDirs).toHaveBeenCalled())
    fireEvent.keyDown(document.body, { key: 'Escape' })
    // Now open Project Browse and commit a path.
    fireEvent.click(screen.getByTestId('folder-config-browse'))
    const combo = await screen.findByRole('combobox', { name: /project directory path/i })
    fireEvent.change(combo, { target: { value: '/proj/root' } })
    pressMouse(screen.getByText('Select'))
    fireEvent.click(screen.getByTestId('folder-config-submit'))
    await waitFor(() => expect(onSubmit).toHaveBeenCalled())
    const submitted = onSubmit.mock.calls[0][0]
    expect(submitted.projectDir).toBe('/proj/root')
    expect(submitted.steeringDirs).toEqual([])
  })

  describe('tag picker', () => {
    const TAGS = [
      { id: 't1', name: 'Payments', color: '#ef4444', order: 0 },
      { id: 't2', name: 'Urgent', color: '#3b82f6', order: 1 },
    ]

    // Chips are labels wrapping a visually-hidden checkbox (AUTOSDE
    // max-two-buttons-per-row: a multi-select is not an action row).
    const tagCheckbox = (id: string) =>
      within(screen.getByTestId(`folder-config-tag-${id}`)).getByRole('checkbox')

    it('renders a loading placeholder while the vocabulary is unresolved', () => {
      // UX round-4 chose `undefined` = unresolved so the onboarding hint
      // cannot lie to a user who HAS tags; this round replaces the bare
      // nothing with a muted placeholder under the section heading, so a
      // failed `chat-tags` query no longer silently erases the feature and
      // the section resolving after open does not shift the layout.
      open()
      expect(screen.queryByTestId('folder-config-tags')).toBeNull()
      expect(screen.queryByTestId('folder-config-tags-empty')).toBeNull()
      expect(screen.getByTestId('folder-config-tags-loading')).toBeTruthy()
      expect(screen.queryByTestId('folder-config-tags-error')).toBeNull()
    })

    it('renders an error line, not the loading hint, when the vocabulary query failed', () => {
      // UX round-5: a dead query must not assert an in-progress state
      // indefinitely — "Loading tags…" on a failed fetch misstates what
      // happened and offers no way out.
      open({ availableTagsFailed: true })
      expect(screen.queryByTestId('folder-config-tags-loading')).toBeNull()
      expect(screen.getByTestId('folder-config-tags-error')).toBeTruthy()
    })

    it('recovers a failed vocabulary in place via the inline Retry — no modal dismissal', () => {
      // UX round-7: the previous "close and reopen to retry" copy told users
      // to destroy their own draft (Escape is dismiss-guarded while dirty;
      // X discards typed input). The retry must happen INSIDE the modal.
      const onRetryTags = vi.fn()
      open({ availableTagsFailed: true, onRetryTags })
      const retry = screen.getByTestId('folder-config-tags-retry')
      fireEvent.click(retry)
      expect(onRetryTags).toHaveBeenCalledTimes(1)
      // The modal stayed open — the form is still there.
      expect(screen.getByTestId('folder-config-name')).toBeTruthy()
    })

    it('shows the onboarding hint when the vocabulary is empty', () => {
      open({ availableTags: [] })
      expect(screen.queryByTestId('folder-config-tags')).toBeNull()
      expect(screen.getByTestId('folder-config-tags-empty')).toBeTruthy()
    })

    it('a dangling persisted tag id is filtered out of the seed', () => {
      // A failed best-effort folder strip during tag deletion can leave a
      // deleted id on the folder. Seeding it into the draft would make every
      // save 400 (tags_invalid) — the folder becomes permanently uneditable
      // (GPT round-1 blocker). The seed keeps only ids the vocabulary knows.
      const f = folder('f1', { name: 'Payments', tags: ['gone', 't1'] })
      const { onSubmit } = open({ mode: 'edit', folder: f, folders: [f], availableTags: TAGS })
      expect(tagCheckbox('t1')).toBeChecked()
      // Touch the selection: the submitted list must not carry the dangler.
      fireEvent.click(tagCheckbox('t2'))
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({
        tags: ['t1', 't2'], touched: expect.arrayContaining(['tags']),
      }))
    })

    it('a dangling id alone does not mark tags as touched', async () => {
      // Renaming a folder that carries a dangler must succeed: the seed and the
      // draft agree (both filtered), so `tags` stays out of touched and the
      // PATCH never sends the stale reference that would 400.
      const f = folder('f1', { name: 'Payments', tags: ['gone'] })
      const onSubmit = vi.fn().mockResolvedValue(undefined)
      render(
        <FolderConfigModal open={true} mode="edit" folder={f} folders={[f]}
          installedAgents={AGENTS} availableTags={TAGS} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Renamed' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      expect(onSubmit.mock.calls[0][0].touched).not.toContain('tags')
    })

    it('a cold load cannot delete existing tags (unknown vocabulary keeps the seed)', async () => {
      // GPT round-2 blocker: the tags query is unresolved when the modal opens
      // (availableTags === undefined), so filtering against it as an EMPTY
      // vocabulary would seed [], and a save after the query resolves would
      // silently delete the folder's existing tags. Unknown vocabulary must
      // preserve the persisted ids.
      const f = folder('f1', { name: 'Payments', tags: ['t1'] })
      const onSubmit = vi.fn().mockResolvedValue(undefined)
      const { rerender } = render(
        <FolderConfigModal open={true} mode="edit" folder={f} folders={[f]}
          installedAgents={AGENTS} availableTags={undefined} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      // The vocabulary resolves while the modal is open; chips render.
      rerender(
        <FolderConfigModal open={true} mode="edit" folder={f} folders={[f]}
          installedAgents={AGENTS} availableTags={TAGS} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      expect(tagCheckbox('t1')).toBeChecked()
      // The user toggles ANOTHER tag — t1 must survive the save.
      fireEvent.click(tagCheckbox('t2'))
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      expect(onSubmit.mock.calls[0][0].tags.sort()).toEqual(['t1', 't2'])
    })

    it('submits the draft list as-is — dangling-id filtering is the SERVER\'s job', async () => {
      // The folder endpoint silently filters unknown ids exactly like the
      // slot-tags endpoint it mirrors (FP round-4 subtraction), so the modal
      // ships no client-side prune: a dangler that survived into the draft
      // under an unknown-vocabulary seed is shed by the server on save and
      // can never 400 the folder.
      const f = folder('f1', { name: 'Payments', tags: ['gone', 't1'] })
      const onSubmit = vi.fn().mockResolvedValue(undefined)
      const { rerender } = render(
        <FolderConfigModal open={true} mode="edit" folder={f} folders={[f]}
          installedAgents={AGENTS} availableTags={undefined} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      rerender(
        <FolderConfigModal open={true} mode="edit" folder={f} folders={[f]}
          installedAgents={AGENTS} availableTags={TAGS} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      fireEvent.click(tagCheckbox('t2'))
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      // The raw draft goes through — 'gone' included; the server drops it.
      expect(onSubmit.mock.calls[0][0].tags.sort()).toEqual(['gone', 't1', 't2'])
      expect(onSubmit.mock.calls[0][0].touched).toContain('tags')
    })

    it('a rename-only save never sends tags, even when the seed carries a dangler', async () => {
      // GPT round-3 blocker: pruning must piggyback on a genuine tag edit,
      // never on a rename. A rename that sent a "corrected" tag list would
      // overwrite tags another client added to the folder while this modal
      // sat open — vocabulary pruning is not a user edit.
      const f = folder('f1', { name: 'Payments', tags: ['gone', 't1'] })
      const onSubmit = vi.fn().mockResolvedValue(undefined)
      const { rerender } = render(
        <FolderConfigModal open={true} mode="edit" folder={f} folders={[f]}
          installedAgents={AGENTS} availableTags={undefined} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      // Vocabulary resolves while the modal is open; the seed kept raw ids.
      rerender(
        <FolderConfigModal open={true} mode="edit" folder={f} folders={[f]}
          installedAgents={AGENTS} availableTags={TAGS} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Renamed' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      const call = onSubmit.mock.calls[0][0]
      expect(call.touched).not.toContain('tags')
      // The payload list is the untouched draft — no pruned "correction" that
      // the backend could mistake for an intentional replacement.
      expect(call.tags.sort()).toEqual(['gone', 't1'])
    })

    it('marks selected chips with a check glyph, not just a ring', () => {
      // UX round-2: selection must not hinge on a 1px ring-width difference
      // from the same-colored keyboard-focus ring. Same glyph SlotTagPopover
      // uses for the same "tag is on" state.
      const f = folder('f1', { name: 'Payments', tags: ['t1'] })
      open({ mode: 'edit', folder: f, folders: [f], availableTags: TAGS })
      expect(screen.getByTestId('folder-config-tag-t1').querySelector('svg')).toBeTruthy()
      expect(screen.getByTestId('folder-config-tag-t2').querySelector('svg.lucide-check')).toBeNull()
    })

    it('renders a chip for every tag in the vocabulary', () => {
      open({ availableTags: TAGS })
      const picker = screen.getByTestId('folder-config-tags')
      expect(picker).toBeTruthy()
      expect(screen.getByTestId('folder-config-tag-t1')).toHaveTextContent('Payments')
      expect(screen.getByTestId('folder-config-tag-t2')).toHaveTextContent('Urgent')
    })

    it('pre-selects the folder’s existing tags in edit mode', () => {
      const f = folder('f1', { name: 'Payments', tags: ['t2'] })
      open({ mode: 'edit', folder: f, folders: [f], availableTags: TAGS })
      expect(tagCheckbox('t2')).toBeChecked()
      expect(tagCheckbox('t1')).not.toBeChecked()
    })

    it('toggling a chip updates the draft and submits the selected ids', () => {
      const { onSubmit } = open({ availableTags: TAGS })
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Tagged' } })
      fireEvent.click(tagCheckbox('t1'))
      fireEvent.click(tagCheckbox('t2'))
      // Second click on t1 removes it — toggle, not add-only.
      fireEvent.click(tagCheckbox('t1'))
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({
        tags: ['t2'], touched: expect.arrayContaining(['tags']),
      }))
    })

    it('reports tags in touched only when the selection changed', async () => {
      const f = folder('f1', { name: 'Payments', tags: ['t1'] })
      const onSubmit = vi.fn().mockResolvedValue(undefined)
      render(
        <FolderConfigModal open={true} mode="edit" folder={f} folders={[f]}
          installedAgents={AGENTS} availableTags={TAGS} onClose={vi.fn()} onSubmit={onSubmit} />
      )
      // Open and save without touching the selection.
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      expect(onSubmit.mock.calls[0][0].touched).not.toContain('tags')
    })

    it('a tag-only change arms the dismiss guard', () => {
      const { onClose } = open({ availableTags: TAGS })
      fireEvent.click(tagCheckbox('t1'))
      fireEvent.keyDown(window, { key: 'Escape' })
      expect(onClose).not.toHaveBeenCalled()
    })

    it('deselecting back to the original set is not a change', () => {
      const f = folder('f1', { name: 'Payments', tags: ['t1'] })
      const { onClose } = open({ mode: 'edit', folder: f, folders: [f], availableTags: TAGS })
      // Add t2 then remove it — draft equals the seed again.
      fireEvent.click(tagCheckbox('t2'))
      fireEvent.click(tagCheckbox('t2'))
      fireEvent.keyDown(window, { key: 'Escape' })
      // Order-insensitive set equality means Escape still dismisses cleanly.
      expect(onClose).toHaveBeenCalled()
    })
  })

  describe('steering directories', () => {
    // The "Add directory" button opens the SAME ProjectPicker the project-dir
    // Browse button uses, routed to push into an ordered array. The mock picker
    // (recentProjects/browseDirs above) resolves the Browse tab at path '/', so
    // clicking its "Select" button commits a path we can assert on.
    const addDir = async (path: string) => {
      fireEvent.click(screen.getByTestId('folder-config-steering-add'))
      const { api } = await import('../api/client')
      await waitFor(() => expect(api.browseDirs).toHaveBeenCalled())
      // Type an absolute path into the picker's combobox and commit it.
      const combo = await screen.findByRole('combobox', { name: /project directory path/i })
      fireEvent.change(combo, { target: { value: path } })
      pressMouse(screen.getByText('Select'))
    }

    it('renders no directory rows for a folder with none', () => {
      open()
      expect(screen.queryByTestId('folder-config-steering-dirs')).toBeNull()
      expect(screen.getByTestId('folder-config-steering-add')).toBeTruthy()
    })

    it('prefills existing steering dirs in edit mode', () => {
      const f = folder('f1', { name: 'Payments', steering_dirs: ['/std/a', '/std/b'] })
      open({ mode: 'edit', folder: f, folders: [f] })
      const list = screen.getByTestId('folder-config-steering-dirs')
      expect(list.textContent).toContain('/std/a')
      expect(list.textContent).toContain('/std/b')
    })

    it('adds a directory via the picker and submits it under steering_dirs', async () => {
      const { onSubmit } = open()
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Standards' } })
      await addDir('/org/standards')
      await waitFor(() =>
        expect(screen.getByTestId('folder-config-steering-dir-0').textContent).toContain('/org/standards'))
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({
        steeringDirs: ['/org/standards'],
        touched: expect.arrayContaining(['steeringDirs']),
      }))
    })

    it('removes a directory row', async () => {
      const f = folder('f1', { name: 'Payments', steering_dirs: ['/std/a', '/std/b'] })
      const { onSubmit } = open({ mode: 'edit', folder: f, folders: [f] })
      fireEvent.click(screen.getByTestId('folder-config-steering-dir-remove-0'))
      // /std/a removed, /std/b shifts to index 0.
      await waitFor(() =>
        expect(screen.getByTestId('folder-config-steering-dir-0').textContent).toContain('/std/b'))
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({
        steeringDirs: ['/std/b'],
        touched: expect.arrayContaining(['steeringDirs']),
      }))
    })

    it('clearing every directory submits an empty array (PATCH [] clears)', async () => {
      const f = folder('f1', { name: 'Payments', steering_dirs: ['/only'] })
      const { onSubmit } = open({ mode: 'edit', folder: f, folders: [f] })
      fireEvent.click(screen.getByTestId('folder-config-steering-dir-remove-0'))
      await waitFor(() => expect(screen.queryByTestId('folder-config-steering-dirs')).toBeNull())
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({
        steeringDirs: [],
        touched: expect.arrayContaining(['steeringDirs']),
      }))
    })

    it('does not report steeringDirs in touched when unchanged', async () => {
      const f = folder('f1', { name: 'Payments', steering_dirs: ['/std/a'] })
      const onSubmit = vi.fn().mockResolvedValue(undefined)
      render(
        <FolderConfigModal open={true} mode="edit" folder={f} folders={[f]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={onSubmit} onRetryTags={vi.fn()} />
      )
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Renamed' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      expect(onSubmit.mock.calls[0][0].touched).not.toContain('steeringDirs')
    })

    it('shows ancestor steering dirs read-only, accumulative and root-first', () => {
      // A parent folder's dirs are always in effect for a child; the modal
      // shows them read-only so the effective set is visible without letting
      // the child edit the parent's contribution.
      const folders = [
        folder('org', { name: 'Org', steering_dirs: ['/org/standards'] }),
        folder('repo', { name: 'Repo', parent_id: 'org' }),
      ]
      open({ folders, parentId: 'repo' })
      const inherited = screen.getByTestId('folder-config-steering-inherited')
      expect(inherited.textContent).toContain('/org/standards')
      // Read-only: no editable control (remove button) inside the inherited group.
      expect(inherited.querySelector('button')).toBeNull()
    })

    it('shows a cut-off own or inherited directory in the tip on keyboard focus, never in a native title', () => {
      const folders = [
        folder('org', { name: 'Org', steering_dirs: ['/org/standards'] }),
        folder('repo', { name: 'Repo', parent_id: 'org', steering_dirs: ['/repo/rules'] }),
      ]
      open({ mode: 'edit', folder: folders[1], folders })
      for (const dir of ['/repo/rules', '/org/standards']) {
        const line = screen.getByText(dir)
        expect(line).toHaveAttribute('title', '')
        expect(line).toHaveAttribute('tabindex', '0')
        fireEvent.focus(line)
        expect(screen.getByRole('tooltip')).toHaveTextContent(dir)
        fireEvent.blur(line)
      }
    })

    it('does not list an ancestor owned by another principal as inherited', () => {
      // The backend never delivers an app-owned ancestor's dirs to a
      // person-owned child's chats, so the modal must not present them as
      // inherited. A folder created from this dashboard is the person's.
      const folders = [
        folder('app-root', { name: 'Radar', owner_app: 'radar', steering_dirs: ['/radar/rules'] }),
        folder('org', { name: 'Org', parent_id: 'app-root', steering_dirs: ['/org/standards'] }),
      ]
      open({ folders, parentId: 'org' })
      const inherited = screen.getByTestId('folder-config-steering-inherited')
      expect(inherited.textContent).toContain('/org/standards')
      expect(inherited.textContent).not.toContain('/radar/rules')
    })

    it('lists an ancestor owned by the SAME principal as the folder being edited', () => {
      const parent = folder('app-root', { name: 'Radar', owner_app: 'radar', steering_dirs: ['/radar/rules'] })
      const child = folder('app-child', { name: 'Radar child', parent_id: 'app-root', owner_app: 'radar' })
      render(
        <FolderConfigModal open={true} mode="edit" folder={child} folders={[parent, child]}
          installedAgents={AGENTS} onClose={vi.fn()} onSubmit={vi.fn()} onRetryTags={vi.fn()} />
      )
      expect(screen.getByTestId('folder-config-steering-inherited').textContent).toContain('/radar/rules')
    })

    it('shows no inherited group when every ancestor with dirs belongs to another principal', () => {
      const folders = [folder('app-root', { name: 'Radar', owner_app: 'radar', steering_dirs: ['/radar/rules'] })]
      open({ folders, parentId: 'app-root' })
      expect(screen.queryByTestId('folder-config-steering-inherited')).toBeNull()
    })

    it('adding a steering dir arms the dismiss guard', async () => {
      const { onClose } = open()
      await addDir('/org/standards')
      await waitFor(() =>
        expect(screen.getByTestId('folder-config-steering-dir-0')).toBeTruthy())
      fireEvent.keyDown(window, { key: 'Escape' })
      expect(onClose).not.toHaveBeenCalled()
    })

    it('closing the picker without a selection leaves the list unchanged', async () => {
      // Req 8.2: a cancelled pick must neither add a row nor mark the field
      // touched. Escape on the picker's path field is its no-selection close.
      const f = folder('f1', { name: 'Payments', steering_dirs: ['/std/a'] })
      const { onSubmit } = open({ mode: 'edit', folder: f, folders: [f] })
      fireEvent.click(screen.getByTestId('folder-config-steering-add'))
      const { api } = await import('../api/client')
      await waitFor(() => expect(api.browseDirs).toHaveBeenCalled())
      const combo = await screen.findByRole('combobox', { name: /project directory path/i })
      fireEvent.change(combo, { target: { value: '/never/picked' } })
      fireEvent.keyDown(combo, { key: 'Escape' })
      await waitFor(() =>
        expect(screen.queryByRole('combobox', { name: /project directory path/i })).toBeNull())
      const list = screen.getByTestId('folder-config-steering-dirs')
      expect(list.textContent).toContain('/std/a')
      expect(list.textContent).not.toContain('/never/picked')
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Renamed' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      expect(onSubmit.mock.calls[0][0].steeringDirs).toEqual(['/std/a'])
      expect(onSubmit.mock.calls[0][0].touched).not.toContain('steeringDirs')
    })

    it('surfaces the server steering_dirs_invalid message in the error area', async () => {
      // Req 8.5: the server's own wording reaches the modal so the user learns
      // WHICH directory was refused, not just that the save failed.
      const f = folder('f1', { name: 'Payments', steering_dirs: ['/std/a'] })
      const { onSubmit } = open({ mode: 'edit', folder: f, folders: [f] })
      onSubmit.mockRejectedValueOnce(
        new Error('Steering directory must be an existing directory: /std/a'))
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Renamed' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      const err = await screen.findByTestId('folder-config-error')
      expect(err.textContent).toContain('Steering directory must be an existing directory: /std/a')
    })

    it('falls back to the generic save-failed string when the rejection carries no message', async () => {
      // Req 8.5: a bare rejection (no message) must still tell the user the
      // save did not land, via the modal's generic string.
      const f = folder('f1', { name: 'Payments', steering_dirs: ['/std/a'] })
      const { onSubmit } = open({ mode: 'edit', folder: f, folders: [f] })
      onSubmit.mockRejectedValueOnce(new Error(''))
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Renamed' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      const err = await screen.findByTestId('folder-config-error')
      expect(err.textContent).toContain('Could not save the folder.')
    })
  })

  describe('default crew picker', () => {
    // Offered only while the Remote crew sessions preview is on: the host passes
    // `crewChoices` then, and withholds it otherwise. Same SearchableSelect and
    // aria-label-as-heading contract as the agent picker.
    const CREWS = [
      { id: 'i-nobita', name: 'nobita', online: true },
      { id: 'i-gian', name: 'gian', online: false },
    ]
    const crewTrigger = () => screen.getByRole('button', { name: 'Default crew' })
    async function openCrews(): Promise<string[]> {
      // The modal moves focus to the name field one frame after opening, and that
      // move dismisses a popup already open: wait for the focus, not for a frame.
      await waitFor(() => expect(screen.getByTestId('folder-config-name')).toHaveFocus())
      fireEvent.click(crewTrigger())
      await screen.findByPlaceholderText('Type to filter…')
      return (await screen.findAllByRole('option')).map(o => o.textContent ?? '')
    }
    async function pickCrew(label: string | RegExp) {
      await openCrews()
      fireEvent.click(await screen.findByRole('option', { name: label }))
      await waitFor(() => expect(screen.queryByRole('option')).toBeNull())
    }

    it('is absent while the preview is off (no crew choices passed)', () => {
      open()
      expect(screen.queryByRole('button', { name: 'Default crew' })).toBeNull()
      expect(screen.queryByTestId('folder-config-crew-hint')).toBeNull()
      // The agent picker next to it is unaffected.
      expect(agentTrigger()).toBeTruthy()
    })

    it('lists Local first, then each crew with its online state', async () => {
      open({ crewChoices: CREWS })
      expect(crewTrigger()).toHaveTextContent('Local')
      expect(await openCrews()).toEqual(['Local', 'nobita (online)', 'gian (offline)'])
    })

    it('create: picking a crew submits it and marks the field edited', async () => {
      const { onSubmit } = open({ crewChoices: CREWS })
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Billing' } })
      await pickCrew('nobita (online)')
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ defaultCrew: 'i-nobita', touched: expect.arrayContaining(['defaultCrew']) }))
    })

    it('create: leaves the crew empty (Local) when nothing is picked', async () => {
      const { onSubmit } = open({ crewChoices: CREWS })
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Billing' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      expect(onSubmit.mock.calls[0][0]).toMatchObject({ defaultCrew: '', touched: expect.not.arrayContaining(['defaultCrew']) })
    })

    it('edit: shows the pinned crew and clearing it back to Local reports the edit', async () => {
      const f = folder('f1', { name: 'Billing', default_crew: 'i-nobita' })
      const { onSubmit } = open({ mode: 'edit', folder: f, folders: [f], crewChoices: CREWS })
      expect(crewTrigger()).toHaveTextContent('nobita (online)')
      expect(screen.getByTestId('folder-config-crew-hint').textContent).toContain('Moving an existing chat here keeps it where it runs')
      await pickCrew('Local')
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      expect(onSubmit.mock.calls[0][0]).toMatchObject({ defaultCrew: '', touched: ['defaultCrew'] })
    })

    it('warns when the pinned crew is offline, and still lets Save through', () => {
      const f = folder('f1', { name: 'Billing', default_crew: 'i-gian' })
      const { onSubmit } = open({ mode: 'edit', folder: f, folders: [f], crewChoices: CREWS })
      expect(crewTrigger()).toHaveTextContent('gian (offline)')
      const hint = screen.getByTestId('folder-config-crew-hint')
      expect(hint.textContent).toContain('This crew is offline')
      expect(hint.className).toContain('text-warn')
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ defaultCrew: 'i-gian', touched: [] }))
    })

    it('keeps a crew that is no longer registered selectable so Save cannot wipe it', async () => {
      const f = folder('f1', { name: 'Billing', default_crew: 'i-gone' })
      const { onSubmit } = open({ mode: 'edit', folder: f, folders: [f], crewChoices: CREWS })
      expect(crewTrigger()).toHaveTextContent('i-gone (not registered)')
      // A removed crew is not "offline": the hint says it is gone.
      const hint = screen.getByTestId('folder-config-crew-hint')
      expect(hint.textContent).toContain('This crew is no longer registered')
      expect(hint.textContent).not.toContain('offline')
      expect(await openCrews()).toEqual(['Local', 'i-gone (not registered)', 'nobita (online)', 'gian (offline)'])
      fireEvent.keyDown(document, { key: 'Escape' })
      await waitFor(() => expect(screen.queryByRole('option')).toBeNull())
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ defaultCrew: 'i-gone', touched: [] }))
    })

    it('never calls a pin "not registered" while the crew list is pending or failed', async () => {
      // The host passes an empty list as a stand-in until ['instances'] answers;
      // that says nothing about the pin, so no warn notice and no orphan label.
      const f = folder('f1', { name: 'Billing', default_crew: 'i-nobita' })
      const { onSubmit } = open({ mode: 'edit', folder: f, folders: [f], crewChoices: [], crewChoicesLoaded: false })
      expect(crewTrigger()).toHaveTextContent('i-nobita')
      expect(crewTrigger()).not.toHaveTextContent('not registered')
      const hint = screen.getByTestId('folder-config-crew-hint')
      expect(hint.textContent).not.toContain('no longer registered')
      expect(hint.className).not.toContain('text-warn')
      expect(await openCrews()).toEqual(['Local', 'i-nobita'])
      fireEvent.keyDown(document, { key: 'Escape' })
      await waitFor(() => expect(screen.queryByRole('option')).toBeNull())
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      // The pin rides the save untouched.
      await waitFor(() => expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ defaultCrew: 'i-nobita', touched: [] })))
    })

    it('says a folder agent applies to Local chats only once a crew is set', () => {
      const f = folder('f1', { name: 'Billing', default_crew: 'i-nobita' })
      open({ mode: 'edit', folder: f, folders: [f], crewChoices: CREWS })
      expect(screen.getByTestId('folder-config-agent-hint').textContent).toContain("uses that crew's own default agent")
    })

    it('keeps the plain agent hint with no crew, or while the preview is off', () => {
      const f = folder('f1', { name: 'Billing', default_crew: 'i-nobita' })
      open({ mode: 'edit', folder: f, folders: [f] })
      expect(screen.getByTestId('folder-config-agent-hint').textContent).toBe('Pre-selected for new chats created here.')
    })

    it('preview off: a stored crew rides an unrelated edit untouched', async () => {
      const f = folder('f1', { name: 'Billing', default_crew: 'i-nobita' })
      const { onSubmit } = open({ mode: 'edit', folder: f, folders: [f] })
      fireEvent.change(screen.getByTestId('folder-config-name'), { target: { value: 'Billing v2' } })
      fireEvent.click(screen.getByTestId('folder-config-submit'))
      await waitFor(() => expect(onSubmit).toHaveBeenCalled())
      // Not in `touched`, so the caller's PATCH omits default_crew and the pin survives.
      expect(onSubmit.mock.calls[0][0]).toMatchObject({ defaultCrew: 'i-nobita', touched: ['name'] })
    })
  })
})
