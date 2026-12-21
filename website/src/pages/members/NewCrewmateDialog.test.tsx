import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, fireEvent, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { renderWithProviders } from '../../test/helpers'
import { NavigationLeaveGuardProvider, useMayLeaveForNavigation } from '../../components/NavigationLeaveGuard'
import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import NewCrewmateDialog from './NewCrewmateDialog'
import { i18nT } from '../../i18n/t'
import { POSE_IDS, seedIconPose } from '../../lib/avatarPoses'

vi.mock('../../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      agentCatalog: vi.fn(() => Promise.resolve({ agents: [], default_agent: 'kirocrew' })),
      workspaces: vi.fn(() => Promise.resolve({ workspaces: [{ name: 'default' }] })),
      availableModels: vi.fn(() => Promise.resolve({ models: [] })),
      members: vi.fn(() => Promise.resolve({ members: [] })),
      createKirocrewAgent: vi.fn(() => Promise.resolve({ ok: true, name: 'Scout' })),
      memoryOwnerlessStores: vi.fn(() => Promise.resolve({ stores: [] })),
    },
  }
})

let mayLeave: () => boolean = () => true
function Probe() {
  mayLeave = useMayLeaveForNavigation()
  return null
}
const unloadPrevented = () => {
  const ev = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(ev)
  return ev.defaultPrevented
}
const props = { onClose: vi.fn(), onCreated: vi.fn(), existingNames: [] as string[] }
const typeName = (v: string) => fireEvent.change(screen.getByRole('textbox', { name: 'Name' }), { target: { value: v } })
/** The helper line `Field` renders under a control: its frame's last child. */
const fieldHint = (control: HTMLElement) => {
  const frame = control.closest('.flex.flex-col.gap-1\\.5')
  if (!frame?.lastElementChild || frame.lastElementChild.contains(control)) throw new Error('field has no hint')
  return frame.lastElementChild as HTMLElement
}

