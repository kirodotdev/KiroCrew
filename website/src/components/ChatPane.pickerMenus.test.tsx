import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { setTerminalEnabledFlag } from '../utils/terminalRegistry'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { createRef } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ChatPaneAgentMenu, ChatPaneModelMenu, ChatPaneProjectMenu } from './ChatPanePickerMenus'
import type { useChatPanePickerActions, useChatPanePickerModels } from './useChatPanePickers'
import { settingsPath } from './settingsPath'
import { i18nT } from '../i18n/t'
import { api } from '../api/client'
import { renderWithProviders } from '../test/helpers'

/* ── ChatPane's two portaled picker menus, driven through their own props: what
 *    each control in the agent and the model menu does with the picker state
 *    and actions `useChatPanePickers` hands them. The effort control is a stub
 *    here; its own spec covers it. ── */

vi.mock('./ReasoningEffortDropdown', () => ({
  default: ({ onClose }: { onClose: () => void }) => <button type="button" onClick={onClose}>effort-stub</button>,
}))

type Models = ReturnType<typeof useChatPanePickerModels>
type Actions = ReturnType<typeof useChatPanePickerActions>

function dropdown(items: { name: string }[]) {
  return {
    open: true,
    setOpen: vi.fn(),
    filter: '',
    setFilter: vi.fn(),
    filtered: items,
    dropdownRef: createRef<HTMLDivElement>(),
    inputRef: createRef<HTMLInputElement>(),
  }
}

function setup(overrides: Partial<Record<string, unknown>> = {}, openBelow = false) {
  const agentDD = dropdown([{ name: 'alpha', source: 'builtin' }, { name: 'beta', source: 'user' }] as never)
  const modelDD = dropdown([{ name: 'model-one' }, { name: 'model-two' }])
  const models = {
    agentDD,
    agentBtnRect: { left: 12, top: 400 } as DOMRect,
    paneAgentName: 'alpha',
    defaultAgent: 'beta',
    installedAgents: [],
    agentChoices: [],
    toggleDefaultAgent: vi.fn(),
    defaultAgentFailed: false,
    modelDD,
    modelBtnRect: { left: 12, top: 400 } as DOMRect,
    hiddenModelsQ: { isError: true, refetch: vi.fn() },
    selectionCapabilitiesQ: { data: undefined },
    attachModelList: vi.fn(),
    modelListEdges: { bottom: false },
    shownModel: 'model-one',
    modelPickerConfigured: false,
    effortSupported: true,
    codexPairModels: false,
    defaultEffort: '',
    effortLevelsOverride: undefined,
    activeSlotRunsHere: true,
    ...overrides,
  } as unknown as Models
  const actions = {
    switchAgent: vi.fn(),
    switchModel: vi.fn(),
    onAgentListKeyDown: vi.fn(),
    onModelListKeyDown: vi.fn(),
    modelDialogIme: { claimKey: vi.fn(() => true), bindComposition: () => ({}) },
  } as unknown as Actions
  const navigate = vi.fn()
  // The session switches under the effort control write through react-query.
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ChatPaneAgentMenu paneSlot={undefined} models={models} actions={actions} navigate={navigate} openBelow={openBelow} />
      <ChatPaneModelMenu slotKey="slot-1" paneSlot={undefined} models={models} actions={actions} navigate={navigate} />
    </QueryClientProvider>,
  )
  const [agentMenu, modelMenu] = screen.getAllByRole('dialog')
  return { models, actions, navigate, agentDD, modelDD, agentMenu, modelMenu }
}

// A test that turns the terminal on must not leave it on for the next one.
afterEach(() => { cleanup(); setTerminalEnabledFlag(false) })

