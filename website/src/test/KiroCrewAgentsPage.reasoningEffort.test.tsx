/**
 * The crewmate editor's model field comes with a REASONING EFFORT pin.
 *
 * A crew could pin the expensive model and then not say how hard it should think,
 * so the two halves of one decision lived on different surfaces (the model on the
 * crew, the effort on a chat slot the crew may not even have — a scheduled or
 * webhook-woken crew has no slot at all).
 *
 * The control is gated on the model the crew will actually run on, the same way
 * the chat picker is: offering a level on a model the backend drops it for is a
 * control that silently does nothing. The one exception is a pin already stored
 * on such a model — the select stays so it can be cleared without first putting
 * the old model back.
 *
 * SimpleSelect is stubbed with a plain listbox for the reason documented at
 * length in CrewEditorSelect.test.tsx: Radix commits discrete events through
 * `flushSync`, which React refuses inside Testing Library's `act()`.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import dashboardReducer from '../store/dashboardSlice'
import chatReducer from '../store/chatSlice'
import notificationsReducer from '../store/notificationsSlice'
import { acpBackendName } from '../api/acpBackend'
import { i18nT } from '../i18n/t'

globalThis.ResizeObserver = class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as typeof ResizeObserver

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
    motion: new Proxy({}, {
      get: (_t, tag: string) => {
        if (!cache.has(tag)) cache.set(tag, make(tag))
        return cache.get(tag)
      },
    }),
    AnimatePresence: ({ children }: { children?: React.ReactNode }) =>
      React.createElement(React.Fragment, null, children),
    useReducedMotion: () => false,
  }
})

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
  createChatSlot: vi.fn(),
  models: vi.fn(),
}))

vi.mock('../api/client', () => ({ api: mockApi }))

vi.mock('../components/SimpleSelect', () => ({
  default: ({
    options, value, onChange, optionLabels, 'aria-label': ariaLabel,
  }: {
    options: string[]
    value: string
    onChange: (v: string) => void
    optionLabels?: string[]
    'aria-label'?: string
  }) => (
    <div>
      <button
        type="button"
        role="combobox"
        aria-label={ariaLabel}
        aria-expanded={false}
        // Required alongside aria-expanded for the role; the stub is a plain
        // listbox, so the options it controls are its own siblings.
        aria-controls={`${ariaLabel}-options`}
      >
        {optionLabels?.[options.indexOf(value)] ?? value}
      </button>
      <div id={`${ariaLabel}-options`}>
        {options.map((o, i) => (
          <button
            key={o || 'inherit'}
            type="button"
            role="option"
            aria-selected={o === value}
            // The effort select's inherit choice is the EMPTY string, which is a
            // real value here (clear the pin), so it needs a name to be clickable.
            onClick={() => onChange(o)}
          >
            {optionLabels?.[i] ?? o}
          </button>
        ))}
      </div>
    </div>
  ),
}))

import KiroCrewAgentsPage from '../pages/KiroCrewAgentsPage'

/** Opening the editor is a lazy `CrewEditorModal` chunk import followed by a
 *  fresh-roster read (`staleTime: 0`) before the dialog renders, which can
 *  outlast RTL's 1s default on a loaded runner. An explicit deadline. */
const EDITOR_OPEN_TIMEOUT_MS = 5000

const REVIEWER = {
  name: 'reviewer',
  kiro_agent: 'reviewer-agent',
  workspace: 'default',
  memory_store: 'default',
  model: 'claude-opus-5',
  reasoning_effort: 'max',
}

function renderPage() {
  const store = configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <MemoryRouter>
          <KiroCrewAgentsPage />
        </MemoryRouter>
      </Provider>
    </QueryClientProvider>,
  )
}

/** The Model pane's list and effort answer arrive through a chain: resolved-model names the pin's
 *  backend, then that backend's model list loads (or refetches, after a Retry). */
const PIN_CHAIN = { timeout: 5000 }

