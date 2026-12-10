/**
 * Settings ▸ Slack ▸ Slack Code: the agent-sessions and code-channels switches
 * and the code-channel defaults. The "Update your Slack app" panel is in
 * `SettingsSlackCodePanel.manifestUpdate.test.tsx`; the fixtures both use are
 * in `slackCodePanelFixtures.tsx`.
 *
 * Seams: the Slack config/manifest/status calls and the folder and agent lists
 * are spied on the real `api` object; the global fetch stub answers the schema
 * read the restart badges make.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, screen, fireEvent, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import { renderWithProviders } from './helpers'
import { api, type SlackConfigData } from '../api/client'
import { SlackPanel } from '../pages/settings/SlackPanel'
import { slackCodePayload, slackCodeDraftFrom } from '../pages/settings/SlackCodePanel'
import { conductorModeFromEarlierKey } from '../pages/settings/slackCodeDraft'
import { markModelsDegraded } from '../providers/modelListHealth'
import { turnOffCrewModeAsLts } from './crewModeOff'
import { CHAINED, FOLDERS, MCP_SETTINGS, config, editCommand, hydrated, saveBtn, seed, status } from './slackCodePanelFixtures'

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: true,
    json: async () => ({ entries: [
      { path: 'slack.code_channels', type: 'boolean', requiresRestart: true },
    ] }),
  })) as unknown as typeof fetch)
})
afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('Slack Code payload', () => {
  it('sends only what changed, so an unrelated save never re-validates a default', () => {
    const saved = slackCodeDraftFrom(config({ code_channel_defaults: { folder: 'aaaaaaaaaaaa', agent: null, model: 'gone-model', reasoning_effort: null } }))
    expect(slackCodePayload(saved, saved)).toEqual({})
    expect(slackCodePayload({ ...saved, effort: 'high' }, saved)).toEqual({ code_channel_defaults: { reasoning_effort: 'high' } })
    // The pickers only: a switch saves when it is flipped, never with them.
    expect(slackCodePayload({ ...saved, folder: '', dispatch: true, conductorMode: true, switches: { agent_sessions: false, code_channels: true, slack_mcp: false } }, saved)).toEqual({
      code_channel_defaults: { folder: null },
    })
  })

  it('stores the inherit model as unset', () => {
    const saved = slackCodeDraftFrom(config({ code_channel_defaults: { folder: null, agent: null, model: 'claude-x', reasoning_effort: null } }))
    expect(slackCodePayload({ ...saved, model: 'auto' }, saved)).toEqual({ code_channel_defaults: { model: null } })
  })

  it('reads the switch as on only when slack.conductor_mode itself is on', () => {
    const earlierKeyOnly = config({
      conductor_mode: null,
      code_channel_defaults: { folder: null, agent: null, model: null, reasoning_effort: null, conductor_mode: true },
    })
    // The earlier code-channel key alone: a new thread gets no Conductor, so the switch is off.
    expect(slackCodeDraftFrom(earlierKeyOnly).conductorMode).toBe(false)
    expect(conductorModeFromEarlierKey(earlierKeyOnly)).toBe(true)
    // A chosen switch decides, on or off, and the earlier key no longer counts.
    const chosenOff = config({ ...earlierKeyOnly, conductor_mode: false })
    expect(slackCodeDraftFrom(chosenOff).conductorMode).toBe(false)
    expect(conductorModeFromEarlierKey(chosenOff)).toBe(false)
    const chosenOn = config({ ...earlierKeyOnly, conductor_mode: true })
    expect(slackCodeDraftFrom(chosenOn).conductorMode).toBe(true)
    expect(conductorModeFromEarlierKey(chosenOn)).toBe(false)
  })

  it('reads an unset or unknown approval mode as Ask and stores Ask as unset', () => {
    expect(slackCodeDraftFrom(config()).approval).toBe('ask')
    expect(slackCodeDraftFrom(config({ code_channel_defaults: { folder: null, agent: null, model: null, reasoning_effort: null, approval_mode: 'yolo' } })).approval).toBe('ask')
    const saved = slackCodeDraftFrom(config({ code_channel_defaults: { folder: null, agent: null, model: null, reasoning_effort: null, approval_mode: 'trust_reads' } }))
    expect(saved.approval).toBe('trust_reads')
    expect(slackCodePayload(saved, saved)).toEqual({})
    expect(slackCodePayload({ ...saved, approval: 'trust' }, saved)).toEqual({ code_channel_defaults: { approval_mode: 'trust' } })
    expect(slackCodePayload({ ...saved, approval: 'ask' }, saved)).toEqual({ code_channel_defaults: { approval_mode: null } })
  })
})

describe('Agent sessions switch', () => {
  it('flips on without a confirmation and its note says only what the switch changes', async () => {
    const { save } = seed()
    await hydrated()
    const note = screen.getByTestId('slack-agent-sessions-note')
    // The one name the steps and buttons use, "app manifest", glossed in plain words.
    expect(note).toHaveTextContent('Turning this on changes nothing in Slack yet. It only adds to the app manifest, the setup text you copy into Slack in the steps below.')
    // The permanence warning lives at the update steps alone: neither the switch
    // nor its note says "permanent", and the intro never calls this undoable.
    expect(note).not.toHaveTextContent(/permanent|safe/i)
    expect(screen.getByTestId('slack-code-switches')).not.toHaveTextContent(/permanent/i)
    expect(screen.getByTestId('slack-code-section')).not.toHaveTextContent('You can turn it off')
    expect(note.className).toContain('text-muted')

    fireEvent.click(screen.getByRole('switch', { name: 'Agent sessions' }))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByRole('switch', { name: 'Agent sessions' })).toBeChecked()
    // The switch does not repeat the permanence warning in a box of its own.
    expect(screen.queryAllByText(/Chat and History tabs/)).toHaveLength(0)

    // The flip is the save: only its own key goes.
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ agent_sessions: true })
  })

  it('turns off without asking', async () => {
    const { save } = seed({ agent_sessions: true })
    await hydrated()
    const toggle = screen.getByRole('switch', { name: 'Agent sessions' })
    await waitFor(() => expect(toggle).toBeChecked())
    fireEvent.click(toggle)
    expect(screen.queryByRole('dialog')).toBeNull()
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ agent_sessions: false })
  })

  it('puts the permanent-step warning at the manifest update steps', async () => {
    seed({ agent_sessions: true }, status({ status: 'needs_update', missing_scopes: ['assistant:write'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    const warning = within(panel).getByTestId('slack-manifest-agent-sessions-warning')
    expect(warning).toHaveTextContent("Agent sessions: saving this manifest in Slack can't be undone.")
    // What moves, what keeps working, and what the user gets for it.
    expect(warning).toHaveTextContent("from its separate Chat and History tabs into the app's Messages tab")
    expect(warning).toHaveTextContent('a live status and a Stop button')
    expect(warning).toHaveTextContent('DMs and channel threads keep working')
    expect(warning).toHaveTextContent('turning Agent sessions off here does not switch the app back')
    expect(warning.className).toContain('border-warn/40')
    const steps = within(panel).getByRole('list')
    expect(warning.compareDocumentPosition(steps) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    const keeps = within(panel).getAllByTestId('slack-manifest-keeps-working')
    expect(keeps).toHaveLength(1)
    expect(keeps[0]).toHaveTextContent('Slack keeps working as before until you update.')
    expect(warning).toContainElement(keeps[0])
  })

  it('shows no agent-sessions warning at the steps when only code channels need the update', async () => {
    seed({ code_channels: true }, status({ status: 'needs_update', missing_scopes: ['code_channels:manage'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(within(panel).queryByTestId('slack-manifest-agent-sessions-warning')).toBeNull()
    expect(within(panel).getByTestId('slack-manifest-keeps-working')).toBeInTheDocument()
  })
})

describe('Code channels card', () => {
  it('labels the switch a preview and says the switch can be undone', async () => {
    seed()
    await hydrated()
    const section = await screen.findByTestId('slack-code-section', {}, CHAINED)
    const note = within(section).getByTestId('slack-code-preview-note')
    expect(note).toHaveTextContent('Preview')
    // One message for the row: what on and off do, all in the switch's own
    // description, with no promise of a later release: the runtime is live.
    // What turning it on lets the app do, in plain words, before the count.
    // The channel's context bar and diff tab are named with it.
    expect(section).toHaveTextContent(/On: lets the agent open a Slack channel for each coding task, with a context bar and a diff tab, invite you to it, and post and pin messages and keep notes there under its own name\. Your Slack app gets 6 permissions for this\./)
    expect(section).not.toHaveTextContent(/adds 6 permissions/)
    expect(section).not.toHaveTextContent('later release')
    expect(section).toHaveTextContent('Off: nothing changes, and you can remove the permissions in Slack later.')
    expect(screen.getByTitle(/You can turn code channels off and remove their permissions later\./)).toBeInTheDocument()
    expect(section).not.toHaveTextContent("changes your Slack app's manifest")
  })

  it('names every fallback Inherited in the pickers and the preview', async () => {
    seed({ code_channels: true }, status(), [])
    const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    expect(within(card).getByLabelText('Default agent')).toHaveTextContent('Inherited')
    const preview = screen.getByTestId('slack-code-preview')
    expect(preview).toHaveTextContent('Inherited')
    // The Model row names its source like the rows above it.
    expect(preview).toHaveTextContent(/Model\s*Inherited\s*From the agent/)
    for (const old of ["Use the folder's agent", 'Folder default', "The agent's own model"]) {
      expect(card).not.toHaveTextContent(old)
    }
  })

  it('says a model picked here is set here', async () => {
    seed({ code_channels: true, code_channel_defaults: { folder: null, agent: null, model: 'example-model', reasoning_effort: null } }, status(), [])
    const preview = await screen.findByTestId('slack-code-preview', {}, CHAINED)
    expect(preview).toHaveTextContent(/Model\s*example-model\s*Set here/)
    expect(preview).not.toHaveTextContent('From the agent')
  })

  it('with two top-level Code channels folders, uses neither and creates none', async () => {
    seed({ code_channels: true }, status(), [
      ...FOLDERS,
      { id: 'cccccccccccc', name: 'Code channels', order: 2, default_agent: 'builder' },
      { id: 'dddddddddddd', name: 'code channels', order: 3 },
    ])
    const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    await waitFor(() => expect(within(card).getByLabelText('Default folder')).toHaveTextContent('two folders have this name'))
    expect(card).toHaveTextContent('Two top-level folders are named Code channels')
    const preview = screen.getByTestId('slack-code-preview')
    expect(preview).toHaveTextContent('Unfiled')
    expect(preview).not.toHaveTextContent('created on first use')
    expect(preview).not.toHaveTextContent('kirocrew-conductor')
  })

  it('with no first enable read, turning Code channels on sends the off it shows and says what turning it on does', async () => {
    // Also the stale-card case: the GET read no first enable (a value stored, or
    // config.json unreadable then), so the server must not decide helpers on
    // from files the card never showed.
    const { save } = seed()
    await hydrated()
    expect(screen.queryByTestId('slack-code-dispatch')).toBeNull()
    fireEvent.click(screen.getByRole('switch', { name: 'Code channels' }))
    const sub = await screen.findByTestId('slack-code-dispatch')
    expect(within(sub).getByRole('switch', { name: 'Let code channels start helper agents' })).not.toBeChecked()
    // The help text says what turning it on does; no separate Off box repeats the switch.
    expect(sub).toHaveTextContent("Helpers work in the code channel's folder and ask you before changing files")
    expect(sub).toHaveTextContent('unless that channel is set to approve automatically (Trust).')
    expect(sub).not.toHaveTextContent('conductor')
    expect(screen.queryByTestId('slack-code-dispatch-off')).toBeNull()
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ code_channels: true, code_channel_dispatch: false })
  })

  it('turning Code channels on while config.local.json owns helper agents sends no helper value', async () => {
    const { save } = seed({ code_channel_dispatch_overlay: true, code_channel_dispatch_overlay_state: 'unreadable' })
    await hydrated()
    fireEvent.click(screen.getByRole('switch', { name: 'Code channels' }))
    await screen.findByTestId('slack-code-dispatch')
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ code_channels: true })
  })

  it('a first enable of Code channels turns helper agents on with it', async () => {
    const { save } = seed({ code_channel_dispatch_on_enable: true })
    await hydrated()
    fireEvent.click(screen.getByRole('switch', { name: 'Code channels' }))
    const sub = await screen.findByTestId('slack-code-dispatch')
    expect(within(sub).getByRole('switch', { name: 'Let code channels start helper agents' })).toBeChecked()
    expect(sub).toHaveTextContent('On by default when you first turn on Code channels.')
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ code_channels: true, code_channel_dispatch: true })
  })

  it('helper agents turned off after a first enable are stored as an explicit off', async () => {
    const { save } = seed({ code_channel_dispatch_on_enable: true })
    await hydrated()
    fireEvent.click(screen.getByRole('switch', { name: 'Code channels' }))
    const toggle = await screen.findByRole('switch', { name: 'Let code channels start helper agents' })
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    fireEvent.click(toggle)
    expect(toggle).not.toBeChecked()
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(save.mock.calls[1][0]).toEqual({ code_channel_dispatch: false })
  })

  it('turning Code channels off after the flip that enabled them leaves helper agents as saved', async () => {
    const { save } = seed({ code_channel_dispatch_on_enable: true })
    await hydrated()
    const cc = screen.getByRole('switch', { name: 'Code channels' })
    fireEvent.click(cc)
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ code_channels: true, code_channel_dispatch: true })
    await screen.findByTestId('slack-code-dispatch')
    fireEvent.click(cc)
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(save.mock.calls[1][0]).toEqual({ code_channels: false })
  })

  it('a helper-agents lock read after a save keeps the next enabling flip from sending them', async () => {
    const { save } = seed()
    await hydrated()
    // config.local.json starts setting helper agents while the panel is open;
    // the save's refetch is the first read that says so (and, as the pill
    // shows, the read the form takes in that render's effect).
    vi.mocked(api.getSlackConfig).mockResolvedValue(config({
      connected: false, code_channel_dispatch_overlay: true, code_channel_dispatch_overlay_state: 'pinned',
    }))
    fireEvent.click(screen.getByRole('switch', { name: 'Show thinking' }))
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    await screen.findByText('Not connected', undefined, CHAINED)
    fireEvent.click(screen.getByRole('switch', { name: 'Code channels' }))
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(save.mock.calls[1][0]).toEqual({ code_channels: true })
  })

  it('a flip of another switch sends only that switch, never one saved before', async () => {
    const { save } = seed()
    await hydrated()
    fireEvent.click(screen.getByRole('switch', { name: 'Code channels' }))
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ code_channels: true, code_channel_dispatch: false })
    fireEvent.click(screen.getByRole('switch', { name: 'Show thinking' }))
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(save.mock.calls[1][0]).toEqual({ show_thinking: false })
  })

  it('saves the dispatch sub-toggle on its own and drops the off note', async () => {
    const { save } = seed({ code_channels: true })
    await hydrated()
    const toggle = await screen.findByRole('switch', { name: 'Let code channels start helper agents' })
    fireEvent.click(toggle)
    expect(toggle).toBeChecked()
    expect(screen.queryByTestId('slack-code-dispatch-off')).toBeNull()
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ code_channel_dispatch: true })
  })

  it('reads a saved opt-in back as on', async () => {
    seed({ code_channels: true, code_channel_dispatch: true })
    await hydrated()
    await waitFor(() => expect(screen.getByRole('switch', { name: 'Let code channels start helper agents' })).toBeChecked())
    expect(screen.queryByTestId('slack-code-dispatch-off')).toBeNull()
  })

  it('disables the sub-toggle and says why when config.local.json sets it', async () => {
    seed({ code_channels: true, code_channel_dispatch: true, code_channel_dispatch_overlay: true, code_channel_dispatch_overlay_state: 'pinned', code_channel_dispatch_overlay_path: '~/.kiro/crew/config.local.json' })
    await hydrated()
    await waitFor(() => expect(screen.getByRole('switch', { name: 'Let code channels start helper agents' })).toHaveAttribute('aria-disabled', 'true'))
    expect(screen.getByTestId('slack-code-dispatch-overlay')).toHaveTextContent(/^On, set in ~\/\.kiro\/crew\/config\.local\.json, which overrides/)
    expect(screen.getByTestId('slack-code-dispatch-overlay')).toHaveAttribute('data-state', 'pinned')
  })
  it('shows only the overlay note when config.local.json pins dispatch off', async () => {
    seed({ code_channels: true, code_channel_dispatch: false, code_channel_dispatch_overlay: true })
    await hydrated()
    await waitFor(() => expect(screen.getByTestId('slack-code-dispatch-overlay')).toBeInTheDocument())
    expect(screen.getByTestId('slack-code-dispatch-overlay')).toHaveTextContent(/^Off, set in ~\/\.kiro\/crew\/config\.local\.json/)
    expect(screen.queryByTestId('slack-code-dispatch-off')).toBeNull()
  })
  it('says an unreadable config.local.json cannot be read instead of stating a value', async () => {
    seed({ code_channels: true, code_channel_dispatch: false, code_channel_dispatch_overlay: true, code_channel_dispatch_overlay_state: 'unreadable', code_channel_dispatch_overlay_path: '~/.kiro/crew/config.local.json' })
    await hydrated()
    await waitFor(() => expect(screen.getByTestId('slack-code-dispatch-overlay')).toHaveTextContent(/^~\/\.kiro\/crew\/config\.local\.json can't be read, so helper agents are off\. Fix that file, then restart Kiro Crew/))
    // Looks different from the pinned note: a warning, not an info line.
    expect(screen.getByTestId('slack-code-dispatch-overlay')).toHaveAttribute('data-state', 'unreadable')
    // A failed read renders through the shared error surface (ErrorNotice), not a hand-built warning.
    expect(within(screen.getByTestId('slack-code-dispatch-overlay')).getByRole('alert')).toBeInTheDocument()
    expect(screen.getByTestId('slack-code-dispatch-overlay')).not.toHaveTextContent(/^Off,/)
  })
  it('with nothing configured, files into an auto-created Code channels folder on the default agent', async () => {
    seed({ code_channels: true }, status(), [])
    await hydrated()
    const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    await waitFor(() => expect(within(card).getByLabelText('Default folder')).toHaveTextContent('Code channels (created automatically)'), CHAINED)
    // The hint names the picker that holds New folder…, since the row is
    // only visible once that picker is open.
    expect(card).toHaveTextContent('No folders yet. To create one, open Default folder and pick New folder…')
    const preview = screen.getByTestId('slack-code-preview')
    expect(preview).toHaveTextContent('Code channels (created automatically)')
    expect(preview).not.toHaveTextContent('kirocrew-conductor')
    expect(preview).toHaveTextContent(/Agent\s*kirocrew\s*Inherited from Slack/)
  })

  it('uses an existing Code channels folder as the default row, with its own agent', async () => {
    const auto = { id: 'cccccccccccc', name: 'Code channels', order: 2, default_agent: 'reviewer', project_dir: '/repo/cc' }
    seed({ code_channels: true }, status(), [...FOLDERS, auto])
    await hydrated()
    const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    await waitFor(() => expect(within(card).getByLabelText('Default folder')).toHaveTextContent('Code channels (default · reviewer)'), CHAINED)
    const preview = screen.getByTestId('slack-code-preview')
    expect(preview).toHaveTextContent('/repo/cc')
    expect(preview).toHaveTextContent('reviewer')
    // Listed once, as the default row, not again among the folders.
    await userEvent.click(within(card).getByLabelText('Default folder'))
    expect(screen.getAllByRole('option', { name: /Code channels/ })).toHaveLength(1)
  })

  it('reads the legacy conductor on an existing Code channels folder as no folder agent', async () => {
    const auto = { id: 'cccccccccccc', name: 'Code channels', order: 2, default_agent: 'kirocrew-conductor' }
    seed({ code_channels: true }, status(), [...FOLDERS, auto])
    await hydrated()
    const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    await waitFor(() => expect(within(card).getByLabelText('Default folder')).toHaveTextContent('Code channels (default)'), CHAINED)
    const preview = screen.getByTestId('slack-code-preview')
    expect(preview).not.toHaveTextContent('kirocrew-conductor')
    expect(preview).toHaveTextContent(/Agent\s*kirocrew\s*Inherited from Slack/)
  })

  describe('Always use conductor mode', () => {
    it('is hidden where conductor mode is not offered (LTS)', async () => {
      turnOffCrewModeAsLts()
      seed({ code_channels: true })
      await screen.findByTestId('slack-code-defaults', {}, CHAINED)
      expect(screen.queryByTestId('slack-conductor-mode')).toBeNull()
      expect(screen.queryByRole('switch', { name: 'Always use conductor mode' })).toBeNull()
    })

    it('sits in the Behavior section, so it is there with Code channels off, and saves on its own', async () => {
      const { save } = seed()
      const toggle = await screen.findByRole('switch', { name: 'Always use conductor mode' }, CHAINED)
      expect(screen.queryByTestId('slack-code-defaults')).toBeNull()
      const row = screen.getByTestId('slack-conductor-mode')
      expect(row).toHaveTextContent('Every new Slack thread starts as a Conductor thread, and every new code channel starts on kirocrew-conductor, which plans the work and hands it to helper agents.')
      // The info tip (the glyph's title while hidden) names the gates a thread needs.
      expect(within(row).getByTitle(/slack\.thread_conductor\).*slack\.thread_conductor_public_channels/)).toBeInTheDocument()
      expect(screen.queryByRole('radiogroup', { name: 'Always use conductor mode' })).toBeNull()
      expect(row).not.toHaveAttribute('data-state')
      expect(toggle).not.toBeChecked()
      fireEvent.click(toggle)
      await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
      expect(save.mock.calls[0][0]).toEqual({ conductor_mode: true })
    })

    // The owner's setup after the update to 0.16.0: the earlier code-channel key
    // on, Conductor threads allowed everywhere, and the new key never chosen.
    // (The GET does not carry the two thread keys; they are named because they
    // are part of that setup, and they change nothing the page shows.)
    const EARLIER_KEY_ONLY = {
      code_channels: true,
      code_channel_dispatch: true,
      conductor_mode: null,
      code_channel_defaults: { folder: null, agent: 'reviewer', model: null, reasoning_effort: null, conductor_mode: true },
      thread_conductor: true,
      thread_conductor_public_channels: true,
    } as Partial<SlackConfigData>
    const OFF = 'Off'
    const CODE_ONLY = 'Code channels only'
    const EVERYWHERE = 'Threads and code channels'
    const conductorChoices = () => screen.getByRole('radiogroup', { name: 'Always use conductor mode' })
    const conductorChoice = (name: string) => within(conductorChoices()).getByRole('radio', { name })
    const conductorSwitch = () => screen.getByRole('switch', { name: 'Always use conductor mode' })
    /** What the gateway answers for the switch right now. */
    const gatewayConductorMode = async () => (await api.getSlackConfig()).conductor_mode

    it('with the earlier code-channel key on and slack.conductor_mode unset, shows what the gateway uses at every step', async () => {
      const { save } = seed(EARLIER_KEY_ONLY)
      // Loaded: the gateway has the switch unset, so new code channels run in
      // conductor mode and a new thread is a normal chat. The row shows that
      // half-on state as three choices, with code channels only selected.
      const choices = await screen.findByRole('radiogroup', { name: 'Always use conductor mode' }, CHAINED)
      expect(await gatewayConductorMode()).toBeNull()
      expect(screen.queryByRole('switch', { name: 'Always use conductor mode' })).toBeNull()
      expect(screen.getByTestId('slack-conductor-mode')).toHaveAttribute('data-state', 'code-only')
      expect(within(choices).getAllByRole('radio').map(r => r.textContent)).toEqual([OFF, CODE_ONLY, EVERYWHERE])
      expect(conductorChoice(CODE_ONLY)).toHaveAttribute('aria-checked', 'true')
      expect(conductorChoice(OFF)).toHaveAttribute('aria-checked', 'false')
      expect(conductorChoice(EVERYWHERE)).toHaveAttribute('aria-checked', 'false')
      expect(screen.getByTestId('slack-conductor-mode')).toHaveTextContent('Your pick is saved at once. Code channels: a new code channel starts on kirocrew-conductor')
      expect(screen.getByTestId('slack-conductor-mode')).not.toHaveTextContent('Every new Slack thread starts as a Conductor thread')
      // New code channels run the conductor, so the card says and previews that.
      const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
      await waitFor(() => expect(within(card).getByLabelText('Default agent')).toBeDisabled())
      expect(screen.getByTestId('slack-code-preview')).toHaveTextContent(/Agent\s*kirocrew-conductor\s*Conductor mode/)
      // Picking the selected choice stores nothing.
      fireEvent.click(conductorChoice(CODE_ONLY))
      expect(save).not.toHaveBeenCalled()

      // Changed: the pick is stored at once, and the row becomes the switch, which says so.
      fireEvent.click(conductorChoice(EVERYWHERE))
      await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
      expect(save.mock.calls[0][0]).toEqual({ conductor_mode: true })
      expect(await gatewayConductorMode()).toBe(true)
      const toggle = await screen.findByRole('switch', { name: 'Always use conductor mode' }, CHAINED)
      expect(toggle).toBeChecked()
      const row = toggle.closest('[data-setting-label]') as HTMLElement
      expect(await within(row).findByTestId('slack-switch-saved', undefined, CHAINED)).toHaveTextContent('Saved.')
      expect(within(screen.getByTestId('slack-save-bar')).queryByText(/Saved/)).toBeNull()
      expect(screen.queryByRole('radiogroup', { name: 'Always use conductor mode' })).toBeNull()
      expect(screen.getByTestId('slack-conductor-mode')).not.toHaveAttribute('data-state')
      expect(screen.getByTestId('slack-conductor-mode')).toHaveTextContent('Every new Slack thread starts as a Conductor thread')
      expect(screen.queryByTestId('slack-unsaved')).toBeNull()

      // Reloaded: a new page, with nothing cached, opens on what the gateway has.
      cleanup()
      renderWithProviders(<SlackPanel />)
      await waitFor(() => expect(conductorSwitch()).toBeChecked(), CHAINED)
      expect(await gatewayConductorMode()).toBe(true)

      // Changed back: stored at once as an explicit off, which the page shows.
      fireEvent.click(conductorSwitch())
      await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
      expect(save.mock.calls[1][0]).toEqual({ conductor_mode: false })
      expect(await gatewayConductorMode()).toBe(false)
      await waitFor(() => expect(conductorSwitch()).not.toBeChecked())
      // The switch is chosen now, so the earlier key no longer decides anything.
      expect(screen.queryByRole('radiogroup', { name: 'Always use conductor mode' })).toBeNull()
    })

    it('with only the earlier code-channel key on, a flip of another switch leaves the conductor switch unchosen', async () => {
      const { save } = seed(EARLIER_KEY_ONLY)
      await screen.findByRole('radiogroup', { name: 'Always use conductor mode' }, CHAINED)
      fireEvent.click(screen.getByRole('switch', { name: 'Show thinking' }))
      await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
      expect(save.mock.calls[0][0]).toEqual({ show_thinking: false })
      expect(await gatewayConductorMode()).toBeNull()
      expect(conductorChoice(CODE_ONLY)).toHaveAttribute('aria-checked', 'true')
      expect(screen.queryByRole('switch', { name: 'Always use conductor mode' })).toBeNull()
    })

    it('with only the earlier code-channel key on, picking Off stops conductor mode for code channels too', async () => {
      const { save } = seed(EARLIER_KEY_ONLY)
      await screen.findByRole('radiogroup', { name: 'Always use conductor mode' }, CHAINED)
      fireEvent.click(conductorChoice(OFF))
      await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
      // An off is stored as false, which wins over the earlier key.
      expect(save.mock.calls[0][0]).toEqual({ conductor_mode: false })
      const toggle = await screen.findByRole('switch', { name: 'Always use conductor mode' }, CHAINED)
      expect(toggle).not.toBeChecked()
      expect(screen.queryByRole('radiogroup', { name: 'Always use conductor mode' })).toBeNull()
      const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
      await waitFor(() => expect(within(card).getByLabelText('Default agent')).not.toBeDisabled())
    })

    it('with only the earlier code-channel key on, picking Threads and code channels turns conductor mode on for new Slack threads too', async () => {
      const { save } = seed(EARLIER_KEY_ONLY)
      await screen.findByRole('radiogroup', { name: 'Always use conductor mode' }, CHAINED)
      fireEvent.click(conductorChoice(EVERYWHERE))
      await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
      expect(save.mock.calls[0][0]).toEqual({ conductor_mode: true })
      expect(await gatewayConductorMode()).toBe(true)
      const toggle = await screen.findByRole('switch', { name: 'Always use conductor mode' }, CHAINED)
      expect(toggle).toBeChecked()
      expect(screen.queryByRole('radiogroup', { name: 'Always use conductor mode' })).toBeNull()
    })

    it('a stored on is inert where conductor mode is not offered: the default agent stays usable', async () => {
      turnOffCrewModeAsLts()
      seed({
        code_channels: true,
        conductor_mode: true,
        code_channel_defaults: { folder: null, agent: 'reviewer', model: null, reasoning_effort: null, conductor_mode: true },
      })
      const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
      await waitFor(() => expect(within(card).getByLabelText('Default agent')).toHaveTextContent('reviewer'))
      expect(within(card).getByLabelText('Default agent')).not.toBeDisabled()
      expect(screen.getByTestId('slack-code-preview')).toHaveTextContent(/Agent\s*reviewer\s*Set here/)
    })

    it('overrides the default agent: the field is disabled with a note and the preview names the conductor mode agent', async () => {
      const { save } = seed({
        code_channels: true,
        code_channel_dispatch: true,
        code_channel_defaults: { folder: 'bbbbbbbbbbbb', agent: 'reviewer', model: null, reasoning_effort: null },
      })
      const toggle = await screen.findByRole('switch', { name: 'Always use conductor mode' }, CHAINED)
      await screen.findByTestId('slack-code-defaults', {}, CHAINED)
      // The info tip (the glyph's title while hidden) names the helpers switch.
      expect(within(screen.getByTestId('slack-conductor-mode')).getByTitle(/“Let code channels start helper agents”/)).toBeInTheDocument()
      const agentField = within(screen.getByTestId('slack-code-defaults')).getByLabelText('Default agent')
      expect(agentField).not.toBeDisabled()
      fireEvent.click(toggle)
      await waitFor(() => expect(agentField).toBeDisabled())
      // The stored pick stays shown, and comes back when the switch goes off.
      expect(agentField).toHaveTextContent('reviewer')
      expect(screen.getByTestId('slack-code-defaults')).toHaveTextContent('Always use conductor mode picks the agent while it is on.')
      // Helper agents are on, so no warning.
      expect(screen.queryByTestId('slack-code-conductor-helpers-off')).toBeNull()
      const preview = screen.getByTestId('slack-code-preview')
      expect(preview).toHaveTextContent(/Agent\s*kirocrew-conductor\s*Conductor mode/)
      // The flip stored the switch alone: no default and no helper value with it.
      await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
      expect(save.mock.calls[0][0]).toEqual({ conductor_mode: true })
    })

    it('warns while it is on and helper agents are off, and never turns them on itself', async () => {
      const { save } = seed({
        code_channels: true,
        code_channel_dispatch: false,
        conductor_mode: true,
        code_channel_defaults: { folder: null, agent: null, model: null, reasoning_effort: null, conductor_mode: true },
      })
      const warning = await screen.findByTestId('slack-code-conductor-helpers-off', {}, CHAINED)
      expect(warning).toHaveTextContent('Helper agents are off, so the conductor can\'t hand out work. Turn on Let code channels start helper agents under Code channels on this page.')
      // The setting's name in the warning is a link to that toggle: it scrolls to it and focuses it.
      const scroll = vi.fn()
      const before = Element.prototype.scrollIntoView
      Element.prototype.scrollIntoView = scroll
      try {
        fireEvent.click(within(warning).getByRole('button', { name: 'Let code channels start helper agents' }))
      } finally {
        Element.prototype.scrollIntoView = before
      }
      const helpersSwitch = screen.getByRole('switch', { name: 'Let code channels start helper agents' })
      expect(helpersSwitch).toHaveFocus()
      expect(scroll).toHaveBeenCalled()
      // Nothing was stored by reading the warning or following its link.
      expect(save).not.toHaveBeenCalled()
      // Turning the conductor switch off clears the warning; the flip stores that
      // switch alone and never sets helper agents.
      fireEvent.click(screen.getByRole('switch', { name: 'Always use conductor mode' }))
      await waitFor(() => expect(screen.queryByTestId('slack-code-conductor-helpers-off')).toBeNull())
      await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
      expect(save.mock.calls[0][0]).toEqual({ conductor_mode: false })
      // Turning helper agents on is its own flip.
      fireEvent.click(helpersSwitch)
      await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
      expect(save.mock.calls[1][0]).toEqual({ code_channel_dispatch: true })
    })

    it('hides the stale-agent warnings while it decides the agent', async () => {
      seed({
        code_channels: true,
        code_channel_dispatch: true,
        conductor_mode: true,
        code_channel_defaults: { folder: null, agent: 'ghost', model: null, reasoning_effort: null, conductor_mode: true },
        code_channel_warnings: ['agent_missing'],
      })
      await screen.findByRole('switch', { name: 'Always use conductor mode' }, CHAINED)
      await screen.findByTestId('slack-code-defaults', {}, CHAINED)
      expect(screen.queryByText(/“ghost” is no longer installed/)).toBeNull()
      // Turned off, the dormant pick is live again and the warning is back.
      fireEvent.click(screen.getByRole('switch', { name: 'Always use conductor mode' }))
      expect(await screen.findByText(/“ghost” is no longer installed/)).toBeInTheDocument()
    })

    it('is disabled and says so when config.local.json sets it', async () => {
      seed({
        code_channels: true,
        code_channel_dispatch: true,
        conductor_mode: true,
        code_channel_defaults: { folder: null, agent: null, model: null, reasoning_effort: null, conductor_mode: true },
        conductor_mode_overlay_state: 'pinned',
        code_channel_dispatch_overlay_path: '~/.kiro/crew/config.local.json',
      })
      const toggle = await screen.findByRole('switch', { name: 'Always use conductor mode' }, CHAINED)
      await waitFor(() => expect(toggle).toHaveAttribute('aria-disabled', 'true'))
      expect(screen.getByTestId('slack-conductor-mode-overlay')).toHaveTextContent(/^On, set in ~\/\.kiro\/crew\/config\.local\.json, which overrides/)
    })

    it('follows a pin that lands after the draft was seeded, not the kept draft', async () => {
      // Off when the page opened; then config.local.json pins it on and the config
      // is read again (Check again). The page keeps its draft, but the card must
      // show and preview the pinned value the bind and the save use.
      const { queryClient } = seed({ code_channels: true, code_channel_dispatch: true })
      const toggle = await screen.findByRole('switch', { name: 'Always use conductor mode' }, CHAINED)
      await screen.findByTestId('slack-code-defaults', {}, CHAINED)
      expect(toggle).not.toBeChecked()
      vi.mocked(api.getSlackConfig).mockResolvedValue(config({
        code_channels: true,
        code_channel_dispatch: true,
        conductor_mode: true,
        code_channel_defaults: { folder: null, agent: null, model: null, reasoning_effort: null, conductor_mode: true },
        conductor_mode_overlay_state: 'pinned',
      }))
      await act(async () => { await queryClient.refetchQueries() })
      await waitFor(() => expect(screen.getByRole('switch', { name: 'Always use conductor mode' })).toBeChecked())
      expect(screen.getByTestId('slack-code-preview')).toHaveTextContent(/Agent\s*kirocrew-conductor\s*Conductor mode/)
      expect(within(screen.getByTestId('slack-code-defaults')).getByLabelText('Default agent')).toBeDisabled()
    })

    it('takes back a flip the gateway refuses because config.local.json now sets the switch, and shows the pin', async () => {
      // Off when the page opened; config.local.json pins it off before the click,
      // so the gateway refuses the save, and the read after it says why.
      const { save } = seed({ code_channels: true, code_channel_dispatch: true })
      const conductor = () => screen.getByRole('switch', { name: 'Always use conductor mode' })
      await screen.findByRole('switch', { name: 'Always use conductor mode' }, CHAINED)
      save.mockRejectedValue(new Error(JSON.stringify({ error: 'Always use conductor mode is set in config.local.json' })))
      vi.mocked(api.getSlackConfig).mockResolvedValue(config({
        code_channels: true, code_channel_dispatch: true, conductor_mode_overlay_state: 'pinned',
      }))
      fireEvent.click(conductor())
      await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
      expect(save.mock.calls[0][0]).toEqual({ conductor_mode: true })
      expect(await screen.findByText('Always use conductor mode is set in config.local.json')).toBeInTheDocument()
      await waitFor(() => expect(conductor()).toHaveAttribute('aria-disabled', 'true'))
      expect(conductor()).not.toBeChecked()
      expect(screen.getByTestId('slack-conductor-mode-overlay')).toHaveAttribute('data-state', 'pinned')
    })

    it('is disabled with an error when config.local.json cannot be read', async () => {
      seed({
        code_channels: true,
        conductor_mode: true,
        code_channel_defaults: { folder: null, agent: 'ghost', model: null, reasoning_effort: null, conductor_mode: true },
        code_channel_warnings: ['agent_missing'],
        conductor_mode_overlay_state: 'unreadable',
        code_channel_dispatch_overlay_path: '~/.kiro/crew/config.local.json',
      })
      const toggle = await screen.findByRole('switch', { name: 'Always use conductor mode' }, CHAINED)
      await screen.findByTestId('slack-code-defaults', {}, CHAINED)
      await waitFor(() => expect(toggle).toHaveAttribute('aria-disabled', 'true'))
      const note = screen.getByTestId('slack-conductor-mode-overlay')
      expect(note).toHaveAttribute('data-state', 'unreadable')
      expect(note).toHaveTextContent(/^Off: ~\/\.kiro\/crew\/config\.local\.json can't be read, so this switch is off and can't be changed here/)
      // The toggle draws the value in force (off), not the stored on.
      expect(toggle).not.toBeChecked()
      // Whether config.local.json turns the switch off is unknown, so it counts as
      // off everywhere (the bind, the save, this card): the default agent is what
      // runs, its picker is usable and its stale warning shows.
      expect(within(screen.getByTestId('slack-code-defaults')).getByLabelText('Default agent')).not.toBeDisabled()
      expect(screen.getByText(/“ghost” is no longer installed/)).toBeInTheDocument()
      expect(screen.queryByTestId('slack-code-conductor-helpers-off')).toBeNull()
      expect(screen.getByTestId('slack-code-preview')).not.toHaveTextContent('Conductor mode')
    })

    it('reads a saved on back and sends false when turned off', async () => {
      const { save } = seed({
        code_channels: true,
        conductor_mode: true,
        code_channel_defaults: { folder: null, agent: null, model: null, reasoning_effort: null, conductor_mode: true },
      })
      const toggle = await screen.findByRole('switch', { name: 'Always use conductor mode' }, CHAINED)
      await waitFor(() => expect(toggle).toBeChecked())
      fireEvent.click(toggle)
      await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
      expect(save.mock.calls[0][0]).toEqual({ conductor_mode: false })
    })
  })

  it('offers the shipped agents the server lists, conductor and team lead included', async () => {
    seed({ code_channels: true, code_channel_agents: ['kirocrew', 'kirocrew-conductor', 'kirocrew-team-lead'] })
    await hydrated()
    const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    await userEvent.click(within(card).getByLabelText('Default agent'))
    for (const name of ['kirocrew-conductor', 'kirocrew-team-lead']) {
      expect(await screen.findByRole('option', { name })).toBeInTheDocument()
    }
  })

  it('offers the agents of a folder picked but not saved, from that folder\u2019s project', async () => {
    seed({ code_channels: true, code_channel_agents: ['builder', 'reviewer'] })
    const scoped = vi.spyOn(api, 'getSlackCodeChannelAgents').mockResolvedValue({ agents: ['builder', 'dev-only'] })
    const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    // The default row (no folder saved) is asked for too, against today's folders.
    await waitFor(() => expect(scoped).toHaveBeenCalledWith(''))
    await userEvent.click(within(card).getByLabelText('Default folder'))
    await userEvent.click(await screen.findByRole('option', { name: 'Dev' }))
    await waitFor(() => expect(scoped).toHaveBeenCalledWith('aaaaaaaaaaaa'))
    await userEvent.click(within(card).getByLabelText('Default agent'))
    expect(await screen.findByRole('option', { name: 'dev-only' })).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: 'reviewer' })).toBeNull()
  })

  it('flags a picked agent the newly picked folder\u2019s project does not have', async () => {
    seed({
      code_channels: true,
      code_channel_defaults: { folder: null, agent: 'reviewer', model: null, reasoning_effort: null },
      code_channel_agents: ['builder', 'reviewer'],
    })
    vi.spyOn(api, 'getSlackCodeChannelAgents').mockImplementation(async folder => ({
      agents: folder === 'aaaaaaaaaaaa' ? ['builder'] : ['builder', 'reviewer'],
    }))
    const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    expect(card).not.toHaveTextContent(/not installed in this folder/)
    await userEvent.click(within(card).getByLabelText('Default folder'))
    await userEvent.click(await screen.findByRole('option', { name: 'Dev' }))
    const warning = await within(card).findByText(/“reviewer” is not installed in this folder’s project/)
    expect(warning).toBeInTheDocument()
    // Nothing failed: a configuration warning, not an error alert.
    expect(warning.closest('[role="alert"]')).toBeNull()
  })

  it('does not offer to copy a manifest from before the saved switches', async () => {
    seed({ code_channels: false }, status({ status: 'needs_update', missing_scopes: ['code_channels:manage'] }))
    const manifest = vi.mocked(api.getSlackManifest)
    manifest.mockResolvedValue({ alias: 'kirocrew', manifest: 'old: yaml\n', create_url: 'https://example.invalid/new', features: [] })
    await hydrated()
    // The saved config now has the switch on, but the manifest refetch fails:
    // React Query keeps the old YAML, which must not be copyable.
    manifest.mockRejectedValue(new Error('down'))
    fireEvent.click(screen.getByRole('switch', { name: 'Code channels' }))
    // Wait for the refetch to settle as failed, then the old YAML stays uncopyable.
    expect(await screen.findByText(/Could not load the Slack app manifest/, {}, CHAINED)).toBeInTheDocument()
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(within(panel).getByRole('button', { name: 'Copy manifest' })).toBeDisabled()
    // The setup card's Copy and Create export the same YAML: both are off too.
    for (const btn of screen.getAllByRole('button', { name: /^Copy manifest( YAML)?$/ })) expect(btn).toBeDisabled()
    const create = screen.getByRole('link', { name: /Create Slack app/ })
    expect(create).toHaveAttribute('aria-disabled', 'true')
    expect(create).toHaveAttribute('href', '#')
    expect(create).toHaveAttribute('tabindex', '-1')
  })

  it('does not offer to copy a manifest rendered for other switches than the saved ones', async () => {
    seed({ code_channels: true }, status({ status: 'needs_update', missing_scopes: ['code_channels:manage'] }))
    const manifest = vi.mocked(api.getSlackManifest)
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    const copyBtn = () => within(panel).getByRole('button', { name: 'Copy manifest' })
    manifest.mockResolvedValue({ alias: 'kirocrew', manifest: 'old: yaml\n', create_url: 'https://example.invalid/new', features: [] })
    fireEvent.click(within(panel).getByRole('button', { name: /Check again/ }))
    await waitFor(() => expect(copyBtn()).toBeDisabled())
    manifest.mockResolvedValue({ alias: 'kirocrew', manifest: 'new: yaml\n', create_url: 'https://example.invalid/new', features: ['code_channels'] })
    fireEvent.click(within(panel).getByRole('button', { name: /Check again/ }))
    await waitFor(() => expect(copyBtn()).toBeEnabled())
  })

  it('says when the agent list for the saved folder could not load', async () => {
    seed({ code_channels: true })
    vi.spyOn(api, 'getSlackCodeChannelAgents').mockRejectedValue(new Error('down'))
    const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    expect(await within(card).findByText(/Could not load folders or agents/)).toBeInTheDocument()
  })

  it('creates a folder from the picker through the sidebar create call and selects it', async () => {
    const { save } = seed({ code_channels: true, code_channel_agents: ['kirocrew-conductor', 'kirocrew-team-lead'] }, status(), [])
    const created = {
      id: 'eeeeeeeeeeee', name: 'Payments', order: 0, project_dir: '/repo/payments', default_agent: 'kirocrew-team-lead',
    }
    const create = vi.spyOn(api, 'createChatFolder').mockImplementation(async () => {
      // As on the server: the next folder read includes it.
      vi.mocked(api.chatFolders).mockResolvedValue([created] as never)
      return created as never
    })
    await hydrated()
    const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    await userEvent.click(within(card).getByLabelText('Default folder'))
    await userEvent.click(await screen.findByRole('option', { name: 'New folder…' }))

    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Name'), 'Payments')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Create folder' }))

    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create.mock.calls[0][0]).toBe('Payments')
    expect(create.mock.calls[0][1]).toBeUndefined()   // top level
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    // Selected, and the preview follows the new folder at once.
    expect(within(card).getByLabelText('Default folder')).toHaveTextContent('Payments')
    const preview = screen.getByTestId('slack-code-preview')
    expect(preview).toHaveTextContent('/repo/payments')
    expect(preview).toHaveTextContent('kirocrew-team-lead')

    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ code_channel_defaults: { folder: 'eeeeeeeeeeee' } })
  })

  it('keeps the create dialog open with the reason when the server refuses', async () => {
    seed({ code_channels: true }, status(), [])
    const create = vi.spyOn(api, 'createChatFolder').mockRejectedValue(new Error('project_dir is not an existing directory'))
    await hydrated()
    const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    await userEvent.click(within(card).getByLabelText('Default folder'))
    await userEvent.click(await screen.findByRole('option', { name: 'New folder…' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Name'), 'Broken')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Create folder' }))
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(await within(dialog).findByText(/not an existing directory/)).toBeInTheDocument()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('sends the Chat expiry time typed in the New folder… dialog', async () => {
    seed({ code_channels: true }, status(), [])
    const create = vi.spyOn(api, 'createChatFolder').mockResolvedValue({ id: 'dddddddddddd', name: 'Cron runs', order: 0 } as never)
    await hydrated()
    const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    await userEvent.click(within(card).getByLabelText('Default folder'))
    await userEvent.click(await screen.findByRole('option', { name: 'New folder…' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Name'), 'Cron runs')
    fireEvent.change(within(dialog).getByRole('spinbutton', { name: 'Chat expiry time (hours)' }), { target: { value: '12' } })
    await userEvent.click(within(dialog).getByRole('button', { name: 'Create folder' }))
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create.mock.calls[0][2]).toMatchObject({ chat_expiry_hours: 12 })
  })

  it('reveals the defaults, previews the folder resolution and saves the picks', async () => {
    const { save } = seed()
    await hydrated()
    expect(screen.queryByTestId('slack-code-defaults')).toBeNull()

    fireEvent.click(screen.getByRole('switch', { name: 'Code channels' }))
    const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    await userEvent.click(within(card).getByLabelText('Default folder'))
    await userEvent.click(await screen.findByRole('option', { name: /Slack Code/ }))

    const preview = screen.getByTestId('slack-code-preview')
    expect(preview).toHaveTextContent('/repo/app')   // inherited from the parent folder
    expect(preview).toHaveTextContent('builder')     // the folder's default agent
    expect(preview).toHaveTextContent('Inherited from folder')
    // The switch stored itself when it was flipped; the pick waits for Save,
    // and says so at the picker.
    expect(save).toHaveBeenCalledTimes(1)
    expect(save.mock.calls[0][0]).toEqual({ code_channels: true, code_channel_dispatch: false })
    const folderField = within(card).getByLabelText('Default folder').closest('div.flex-col')
    expect(within(folderField as HTMLElement).getByTestId('slack-unsaved')).toHaveTextContent('Not saved yet')

    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(save.mock.calls[1][0]).toEqual({ code_channel_defaults: { folder: 'bbbbbbbbbbbb' } })
    await waitFor(() => expect(screen.queryByTestId('slack-unsaved')).toBeNull())
  })

  it('explains a saved folder that was deleted since', async () => {
    seed({
      code_channels: true,
      code_channel_defaults: { folder: '999999999999', agent: null, model: null, reasoning_effort: null },
      code_channel_warnings: ['folder_missing'],
    })
    // The warning sits in the lazy defaults card, mounted only after the config
    // query and the draft-seeding effect: the same chain as every CHAINED wait.
    expect(await screen.findByText(/The saved folder no longer exists/, {}, CHAINED)).toBeInTheDocument()
  })

  it('says when the model list could not load', async () => {
    markModelsDegraded('acp', true)
    try {
      seed({ code_channels: true })
      expect(await screen.findByText(/Could not load the model list/, {}, CHAINED)).toBeInTheDocument()
    } finally {
      markModelsDegraded('acp', false)
    }
  })

  it('previews a folder the server reports missing as unfiled, even if the list still has it', async () => {
    seed({
      code_channels: true,
      code_channel_defaults: { folder: 'bbbbbbbbbbbb', agent: null, model: null, reasoning_effort: null },
      code_channel_warnings: ['folder_missing'],
    })
    const preview = await screen.findByTestId('slack-code-preview', {}, CHAINED)
    await waitFor(() => expect(preview).toHaveTextContent('Unfiled'))
    expect(preview).not.toHaveTextContent('Slack Code')
    expect(preview).not.toHaveTextContent('/repo/app')
    expect(preview).not.toHaveTextContent('builder')
    // The picker does not keep showing the folder the notice says is gone.
    await waitFor(() => expect(within(screen.getByTestId('slack-code-defaults')).getByLabelText('Default folder')).toHaveTextContent('Unfiled'), CHAINED)
  })

  it('shows a folder stored as a sidebar path as that folder, and an unrelated save keeps it', async () => {
    const { save } = seed({
      code_channels: true,
      code_channel_defaults: { folder: 'Dev/Slack Code', agent: null, model: null, reasoning_effort: null },
      code_channel_effective: {
        folder: { id: 'bbbbbbbbbbbb', path: 'Dev/Slack Code', project_dir: '/repo/app', default_agent: 'builder' },
        agent: 'builder', agent_source: 'folder', model: null, reasoning_effort: null,
        project_dir: '/repo/app', project_source: 'folder', slack_agent: 'kirocrew',
      },
    })
    const preview = await screen.findByTestId('slack-code-preview', {}, CHAINED)
    await waitFor(() => expect(preview).toHaveTextContent('/repo/app'))
    expect(preview).toHaveTextContent('builder')
    expect(preview).not.toHaveTextContent('Unfiled')
    expect(within(screen.getByTestId('slack-code-defaults')).getByLabelText('Default folder')).toHaveTextContent('Dev › Slack Code')

    editCommand()
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ command: 'crew' })
  })

  it('explains a saved agent that was removed since', async () => {
    seed({
      code_channels: true,
      code_channel_defaults: { folder: null, agent: 'ghost', model: null, reasoning_effort: null },
      code_channel_warnings: ['agent_missing'],
    })
    // Lazy defaults card behind the config → draft-seeding effect chain (CHAINED).
    expect(await screen.findByText(/“ghost” is no longer installed/, {}, CHAINED)).toBeInTheDocument()
    // The preview names the agent that runs instead, not the missing one.
    const preview = screen.getByTestId('slack-code-preview')
    expect(preview).not.toHaveTextContent('ghost')
    expect(preview).toHaveTextContent(/Agent\s*kirocrew\s*Inherited from Slack/)
  })

  it('previews the inherited agent when the picked one is not in the folder', async () => {
    vi.spyOn(api, 'getSlackCodeChannelAgents').mockResolvedValue({ agents: ['builder'] })
    seed({
      code_channels: true,
      code_channel_defaults: { folder: 'bbbbbbbbbbbb', agent: 'reviewer', model: null, reasoning_effort: null },
    })
    const preview = await screen.findByTestId('slack-code-preview', {}, CHAINED)
    await waitFor(() => expect(preview).toHaveTextContent(/Agent\s*builder\s*Inherited from folder/))
    expect(preview).not.toHaveTextContent('reviewer')
  })

  it('picks an approval mode, warns on Trust, previews it and saves it', async () => {
    const { save } = seed({ code_channels: true })
    const card = await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    const preview = screen.getByTestId('slack-code-preview')
    // The same name as the field above it.
    expect(preview).toHaveTextContent('Approval mode')
    expect(preview).not.toHaveTextContent('Approvals')
    expect(preview).toHaveTextContent('Normal')
    // Every row says where its value comes from, Normal included.
    expect(preview).toHaveTextContent('Built-in default')
    expect(screen.queryByTestId('slack-code-approval-warning')).toBeNull()
    // The field says what the picked mode does (the dashboard picker's words).
    expect(card).toHaveTextContent(/looks things up on its own.*but checks with you before anything else/)

    await userEvent.click(within(card).getByLabelText('Approval mode'))
    await userEvent.click(await screen.findByRole('option', { name: 'Reads' }))
    expect(preview).toHaveTextContent('Reads')
    expect(card).toHaveTextContent(/In each new code channel and the sessions it starts, .*also searches its memory, past chats, skills and knowledge library on its own, but asks for everything else/)
    expect(card).not.toHaveTextContent(/In this chat/)
    // Reads adds only searches: no warning.
    expect(screen.queryByTestId('slack-code-approval-warning')).toBeNull()

    await userEvent.click(within(card).getByLabelText('Approval mode'))
    await userEvent.click(await screen.findByRole('option', { name: 'Trust' }))
    const warning = screen.getByTestId('slack-code-approval-warning')
    // Trust keeps its own description too, like every other mode, above the warning.
    expect(card).toHaveTextContent(/In each new code channel and the sessions it starts, .*works without asking you first/)
    // This page sets defaults for new channels, so no mode says "In this chat".
    expect(card).not.toHaveTextContent(/In this chat/)
    expect(warning).toHaveTextContent('anyone allowed to talk to the bot in this channel')
    expect(warning).toHaveTextContent('sessions it starts inherit that')
    expect(preview).toHaveTextContent('Trust')
    expect(preview).toHaveTextContent('Set here')

    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ code_channel_defaults: { approval_mode: 'trust' } })
  })

  it('shows the Trust warning for a saved Trust default', async () => {
    seed({
      code_channels: true,
      code_channel_defaults: { folder: null, agent: null, model: null, reasoning_effort: null, approval_mode: 'trust' },
    })
    expect(await screen.findByTestId('slack-code-approval-warning', {}, CHAINED)).toBeInTheDocument()
  })
})