describe('ChatPaneAgentMenu', () => {
  it('filters, picks an agent and closes', () => {
    const { actions, agentDD, agentMenu } = setup()
    fireEvent.change(within(agentMenu).getByLabelText(i18nT('components.chatPane.type_to_filter')), { target: { value: 'be' } })
    expect(agentDD.setFilter).toHaveBeenCalledWith('be')
    fireEvent.click(within(agentMenu).getAllByRole('option')[1])
    expect(actions.switchAgent).toHaveBeenCalledWith('beta', undefined)
    expect(agentDD.setOpen).toHaveBeenCalledWith(false)
  })

  it('writes the default agent from its row and opens the manage page', () => {
    const { models, navigate, agentDD, agentMenu } = setup()
    const row = agentMenu.querySelector<HTMLButtonElement>('button[data-option]:not([role="option"])')
    expect(row).not.toBeNull()
    fireEvent.click(row!)
    expect(vi.mocked(models.toggleDefaultAgent).mock.calls[0][0]).toBe('alpha')
    fireEvent.click(within(agentMenu).getByText(i18nT('components.agentDropdownList.manage_agents')))
    expect(agentDD.setOpen).toHaveBeenCalledWith(false)
    expect(navigate).toHaveBeenCalledWith('/capabilities?tab=crews')
  })

  it('routes keys to the listbox handler', () => {
    const { actions, agentMenu } = setup()
    fireEvent.keyDown(agentMenu, { key: 'ArrowDown' })
    expect(actions.onAgentListKeyDown).toHaveBeenCalledTimes(1)
  })

  it('scrolls the complete downward menu inside its cap, so the footer rows stay reachable', () => {
    const bottom = window.innerHeight - 200
    const { agentMenu } = setup({
      agentBtnRect: { left: 12, top: bottom - 24, bottom } as DOMRect,
    }, true)
    const list = within(agentMenu).getByRole('listbox')

    expect(agentMenu.style.top).toBe(`${bottom + 4}px`)
    expect(agentMenu.style.bottom).toBe('')
    expect(agentMenu.style.maxHeight).toBe(`${200 - 4 - 8}px`)
    expect(agentMenu.className.split(/\s+/)).toContain('overflow-y-auto')
    expect(list.className.split(/\s+/)).toContain('overflow-y-auto')
    expect(list.style.minHeight).toBe('96px')
    expect(agentMenu.contains(within(agentMenu).getByText(i18nT('components.agentDropdownList.manage_agents')))).toBe(true)
  })

  it('falls back above when a downward menu would have less than usable room, capped to the room above', () => {
    const bottom = window.innerHeight - 20
    const { agentMenu } = setup({
      agentBtnRect: { left: 12, top: bottom - 24, bottom } as DOMRect,
    }, true)
    const list = within(agentMenu).getByRole('listbox')

    expect(agentMenu.style.top).toBe('')
    expect(agentMenu.style.bottom).toBe('48px')
    // Capped, so a picker taller than the room above scrolls with its search
    // field on screen instead of running past the viewport top (PR #54098 review).
    expect(agentMenu.style.maxHeight).toBe(`${bottom - 24 - 4 - 8}px`)
    expect(agentMenu.className.split(/\s+/)).toContain('overflow-y-auto')
    expect(list.className.split(/\s+/)).toContain('overflow-y-auto')
    expect(list.style.minHeight).toBe('96px')
    expect(agentMenu.contains(within(agentMenu).getByText(i18nT('components.agentDropdownList.manage_agents')))).toBe(true)
  })

  it('keeps the main upward placement and list styles by default', () => {
    const { agentMenu } = setup()
    const list = within(agentMenu).getByRole('listbox')

    expect(agentMenu.style.bottom).toBe(`${window.innerHeight - 400 + 4}px`)
    expect(agentMenu.style.top).toBe('')
    expect(agentMenu.style.maxHeight).toBe(`${400 - 4 - 8}px`)
    expect(list.className).toBe('min-h-0 flex-1 overflow-y-auto max-h-[280px]')
    expect(list.style.minHeight).toBe('')
  })
})

