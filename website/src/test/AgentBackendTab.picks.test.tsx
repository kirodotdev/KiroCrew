/**
 * Settings > Agent Harness, where a harness is picked: the Default harness menu and
 * the Bot harnesses list. A pick saves at once, a harness that may run tools unasked
 * is confirmed first, and a cancelled or refused pick leaves the old one showing.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react'

const mockApi = vi.hoisted(() => ({
  kirocrewConfig: vi.fn(),
  patchConfig: vi.fn(),
  acpBackends: vi.fn(),
  acpBackendRecheck: vi.fn(),
  kasLoginStatus: vi.fn(),
  kiroPrerequisite: vi.fn(),
  members: vi.fn(),
  updateKirocrewAgent: vi.fn(),
  kasBundleStatus: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))
const schemaValues = vi.hoisted(() => ({ list: ['kas', 'claude', 'codex', 'pi'] }))
vi.mock('../components/settingRef/useConfigSchema', () => ({
  useConfigSchema: () => schemaWith(schemaValues.list),
}))
vi.mock('../pages/developer/KiroAccountStatusLine', () => ({ KiroAccountStatusLine: () => null }))
vi.mock('../pages/developer/KasBundleCard', async importOriginal => ({
  ...(await importOriginal<typeof import('../pages/developer/KasBundleCard')>()),
  KasBundleCard: () => null,
}))
// jsdom answers no pointer query, and the native select is what a test can drive.
vi.mock('../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => true }))

import { ApiError } from '../api/apiError'
import type { CrewmateHarnessReadout } from '../api/client'
import { openDefaultMenu, pickDefault, probeRow, row, schemaWith, wrap, wrapWithClient } from './AgentBackendTabTestUtils'

const bot = (name: string, over: Record<string, unknown> = {}) =>
  ({ name, slug: name, slot_key: '', running: false, model: '', ...over })
let readout: CrewmateHarnessReadout
let saved: string

beforeEach(() => {
  vi.resetAllMocks()
  Element.prototype.scrollIntoView = vi.fn()
  schemaValues.list = ['kas', 'claude', 'codex', 'pi']
  saved = 'kas'
  readout = {
    harness: 'kas', source: 'settings', settings_harness: 'kas', kept_on_kas: [], bots_need_sign_in: false,
    pins: { nova: 'codex' }, harnesses: ['claude', 'codex', 'kas', 'pi'],
  }
  mockApi.kirocrewConfig.mockImplementation(async () => ({ agent: { acp_backend: saved } }))
  mockApi.patchConfig.mockImplementation(async (_key: string, value: string) => { saved = value; return {} })
  mockApi.acpBackends.mockImplementation(async () => ({
    backends: ['kas', 'claude', 'codex', 'pi'].map(id => probeRow(id)),
    crewmate_harness: readout,
  }))
  mockApi.kasLoginStatus.mockResolvedValue({ authenticated: true })
  mockApi.kiroPrerequisite.mockResolvedValue({})
  mockApi.members.mockResolvedValue({ members: [bot('atlas'), bot('nova')] })
  // As the server does: the record holds the pick, and the next read says so.
  mockApi.updateKirocrewAgent.mockImplementation(async (name: string, body: { acp_backend: string }) => {
    const pins = { ...readout.pins }
    if (body.acp_backend) pins[name] = body.acp_backend
    else delete pins[name]
    readout = { ...readout, pins }
    return { ok: true }
  })
})
afterEach(cleanup)

const refusedModel = () =>
  new ApiError(400, 'no such model', JSON.stringify({ error: 'no such model', code: 'invalid_model' }))
const section = () => screen.getByTestId('default-harness')
const picker = (name: string) => within(screen.getByTestId(`bot-row-${name}`)).getByRole('combobox') as HTMLSelectElement
const pickFor = (name: string, value: string) => fireEvent.change(picker(name), { target: { value } })
/** The words the row's picker shows. */
const shows = (name: string) => picker(name).options[picker(name).selectedIndex]?.textContent
const ready = async () => {
  wrap()
  await screen.findByTestId('bot-row-atlas')
}