/** Render the roster with one crew shaped by `crew`, then open its editor. */
async function openModelPane(crew: Record<string, unknown>): Promise<HTMLElement> {
  mockApi.kirocrewAgents.mockResolvedValue({
    agents: [{ ...REVIEWER, ...crew }],
    default_agent: 'kirocrew',
  })
  renderPage()
  await waitFor(() => expect(screen.getAllByTestId('crew-card')).toHaveLength(1))
  fireEvent.click(screen.getByRole('button', { name: 'Edit bot reviewer' }))
  // The model and its effort live on General, the section the editor opens on.
  const sheet = await screen.findByTestId('crew-editor-next-dialog', {}, { timeout: EDITOR_OPEN_TIMEOUT_MS })
  // The stored crew is copied into the form by an effect after the dialog mounts; until then
  // the form differs from the crew and shows the unsaved note.
  await waitFor(() => expect(within(sheet).queryByTestId('next-unsaved-note')).toBeNull(), PIN_CHAIN)
  return sheet
}

/** The one select labelled `label`, scoped so a shared option label (both the
 *  model and the effort select offer "Inherited") cannot resolve ambiguously.
 *  The stub renders a trigger and its options as siblings in one wrapper. */
function selectScope(sheet: HTMLElement, label: string) {
  const trigger = within(sheet).getByRole('combobox', { name: label })
  return within(trigger.parentElement as HTMLElement)
}

beforeEach(() => {
  vi.clearAllMocks()
  mockApi.agentsInstalled.mockResolvedValue([{ name: 'reviewer-agent' }])
  mockApi.workspaces.mockResolvedValue({ workspaces: [{ name: 'default' }] })
  mockApi.kirocrewConfig.mockResolvedValue({ memory_stores: { default: {} } })
  mockApi.agentResolvedModel.mockResolvedValue({
    model: 'claude-opus-5',
    pinned: true,
    kiro_agent: 'reviewer-agent',
    reasoning_effort: 'max',
    effort_pinned: true,
  })
  mockApi.models.mockResolvedValue([{ model_name: 'claude-opus-5' }, { model_name: 'claude-haiku-4.5' }])
  mockApi.createKirocrewAgent.mockResolvedValue({})
  mockApi.updateKirocrewAgent.mockResolvedValue({})
  mockApi.deleteKirocrewAgent.mockResolvedValue({})
  mockApi.setDefaultAgent.mockResolvedValue({})
})