describe('ChatPaneModelMenu', () => {
  it('filters, picks a model and closes', () => {
    const { actions, modelDD, modelMenu } = setup()
    fireEvent.change(within(modelMenu).getByLabelText(i18nT('components.chatPane.type_to_filter')), { target: { value: 'two' } })
    expect(modelDD.setFilter).toHaveBeenCalledWith('two')
    fireEvent.click(within(modelMenu).getAllByRole('option')[1])
    expect(actions.switchModel).toHaveBeenCalledWith('model-two')
    expect(modelDD.setOpen).toHaveBeenCalledWith(false)
  })

  it('retries a failed hidden-models read', () => {
    const { models, modelMenu } = setup()
    fireEvent.click(within(modelMenu).getByText(i18nT('pages.settings.chatPanel.retry')))
    expect(models.hiddenModelsQ.refetch).toHaveBeenCalledTimes(1)
  })

  it('opens the visible-models setting and closes', () => {
    const { navigate, modelDD, modelMenu } = setup()
    fireEvent.click(within(modelMenu).getByLabelText(i18nT('components.modelEffortDropdown.manage_visible_models')))
    expect(modelDD.setOpen).toHaveBeenCalledWith(false)
    expect(navigate)
      .toHaveBeenCalledWith(settingsPath({ tab: 'chat', sub: 'models', highlight: 'key:dashboard.model_picker_hidden_models' }))
  })

  it('closes from the embedded effort control and hands Escape to the listbox', () => {
    const { actions, modelDD, modelMenu } = setup()
    fireEvent.click(within(modelMenu).getByText('effort-stub'))
    expect(modelDD.setOpen).toHaveBeenCalledWith(false)
    fireEvent.keyDown(within(modelMenu).getByLabelText(i18nT('components.chatPane.type_to_filter')), { key: 'Escape' })
    expect(actions.onModelListKeyDown).toHaveBeenCalledTimes(1)
  })

  it.each([
    [{ known: true, fast: false }, true],
    [{ known: true }, false],
  ])('draws the Fast mode switch only while the selection-capabilities read carries it (%o)', (data, shown) => {
    const { modelMenu } = setup({ selectionCapabilitiesQ: { data } })
    const toggle = within(modelMenu).queryByRole('switch', { name: i18nT('components.fastModeToggle.label') })
    expect(toggle !== null).toBe(shown)
    if (toggle) expect(toggle.getAttribute('aria-disabled')).toBeNull()
  })

  it("draws a Fast mode switch the harness says cannot be turned on disabled, with the harness's reason", () => {
    const reason = 'not available on this API provider'
    const { modelMenu } = setup({ selectionCapabilitiesQ: { data: { known: true, fast: false, fast_unavailable: reason } } })
    const toggle = within(modelMenu).getByRole('switch', { name: i18nT('components.fastModeToggle.label') })
    expect(toggle.getAttribute('aria-disabled')).toBe('true')
    expect(document.getElementById(toggle.getAttribute('aria-describedby') ?? '')?.textContent)
      .toBe(i18nT('components.fastModeToggle.unavailable', { reason }))
  })

  it.each([
    [{ known: true, auto_mode: true }, 'true', null, 'components.autoModeToggle.hint'],
    [{ known: true, auto_mode: false }, 'false', 'true', 'components.autoModeToggle.hint_off'],
  ] as const)('draws the Auto mode switch on, or off and disabled once turned off (%o)', (data, checked, disabled, hint) => {
    const { modelMenu } = setup({ selectionCapabilitiesQ: { data } })
    const toggle = within(modelMenu).getByRole('switch', { name: i18nT('components.autoModeToggle.label') })
    expect(toggle.getAttribute('aria-checked')).toBe(checked)
    expect(toggle.getAttribute('aria-disabled')).toBe(disabled)
    expect(document.getElementById(toggle.getAttribute('aria-describedby') ?? '')?.textContent).toBe(i18nT(hint))
  })

  it('draws no Auto mode switch while the read carries no auto_mode', () => {
    const { modelMenu } = setup({ selectionCapabilitiesQ: { data: { known: true } } })
    expect(within(modelMenu).queryByRole('switch', { name: i18nT('components.autoModeToggle.label') })).toBeNull()
  })

  it("says kiro-cli's sign-in holds the list back, closes, and asks to run the sign-in", () => {
    setTerminalEnabledFlag(true)
    const { modelDD, modelMenu } = setup({ kiroCliSignedOut: true, paneRunsHere: true })
    expect(within(modelMenu).getByText(i18nT('components.kiroCliSignInInTerminal.models_signed_out'))).toBeInTheDocument()
    fireEvent.click(within(modelMenu).getByRole('button', { name: i18nT('components.kiroCliSignInInTerminal.sign_in') }))
    expect(modelDD.setOpen).toHaveBeenCalledWith(false)
    // The confirm is hosted outside the picker, so it survives the picker closing.
    expect(screen.getByText('kiro-cli login')).toBeInTheDocument()
  })

  it.each([
    ['runs on another machine', false],
    ['placement is not read yet', undefined],
  ])('copies the sign-in command for a pane whose chat %s', (_label, paneRunsHere) => {
    setTerminalEnabledFlag(true)
    const { modelMenu } = setup({ kiroCliSignedOut: true, paneRunsHere })
    expect(within(modelMenu).queryByRole('button', { name: i18nT('components.kiroCliSignInInTerminal.sign_in') })).toBeNull()
    expect(within(modelMenu).getByRole('button', { name: i18nT('components.kiroCliSignInInTerminal.copy_sign_in') })).toBeInTheDocument()
  })

  it.each([
    ['remote', false],
    ['unread', undefined],
  ])('copies the sign-in command for a local pane when the active chat placement is %s', (_label, activeSlotRunsHere) => {
    setTerminalEnabledFlag(true)
    const { modelMenu } = setup({ kiroCliSignedOut: true, paneRunsHere: true, activeSlotRunsHere })
    expect(within(modelMenu).getByRole('button', { name: i18nT('components.kiroCliSignInInTerminal.copy_sign_in') })).toBeInTheDocument()
    expect(within(modelMenu).queryByRole('button', { name: i18nT('components.kiroCliSignInInTerminal.sign_in') })).toBeNull()
  })

  it('draws no sign-in row while the list is not held back', () => {
    const { modelMenu } = setup()
    expect(within(modelMenu).queryByTestId('kiro-cli-models-signed-out')).toBeNull()
  })

  it('draws nothing while closed', () => {
    const closed = { ...dropdown([]), open: false }
    render(
      <ChatPaneModelMenu slotKey="s" paneSlot={undefined} actions={{} as Actions} navigate={vi.fn()}
        models={{ modelDD: closed, modelBtnRect: null } as unknown as Models} />,
    )
    expect(screen.queryByRole('dialog')).toBeNull()
  })
})