describe('Default harness', () => {
  it('asks before Claude Code, and Cancel keeps the old default', async () => {
    await ready()
    openDefaultMenu()
    fireEvent.click(screen.getByRole('menuitemradio', { name: /Claude Code/ }))
    const dialog = await screen.findByRole('dialog', { name: 'Confirm Claude Code tool use' })
    expect(dialog).toHaveTextContent('Claude Code can read files, and use connected tools (MCP) that your Claude settings already allow, without asking you.')
    expect(dialog).toHaveTextContent('This applies to chats and bots that use the default harness.')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(mockApi.patchConfig).not.toHaveBeenCalled()
    expect(within(section()).getByRole('button')).toHaveTextContent('Kiro Agent')
    expect(within(section()).queryByText('Saved.')).toBeNull()
  })

  it('saves Claude Code on Accept, and moves the mark and the bots that follow it', async () => {
    await ready()
    mockApi.patchConfig.mockImplementation(async (_key: string, value: string) => {
      saved = value
      readout = { ...readout, harness: value, settings_harness: value }
      return {}
    })
    await pickDefault('Claude Code')
    expect(await within(section()).findByText('Saved.')).toBeInTheDocument()
    expect(mockApi.patchConfig).toHaveBeenCalledWith('agent.acp_backend', 'claude')
    expect(row('Claude Code')).toHaveAttribute('aria-current', 'true')
    await waitFor(() => expect(shows('atlas')).toBe('Default (Claude Code)'))
    expect(shows('nova')).toBe('OpenAI Codex')
  })

  it('saves any other harness with no question', async () => {
    await ready()
    await pickDefault('Pi')
    expect(await within(section()).findByText('Saved.')).toBeInTheDocument()
    expect(mockApi.patchConfig).toHaveBeenCalledWith('agent.acp_backend', 'pi')
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('keeps the old default showing when the save is refused', async () => {
    await ready()
    mockApi.patchConfig.mockRejectedValue(new ApiError(409, 'no', JSON.stringify({ code: 'acp_backend_sandbox_refused' })))
    await pickDefault('Pi')
    expect(await screen.findByText('Could not save the agent backend.')).toBeInTheDocument()
    expect(within(section()).getByRole('button')).toHaveTextContent('Kiro Agent')
    expect(within(section()).queryByText('Saved.')).toBeNull()
  })

  it("says why in the policy's words when a policy denies the default", async () => {
    mockApi.acpBackends.mockImplementation(async () => ({
      backends: [probeRow('kas', { policy_denied: true, policy_refusal: 'Your company allows no agent here.' })],
      crewmate_harness: readout,
    }))
    wrap()
    const warning = await screen.findByTestId('default-harness-blocked')
    expect(warning).toHaveTextContent('Your company allows no agent here.')
    expect(within(warning).queryByText('Ask the agent')).toBeNull()
  })

  it.each([[true, false], [false, true]])('with a key signing Kiro Agent in: %s, says signed out: %s', async (keyInUse, said) => {
    mockApi.kasLoginStatus.mockResolvedValue({ authenticated: false })
    mockApi.kasBundleStatus.mockResolvedValue({ api_key_in_use: keyInUse })
    const { qc } = wrapWithClient()
    await screen.findByTestId('bot-row-atlas')
    // Two reads in a row: the engine is asked only once the sign-in read says "signed out".
    await waitFor(() => expect(qc.getQueryState(['kas-bundle'])?.status).toBe('success'), { timeout: 5000 })
    openDefaultMenu()
    // The page reads that answer in the same notification, so one flush settles both cases.
    await act(async () => {})
    expect(screen.queryAllByText('Not signed in to Kiro.')).toHaveLength(said ? 1 : 0)
  })

  it('jumps to the setup list from the link and from the last menu row, with the focus', async () => {
    await ready()
    const title = screen.getByRole('heading', { name: 'Set up harnesses' })
    fireEvent.click(within(section()).getByRole('link', { name: 'Set up harnesses' }))
    expect(title).toHaveFocus()
    title.blur()
    openDefaultMenu()
    // An action, not one of the choices.
    fireEvent.click(screen.getByRole('menuitem', { name: 'Add harness option' }))
    await waitFor(() => expect(title).toHaveFocus())
    expect(screen.queryByRole('menu')).toBeNull()
    expect(mockApi.patchConfig).not.toHaveBeenCalled()
  })
})

describe('Bot harnesses', () => {
  it('saves a pick at once and says so on that row', async () => {
    await ready()
    expect(shows('atlas')).toBe('Default (Kiro Agent)')
    pickFor('atlas', 'codex')
    const atlas = screen.getByTestId('bot-row-atlas')
    expect(await within(atlas).findByText('Saved.')).toBeInTheDocument()
    expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('atlas', { acp_backend: 'codex' })
    await waitFor(() => expect(shows('atlas')).toBe('OpenAI Codex'))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('asks before Claude Code for the bot by name, and Cancel keeps the old pick', async () => {
    await ready()
    pickFor('nova', 'claude')
    const dialog = await screen.findByRole('dialog', { name: 'Confirm Claude Code tool use' })
    expect(dialog).toHaveTextContent('This applies to nova.')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(picker('nova')).toHaveFocus())
    expect(mockApi.updateKirocrewAgent).not.toHaveBeenCalled()
    expect(shows('nova')).toBe('OpenAI Codex')
    pickFor('nova', 'claude')
    fireEvent.click(await screen.findByRole('button', { name: 'Accept' }))
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('nova', { acp_backend: 'claude' }))
  })

  it('goes back to the default with no question, even when that is Claude Code', async () => {
    saved = 'claude'
    readout = { ...readout, harness: 'claude', settings_harness: 'claude' }
    await ready()
    pickFor('nova', '\u0000simple-select-empty')
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('nova', { acp_backend: '' }))
    expect(screen.queryByRole('dialog')).toBeNull()
    await waitFor(() => expect(shows('nova')).toBe('Default (Claude Code)'))
  })

  it("shows the server's reason for a refused pick and keeps the old one", async () => {
    await ready()
    const reason = 'nova is in the middle of a reply. Wait for it to finish, or stop it, then change the agent harness.'
    mockApi.updateKirocrewAgent.mockRejectedValue(new ApiError(409, reason, JSON.stringify({ error: reason, code: 'crewmate_harness_busy' })))
    pickFor('nova', 'pi')
    const nova = screen.getByTestId('bot-row-nova')
    expect(await within(nova).findByTestId('bot-pick-refused')).toHaveTextContent(reason)
    expect(shows('nova')).toBe('OpenAI Codex')
    expect(within(nova).queryByText('Saved.')).toBeNull()
  })

  it('clears only the model the gateway refuses on the new harness, and says so', async () => {
    mockApi.members.mockResolvedValue({ members: [bot('atlas', { model: 'claude-opus-5', worker_model: 'gpt-x' })] })
    mockApi.updateKirocrewAgent.mockImplementation(async (_name: string, body: { model?: string }) => {
      if (body.model !== '') throw refusedModel()
      return { ok: true }
    })
    await ready()
    pickFor('atlas', 'codex')
    expect(await screen.findByTestId('bot-pick-models')).toHaveTextContent('Model goes back to Inherited.')
    expect(mockApi.updateKirocrewAgent.mock.calls).toEqual([
      ['atlas', { acp_backend: 'codex' }], ['atlas', { acp_backend: 'codex', model: '' }],
    ])
  })

  it('keeps a model the gateway accepts, "Default" included', async () => {
    mockApi.members.mockResolvedValue({ members: [bot('atlas'), bot('nova', { model: 'gpt-x' })] })
    await ready()
    pickFor('nova', '\u0000simple-select-empty')
    expect(await within(screen.getByTestId('bot-row-nova')).findByText('Saved.')).toBeInTheDocument()
    expect(mockApi.updateKirocrewAgent.mock.calls).toEqual([['nova', { acp_backend: '' }]])
    expect(screen.queryByTestId('bot-pick-models')).toBeNull()
  })

  it('gives up when clearing the model does not help', async () => {
    mockApi.updateKirocrewAgent.mockRejectedValue(refusedModel())
    await ready()
    pickFor('atlas', 'codex')
    expect(await screen.findByTestId('bot-pick-refused')).toHaveTextContent('no such model')
    expect(mockApi.updateKirocrewAgent).toHaveBeenCalledTimes(2)
  })

  it('shows four of many bots, own picks first, and filters them all once opened', async () => {
    mockApi.members.mockResolvedValue({ members: ['atlas', 'bee', 'cat', 'dog', 'elk', 'nova'].map(n => bot(n)) })
    await ready()
    const names = () => screen.getAllByTestId(/^bot-row-/).map(el => el.dataset.testid?.slice(8))
    expect(names()).toEqual(['nova', 'atlas', 'bee', 'cat'])
    fireEvent.click(screen.getByRole('button', { name: 'Show 2 more' }))
    expect(names()).toEqual(['nova', 'atlas', 'bee', 'cat', 'dog', 'elk'])
    fireEvent.change(screen.getByRole('textbox', { name: 'Filter bots' }), { target: { value: 'EL' } })
    expect(names()).toEqual(['elk'])
    // A row keeps its place when its pick changes.
    fireEvent.change(screen.getByRole('textbox', { name: 'Filter bots' }), { target: { value: '' } })
    pickFor('elk', 'pi')
    await waitFor(() => expect(shows('elk')).toBe('Pi'))
    expect(names()).toEqual(['nova', 'atlas', 'bee', 'cat', 'dog', 'elk'])
    fireEvent.click(screen.getByRole('button', { name: 'Show less' }))
    expect(names()).toHaveLength(4)
  })

  it('says so when the older setting for all bots decides, never "Default"', async () => {
    readout = { ...readout, harness: 'claude', source: 'legacy' }
    await ready()
    expect(screen.getByTestId('bots-harness-legacy')).toHaveTextContent(
      "Bots without their own choice don't use the default above yet, because your config file sets Claude Code for them. To use the default, remove member_acp_backend from config.json or config.local.json.",
    )
    expect(shows('atlas')).toBe('Inherited from your config file (Claude Code)')
    expect(within(picker('atlas')).queryByText(/^Default/)).toBeNull()
  })

  it('names what each bot really gets, and keeps a pick that cannot run here', async () => {
    saved = 'claude'
    readout = { ...readout, harness: 'claude', settings_harness: 'claude', kept_on_kas: ['atlas'], inherits_kas: ['atlas'], pins: { nova: 'goose' } }
    await ready()
    expect(shows('atlas')).toBe('Default (Kiro Agent)')
    expect(shows('nova')).toBe('goose (unavailable)')
  })

  it('offers a bot no harness that is not installed, and keeps a stored one by name', async () => {
    mockApi.acpBackends.mockImplementation(async () => ({
      backends: ['kas', 'claude', 'codex', 'pi'].map(id =>
        probeRow(id, id === 'pi' || id === 'codex' ? { installed: 'missing' } : {})),
      crewmate_harness: readout,
    }))
    await ready()
    expect([...picker('atlas').options].map(o => o.textContent)).toEqual(['Default (Kiro Agent)', 'Claude Code', 'Kiro Agent'])
    expect(shows('nova')).toBe('OpenAI Codex (unavailable)')
  })

  it('says what "Default" would give a bot that has a pick', async () => {
    readout = { ...readout, harness: 'claude', settings_harness: 'claude', inherits_kas: ['nova'] }
    await ready()
    expect(picker('nova').options[0]).toHaveTextContent('Default (Kiro Agent)')
    expect(picker('atlas').options[0]).toHaveTextContent('Default (Claude Code)')
  })

  it('reads a bot name that is also an object property as no pick', async () => {
    mockApi.members.mockResolvedValue({ members: [bot('atlas'), bot('constructor')] })
    await ready()
    expect(shows('constructor')).toBe('Default (Kiro Agent)')
  })

  it('says the older setting decides with no bot to list', async () => {
    readout = { ...readout, harness: 'claude', source: 'legacy' }
    mockApi.members.mockResolvedValue({ members: [] })
    wrap()
    expect(await screen.findByTestId('bots-harness-legacy')).toHaveTextContent('Claude Code')
    expect(screen.queryByTestId('bots-harness-list')).toBeNull()
  })

  it('still says the older setting decides on a gateway that sends no picks', async () => {
    readout = { harness: 'claude', source: 'legacy', settings_harness: 'kas' }
    wrap()
    expect(await screen.findByTestId('bots-harness-legacy')).toHaveTextContent('Claude Code')
  })

  it('shows no list on a gateway that does not say what each bot picked', async () => {
    readout = { harness: 'kas', source: 'settings', settings_harness: 'kas' }
    wrap()
    await waitFor(() => expect(row('Kiro Agent')).toBeInTheDocument())
    await waitFor(() => expect(mockApi.members).toHaveBeenCalled())
    expect(screen.queryByTestId('bots-harness-list')).toBeNull()
  })
})

describe('Set up harnesses', () => {
  it('says how to sign in, and claims no more than "installed" where nobody checked', async () => {
    mockApi.acpBackends.mockResolvedValue({
      backends: [
        probeRow('kas'),
        probeRow('pi', { auth: { sign_in_remedy: 'x', signs_in_separately: true, sign_in_steps: ['pi', '/login'] } }),
      ],
    })
    wrap()
    await waitFor(() => expect(row('Pi')).toBeInTheDocument())
    fireEvent.click(row('Pi'))
    const detail = screen.getByTestId('agent-harness-detail')
    expect(await within(detail).findByText('Pi is installed.')).toBeInTheDocument()
    expect(within(detail).getByTestId('agent-harness-sign-in')).toHaveTextContent(
      "To sign in, run pi in a terminal on the gateway host, then type /login. The gateway owner can open one in the Terminal panel, where that panel is on. Kiro Crew can't check this sign-in for you.",
    )
    fireEvent.click(row('Pi'))
    expect(screen.queryByTestId('agent-harness-detail')).toBeNull()
  })
})

describe('A harness profile', () => {
  // A second sign-in of Claude Code under its own id: it runs Claude Code, so it is
  // named and asked about as Claude Code.
  const PROFILE = 'Claude Code · claude-work'
  beforeEach(() => {
    schemaValues.list = ['kas', 'claude', 'codex', 'pi', 'claude-work']
    readout = { ...readout, harnesses: [...(readout.harnesses ?? []), 'claude-work'] }
    mockApi.kirocrewConfig.mockImplementation(async () => ({
      agent: {
        acp_backend: saved,
        harness_profiles: { 'claude-work': { base: 'claude', env: { CLAUDE_CONFIG_DIR: '~/.claude-work' } } },
        harness_profile_sign_in: { 'claude-work': 'CLAUDE_CONFIG_DIR="$HOME/.claude-work" claude' },
        harness_profile_dir: { 'claude-work': '~/.claude-work' },
      },
    }))
    mockApi.acpBackends.mockImplementation(async () => ({
      backends: ['kas', 'codex', 'pi'].map(id => probeRow(id)).concat(
        probeRow('claude', { auth: { sign_in_remedy: 'x', signs_in_separately: true, sign_in_steps: ['claude', '/login'] } }),
      ),
      crewmate_harness: readout,
    }))
  })

  it('is offered as the default by its own name and asked about as Claude Code', async () => {
    await ready()
    openDefaultMenu()
    const option = await screen.findByRole('menuitemradio', { name: new RegExp(PROFILE) })
    expect(within(option).getByTestId('harness-logo-claude')).toBeInTheDocument()
    fireEvent.click(option)
    const dialog = await screen.findByRole('dialog', { name: `Confirm ${PROFILE} tool use` })
    expect(dialog).toHaveTextContent('use connected tools (MCP) that your Claude settings already allow')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Accept' }))
    await waitFor(() => expect(mockApi.patchConfig).toHaveBeenCalledWith('agent.acp_backend', 'claude-work'))
  })

  it('is offered to a bot by its own name and asked about first', async () => {
    await ready()
    expect([...picker('atlas').options].map(o => o.textContent)).toContain(PROFILE)
    pickFor('atlas', 'claude-work')
    const dialog = await screen.findByRole('dialog', { name: `Confirm ${PROFILE} tool use` })
    expect(dialog).toHaveTextContent('This applies to atlas.')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Accept' }))
    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalledWith('atlas', { acp_backend: 'claude-work' }))
  })

  it('names a profile default by its own id in a bot\u2019s "Default", so a cut label still tells it apart', async () => {
    readout = { ...readout, harness: 'claude-work' }
    await ready()
    await waitFor(() => expect(shows('atlas')).toBe('Default (claude-work)'))
  })

  it("shows its own sign-in step, never the base's default sign-in", async () => {
    await ready()
    fireEvent.click(row(PROFILE))
    const detail = screen.getByTestId('agent-harness-detail')
    expect(within(detail).getByTestId('agent-harness-profile-sign-in')).toBeInTheDocument()
    expect(within(detail).queryByTestId('agent-harness-sign-in')).toBeNull()
  })
})