describe('crew editor — reasoning effort pin', () => {
  it('shows the stored level on a model that reasons', async () => {
    const sheet = await openModelPane({})
    const select = within(sheet).getByRole('combobox', { name: 'Edit reasoning effort' })
    expect(select).toHaveTextContent('Max')
  })

  it('reports where the effort resolves from, not just which level', async () => {
    // The pane already did this for model. Without the same readout for effort a
    // user cannot tell "this crew pins max" from "your global default is max",
    // which are different facts with different blast radius.
    const sheet = await openModelPane({})
    const line = await waitFor(() => within(sheet).getByText(/Thinking at Max/))
    expect(line.parentElement).toHaveTextContent('chosen for this bot')
  })

  it('sends the level on save', async () => {
    const sheet = await openModelPane({})
    fireEvent.click(selectScope(sheet, 'Edit reasoning effort').getByRole('option', { name: 'High' }))
    fireEvent.click(within(sheet).getByText('Save changes'))

    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalled())
    const [, body] = mockApi.updateKirocrewAgent.mock.calls[0]
    expect(body.reasoning_effort).toBe('high')
  })

  it('sends an empty string when the pin is cleared, so clearing is a real write', async () => {
    // A skipped field would make clearing impossible: the server only writes the
    // keys the body carries.
    const sheet = await openModelPane({})
    fireEvent.click(
      selectScope(sheet, 'Edit reasoning effort').getByRole('option', { name: 'Inherited' }),
    )
    fireEvent.click(within(sheet).getByText('Save changes'))

    await waitFor(() => expect(mockApi.updateKirocrewAgent).toHaveBeenCalled())
    const [, body] = mockApi.updateKirocrewAgent.mock.calls[0]
    expect(body.reasoning_effort).toBe('')
  })

  it('hides the control on a model that takes no effort', async () => {
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'claude-haiku-4.5',
      pinned: true,
      kiro_agent: 'reviewer-agent',
      reasoning_effort: '',
      effort_pinned: false,
    })
    const sheet = await openModelPane({ model: 'claude-haiku-4.5', reasoning_effort: '' })

    expect(
      within(sheet).queryByRole('combobox', { name: 'Edit reasoning effort' }),
    ).not.toBeInTheDocument()
    // And no resolution readout either — there is nothing to resolve.
    expect(within(sheet).queryByText(/Thinking at/)).not.toBeInTheDocument()
    // But it SAYS so: an absent control with no explanation is the complaint
    // this feature started from.
    expect(
      within(sheet).getByText(/claude-haiku-4\.5 takes no reasoning effort/),
    ).toBeInTheDocument()
  })

  it('says nothing extra about a model chosen for this mate', async () => {
    const sheet = await openModelPane({})
    await waitFor(() => within(sheet).getByText(/Thinking at Max/))
    expect(within(sheet).queryByTestId('next-model-uses-line')).not.toBeInTheDocument()
  })

  it('names the model in use when none is chosen for this mate', async () => {
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'claude-opus-5',
      pinned: false,
      kiro_agent: 'reviewer-agent',
      reasoning_effort: '',
      effort_pinned: false,
    })
    const sheet = await openModelPane({ model: '', reasoning_effort: '' })
    expect(await within(sheet).findByTestId('next-model-uses-line')).toHaveTextContent(
      'Uses claude-opus-5.',
    )
  })

  it('does not call a model the template pins "your default"', async () => {
    // No model on the mate, but its template (reviewer-agent) pins one: the
    // resolver's tier 2 answers, with `pinned` still false because the MATE
    // pins nothing. Changing the default in Settings would not move this mate,
    // so the line must not say the model is the user's default.
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'claude-sonnet-5',
      pinned: false,
      kiro_agent: 'reviewer-agent',
      reasoning_effort: '',
      effort_pinned: false,
    })
    const sheet = await openModelPane({ model: '', reasoning_effort: '' })
    const line = await within(sheet).findByTestId('next-model-uses-line')
    expect(line).toHaveTextContent('Uses claude-sonnet-5.')
    expect(line).not.toHaveTextContent(/default/i)
  })

  it('says the model is picked automatically when no default is set either', async () => {
    mockApi.agentResolvedModel.mockResolvedValue({
      model: '',
      pinned: false,
      kiro_agent: 'reviewer-agent',
      reasoning_effort: '',
      effort_pinned: false,
    })
    const sheet = await openModelPane({ model: '', reasoning_effort: '' })
    const line = await within(sheet).findByTestId('next-model-uses-line')
    expect(line).toHaveTextContent('Picked automatically.')
    expect(line).not.toHaveTextContent(/default/i)
    expect(line).not.toHaveTextContent('Inherited')
  })

  it('explains that a model must be chosen before an effort can be', async () => {
    // The common shape of a fresh crew: it pins no model, and nothing else pins
    // one either, so the backend chooses and no level can be applied. Silently
    // hiding the control here is what would make the feature look missing in the
    // very configuration most crews start in.
    mockApi.agentResolvedModel.mockResolvedValue({
      model: '',
      pinned: false,
      kiro_agent: 'reviewer-agent',
      reasoning_effort: '',
      effort_pinned: false,
    })
    const sheet = await openModelPane({ model: '', reasoning_effort: '' })

    expect(
      within(sheet).queryByRole('combobox', { name: 'Edit reasoning effort' }),
    ).not.toBeInTheDocument()
    expect(
      within(sheet).getByText('Pick a model to set a reasoning effort.'),
    ).toBeInTheDocument()
  })

  it('keeps the control, and says the pin is ignored, when a stored pin cannot apply', async () => {
    // Reachable by pinning a level and then switching the model: hiding the
    // select outright would strand the value with no way to clear it, and saying
    // nothing would leave a stored level that never takes effect looking active.
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'claude-haiku-4.5',
      pinned: true,
      kiro_agent: 'reviewer-agent',
      reasoning_effort: 'max',
      effort_pinned: true,
    })
    const sheet = await openModelPane({ model: 'claude-haiku-4.5', reasoning_effort: 'max' })

    expect(
      within(sheet).getByRole('combobox', { name: 'Edit reasoning effort' }),
    ).toBeInTheDocument()
    expect(
      within(sheet).getByText(/claude-haiku-4\.5 takes no reasoning effort and ignores this one/),
    ).toBeInTheDocument()
    // The warning owns this state; the readout must not repeat it in weaker words
    // ("there is none to set" would also be false — one IS set, it is ignored).
    expect(
      within(sheet).queryByText(/takes no reasoning effort\./),
    ).not.toBeInTheDocument()
  })

  it('does not claim "Inherited" is a model that takes no effort', async () => {
    // Reachable by pinning an effort and then clearing the model: the stranded-pin
    // warning used to substitute the "Inherited" LABEL for {{model}}, producing a
    // sentence that names no model and states nothing true.
    mockApi.agentResolvedModel.mockResolvedValue({
      model: '',
      pinned: false,
      kiro_agent: 'reviewer-agent',
      reasoning_effort: 'max',
      effort_pinned: true,
    })
    const sheet = await openModelPane({ model: '', reasoning_effort: 'max' })

    // The select stays, so the stranded pin can still be cleared.
    expect(
      within(sheet).getByRole('combobox', { name: 'Edit reasoning effort' }),
    ).toBeInTheDocument()
    expect(
      within(sheet).getByText(/This effort is ignored until a model is chosen/),
    ).toBeInTheDocument()
    expect(within(sheet).queryByText(/Inherited takes no reasoning effort/)).not.toBeInTheDocument()
  })

  it('stops trusting the saved resolution once the model pin is cleared', async () => {
    // `resolved` describes the SAVED state. A crew that pins claude-opus-5 resolves
    // to it, so switching the select to Inherited and reading resolved.model would
    // keep offering an effort control on the strength of a model the crew is about
    // to stop using -- and the level would be dropped at spawn if the inherit chain
    // lands somewhere that takes none. Until the write happens nothing here can
    // know, so the pane must report unresolved.
    const sheet = await openModelPane({})
    expect(
      within(sheet).getByRole('combobox', { name: 'Edit reasoning effort' }),
    ).toBeInTheDocument()

    fireEvent.click(selectScope(sheet, 'Edit default model').getByRole('option', { name: 'Inherited' }))

    await waitFor(() =>
      expect(
        within(sheet).getByText(/This effort is ignored until a model is chosen/),
      ).toBeInTheDocument(),
    )
    // Not the "that model takes none" sentence: no model is named, because none
    // is known.
    expect(within(sheet).queryByText(/claude-opus-5 takes no reasoning effort/)).not.toBeInTheDocument()
  })

  it('follows the PENDING model pick, not the saved one', async () => {
    // The gate has to move with the select: choosing Haiku and only then being
    // told the effort no longer applies is one save too late.
    const sheet = await openModelPane({})
    expect(
      within(sheet).getByRole('combobox', { name: 'Edit reasoning effort' }),
    ).toBeInTheDocument()

    const modelPane = selectScope(sheet, 'Edit default model')
    fireEvent.click(modelPane.getByRole('option', { name: 'claude-haiku-4.5' }))

    await waitFor(() =>
      expect(
        within(sheet).getByText(/claude-haiku-4\.5 takes no reasoning effort and ignores this one/),
      ).toBeInTheDocument(),
    )
  })
})