describe('ChatPaneProjectMenu', () => {
  // ProjectPicker picks its own side from the chip's rect: below while the chip
  // is in the top half with 200px under it, above otherwise. The top-down dock
  // puts the chip near the top of the pane, so the menu takes no `openBelow`.
  it('opens below a chip in the top-down dock, and above a chip in the bottom dock', async () => {
    const spies = [
      vi.spyOn(api, 'browseDirs').mockResolvedValue({ path: '/home/u', parent: '/home', dirs: [] }),
      vi.spyOn(api, 'recentProjects').mockResolvedValue({ dirs: ['/home/u/projA'] }),
      vi.spyOn(api, 'favoriteProjects').mockResolvedValue({ dirs: [] }),
    ]
    onTestFinished(() => { for (const spy of spies) spy.mockRestore() })
    const chip = (top: number) => ({ top, left: 500, right: 580, bottom: top + 24, width: 80, height: 24 } as DOMRect)
    const menuFor = async (rect: DOMRect) => {
      const models = { projectPickerOpen: true, setProjectPickerOpen: vi.fn(), projectBtnRect: rect } as unknown as Models
      const view = renderWithProviders(
        <ChatPaneProjectMenu paneSlot={undefined} models={models} actions={{ switchProject: vi.fn() } as unknown as Actions} />,
      )
      const list = await screen.findByRole('listbox', { name: i18nT('components.projectPicker.recent_projects') })
      return { menu: list.closest('.fixed') as HTMLElement, view }
    }

    const topDown = await menuFor(chip(120))
    expect(topDown.menu.style.top).toBe(`${120 + 24 + 4}px`)
    expect(topDown.menu.style.bottom).toBe('')
    topDown.view.unmount()

    const bottomTop = window.innerHeight - 80
    const bottom = await menuFor(chip(bottomTop))
    expect(bottom.menu.style.bottom).toBe(`${window.innerHeight - bottomTop + 4}px`)
    expect(bottom.menu.style.top).toBe('')
  })
})