describe('NewCrewmateDialog', () => {
  beforeEach(() => {
    props.onClose = vi.fn()
    props.onCreated = vi.fn()
    vi.mocked(api.createKirocrewAgent).mockClear()
  })
  afterEach(() => { vi.restoreAllMocks() })

  it('the complete form lives inside the modal dialog, dismissed by its own X', async () => {
    renderWithProviders(<NewCrewmateDialog open {...props} />)
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toContainElement(screen.getByTestId('crewmate-create-form'))
    expect(dialog).toContainElement(screen.getByTestId('crewmate-create-submit'))
    // The expert fields are still there behind Advanced settings.
    fireEvent.click(screen.getByTestId('crewmate-create-advanced-toggle'))
    expect(screen.getByTestId('crewmate-create-advanced')).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
    expect(props.onClose).toHaveBeenCalledTimes(1)
  })

  it('renders nothing while closed and submits the same create', async () => {
    const { rerender } = renderWithProviders(<NewCrewmateDialog open={false} {...props} />)
    expect(screen.queryByTestId('crewmate-create-form')).toBeNull()
    rerender(<NewCrewmateDialog open {...props} />)
    await screen.findByTestId('crewmate-create-form')
    typeName('Scout')
    fireEvent.click(screen.getByTestId('crewmate-create-submit'))
    await waitFor(() => expect(api.createKirocrewAgent).toHaveBeenCalledTimes(1))
    // Unasked, the create owes no first greeting.
    const body = vi.mocked(api.createKirocrewAgent).mock.calls[0][0] as Record<string, unknown>
    expect(body).toMatchObject({ name: 'Scout', kiro_agent: 'kirocrew' })
    expect(body).not.toHaveProperty('first_greeting')
    await waitFor(() => expect(props.onCreated).toHaveBeenCalledWith({ name: 'Scout', job: '' }), { timeout: 4000 })
  })

  it('holds Create while the name is empty, and pressing it says why instead of closing', async () => {
    renderWithProviders(<NewCrewmateDialog open {...props} />)
    await screen.findByTestId('crewmate-create-form')
    const create = screen.getByTestId('crewmate-create-submit')
    expect(create.getAttribute('aria-disabled')).toBe('true')
    // Held, not native-disabled: it stays focusable and still answers a press.
    expect(create).not.toBeDisabled()
    fireEvent.click(create)
    expect(await screen.findByText(i18nT('pages.membersPage.create_name_required'))).toBeInTheDocument()
    expect(api.createKirocrewAgent).not.toHaveBeenCalled()
    expect(props.onClose).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    typeName('   ')
    expect(create.getAttribute('aria-disabled')).toBe('true')
    typeName('Scout')
    expect(create.getAttribute('aria-disabled')).not.toBe('true')
  })

  it('Advanced settings offers no template to build from: every mate starts as the built-in worker', async () => {
    renderWithProviders(<NewCrewmateDialog open startExpanded {...props} />)
    expect(await screen.findByRole('textbox', { name: 'Goal' })).toBeInTheDocument()
    expect(screen.queryByRole('combobox', { name: 'Built from' })).toBeNull()
    expect(api.agentCatalog).not.toHaveBeenCalled()
  })

  it('the Model helper text is a sentence of its own, not a lowercase fragment', async () => {
    renderWithProviders(<NewCrewmateDialog open startExpanded {...props} />)
    const select = await screen.findByRole('combobox', { name: 'Edit default model' })
    const hint = fieldHint(select).textContent ?? ''
    expect(hint).toMatch(/^\p{Lu}/u)
    expect(hint).toMatch(/\.$/)
  })

  describe('one card with Advanced settings inline', () => {
    const card = (extra: Record<string, unknown> = {}) =>
      renderWithProviders(<NewCrewmateDialog open firstGreeting {...props} {...extra} />)
    const toggle = () => screen.getByTestId('crewmate-create-advanced-toggle')

    it('folded by default: only the name, the avatar, the hint and the footer, and the template is never named', async () => {
      card()
      const region = await screen.findByRole('dialog')
      expect(screen.getByRole('textbox', { name: 'Name' })).toBeInTheDocument()
      expect(screen.getByTestId('crewmate-create-look')).toBeInTheDocument()
      // The look is the hero: the tile centred alone, and the name sits
      // under its own visible label.
      const identity = screen.getByTestId('crewmate-create-identity')
      expect(Array.from(identity.children)).toEqual([screen.getByTestId('crewmate-create-look')])
      expect(identity).toHaveClass('flex-col', 'items-center')
      expect(identity).not.toContainElement(screen.getByRole('textbox', { name: 'Name' }))
      expect(within(region).queryByText('Avatar')).toBeNull()
      expect(screen.getByTestId('crewmate-create-name-label')).toHaveTextContent('Name')
      // The tile is the one avatar control and it edits, never re-rolls.
      expect(screen.getAllByRole('button', { name: 'Edit avatar' })).toEqual([screen.getByTestId('crewmate-create-look')])
      expect(screen.queryByRole('button', { name: 'Try another look' })).toBeNull()
      // The hint is the shared tooltip, not the native one.
      expect(screen.getByTestId('crewmate-create-look')).not.toHaveAttribute('title')
      expect(screen.queryByTestId('crewmate-create-quick-hint')).toBeNull()
      expect(screen.getAllByRole('textbox')).toHaveLength(1)
      expect(screen.queryByRole('combobox')).toBeNull()
      expect(screen.queryByTestId('crewmate-create-advanced')).toBeNull()
      expect(toggle()).toHaveAttribute('aria-expanded', 'false')
      expect(toggle()).toHaveTextContent('Advanced settings')
      expect(region).not.toHaveTextContent(/kirocrew/i)
    })

    it('unfolding shows every setting in the same card, under the same heading', async () => {
      card()
      const region = await screen.findByRole('dialog')
      fireEvent.click(toggle())
      expect(toggle()).toHaveAttribute('aria-expanded', 'true')
      const advanced = screen.getByTestId('crewmate-create-advanced')
      expect(toggle()).toHaveAttribute('aria-controls', advanced.id)
      expect(region).toContainElement(advanced)
      expect(advanced).toContainElement(await screen.findByRole('textbox', { name: 'Goal' }))
      expect(screen.queryByRole('combobox', { name: 'Built from' })).toBeNull()
      expect(within(advanced).getByLabelText('Workspace')).toBeInTheDocument()
      expect(within(advanced).getByLabelText('Edit default model')).toBeInTheDocument()
      // One disclosure, not a second one nested inside it, and no way "back".
      expect(screen.getAllByTestId('crewmate-create-advanced-toggle')).toHaveLength(1)
      expect(screen.queryByRole('button', { name: 'Back' })).toBeNull()
      expect(screen.getByRole('dialog')).toBe(region)
    })

    it('values set under Advanced settings survive folding and unfolding, and are sent', async () => {
      card()
      await screen.findByTestId('crewmate-create-form')
      typeName('Scout')
      fireEvent.click(toggle())
      fireEvent.change(screen.getByRole('textbox', { name: 'Goal' }), { target: { value: 'Watch PRs' } })
      fireEvent.click(toggle())
      await waitFor(() => expect(screen.queryByTestId('crewmate-create-advanced')).toBeNull())
      fireEvent.click(toggle())
      expect(screen.getByRole('textbox', { name: 'Goal' })).toHaveValue('Watch PRs')
      expect(screen.getByRole('textbox', { name: 'Name' })).toHaveValue('Scout')
      // Folded again: still sent.
      fireEvent.click(toggle())
      fireEvent.click(screen.getByTestId('crewmate-create-submit'))
      await waitFor(() => expect(api.createKirocrewAgent).toHaveBeenCalledTimes(1))
      expect(vi.mocked(api.createKirocrewAgent).mock.calls[0][0]).toMatchObject({
        name: 'Scout',
        kiro_agent: 'kirocrew',
        description: 'Watch PRs',
        first_greeting: true,
      })
      // No pick: the create still defaults the look to an icon (a shipped pose
      // over a palette colour) rather than falling back to the name's ghost.
      const foldedBody = vi.mocked(api.createKirocrewAgent).mock.calls[0][0] as { avatar: { kind: string; pose: string; bg: string } }
      expect(foldedBody.avatar).toMatchObject({ kind: 'icon', pose: seedIconPose('Scout') })
      expect(foldedBody.avatar.bg).toMatch(/^#[0-9a-f]{6}$/i)
    })

    it('Create from the folded card builds from kirocrew, follows the name\'s own look and asks for the first greeting', async () => {
      card()
      await screen.findByTestId('crewmate-create-form')
      typeName('Scout')
      fireEvent.click(screen.getByTestId('crewmate-create-submit'))
      await waitFor(() => expect(api.createKirocrewAgent).toHaveBeenCalledTimes(1))
      const body = vi.mocked(api.createKirocrewAgent).mock.calls[0][0] as Record<string, unknown>
      expect(body).toMatchObject({
        name: 'Scout',
        kiro_agent: 'kirocrew',
        workspace: '',
        description: '',
        first_greeting: true,
      })
      expect(body).not.toHaveProperty('model')
      // No pick: the create defaults the look to a name-seeded icon rather than
      // leaving the record faceless and falling back to the name's ghost.
      const defaulted = body as { avatar: { kind: string; pose: string; bg: string } }
      expect(defaulted.avatar).toMatchObject({ kind: 'icon', pose: seedIconPose('Scout') })
      expect(defaulted.avatar.bg).toMatch(/^#[0-9a-f]{6}$/i)
    })

    it('the pencil opens the icon-only avatar editor, and the picked icon is sent even after a rename', async () => {
      card()
      await screen.findByTestId('crewmate-create-form')
      typeName('Scout')
      const badge = screen.getByTestId('crewmate-create-look-edit')
      expect(screen.getByTestId('crewmate-create-look')).toContainElement(badge)
      fireEvent.click(screen.getByTestId('crewmate-create-look'))
      // Icon tier only: no tier strip, no reset link back to another tier.
      await screen.findByTestId('avatar-icon-pane')
      expect(screen.queryByTestId('avatar-builder-tabs')).toBeNull()
      expect(screen.queryByTestId('avatar-builder-reset')).toBeNull()
      const pose = POSE_IDS[POSE_IDS.length - 1]
      fireEvent.click(screen.getByTestId(`avatar-icon-pose-${pose}`))
      fireEvent.click(screen.getByTestId('avatar-builder-save'))
      await waitFor(() => expect(screen.queryByTestId('avatar-icon-pane')).toBeNull())
      // The pick is pinned: renaming the draft keeps it.
      typeName('Scribe')
      fireEvent.click(screen.getByTestId('crewmate-create-submit'))
      await waitFor(() => expect(api.createKirocrewAgent).toHaveBeenCalledTimes(1))
      const body = vi.mocked(api.createKirocrewAgent).mock.calls[0][0] as { name: string; avatar: { kind: string; pose: string; bg: string } }
      expect(body.name).toBe('Scribe')
      expect(body.avatar).toMatchObject({ kind: 'icon', pose })
      expect(body.avatar.bg).toMatch(/^#[0-9a-f]{6}$/i)
    })

    it('the name\'s own seeded pose is a pick like any other: clicking it marks it and Apply sends it', async () => {
      card()
      await screen.findByTestId('crewmate-create-form')
      typeName('Scout')
      fireEvent.click(screen.getByTestId('crewmate-create-look'))
      await screen.findByTestId('avatar-icon-pane')
      expect(screen.getByTestId('avatar-builder-save')).toBeDisabled()
      const pose = seedIconPose('Scout')
      fireEvent.click(screen.getByTestId(`avatar-icon-pose-${pose}`))
      expect(screen.getByTestId('avatar-builder-save')).not.toBeDisabled()
      fireEvent.click(screen.getByTestId('avatar-builder-save'))
      await waitFor(() => expect(screen.queryByTestId('avatar-icon-pane')).toBeNull())
      fireEvent.click(screen.getByTestId('crewmate-create-submit'))
      await waitFor(() => expect(api.createKirocrewAgent).toHaveBeenCalledTimes(1))
      expect(vi.mocked(api.createKirocrewAgent).mock.calls[0][0]).toMatchObject({ avatar: { kind: 'icon', pose } })
    })

    it('the original look comes back after a pick: the editor offers it and the create then defaults to a name-seeded icon', async () => {
      card()
      await screen.findByTestId('crewmate-create-form')
      typeName('Scout')
      fireEvent.click(screen.getByTestId('crewmate-create-look'))
      await screen.findByTestId('avatar-icon-pane')
      // Before any applied pick the card already wears that face: no link.
      expect(screen.queryByTestId('avatar-builder-use-original')).toBeNull()
      fireEvent.click(screen.getByTestId(`avatar-icon-pose-${POSE_IDS[POSE_IDS.length - 1]}`))
      fireEvent.click(screen.getByTestId('avatar-builder-save'))
      await waitFor(() => expect(screen.queryByTestId('avatar-icon-pane')).toBeNull())
      fireEvent.click(screen.getByTestId('crewmate-create-look'))
      await screen.findByTestId('avatar-icon-pane')
      fireEvent.click(screen.getByRole('button', { name: "Back to Scout's original look" }))
      await waitFor(() => expect(screen.queryByTestId('avatar-icon-pane')).toBeNull())
      fireEvent.click(screen.getByTestId('crewmate-create-submit'))
      await waitFor(() => expect(api.createKirocrewAgent).toHaveBeenCalledTimes(1))
      // Reverting to the original clears the explicit pick, so the create falls
      // to the same name-seeded icon default a never-opened editor produces.
      const reverted = vi.mocked(api.createKirocrewAgent).mock.calls[0][0] as { avatar: { kind: string; pose: string; bg: string } }
      expect(reverted.avatar).toMatchObject({ kind: 'icon', pose: seedIconPose('Scout') })
      expect(reverted.avatar.bg).toMatch(/^#[0-9a-f]{6}$/i)
    })

    it('the avatar tile and the Advanced toggle are the shared Btn, with its press feedback', async () => {
      card()
      await screen.findByTestId('crewmate-create-form')
      for (const id of ['crewmate-create-look', 'crewmate-create-advanced-toggle']) {
        expect(screen.getByTestId(id)).toHaveClass('active:scale-[0.97]')
      }
    })

    it('Apply waits for a pick, so an untouched editor never swaps the card\'s own face', async () => {
      card()
      await screen.findByTestId('crewmate-create-form')
      typeName('Scout')
      fireEvent.click(screen.getByTestId('crewmate-create-look'))
      await screen.findByTestId('avatar-icon-pane')
      expect(screen.getByTestId('avatar-builder-save')).toBeDisabled()
      // Untouched, the editor previews the seeded ICON (not the trait ghost):
      // the current-preview is the pose image and the custom colour is a hex.
      expect(screen.getByTestId('avatar-icon-preview-current')).toBeInTheDocument()
      expect((screen.getByTestId('avatar-icon-bg-custom') as HTMLInputElement).value).toMatch(/^#[0-9a-f]{6}$/i)
      fireEvent.click(screen.getByTestId(`avatar-icon-pose-${POSE_IDS.find((p) => p !== seedIconPose('Scout'))}`))
      expect(screen.getByTestId('avatar-builder-save')).toBeEnabled()
      expect(screen.getByTestId('avatar-icon-preview')).toBeInTheDocument()
    })

    it('an open avatar editor counts as a draft, so leaving asks even before Apply', async () => {
      const onDraftStateChange = vi.fn()
      card({ onDraftStateChange })
      await screen.findByTestId('crewmate-create-form')
      expect(onDraftStateChange).toHaveBeenLastCalledWith({ edited: false, busy: false })
      fireEvent.click(screen.getByTestId('crewmate-create-look'))
      await screen.findByTestId('avatar-icon-pane')
      expect(onDraftStateChange).toHaveBeenLastCalledWith({ edited: true, busy: false })
    })

    it('cancelling the avatar editor leaves no pick, so the create defaults to a name-seeded icon', async () => {
      card()
      await screen.findByTestId('crewmate-create-form')
      typeName('Scout')
      fireEvent.click(screen.getByTestId('crewmate-create-look'))
      await screen.findByTestId('avatar-icon-pane')
      fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
      await waitFor(() => expect(screen.queryByTestId('avatar-icon-pane')).toBeNull())
      fireEvent.click(screen.getByTestId('crewmate-create-submit'))
      await waitFor(() => expect(api.createKirocrewAgent).toHaveBeenCalledTimes(1))
      const cancelled = vi.mocked(api.createKirocrewAgent).mock.calls[0][0] as { avatar: { kind: string; pose: string; bg: string } }
      expect(cancelled.avatar).toMatchObject({ kind: 'icon', pose: seedIconPose('Scout') })
      expect(cancelled.avatar.bg).toMatch(/^#[0-9a-f]{6}$/i)
    })

    it('the edit badge shows the shared tooltip on hover, and the tile keeps its name', async () => {
      card()
      await screen.findByTestId('crewmate-create-form')
      const tile = screen.getByTestId('crewmate-create-look')
      expect(tile).toHaveAccessibleName('Edit avatar')
      fireEvent.mouseEnter(screen.getByTestId('crewmate-create-look-edit'))
      expect(await screen.findByRole('tooltip')).toHaveTextContent('Edit avatar')
      fireEvent.mouseLeave(screen.getByTestId('crewmate-create-look-edit'))
      await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull())
    })

    it('startExpanded opens with Advanced settings already unfolded, on every open', async () => {
      const { rerender } = card({ startExpanded: true })
      await screen.findByRole('textbox', { name: 'Goal' })
      expect(toggle()).toHaveAttribute('aria-expanded', 'true')
      fireEvent.click(toggle())
      rerender(<NewCrewmateDialog open={false} firstGreeting startExpanded {...props} />)
      rerender(<NewCrewmateDialog open firstGreeting startExpanded {...props} />)
      expect(await screen.findByRole('textbox', { name: 'Goal' })).toBeInTheDocument()
    })

    it('reads top to bottom: look, Name label, name, the Advanced settings toggle, then the one Create in the footer', async () => {
      card()
      const region = await screen.findByRole('dialog')
      // Document order, read off one walk of the card.
      const all = Array.from(region.querySelectorAll('*'))
      const at = (el: Element) => all.indexOf(el)
      const order = [
        screen.getByTestId('crewmate-create-look'),
        screen.getByTestId('crewmate-create-name-label'),
        screen.getByRole('textbox', { name: 'Name' }),
        screen.getByTestId('crewmate-create-secondary'),
        screen.getByTestId('crewmate-create-submit'),
      ]
      for (const el of order) expect(at(el)).toBeGreaterThan(-1)
      for (let i = 1; i < order.length; i++) expect(at(order[i])).toBeGreaterThan(at(order[i - 1]))
      expect(screen.queryByTestId('crewmate-create-quick-hint')).toBeNull()
      expect(within(region).getAllByRole('button').at(-1)).toBe(screen.getByTestId('crewmate-create-submit'))
      expect(screen.getByTestId('crewmate-create-submit')).toHaveClass('w-full')
    })

    it.each([false, true])('renders exactly one Create, in the sticky footer (advanced unfolded: %s)', async (unfold) => {
      card()
      const region = await screen.findByRole('dialog')
      if (unfold) {
        fireEvent.click(toggle())
        await screen.findByTestId('crewmate-create-advanced')
      }
      const creates = within(region).getAllByRole('button', { name: 'Create bot' })
      expect(creates).toHaveLength(1)
      const footer = screen.getByTestId('crewmate-create-footer')
      expect(footer).toContainElement(creates[0])
      expect(footer).toHaveClass('sticky', 'bg-card')
      // The footer is the form's last child, outside the folding region, so
      // it is the same button whether Advanced settings is open or not.
      expect(screen.queryByTestId('crewmate-create-advanced')?.contains(footer) ?? false).toBe(false)
      expect(footer.closest('form')?.getAttribute('data-testid')).toBe('crewmate-create-form')
    })

    it('the secondary line under Create holds only the centred Advanced settings toggle, chevron before its label', async () => {
      card()
      const line = await screen.findByTestId('crewmate-create-secondary')
      expect(line).toHaveClass('justify-center')
      expect(within(line).getAllByRole('button')).toEqual([toggle()])
      expect(within(line).queryByRole('button', { name: 'Cancel' })).toBeNull()
      expect(toggle().firstElementChild).toBe(screen.getByTestId('crewmate-create-advanced-chevron'))
      expect(toggle().lastElementChild).toHaveTextContent('Advanced settings')
    })

    it('the modal door keeps only the modal\'s own X: no Cancel in the form', async () => {
      renderWithProviders(<NewCrewmateDialog open firstGreeting {...props} />)
      const dialog = await screen.findByRole('dialog')
      expect(within(dialog).getByRole('button', { name: 'Close' })).toBeInTheDocument()
      expect(within(dialog).queryByRole('button', { name: 'Cancel' })).toBeNull()
      expect(screen.queryByTestId('crewmate-create-close')).toBeNull()
    })

    it('every control is a 44px touch target on a phone', async () => {
      card()
      await screen.findByTestId('crewmate-create-form')
      for (const el of [toggle(), screen.getByTestId('crewmate-create-submit')]) {
        expect(el).toHaveClass('min-h-11')
      }
    })

    it.each([false, true])('Enter in the Name field submits through the footer Create (advanced unfolded: %s)', async (unfold) => {
      vi.mocked(api.createKirocrewAgent).mockImplementationOnce(() => new Promise(() => {}))
      const user = userEvent.setup()
      card()
      await screen.findByTestId('crewmate-create-form')
      if (unfold) fireEvent.click(toggle())
      await user.type(screen.getByRole('textbox', { name: 'Name' }), 'Scout{Enter}')
      await waitFor(() => expect(api.createKirocrewAgent).toHaveBeenCalledTimes(1))
      expect(vi.mocked(api.createKirocrewAgent).mock.calls[0][0]).toMatchObject({ name: 'Scout' })
    })

    it('Advanced settings unfolds directly under its toggle, above the footer Create', async () => {
      card()
      const region = await screen.findByRole('dialog')
      fireEvent.click(toggle())
      const advanced = screen.getByTestId('crewmate-create-advanced')
      const all = Array.from(region.querySelectorAll('*'))
      const at = (el: Element) => all.indexOf(el)
      expect(advanced.previousElementSibling).toBe(screen.getByTestId('crewmate-create-secondary'))
      expect(at(screen.getByTestId('crewmate-create-submit'))).toBeGreaterThan(at(advanced))
      expect(advanced).not.toContainElement(screen.getByTestId('crewmate-create-submit'))
    })

    it('the footer Create submits once per press, and is locked while the create is in flight', async () => {
      vi.mocked(api.createKirocrewAgent).mockImplementationOnce(() => new Promise(() => {}))
      card()
      await screen.findByTestId('crewmate-create-form')
      typeName('Scout')
      fireEvent.click(toggle())
      fireEvent.click(screen.getByTestId('crewmate-create-submit'))
      await waitFor(() => expect(api.createKirocrewAgent).toHaveBeenCalledTimes(1))
      expect(vi.mocked(api.createKirocrewAgent).mock.calls[0][0]).toMatchObject({ name: 'Scout', kiro_agent: 'kirocrew' })
      // Held, not `disabled`: the button a reader pressed keeps focus while the
      // POST is out (a native disable would blur it to <body>), and a second
      // press is refused by the form's busy guard, not by the browser.
      await waitFor(() => expect(screen.getByTestId('crewmate-create-submit')).toHaveAttribute('aria-disabled', 'true'))
      expect(screen.getByTestId('crewmate-create-submit')).not.toBeDisabled()
      fireEvent.click(screen.getByTestId('crewmate-create-submit'))
      expect(api.createKirocrewAgent).toHaveBeenCalledTimes(1)
    })

    it('the toggle, the look and Create are locked with the form while a create is in flight', async () => {
      vi.mocked(api.createKirocrewAgent).mockImplementationOnce(() => new Promise(() => {}))
      card()
      const dialog = await screen.findByRole('dialog')
      typeName('Scout')
      fireEvent.click(screen.getByTestId('crewmate-create-submit'))
      // The toggle and the look cannot be the control a create started from, so
      // they keep the native lock. Create is HELD with aria-disabled instead:
      // the pressed control stays focusable rather than blurring to <body>.
      await waitFor(() => expect(toggle()).toBeDisabled())
      expect(screen.getByTestId('crewmate-create-look')).toBeDisabled()
      expect(screen.getByTestId('crewmate-create-submit')).toHaveAttribute('aria-disabled', 'true')
      expect(screen.getByTestId('crewmate-create-submit')).not.toBeDisabled()
      // The one way out — the modal's own X — is locked too, so an in-flight
      // create cannot be abandoned mid-POST.
      expect(within(dialog).getByRole('button', { name: 'Close' })).toBeDisabled()
    })
  })

  it('a typed draft asks before leaving and before unload; a clean form does not', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    renderWithProviders(
      <NavigationLeaveGuardProvider>
        <Probe />
        <NewCrewmateDialog open {...props} />
      </NavigationLeaveGuardProvider>,
    )
    await screen.findByTestId('crewmate-create-form')
    expect(mayLeave()).toBe(true)
    expect(unloadPrevented()).toBe(false)
    typeName('Scout')
    expect(unloadPrevented()).toBe(true)
    expect(mayLeave()).toBe(false)
    expect(confirm).toHaveBeenCalledTimes(1)
  })

  describe('starting from kept memory', () => {
    const kept = { stores: [{ name: 'member-reviewer-abc', former_owner: 'Reviewer' }] }
    beforeEach(() => { vi.mocked(api.memoryOwnerlessStores).mockResolvedValue(kept) })
    const pick = async (label: string) => {
      const select = await screen.findByRole('combobox', { name: 'Memory' })
      fireEvent.click(select)
      fireEvent.click(await screen.findByRole('option', { name: label }))
    }

    it('offers nothing extra when no memory was kept', async () => {
      vi.mocked(api.memoryOwnerlessStores).mockResolvedValue({ stores: [] })
      renderWithProviders(<NewCrewmateDialog open startExpanded {...props} />)
      await screen.findByTestId('crewmate-create-form')
      await waitFor(() => expect(api.memoryOwnerlessStores).toHaveBeenCalled())
      expect(screen.queryByRole('combobox', { name: 'Memory' })).toBeNull()
    })

    it('says the kept-memory list failed to load instead of offering nothing', async () => {
      vi.mocked(api.memoryOwnerlessStores).mockRejectedValue(new Error('boom'))
      renderWithProviders(<NewCrewmateDialog open startExpanded {...props} />)
      expect(await screen.findByTestId('crewmate-create-options-error')).toHaveTextContent(
        "Couldn't load the Memory choices",
      )
      expect(screen.queryByRole('combobox', { name: 'Memory' })).toBeNull()
    })

    it('a non-owner refused the owner-only list gets no notice, as when nothing is kept', async () => {
      vi.mocked(api.memoryOwnerlessStores).mockRejectedValue(
        new ApiError(403, 'only the Crew owner can do that', JSON.stringify({ code: 'owner_only' })),
      )
      const { queryClient, rerender } = renderWithProviders(<NewCrewmateDialog open startExpanded {...props} />)
      await waitFor(() => expect(queryClient.getQueryState(['memory-ownerless-stores'])?.status).toBe('error'))
      rerender(<NewCrewmateDialog open startExpanded {...props} />)
      expect(screen.queryByTestId('crewmate-create-options-error')).toBeNull()
      expect(screen.queryByRole('combobox', { name: 'Memory' })).toBeNull()
    })

    it('defaults to an empty memory and sends no adopt', async () => {
      renderWithProviders(<NewCrewmateDialog open startExpanded {...props} />)
      const select = await screen.findByRole('combobox', { name: 'Memory' })
      expect(select.textContent?.trim()).toBe('Start with an empty memory')
      expect(fieldHint(select)).toHaveTextContent('Only one bot can take over each kept memory.')
      typeName('Scout')
      fireEvent.click(screen.getByTestId('crewmate-create-submit'))
      await waitFor(() => expect(api.createKirocrewAgent).toHaveBeenCalledTimes(1))
      expect(vi.mocked(api.createKirocrewAgent).mock.calls[0][0]).not.toHaveProperty('adopt_memory_store')
    })

    it('sends the picked kept store as adopt_memory_store', async () => {
      renderWithProviders(<NewCrewmateDialog open startExpanded {...props} />)
      await pick('Memory of Reviewer (deleted bot)')
      typeName('Scout')
      fireEvent.click(screen.getByTestId('crewmate-create-submit'))
      await waitFor(() => expect(api.createKirocrewAgent).toHaveBeenCalledTimes(1))
      expect(vi.mocked(api.createKirocrewAgent).mock.calls[0][0]).toMatchObject({
        name: 'Scout', adopt_memory_store: 'member-reviewer-abc',
      })
    })

    it('says so when the kept memory was taken meanwhile, and re-reads the list', async () => {
      vi.mocked(api.createKirocrewAgent).mockRejectedValueOnce(
        new ApiError(409, 'conflict', JSON.stringify({ code: 'adopt_memory_unavailable' })),
      )
      renderWithProviders(<NewCrewmateDialog open startExpanded {...props} />)
      await pick('Memory of Reviewer (deleted bot)')
      typeName('Scout')
      const reads = vi.mocked(api.memoryOwnerlessStores).mock.calls.length
      fireEvent.click(screen.getByTestId('crewmate-create-submit'))
      expect(await screen.findByTestId('crewmate-create-error')).toHaveTextContent(
        'That memory can no longer be used. Pick another, or start with an empty memory.',
      )
      await waitFor(() => expect(vi.mocked(api.memoryOwnerlessStores).mock.calls.length).toBeGreaterThan(reads))
      // The pick is put back where the user can see it, not kept as a stale value
      // a retry would quietly drop.
      expect(screen.getByRole('combobox', { name: 'Memory' }).textContent?.trim()).toBe('Start with an empty memory')
    })

    it.each(['member_memory_unavailable', 'member_thread_busy'])(
      'keeps the pick when the create fails for a reason other than the store (%s)',
      async (code) => {
        vi.mocked(api.createKirocrewAgent).mockRejectedValueOnce(
          new ApiError(409, 'conflict', JSON.stringify({ code })),
        )
        renderWithProviders(<NewCrewmateDialog open startExpanded {...props} />)
        await pick('Memory of Reviewer (deleted bot)')
        typeName('Scout')
        fireEvent.click(screen.getByTestId('crewmate-create-submit'))
        const error = await screen.findByTestId('crewmate-create-error')
        expect(error).not.toHaveTextContent('That memory can no longer be used')
        expect(screen.getByRole('combobox', { name: 'Memory' }).textContent?.trim()).toBe(
          'Memory of Reviewer (deleted bot)',
        )
      },
    )
  })
})

describe('NewCrewmateDialog opened from a proposal', () => {
  beforeEach(() => {
    props.onClose = vi.fn()
    props.onCreated = vi.fn()
    vi.mocked(api.createKirocrewAgent).mockClear()
  })
  afterEach(() => { vi.restoreAllMocks() })
  const goalField = () => screen.queryByRole('textbox', { name: 'Goal' }) as HTMLTextAreaElement | null

  it('fills the name, and the goal with Advanced settings open so the goal is in view', async () => {
    renderWithProviders(<NewCrewmateDialog open initialDraft={{ name: 'Scout', goal: 'Watch CI' }} {...props} />)
    await screen.findByTestId('crewmate-create-form')
    expect(screen.getByRole('textbox', { name: 'Name' })).toHaveValue('Scout')
    expect(screen.getByTestId('crewmate-create-advanced-toggle')).toHaveAttribute('aria-expanded', 'true')
    expect(goalField()).toHaveValue('Watch CI')
    fireEvent.click(screen.getByTestId('crewmate-create-submit'))
    await waitFor(() => expect(api.createKirocrewAgent).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.createKirocrewAgent).mock.calls[0][0]).toMatchObject({ name: 'Scout', description: 'Watch CI' })
  })

  it('a proposal with no goal keeps Advanced settings folded', async () => {
    renderWithProviders(<NewCrewmateDialog open initialDraft={{ name: 'Scout', goal: '  ' }} {...props} />)
    await screen.findByTestId('crewmate-create-form')
    expect(screen.getByRole('textbox', { name: 'Name' })).toHaveValue('Scout')
    expect(screen.getByTestId('crewmate-create-advanced-toggle')).toHaveAttribute('aria-expanded', 'false')
  })

  it('an untouched proposal leaves without asking and reports itself unedited; an edit is the user\'s draft', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    const states: { edited: boolean; busy: boolean }[] = []
    renderWithProviders(
      <NavigationLeaveGuardProvider>
        <Probe />
        <NewCrewmateDialog open initialDraft={{ name: 'Scout', goal: 'Watch CI' }} onDraftStateChange={(st) => states.push(st)} {...props} />
      </NavigationLeaveGuardProvider>,
    )
    await screen.findByTestId('crewmate-create-form')
    expect(mayLeave()).toBe(true)
    expect(unloadPrevented()).toBe(false)
    expect(states.at(-1)).toEqual({ edited: false, busy: false })
    fireEvent.change(goalField()!, { target: { value: 'Watch CI and the release' } })
    await waitFor(() => expect(states.at(-1)).toEqual({ edited: true, busy: false }))
    expect(unloadPrevented()).toBe(true)
    expect(mayLeave()).toBe(false)
    expect(confirm).toHaveBeenCalledTimes(1)
  })

  it('an untouched proposal whose New workspace form holds input reports itself edited, and unedited once that form is closed', async () => {
    const states: { edited: boolean; busy: boolean }[] = []
    renderWithProviders(
      <NewCrewmateDialog open initialDraft={{ name: 'Scout', goal: 'Watch CI' }} onDraftStateChange={(st) => states.push(st)} {...props} />,
    )
    await screen.findByTestId('crewmate-create-form')
    const workspace = await screen.findByRole('combobox', { name: 'Workspace' })
    fireEvent.keyDown(workspace, { key: 'ArrowDown' })
    fireEvent.click(await screen.findByRole('option', { name: '+ New workspace…' }))
    const wsName = await screen.findByPlaceholderText('e.g. oncall')
    expect(states.at(-1)).toEqual({ edited: false, busy: false })
    // The card's own fields are as proposed; the typed workspace name is the user's.
    fireEvent.change(wsName, { target: { value: 'staging' } })
    await waitFor(() => expect(states.at(-1)).toEqual({ edited: true, busy: false }))
    const cancels = screen.getAllByRole('button', { name: 'Cancel' })
    fireEvent.click(cancels[cancels.length - 1])
    await waitFor(() => expect(screen.queryByPlaceholderText('e.g. oncall')).toBeNull())
    await waitFor(() => expect(states.at(-1)).toEqual({ edited: false, busy: false }))
  })

  it('a new proposal object re-fills an open card', async () => {
    const { rerender } = renderWithProviders(<NewCrewmateDialog open initialDraft={{ name: 'Scout', goal: '' }} {...props} />)
    await screen.findByTestId('crewmate-create-form')
    typeName('Edited')
    rerender(<NewCrewmateDialog open initialDraft={{ name: 'Radar', goal: 'Triage issues' }} {...props} />)
    await waitFor(() => expect(screen.getByRole('textbox', { name: 'Name' })).toHaveValue('Radar'))
    expect(goalField()).toHaveValue('Triage issues')
  })

  it('only the guided door carries the guide anchor on its Create', async () => {
    const { unmount } = renderWithProviders(<NewCrewmateDialog open {...props} />)
    await screen.findByTestId('crewmate-create-form')
    expect(screen.getByTestId('crewmate-create-submit')).not.toHaveAttribute('data-guide-anchor')
    unmount()
    renderWithProviders(<NewCrewmateDialog open guided {...props} />)
    await screen.findByTestId('crewmate-create-form')
    expect(screen.getByTestId('crewmate-create-submit')).toHaveAttribute('data-guide-anchor', 'crewmate.create')
    expect(document.querySelectorAll('[data-guide-anchor]')).toHaveLength(1)
  })
})