describe('crew editor — an Inherited model on another harness\'s member route (#25821)', () => {
  // `model` is resolved on the configured backend; the crew's own sessions run the
  // member route, so the effort control is judged by `harness_model`.
  it.each(['claude', 'goose', 'pi'])('offers effort when the model the %s route resolves takes it', async (harness) => {
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'claude-haiku-4.5', harness_model: 'claude-opus-5', harness, acp_backend: '',
      pinned: false, kiro_agent: 'reviewer-agent', reasoning_effort: '', effort_pinned: false,
    })
    const sheet = await openModelPane({ model: '', reasoning_effort: '' })

    expect(await within(sheet).findByRole('combobox', { name: 'Edit reasoning effort' }, PIN_CHAIN)).toBeInTheDocument()
    // The line names the same model the effort control was judged by.
    expect(within(sheet).getByTestId('next-model-uses-line')).toHaveTextContent('Uses claude-opus-5.')
  })

  it.each(['claude', 'goose', 'pi'])('hides effort when the %s route leaves the model to the harness', async (harness) => {
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'claude-opus-5', harness_model: '', harness, acp_backend: '',
      pinned: false, kiro_agent: 'reviewer-agent', reasoning_effort: '', effort_pinned: false,
    })
    const sheet = await openModelPane({ model: '', reasoning_effort: '' })

    expect(await within(sheet).findByText('Pick a model to set a reasoning effort.', {}, PIN_CHAIN)).toBeInTheDocument()
    expect(within(sheet).queryByRole('combobox', { name: 'Edit reasoning effort' })).toBeNull()
    expect(within(sheet).getByTestId('next-model-uses-line')).toHaveTextContent('Picked automatically.')
  })
})