describe('Slack Code switch saved mark', () => {
  it('says "Saved." beside the Slack Code switch that stored its flip, not in the save bar', async () => {
    const { save } = seed()
    await hydrated()
    const toggle = screen.getByRole('switch', { name: 'Agent sessions' })
    fireEvent.click(toggle)
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ agent_sessions: true })
    const row = toggle.closest('[data-setting-label]') as HTMLElement
    expect(await within(row).findByTestId('slack-switch-saved', undefined, CHAINED)).toHaveTextContent('Saved.')
    expect(screen.getAllByTestId('slack-switch-saved')).toHaveLength(1)
    expect(within(screen.getByTestId('slack-save-bar')).queryByText(/Saved/)).toBeNull()
  })
})

describe('Slack Code section placement', () => {
  it('sits right after the tokens, above identity and behavior', async () => {
    seed({ code_channels: true })
    await hydrated()
    const section = await screen.findByTestId('slack-code-section', {}, CHAINED)
    const tokens = screen.getByText('Required')
    const behavior = screen.getByText('Behavior')
    expect(tokens.compareDocumentPosition(section) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(section.compareDocumentPosition(behavior) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // The switch, its defaults and the update panel live in this one card.
    expect(within(section).getByRole('switch', { name: 'Code channels' })).toBeInTheDocument()
    expect(await within(section).findByTestId('slack-code-defaults', {}, CHAINED)).toBeInTheDocument()
    expect(await within(section).findByTestId('slack-manifest-update', {}, CHAINED)).toBeInTheDocument()
  })
})

describe('Slack Code switch registry', () => {
  it('offers only the registered switches', async () => {
    seed()
    await hydrated()
    expect(screen.getAllByRole('switch', { name: /^(Agent sessions|Code channels)$/ })).toHaveLength(2)
    // In registry order: Agent sessions first, then Code channels.
    const agentSessions = screen.getByRole('switch', { name: 'Agent sessions' })
    const codeChannels = screen.getByRole('switch', { name: 'Code channels' })
    expect(agentSessions.compareDocumentPosition(codeChannels) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('names a feature the server reports that this build does not register by its raw name', async () => {
    seed(
      { code_channels: true },
      status({ status: 'feature_disabled', disabled_features: ['code_channels', 'future_switch'] }),
    )
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(panel).toHaveTextContent('Code channels, future_switch')
  })
})

describe('Capability line under a saved toggle', () => {
  // The update panel owns every status it can read (missing scope, workspace
  // not enabled, rejected token, unread install): the line under the toggle
  // never repeats it, so a status appears once on the page.
  it.each([
    ['missing_scope', status({ status: 'needs_update', missing_scopes: ['code_channels:manage'] })],
    ['feature_disabled', status({ status: 'feature_disabled', disabled_features: ['code_channels'] })],
    ['scopes_unknown', status({ status: 'token_rejected', reason: 'invalid_auth' })],
  ])('leaves %s to the update panel instead of repeating it', async (reason, install) => {
    seed({
      code_channels: true,
      code_channels_capability: { available: false, reason, scope: 'code_channels:manage' },
    }, install)
    await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(screen.queryByTestId('slack-capability')).toBeNull()
  })

  it('drops the "nothing in Slack yet" note once Slack reports Agent sessions live', async () => {
    seed({
      agent_sessions: true,
      agent_sessions_capability: { available: true, reason: '', scope: 'assistant:write' },
    })
    await screen.findByTestId('slack-capability', {}, CHAINED)
    expect(screen.queryByTestId('slack-agent-sessions-note')).toBeNull()
  })

  it('drops the note once Slack has the setup, before the gateway re-reads the scopes', async () => {
    seed(
      {
        agent_sessions: true,
        agent_sessions_capability: { available: false, reason: 'scopes_unknown', scope: 'assistant:write' },
      },
      status({ status: 'up_to_date' }, { features: ['agent_sessions'] }),
    )
    await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await waitFor(() => expect(screen.queryByTestId('slack-agent-sessions-note')).toBeNull())
  })

  it('keeps the note when an update is still due, even with assistant:write granted', async () => {
    // The older assistant view holds that scope too: it does not prove the agent
    // view was saved, so the steps (and the note pointing at them) stay.
    seed(
      {
        agent_sessions: true,
        code_channels: true,
        agent_sessions_capability: { available: false, reason: 'scopes_unknown', scope: 'assistant:write' },
      },
      status({ status: 'needs_update', missing_scopes: ['code_channels:manage'] }, { features: ['agent_sessions', 'code_channels'] }),
    )
    await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(screen.getByTestId('slack-agent-sessions-note')).toBeInTheDocument()
  })

  it('keeps the note on a reading taken for another switch set', async () => {
    seed(
      {
        agent_sessions: true,
        agent_sessions_capability: { available: false, reason: 'scopes_unknown', scope: 'assistant:write' },
      },
      status({ status: 'up_to_date' }, { features: ['agent_sessions', 'code_channels'] }),
    )
    await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    expect(screen.getByTestId('slack-agent-sessions-note')).toBeInTheDocument()
  })

  it('brings the note back when a refetch of the install reading fails', async () => {
    const { getStatus, queryClient } = seed(
      {
        agent_sessions: true,
        agent_sessions_capability: { available: false, reason: 'scopes_unknown', scope: 'assistant:write' },
      },
      status({ status: 'up_to_date' }, { features: ['agent_sessions'] }),
    )
    await waitFor(() => expect(screen.queryByTestId('slack-agent-sessions-note')).toBeNull(), CHAINED)
    getStatus.mockRejectedValue(new Error('slack down'))
    await queryClient.refetchQueries({ queryKey: ['slack-manifest-status'] })
    expect(await screen.findByTestId('slack-agent-sessions-note')).toBeInTheDocument()
  })

  it('brings the note back when Check again fails, as the steps come back below it', async () => {
    const { getStatus } = seed(
      {
        agent_sessions: true,
        agent_sessions_capability: { available: false, reason: 'scopes_unknown', scope: 'assistant:write' },
      },
      status({ status: 'up_to_date' }, { features: ['agent_sessions'] }),
    )
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await waitFor(() => expect(screen.queryByTestId('slack-agent-sessions-note')).toBeNull())
    getStatus.mockRejectedValue(new Error('down'))
    fireEvent.click(within(panel).getByRole('button', { name: /Check again/ }))
    await waitFor(() => expect(getStatus).toHaveBeenLastCalledWith(true))
    expect(await screen.findByTestId('slack-agent-sessions-note')).toBeInTheDocument()
    expect(within(panel).getByRole('list')).toBeInTheDocument()
  })

  it('keeps the permanent-step warning when assistant:write is already granted', async () => {
    // An app on the older assistant view holds assistant:write but not the agent
    // view: the update would still migrate it, which cannot be undone.
    seed(
      { agent_sessions: true, code_channels: true },
      status({ status: 'needs_update', missing_scopes: ['code_channels:manage'] }, { features: ['agent_sessions', 'code_channels'] }),
    )
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await within(panel).findByRole('list')
    expect(within(panel).getByTestId('slack-manifest-agent-sessions-warning')).toBeInTheDocument()
    expect(within(panel).getAllByTestId('slack-manifest-keeps-working')).toHaveLength(1)
  })

  it('shows the keeps-working line on its own when only code channels are saved on', async () => {
    seed({ code_channels: true }, status({ status: 'needs_update', missing_scopes: ['code_channels:manage'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await within(panel).findByRole('list')
    expect(within(panel).queryByTestId('slack-manifest-agent-sessions-warning')).toBeNull()
    expect(within(panel).getAllByTestId('slack-manifest-keeps-working')).toHaveLength(1)
  })

  it('keeps the note while Agent sessions is saved on but not live yet', async () => {
    seed({
      agent_sessions: true,
      agent_sessions_capability: { available: false, reason: 'missing_scope', scope: 'assistant:write' },
    })
    await hydrated()
    expect(await screen.findByTestId('slack-agent-sessions-note')).toBeInTheDocument()
  })

  it('does not read Up to date beside a token-type refusal, and names the fix', async () => {
    // The install reading alone says up to date; the runtime says the token's
    // type is refused. The panel gives one verdict, with the next step.
    seed({
      agent_sessions: true,
      agent_sessions_capability: { available: false, reason: 'not_allowed_token_type', scope: 'assistant:write' },
    }, status({ status: 'up_to_date' }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await waitFor(() => expect(within(panel).getByTestId('slack-manifest-status')).toHaveAttribute('data-status', 'token_type'))
    expect(within(panel).getByTestId('slack-manifest-status')).toHaveTextContent('Needs a different token')
    expect(panel).not.toHaveTextContent('Permissions are up to date.')
    // Which token, and where it comes from: not "paste a current one", which
    // would send the user to re-paste the same token.
    expect(panel).toHaveTextContent('starts with xoxb-')
    expect(panel).not.toHaveTextContent('Paste a current one')
    // One message: the line under the switch does not repeat it.
    expect(screen.queryByTestId('slack-capability')).toBeNull()
    expect(within(panel).queryByRole('list')).toBeNull()
  })

  it('says the app is prepared, not that the feature works, once it holds the permissions', async () => {
    seed({
      code_channels: true,
      code_channels_capability: { available: true, reason: '', scope: 'code_channels:manage' },
    })
    const line = await screen.findByTestId('slack-capability', {}, CHAINED)
    expect(line).toHaveTextContent('Slack app prepared')
    expect(line).not.toHaveTextContent('Ready')
  })

  it('does not say prepared while the update panel asks for an update', async () => {
    // The scope is held but the installed manifest still lacks the feature.
    seed(
      { code_channels: true, code_channels_capability: { available: true, reason: '', scope: 'code_channels:manage' } },
      status({ status: 'needs_update', missing_scopes: [] }),
    )
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await waitFor(() => expect(within(panel).getByTestId('slack-manifest-status')).toHaveAttribute('data-status', 'needs_update'))
    expect(screen.queryByTestId('slack-capability')).toBeNull()
  })

  it('shows nothing under a toggle that is off', async () => {
    seed({ code_channels_capability: { available: false, reason: 'scopes_unknown', scope: 'code_channels:manage' } })
    await hydrated()
    expect(screen.queryByTestId('slack-capability')).toBeNull()
  })
})


/** The first point of the warning box while the switch is on with no Slack card. */
const SLACK_MCP_NO_CARD = 'This switch was turned on earlier, but Settings → Connections is turned off here, so nobody can connect a Slack account yet. Turn Settings → Connections on, or turn this switch off until it is.'

describe('Slack tools for your agents (Slack MCP) switch', () => {
  it('is hidden while Connections offers no Slack card and the switch is off', async () => {
    seed()
    await hydrated()
    await screen.findByRole('switch', { name: 'Code channels' })
    expect(screen.queryByRole('switch', { name: 'Slack tools for your agents' })).toBeNull()
    expect(screen.queryByTestId('slack-mcp-before')).toBeNull()
    expect(screen.queryByTestId('slack-mcp-switch-safe')).toBeNull()
  })

  it('stays shown, with a note, when it is on but Connections offers no Slack card', async () => {
    const { save } = seed({ slack_mcp: true }, status({}, { features: ['slack_mcp'] }))
    await hydrated()
    const toggle = await screen.findByRole('switch', { name: 'Slack tools for your agents' })
    await waitFor(() => expect(toggle).toBeChecked())
    // What is wrong, then what to do about it, as the box's FIRST point, so
    // there is one warning to read, not a line stacked on a box.
    const before = screen.getByTestId('slack-mcp-before')
    const points = within(before).getAllByRole('listitem')
    expect(points[0]).toBe(within(before).getByTestId('slack-mcp-no-card'))
    expect(points[0].textContent).toBe(SLACK_MCP_NO_CARD)
    // Why it is shown, then what to do, with the guide link in the same point;
    // the disclosure says why there is no card, with no config file to edit by hand.
    // Why it is shown comes first, then what to do.
    expect(points[0].textContent).toMatch(/^This switch was turned on earlier, but/)
    expect(before).not.toHaveTextContent('connections_ui')
    const noCardDetail = within(screen.getByTestId('slack-mcp-details')).getByTestId('slack-mcp-details-no-card')
    expect(noCardDetail).toHaveTextContent("Settings → Connections is turned off on this install, so the Slack card isn't shown.")
    // One name for that place everywhere: no "gallery".
    expect(screen.getByTestId('slack-code-switches')).not.toHaveTextContent(/gallery/i)
    expect(noCardDetail).not.toHaveTextContent(/config\.json|connections_ui/)
    // The guide link is the fix itself, inside the sentence, not behind the collapsed disclosure.
    expect(within(noCardDetail).queryByRole('link')).toBeNull()
    const guide = within(points[0]).getByRole('link', { name: 'Turn Settings → Connections on' })
    expect(guide).toHaveAttribute('href', 'https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/connections.md')
    expect(guide).toHaveAttribute('target', '_blank')
    expect(guide).toHaveAttribute('rel', 'noopener noreferrer')
    // No card to point at: the box does not send the reader to one.
    expect(before).not.toHaveTextContent('on the Slack card')
    expect(screen.queryByTestId('slack-mcp-switch-safe')).toBeNull()
    fireEvent.click(toggle)
    // Off: nothing at warning weight is left on the switch.
    expect(screen.queryByTestId('slack-mcp-before')).toBeNull()
    expect(screen.queryByTestId('slack-mcp-no-card')).toBeNull()
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ slack_mcp: false })
  })

  it('says what it gives before it is on, stores the flip, then says what to know before the manifest is saved in Slack', async () => {
    const { save } = seed({ slack_mcp_card: true })
    await hydrated()
    const toggle = screen.getByRole('switch', { name: 'Slack tools for your agents' })
    expect(toggle).not.toBeChecked()
    expect(screen.queryByTestId('slack-mcp-no-card')).toBeNull()
    // Off: no separate note; the description itself says flipping is safe.
    expect(screen.queryByTestId('slack-mcp-before')).toBeNull()
    expect(screen.queryByTestId('slack-mcp-switch-safe')).toBeNull()
    expect(screen.getByTestId('slack-code-switches').querySelector('.text-warn')).toBeNull()
    // The row leads with what the person gets, in plain words; the manifest
    // terms wait in a disclosure, and the box around them names no "MCP server".
    const switches = screen.getByTestId('slack-code-switches')
    // Benefit, then consent, then reach: what the switch gives, for whom it
    // reads (only people who connect), then the way back. Who can see what
    // (DMs included) waits in the disclosure.
    const desc = "Lets your agents search and read Slack, read-only, for each person who connects their own Slack account. Each person can disconnect on the Slack card at any time, which stops their agents reading Slack."
    expect(switches).toHaveTextContent(desc)
    // It never opens by denying it does anything.
    expect(switches).not.toHaveTextContent(/reads nothing/i)
    // The way back sits next to the reach, and nothing near the switch says "stays on".
    expect(switches).toHaveTextContent('Each person can disconnect on the Slack card at any time')
    expect(switches).not.toHaveTextContent(/stays on/i)
    expect(screen.getByTestId('slack-mcp-details')).not.toHaveClass('text-muted')
    const details = screen.getByTestId('slack-mcp-details')
    expect(details.tagName).toBe('DETAILS')
    expect(details).not.toHaveAttribute('open')
    expect(within(details).getByText('What this adds to your Slack app').tagName).toBe('SUMMARY')
    // The counts follow the manifest (test_slack_code_settings pins them per
    // catalog), so this stays count-free. One list: the total, then how many are new.
    expect(details).toHaveTextContent(/\d+ read-only permissions \(\d+ new\)/)
    // Who can see what, DMs included, is said here, not in the description.
    expect(details).toHaveTextContent('private messages and DMs included')
    // What turning it off later leaves on the Slack app lives here, not under the
    // switch, and names only what a save takes out (not the sign-in safeguard).
    expect(details).toHaveTextContent('With the switch off, the manifest keeps the shorter list; to take these permissions and the address out of your Slack app, save the manifest there again.')
    expect(details).not.toHaveTextContent(/stays on/i)
    expect(within(details).queryByTestId('slack-mcp-details-no-card')).toBeNull()
    expect(details).not.toHaveTextContent(/PKCE|user scopes/)
    const outsideDetails = (switches.textContent ?? '').replace(details.textContent ?? '', '')
    expect(outsideDetails).not.toMatch(/MCP server|user scopes|\d+ read-only|PKCE|private messages/)

    fireEvent.click(toggle)
    expect(screen.queryByRole('dialog')).toBeNull()
    // On: the off note goes; the warning box says what to know before saving
    // the manifest in Slack, under one heading.
    expect(screen.queryByTestId('slack-mcp-switch-safe')).toBeNull()
    const before = screen.getByTestId('slack-mcp-before')
    expect(before).toHaveTextContent('Before you save this manifest in Slack')
    const points = within(before).getAllByRole('listitem').map(li => li.textContent)
    expect(points).toEqual([
      // Each names its own action and says what to do.
      "Keep this Slack app to your own workspace: leave the app's Manage Distribution page in Slack alone. If you turn on public distribution there, Slack turns these tools off.",
      "Save this app's Client ID and Client secret on the Slack card under Settings → Connections. Both are on the app's Basic Information page in Slack. Each person then selects Connect on that card to link their own Slack account.",
      'On an app set up this way, Slack ends each sign-in after 30 days, so each person connects again about once a month.',
    ])
    // Tested in a live Slack workspace: no "not yet tested" caveat.
    expect(before).not.toHaveTextContent("haven't been tested")
    expect((screen.getByTestId('slack-code-switches').textContent ?? '').replace(details.textContent ?? '', '')).not.toMatch(/PKCE|MCP server/)
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toEqual({ slack_mcp: true })
  })

  it('lists its user scopes and settings as lines a bot-token reading cannot confirm', async () => {
    // A bot scope of the same name is missing: the user-scope chip must not
    // borrow that reading.
    seed({ slack_mcp: true }, status({ missing_scopes: ['channels:history'], status: 'needs_update' }, { features: ['slack_mcp'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    const rows = within(panel).getAllByTestId('slack-manifest-lines')
    // The box says what added these lines, not the switch's own name, and
    // counts the permissions it lists (two in this fixture).
    expect(panel).toHaveTextContent('2 new permissions added by Slack tools')
    expect(within(panel).queryByText('Slack tools for your agents')).toBeNull()
    const user = rows.find(r => r.textContent?.startsWith('Added permissions people grant (user scopes)'))!
    const settings = rows.find(r => r.textContent?.startsWith('Sign-in settings (app settings)'))!
    expect(user).toHaveTextContent('channels:history')
    expect(user).not.toHaveTextContent('missing')
    expect(user).not.toHaveTextContent('+ ')
    // The legacy scope the switch drops is shown leaving, and says so in words.
    const dropped = within(user).getByText('No longer requested: search:read')
    expect(dropped.closest('span.line-through')).toBeNull()
    expect(user).not.toHaveTextContent('− search:read')
    for (const line of MCP_SETTINGS) expect(settings).toHaveTextContent(line)
    // No Slack card here, so nobody could connect: the note says what the
    // status cannot see and does not urge the one-way save in Slack.
    const note = within(panel).getByTestId('slack-manifest-unconfirmable')
    // Its first words say which part is not checked, so it does not read as a second status.
    expect(note.textContent).toBe("Not checked: whether the manifest with Slack tools is saved in Slack. Slack reports an app's bot permissions but not the user scopes and app settings listed here.")
    expect(within(panel).queryByTestId('slack-manifest-unconfirmable-save')).toBeNull()
    // No capability line: nothing runs for it.
    expect(screen.queryByTestId('slack-capability')).toBeNull()
  })

  it('does not promise a Stop button check when only Slack MCP is saved', async () => {
    seed({ slack_mcp: true }, status({}, { features: ['slack_mcp'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await waitFor(() => expect(within(panel).getByTestId('slack-manifest-status')).toHaveAttribute('data-status', 'up_to_date'))
    expect(panel).not.toHaveTextContent('Permissions are up to date.')
    expect(within(panel).getByTestId('slack-manifest-unconfirmable')).toBeInTheDocument()
    // The pill says what was checked, since the reading does not cover this
    // switch's lines: no bare green "Up to date" above a note that says so.
    const pill = within(panel).getByTestId('slack-manifest-status')
    // Both halves in the pill, what was read and what was not, and no ask:
    // with no Slack card here nobody could connect, so it must not urge the one-way save.
    expect(pill.textContent).toBe('Slack bot permissions OK · Slack tools not checked')
    expect(pill.textContent).not.toMatch(/save/i)
    // It wraps instead of clipping on a narrow screen.
    expect(pill).toHaveClass('whitespace-normal')
    expect(pill).toHaveClass('max-w-full')
    // The note sits right under the pill, in place of a line that would
    // claim more than the reading covers, and before the technical lines.
    expect(panel).not.toHaveTextContent('Your installed app has every permission these switches need.')
    const note = within(panel).getByTestId('slack-manifest-unconfirmable')
    expect(within(panel).getAllByTestId('slack-manifest-unconfirmable')).toHaveLength(1)
    // No Slack card in this seed: under the pill too, no push toward the save.
    expect(within(panel).queryByTestId('slack-manifest-unconfirmable-save')).toBeNull()
    const firstLines = within(panel).getAllByTestId('slack-manifest-lines')[0]
    expect(note.compareDocumentPosition(firstLines) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // The manifest stays on offer to copy, since the reading cannot vouch for it;
    // the button leads with plain words, the raw term in brackets.
    expect(within(panel).getByRole('button', { name: 'Copy manifest' })).toBeInTheDocument()
    // No events footnote: this switch subscribes none, and "Slack reports an
    // app's permissions" would contradict the note above.
    expect(within(panel).queryByTestId('slack-manifest-events-footnote')).toBeNull()
  })

  it('keeps the events footnote when a saved switch subscribes events beside Slack tools', async () => {
    seed({ agent_sessions: true, slack_mcp: true, slack_mcp_card: true }, status({}, { features: ['agent_sessions', 'slack_mcp'] }))
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await waitFor(() => expect(within(panel).getByTestId('slack-manifest-status')).toHaveAttribute('data-status', 'up_to_date'))
    // With a Slack card too, the pill stays a status: the save step below is the one ask.
    expect(within(panel).getByTestId('slack-manifest-status').textContent).toBe('Slack bot permissions OK · Slack tools not checked')
    const note = within(panel).getByTestId('slack-manifest-unconfirmable')
    expect(note).toHaveTextContent('Not checked: whether the manifest with Slack tools is saved in Slack.')
    // The Slack card is offered, so the save step follows, named as the one-way step.
    const saveStep = within(note).getByTestId('slack-manifest-unconfirmable-save')
    // Worded as a step to do once, so it does not read as asked again on every visit.
    // The one place that says what is permanent and what it costs: the bot is
    // untouched and the switch stays reversible.
    expect(saveStep.textContent).toBe("Do this once after turning that switch on: copy the manifest and save it on your app's settings page in Slack (App Manifest). Saving it turns on a sign-in safeguard, which stays on but has no effect on what can be read or on the bot. You can still turn Slack tools off here.")
    // Plain words only: no acronym in the step either.
    expect(saveStep.textContent).not.toMatch(/PKCE/)
    // The safeguard is said once here, in the same words as the disclosure.
    // "Stays on" is said here only, with what it does not change.
    expect(saveStep.textContent).toContain('has no effect on what can be read')
    // The one permanent effect is named as harmless; nothing says "for good".
    expect(document.body.textContent).not.toMatch(/for good/)
    // Nothing else on the page calls a step one-way.
    expect(document.body.textContent).not.toMatch(/only Slack support can/)
    expect(within(panel).getByTestId('slack-manifest-events-footnote')).toHaveTextContent('Slack reports an app\'s permissions but not its event subscriptions')
  })

  it('adds no unconfirmable note for switches that add only bot lines', async () => {
    seed({ code_channels: true })
    const panel = await screen.findByTestId('slack-manifest-update', {}, CHAINED)
    await waitFor(() => expect(within(panel).getByTestId('slack-manifest-status')).toHaveAttribute('data-status', 'up_to_date'))
    expect(panel).toHaveTextContent('Permissions are up to date.')
    expect(within(panel).queryByTestId('slack-manifest-unconfirmable')).toBeNull()
    expect(within(panel).getByTestId('slack-manifest-status').textContent).toBe('Up to date')
    expect(panel).toHaveTextContent('Your installed app has every permission these switches need.')
    expect(within(panel).getByTestId('slack-manifest-events-footnote')).toBeInTheDocument()
  })
})
