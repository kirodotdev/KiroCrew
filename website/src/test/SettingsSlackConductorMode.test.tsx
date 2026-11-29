/**
 * Settings > Slack > Behavior: "Always use conductor mode" (`slack.conductor_mode`),
 * and how it and the earlier `slack.code_channel_defaults.conductor_mode` decide
 * the code-channel defaults card, with and without a `config.local.json` pin.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, fireEvent, waitFor, within } from '@testing-library/react'

import { api } from '../api/client'
import { turnOffCrewModeAsLts } from './crewModeOff'
import { CHAINED, config, saveBtn, seed } from './slackPanelFixtures'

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

describe('Always use conductor mode', () => {
  const toggle = () => screen.findByRole('switch', { name: 'Always use conductor mode' }, CHAINED)
  // The defaults card is its own lazy chunk: a test that reads it waits for it
  // too, so a lookup in it never races its import.
  const toggleWithCard = async () => {
    const sw = await toggle()
    await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    return sw
  }
  const conductor = () => screen.getByRole('switch', { name: 'Always use conductor mode' })
  const PATH = '~/.kiro/crew/config.local.json'

  it('is not drawn where conductor mode is not offered (LTS)', async () => {
    turnOffCrewModeAsLts()
    seed({ code_channels: true, conductor_mode: true })
    await screen.findByTestId('slack-code-defaults', {}, CHAINED)
    expect(screen.queryByTestId('slack-conductor-mode')).toBeNull()
    expect(screen.queryByRole('switch', { name: 'Always use conductor mode' })).toBeNull()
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

  it('is a Behavior toggle, not part of the code-channel defaults, and saves slack.conductor_mode', async () => {
    const { save } = seed({ code_channels: true, code_channel_dispatch: true })
    const sw = await toggleWithCard()
    expect(screen.getByTestId('slack-conductor-mode')).toContainElement(sw)
    expect(within(screen.getByTestId('slack-code-defaults')).queryByRole('switch', { name: 'Always use conductor mode' })).toBeNull()
    expect(screen.getByTestId('slack-conductor-mode')).toHaveTextContent('Starts every new Slack thread as a Conductor thread, with its first message as the goal.')
    // The help text names both gates.
    expect(within(screen.getByTestId('slack-conductor-mode')).getByTitle(/slack\.thread_conductor on.*slack\.thread_conductor_public_channels on/)).toBeInTheDocument()
    fireEvent.click(sw)
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ conductor_mode: true })
    expect(save.mock.calls[0][0]).not.toHaveProperty('code_channel_defaults')
  })

  it('overrides the default agent: the field is disabled with a note and the preview names the conductor mode agent', async () => {
    const { save } = seed({
      code_channels: true,
      code_channel_dispatch: true,
      code_channel_defaults: { folder: 'bbbbbbbbbbbb', agent: 'reviewer', model: null, reasoning_effort: null },
    })
    const sw = await toggleWithCard()
    const agentField = within(screen.getByTestId('slack-code-defaults')).getByLabelText('Default agent')
    expect(agentField).not.toBeDisabled()
    fireEvent.click(sw)
    await waitFor(() => expect(agentField).toBeDisabled())
    // The stored pick stays shown, and comes back when the switch goes off.
    expect(agentField).toHaveTextContent('reviewer')
    expect(screen.getByTestId('slack-code-defaults')).toHaveTextContent('Always use conductor mode picks the agent while it is on.')
    // Helper agents are on, so no warning.
    expect(screen.queryByTestId('slack-code-conductor-helpers-off')).toBeNull()
    expect(screen.getByTestId('slack-code-preview')).toHaveTextContent(/Agent\s*kirocrew-conductor\s*Conductor mode/)
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ conductor_mode: true })
    expect(save.mock.calls[0][0]).not.toHaveProperty('code_channel_defaults')
    expect(save.mock.calls[0][0]).not.toHaveProperty('code_channel_dispatch')
    fireEvent.click(conductor())
    await waitFor(() => expect(agentField).not.toBeDisabled())
    expect(agentField).toHaveTextContent('reviewer')
    expect(screen.getByTestId('slack-code-preview')).toHaveTextContent(/Agent\s*reviewer\s*Set here/)
  })

  it('warns, without saving anything, while it is on and helper agents are off', async () => {
    const { save } = seed({ code_channels: true, code_channel_dispatch: false, conductor_mode: true })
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
    // Turning helpers on in the draft clears it; the switch itself never sets them.
    fireEvent.click(helpersSwitch)
    await waitFor(() => expect(screen.queryByTestId('slack-code-conductor-helpers-off')).toBeNull())
    fireEvent.click(helpersSwitch)
    fireEvent.click(conductor())
    expect(screen.queryByTestId('slack-code-conductor-helpers-off')).toBeNull()
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).not.toHaveProperty('code_channel_dispatch')
  })

  it('hides the stale-agent warnings while it decides the agent', async () => {
    seed({
      code_channels: true,
      code_channel_dispatch: true,
      conductor_mode: true,
      code_channel_defaults: { folder: null, agent: 'ghost', model: null, reasoning_effort: null },
      code_channel_warnings: ['agent_missing'],
    })
    await toggleWithCard()
    expect(screen.queryByText(/“ghost” is no longer installed/)).toBeNull()
    // Turned off, the dormant pick is live again and the warning is back.
    fireEvent.click(conductor())
    expect(await screen.findByText(/“ghost” is no longer installed/)).toBeInTheDocument()
  })

  it('while only the earlier code-channel key is on: off, with a note whose control stops it in one save', async () => {
    const { save } = seed({
      code_channels: true,
      code_channel_dispatch: true,
      code_channel_defaults: { folder: null, agent: 'reviewer', model: null, reasoning_effort: null, conductor_mode: true },
    })
    const sw = await toggleWithCard()
    expect(sw).not.toBeChecked()
    const note = screen.getByTestId('slack-conductor-mode-code-channels')
    expect(note).toHaveTextContent('New code channels still start in conductor mode, from the earlier code-channel setting, while this switch is off.')
    expect(screen.getByTestId('slack-code-preview')).toHaveTextContent(/Agent\s*kirocrew-conductor\s*Conductor mode/)
    // Turning the switch on and back off changes nothing: the key stays unset.
    fireEvent.click(sw)
    fireEvent.click(conductor())
    expect(screen.getByTestId('slack-conductor-mode-code-channels')).toBeInTheDocument()
    fireEvent.click(within(screen.getByTestId('slack-conductor-mode-code-channels')).getByRole('button', { name: 'Stop that for code channels' }))
    await waitFor(() => expect(screen.queryByTestId('slack-conductor-mode-code-channels')).toBeNull())
    expect(conductor()).not.toBeChecked()
    expect(screen.getByTestId('slack-code-preview')).toHaveTextContent(/Agent\s*reviewer\s*Set here/)
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    // One save: an explicit off, which wins for code channels and starts no Conductor thread.
    expect(save.mock.calls[0][0]).toMatchObject({ conductor_mode: false })
    expect(save.mock.calls[0][0]).not.toHaveProperty('code_channel_defaults')
  })

  it('an unrelated save leaves both keys alone', async () => {
    const { save } = seed({
      code_channels: true,
      code_channel_defaults: { folder: null, agent: null, model: null, reasoning_effort: null, conductor_mode: true },
    })
    await toggle()
    fireEvent.click(screen.getByRole('switch', { name: 'Show thinking' }))
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).not.toHaveProperty('conductor_mode')
    expect(save.mock.calls[0][0]).not.toHaveProperty('code_channel_defaults')
  })

  it('a stored off wins over the earlier key for code channels', async () => {
    seed({
      code_channels: true,
      code_channel_dispatch: true,
      conductor_mode: false,
      code_channel_defaults: { folder: null, agent: 'reviewer', model: null, reasoning_effort: null, conductor_mode: true },
    })
    const sw = await toggleWithCard()
    expect(sw).not.toBeChecked()
    expect(screen.queryByTestId('slack-conductor-mode-code-channels')).toBeNull()
    await waitFor(() => expect(screen.getByTestId('slack-code-preview')).toHaveTextContent(/Agent\s*reviewer\s*Set here/))
  })

  it('sends false when turned off after an enabling save, before the config is read again', async () => {
    // The config query still answers "unset" after the first save: the off
    // edit must still reach the server, or auto-start stays on.
    const { save } = seed({})
    const sw = await toggle()
    fireEvent.click(sw)
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ conductor_mode: true })
    fireEvent.click(conductor())
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(save.mock.calls[1][0]).toMatchObject({ conductor_mode: false })
  })

  it('reads a stored on back and sends false when turned off', async () => {
    const { save } = seed({ conductor_mode: true })
    const sw = await toggle()
    await waitFor(() => expect(sw).toBeChecked())
    fireEvent.click(sw)
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).toMatchObject({ conductor_mode: false })
  })

  it('is disabled and says so when config.local.json pins the earlier key, which then decides code channels', async () => {
    const { save } = seed({
      code_channels: true,
      code_channel_dispatch: true,
      conductor_mode: false,
      code_channel_defaults: { folder: null, agent: null, model: null, reasoning_effort: null, conductor_mode: true },
      code_channel_conductor_mode_overlay_state: 'pinned',
      code_channel_dispatch_overlay_path: PATH,
    })
    const sw = await toggleWithCard()
    await waitFor(() => expect(sw).toHaveAttribute('aria-disabled', 'true'))
    expect(screen.getByTestId('slack-code-conductor-mode-overlay')).toHaveTextContent(/^New code channels start in conductor mode, set in ~\/\.kiro\/crew\/config\.local\.json/)
    // The pin beats the config.json off for code channels, as the bind reads it.
    expect(screen.getByTestId('slack-code-preview')).toHaveTextContent(/Agent\s*kirocrew-conductor\s*Conductor mode/)
    expect(screen.queryByTestId('slack-conductor-mode-code-channels')).toBeNull()
    fireEvent.click(screen.getByRole('switch', { name: 'Show thinking' }))
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).not.toHaveProperty('conductor_mode')
  })

  it('is disabled and says so when config.local.json pins slack.conductor_mode', async () => {
    seed({
      code_channels: true,
      code_channel_dispatch: true,
      conductor_mode: true,
      conductor_mode_overlay_state: 'pinned',
      code_channel_dispatch_overlay_path: PATH,
    })
    const sw = await toggle()
    await waitFor(() => expect(sw).toHaveAttribute('aria-disabled', 'true'))
    expect(sw).toBeChecked()
    expect(screen.getByTestId('slack-code-conductor-mode-overlay')).toHaveTextContent(/^On, set in ~\/\.kiro\/crew\/config\.local\.json, which overrides/)
  })

  it('says what code channels run when both keys are pinned to different values', async () => {
  seed({
    code_channels: true,
    code_channel_dispatch: true,
    conductor_mode: true,
    conductor_mode_overlay_state: 'pinned',
    code_channel_defaults: { folder: null, agent: 'reviewer', model: null, reasoning_effort: null, conductor_mode: false },
    code_channel_conductor_mode_overlay_state: 'pinned',
    code_channel_dispatch_overlay_path: PATH,
  })
  const sw = await toggleWithCard()
  await waitFor(() => expect(sw).toHaveAttribute('aria-disabled', 'true'))
  expect(screen.getByTestId('slack-code-conductor-mode-overlay')).toHaveTextContent(/^On, set in /)
  expect(screen.getByTestId('slack-code-conductor-mode-overlay-code-channels')).toHaveTextContent(/^New code channels do not start in conductor mode, set in ~\/\.kiro\/crew\/config\.local\.json/)
  expect(screen.getByTestId('slack-code-preview')).toHaveTextContent(/Agent\s*reviewer\s*Set here/)
})

it('shows one notice when both keys are pinned to the same value', async () => {
  seed({
    conductor_mode: true,
    conductor_mode_overlay_state: 'pinned',
    code_channel_defaults: { folder: null, agent: null, model: null, reasoning_effort: null, conductor_mode: true },
    code_channel_conductor_mode_overlay_state: 'pinned',
  })
  await toggle()
  await waitFor(() => expect(screen.getByTestId('slack-code-conductor-mode-overlay')).toBeInTheDocument())
  expect(screen.queryByTestId('slack-code-conductor-mode-overlay-code-channels')).toBeNull()
})

it('follows a pin that lands after the draft was seeded, not the kept draft', async () => {
    // Off when the page opened; then config.local.json pins the earlier key on and
    // the config is read again (Check again). The page keeps its draft, but the
    // card must preview the pinned value the bind and the save use.
    const { queryClient } = seed({ code_channels: true, code_channel_dispatch: true })
    expect(await toggleWithCard()).not.toBeChecked()
    vi.mocked(api.getSlackConfig).mockResolvedValue(config({
      code_channels: true,
      code_channel_dispatch: true,
      code_channel_defaults: { folder: null, agent: null, model: null, reasoning_effort: null, conductor_mode: true },
      code_channel_conductor_mode_overlay_state: 'pinned',
    }))
    await act(async () => { await queryClient.refetchQueries() })
    await waitFor(() => expect(conductor()).toHaveAttribute('aria-disabled', 'true'))
    expect(screen.getByTestId('slack-code-preview')).toHaveTextContent(/Agent\s*kirocrew-conductor\s*Conductor mode/)
    expect(within(screen.getByTestId('slack-code-defaults')).getByLabelText('Default agent')).toBeDisabled()
  })

  it('sends an edit a pin held back once the pin is gone, after an unrelated save', async () => {
    // Off when the page opened and turned on here; then config.local.json pins
    // it off and the config is read again (Check again).
    const { save, queryClient } = seed({ code_channels: true, code_channel_dispatch: true })
    fireEvent.click(await toggleWithCard())
    const stored = { code_channels: true, code_channel_dispatch: true }
    vi.mocked(api.getSlackConfig).mockResolvedValue(config({ ...stored, conductor_mode: false, conductor_mode_overlay_state: 'pinned' }))
    await act(async () => { await queryClient.refetchQueries() })
    await waitFor(() => expect(conductor()).toHaveAttribute('aria-disabled', 'true'))
    expect(conductor()).not.toBeChecked()
    // The save's refetch still reads the pin, and the workspace as disconnected.
    vi.mocked(api.getSlackConfig).mockResolvedValue(config({
      ...stored, connected: false, show_thinking: false, conductor_mode: false, conductor_mode_overlay_state: 'pinned',
    }))
    fireEvent.click(screen.getByRole('switch', { name: 'Show thinking' }))
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))
    expect(save.mock.calls[0][0]).not.toHaveProperty('conductor_mode')
    await screen.findByText('Not connected', undefined, CHAINED)
    // The pin is removed with the switch still stored unset: the toggle shows the edit.
    vi.mocked(api.getSlackConfig).mockResolvedValue(config({ ...stored, connected: false, show_thinking: false }))
    await act(async () => { await queryClient.refetchQueries() })
    await waitFor(() => expect(conductor()).toBeChecked())
    fireEvent.click(saveBtn())
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2))
    expect(save.mock.calls[1][0]).toMatchObject({ conductor_mode: true })
  })

  it.each([
    ['the earlier key', { code_channel_defaults: { folder: null, agent: 'ghost', model: null, reasoning_effort: null, conductor_mode: true } }],
    ['slack.conductor_mode', { conductor_mode: true, code_channel_defaults: { folder: null, agent: 'ghost', model: null, reasoning_effort: null } }],
  ])('is disabled with an error, and off everywhere, when config.local.json cannot be read (%s on)', async (_name, stored) => {
    seed({
      code_channels: true,
      ...stored,
      code_channel_warnings: ['agent_missing'],
      code_channel_conductor_mode_overlay_state: 'unreadable',
      conductor_mode_overlay_state: 'unreadable',
      code_channel_dispatch_overlay_path: PATH,
    })
    const sw = await toggleWithCard()
    await waitFor(() => expect(sw).toHaveAttribute('aria-disabled', 'true'))
    const note = screen.getByTestId('slack-code-conductor-mode-overlay')
    expect(note).toHaveAttribute('data-state', 'unreadable')
    expect(note).toHaveTextContent(/^Off: ~\/\.kiro\/crew\/config\.local\.json can't be read, so this switch is off and can't be changed here/)
    // The toggle draws the value in force (off), not the stored on, and the
    // code-channel note does not claim code channels still start in conductor mode.
    expect(sw).not.toBeChecked()
    expect(screen.queryByTestId('slack-conductor-mode-code-channels')).toBeNull()
    // Whether config.local.json turns the switch off is unknown, so it counts as
    // off everywhere (the bind, the save, this card): the default agent is what
    // runs, its picker is usable and its stale warning shows.
    expect(within(screen.getByTestId('slack-code-defaults')).getByLabelText('Default agent')).not.toBeDisabled()
    expect(screen.getByText(/“ghost” is no longer installed/)).toBeInTheDocument()
    expect(screen.queryByTestId('slack-code-conductor-helpers-off')).toBeNull()
    expect(screen.getByTestId('slack-code-preview')).not.toHaveTextContent('Conductor mode')
  })
})