describe('crew editor — model list', () => {
  it('offers the models of the harness that judges the crew pin, not the configured one', async () => {
    // A crewmate DM thread on Claude Code under a kiro-cli default: kiro ids are not its choices.
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'claude-opus-5', pinned: true, kiro_agent: 'reviewer-agent',
      reasoning_effort: 'max', effort_pinned: true, models_backend: 'claude',
    })
    mockApi.models.mockImplementation((backend?: string) => Promise.resolve(backend === 'claude'
      ? [{ model_name: 'global.anthropic.claude-opus-5-5[1m]' }]
      : [{ model_name: 'claude-opus-5' }, { model_name: 'claude-haiku-4.5' }]))
    const sheet = await openModelPane({})
    const models = selectScope(sheet, 'Edit default model')

    expect(await models.findByRole('option', { name: 'global.anthropic.claude-opus-5-5[1m]' }, PIN_CHAIN)).toBeInTheDocument()
    expect(models.queryByRole('option', { name: 'claude-haiku-4.5' })).toBeNull()
  })

  it('says only Inherited is left when the list of the harness that judges the pin fails, and retries it', async () => {
    // That list keeps no last-good copy, so a failed fetch leaves only Inherited.
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'claude-opus-5', pinned: true, kiro_agent: 'reviewer-agent',
      reasoning_effort: 'max', effort_pinned: true, models_backend: 'claude',
    })
    mockApi.models.mockImplementation((backend?: string) => (backend === 'claude'
      ? Promise.reject(new Error('Service Unavailable'))
      : Promise.resolve([{ model_name: 'claude-opus-5' }])))
    const sheet = await openModelPane({})

    expect(await within(sheet).findByTestId('next-model-degraded', {}, PIN_CHAIN))
      .toHaveTextContent(i18nT('pages.kiroCrewAgentsPage.harness_models_failed', { harness: 'Claude Code' }))
    // The notice reads the degraded flag, which flips before the failed fetch settles.
    const retry = within(sheet).getByRole('button', { name: 'Retry' })
    await waitFor(() => expect(retry).toBeEnabled(), PIN_CHAIN)
    const asked = mockApi.models.mock.calls.filter(([backend]) => backend === 'claude').length
    mockApi.models.mockResolvedValue([{ model_name: 'global.anthropic.claude-opus-5-5[1m]' }])
    fireEvent.click(retry)

    await waitFor(() => expect(within(sheet).queryByTestId('next-model-degraded')).toBeNull(), PIN_CHAIN)
    expect(mockApi.models.mock.calls.filter(([backend]) => backend === 'claude').length).toBeGreaterThan(asked)
  })

  it('folds a stored pin onto the row the harness serves it as, rather than listing it twice', async () => {
    // Two rows for one model read as two models, and nothing said which one runs.
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'claude-opus-5.5', pinned: true, kiro_agent: 'reviewer-agent', reasoning_effort: 'max',
      effort_pinned: true, models_backend: 'claude', pin_served_as: 'global.anthropic.claude-opus-5-5[1m]',
    })
    mockApi.models.mockResolvedValue([{ model_name: 'global.anthropic.claude-opus-5-5[1m]' }, { model_name: 'claude-opus-5-5' }])
    const sheet = await openModelPane({ model: 'claude-opus-5.5' })
    const models = selectScope(sheet, 'Edit default model')

    const served = await models.findByRole('option', { name: 'global.anthropic.claude-opus-5-5[1m]' }, PIN_CHAIN)
    await waitFor(() => expect(served).toHaveAttribute('aria-selected', 'true'), PIN_CHAIN)
    expect(models.queryByRole('option', { name: /claude-opus-5\.5 \(/ })).toBeNull()
  })

  it.each([
    ['global.anthropic.claude-opus-5-5[1m]', 'claude-opus-5.5 (runs as global.anthropic.claude-opus-5-5[1m])'],
    ['', 'claude-opus-5.5 (not offered by Claude Code)'],
  ])('says what the harness does with a stored pin no row of its list carries (served as %j)', async (served, label) => {
    // A kiro-cli spelling left over from the configured list sat below the harness's own rows unexplained.
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'claude-opus-5.5', pinned: true, kiro_agent: 'reviewer-agent',
      reasoning_effort: 'max', effort_pinned: true, models_backend: 'claude', pin_served_as: served,
    })
    mockApi.models.mockResolvedValue([{ model_name: 'global.anthropic.claude-sonnet-5-5[1m]' }])
    const sheet = await openModelPane({ model: 'claude-opus-5.5' })
    const models = selectScope(sheet, 'Edit default model')

    expect(await models.findByRole('option', { name: label }, PIN_CHAIN)).toBeInTheDocument()
  })
})

describe('crew editor — effort levels', () => {
  it.each([
    ['opencode', 'codex', ''],
    ['opencode', 'codex', 'high'],
    ['codex', undefined, ''],
    ['codex', undefined, 'high'],
  ])('keeps Codex build-level refusal after a draft model change (configured %s, override %s, pin %j)', async (configured, backend, pin) => {
    mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: configured }, memory_stores: { default: {} } })
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'deepseek-chat', pinned: true, kiro_agent: 'reviewer-agent', models_backend: backend,
      reasoning_effort: pin, effort_pinned: !!pin, effort_supported: false, effort_levels: [],
    })
    const draft = 'openai.gpt-6.1-sol'
    mockApi.models.mockResolvedValue([{ model_name: 'deepseek-chat' }, { model_name: draft }])
    const sheet = await openModelPane({ model: 'deepseek-chat', reasoning_effort: pin })
    const warning = i18nT('pages.kiroCrewAgentsPage.effort_ignored_by_this_backend', { harness: acpBackendName({ id: 'codex' }) })
    if (pin) expect(await within(sheet).findByText(warning, {}, PIN_CHAIN)).toBeInTheDocument()

    fireEvent.click(await selectScope(sheet, 'Edit default model').findByRole('option', { name: draft }, PIN_CHAIN))

    await waitFor(() => expect(selectScope(sheet, 'Edit default model').getByRole('option', { name: draft }))
      .toHaveAttribute('aria-selected', 'true'), PIN_CHAIN)
    if (pin) {
      // A stranded pin remains clearable, but must never appear to take effect.
      expect(within(sheet).getByText(warning)).toBeInTheDocument()
      expect(within(sheet).getByRole('combobox', { name: 'Edit reasoning effort' })).toBeInTheDocument()
    } else {
      expect(within(sheet).queryByRole('combobox', { name: 'Edit reasoning effort' })).toBeNull()
      expect(within(sheet).getByText(i18nT('pages.kiroCrewAgentsPage.effort_unavailable_on_this_model', { model: draft })))
        .toBeInTheDocument()
    }
    expect(within(sheet).queryByText(/Thinking at/)).toBeNull()
  })

  it('offers no effort pin where the crew\'s harness takes none', async () => {
    // A codex build that advertises no effort option drops every level a crew pins.
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'claude-opus-5', pinned: true, kiro_agent: 'reviewer-agent',
      reasoning_effort: '', effort_pinned: false, effort_supported: false, effort_levels: [],
    })
    const sheet = await openModelPane({ reasoning_effort: '' })

    await waitFor(() => expect(within(sheet).queryByRole('combobox', { name: 'Edit reasoning effort' })).toBeNull(), PIN_CHAIN)
  })

  it('offers an effort pin where the crew\'s harness takes one on a model the name check does not know', async () => {
    // A pi crew runs the operator's own model ids, and the name check recognises none of them.
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'ollama/qwen3', pinned: true, kiro_agent: 'reviewer-agent',
      reasoning_effort: '', effort_pinned: false, effort_supported: true, effort_levels: ['low', 'high'],
    })
    const sheet = await openModelPane({ model: 'ollama/qwen3', reasoning_effort: '' })

    expect(await within(sheet).findByRole('combobox', { name: 'Edit reasoning effort' }, PIN_CHAIN)).toBeInTheDocument()
  })

  it('blames the named backend, not the model, for a stored pin it cannot take', async () => {
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'claude-opus-5', pinned: true, kiro_agent: 'reviewer-agent', models_backend: 'codex',
      reasoning_effort: 'max', effort_pinned: true, effort_supported: false, effort_levels: [],
    })
    const sheet = await openModelPane({})

    expect(await within(sheet).findByText(
      i18nT('pages.kiroCrewAgentsPage.effort_ignored_by_this_backend', { harness: acpBackendName({ id: 'codex' }) }), {}, PIN_CHAIN,
    )).toBeInTheDocument()
    expect(within(sheet).queryByText(/claude-opus-5 takes no reasoning effort/)).toBeNull()
  })

  it('offers the levels the crew\'s harness reported', async () => {
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'claude-opus-5', pinned: true, kiro_agent: 'reviewer-agent',
      reasoning_effort: 'max', effort_pinned: true, effort_supported: true, effort_levels: ['low', 'high'],
    })
    const sheet = await openModelPane({ reasoning_effort: 'high' })
    const effort = selectScope(sheet, 'Edit reasoning effort')

    await waitFor(() => expect(effort.queryByRole('option', { name: 'Medium' })).toBeNull(), PIN_CHAIN)
    expect(effort.getByRole('option', { name: 'Low' })).toBeInTheDocument()
    expect(effort.getByRole('option', { name: 'High' })).toBeInTheDocument()
  })

  it('uses a live Codex build\'s levels for a newly picked effort-capable model', async () => {
    mockApi.agentResolvedModel.mockResolvedValue({
      model: 'deepseek-chat', pinned: true, kiro_agent: 'reviewer-agent', models_backend: 'codex',
      reasoning_effort: 'high', effort_pinned: true, effort_supported: null, effort_levels: ['low', 'high'],
    })
    mockApi.models.mockResolvedValue([{ model_name: 'deepseek-chat' }, { model_name: 'openai.gpt-6.1-sol' }])
    const sheet = await openModelPane({ model: 'deepseek-chat', reasoning_effort: 'high' })
    expect(within(sheet).getByText(/deepseek-chat takes no reasoning effort and ignores this one/)).toBeInTheDocument()

    fireEvent.click(await selectScope(sheet, 'Edit default model').findByRole('option', { name: 'openai.gpt-6.1-sol' }, PIN_CHAIN))

    await waitFor(() => expect(within(sheet).queryByText(/deepseek-chat takes no reasoning effort and ignores this one/)).toBeNull())
    const effort = selectScope(sheet, 'Edit reasoning effort')
    expect(effort.getByRole('option', { name: 'Low' })).toBeInTheDocument()
    expect(effort.queryByRole('option', { name: 'Medium' })).toBeNull()
  })
})
