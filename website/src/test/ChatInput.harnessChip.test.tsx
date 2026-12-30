// The model chip names the harness the chat's session runs on, on every chat: the
// harness's mark and its display name before the model, the name in full in the
// tooltip. On a 340-440px shelf it shows the mark only, so the agent and project
// labels keep their room. The host passes the selection-capabilities `backend`
// (the live session's, else the one its next session starts on).
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { ModelChip } from '../components/chat-input/ContextShelf'
import CrewComposer from '../pages/members/CrewComposer'
import { acpBackendName, sessionHarnessOf } from '../api/acpBackend'
import { stubStripHeights } from './stripHeights'
import { defaultProps } from './ChatInputTestUtils'
import { namedCeiling } from './namedCeiling'

const LAZY_LOGO = namedCeiling('LAZY_LOGO', 5000)

/** Every harness a plain build can select (`BASELINE_SELECTABLE_BACKENDS`), in the config spelling. */
const SELECTABLE = ['kas', 'claude', 'strands', 'codex', 'opencode', 'pi', 'goose', 'deepseek', 'copilot', 'mimocode', 'antigravity']

beforeEach(() => {
  vi.restoreAllMocks()
  stubStripHeights()
  localStorage.clear()
})

function renderChip(harnessBackend: string | undefined) {
  renderWithProviders(
    <ChatInput {...defaultProps} modelName="opus" onModelClick={vi.fn()} harnessBackend={harnessBackend} />,
  )
  return screen.getByTestId('composer-model-chip')
}

describe('ChatInput model chip harness', () => {
  it('names a Claude Code session on the chip and in its tooltip', async () => {
    const chip = renderChip('claude')
    const mark = screen.getByTestId('composer-model-chip-harness')
    expect(mark).toHaveAttribute('title', 'Runs on Claude Code')
    // The logo is lazy-loaded: wait for the Claude mark itself, past the default
    // 1 s deadline a loaded coverage fork can exceed.
    await waitFor(() => expect(mark.querySelector('[data-testid="harness-logo-claude"]')).not.toBeNull(), LAZY_LOGO)
    expect(chip).toHaveAttribute('aria-label', expect.stringMatching(/^Runs on Claude Code · /))
    expect(chip).toHaveTextContent(/^Claude Code·opus$/)
  })

  it("names the install's own harness too", () => {
    const chip = renderChip('kas')
    expect(screen.getByTestId('composer-model-chip-harness')).toHaveAttribute('title', 'Runs on Kiro Agent')
    expect(screen.getByTestId('composer-model-chip-harness-name')).toHaveTextContent('Kiro Agent')
    expect(chip).toHaveTextContent(/^Kiro Agent·opus$/)
  })

  it.each(SELECTABLE)('names %s by the label Settings > Agent Harness shows', id => {
    const chip = renderChip(id)
    const name = acpBackendName({ id })
    expect(screen.getByTestId('composer-model-chip-harness-name')).toHaveTextContent(name)
    expect(chip).toHaveAttribute('aria-label', expect.stringContaining(`Runs on ${name}`))
  })

  it('draws no harness until the read lands', () => {
    const chip = renderChip(undefined)
    expect(screen.queryByTestId('composer-model-chip-harness')).toBeNull()
    expect(screen.queryByTestId('composer-model-chip-harness-name')).toBeNull()
    expect(chip.getAttribute('aria-label')).not.toMatch(/Runs on/)
    expect(chip).toHaveTextContent(/^opus$/)
  })

  it('keeps the name on the narrowest shelf, where it ellipsizes before the model name', () => {
    renderWithProviders(
      <ModelChip
        modelName="opus" harnessBackend="codex" effortIsDefault={false} isRunning={false}
        shelfTiny composerControl={() => null}
        modelChipPressedFromComposerRef={{ current: false }} onModelClick={vi.fn()}
      />,
    )
    const name = screen.getByTestId('composer-model-chip-harness-name')
    expect(name).toHaveTextContent('OpenAI Codex')
    expect(name).toHaveClass('truncate', 'shrink-[999]')
  })

  it('shows the mark only on a 340-440px shelf, where the agent and project labels need its room', () => {
    const observers = new Map<Element, ResizeObserverCallback>()
    vi.stubGlobal('ResizeObserver', class {
      constructor(private callback: ResizeObserverCallback) {}
      observe(target: Element) { observers.set(target, this.callback) }
      unobserve(target: Element) { observers.delete(target) }
      disconnect() {}
    })
    try {
      const chip = renderChip('claude')
      const shelf = screen.getByTestId('composer-context-shelf')
      const resize = (width: number) => act(() => observers.get(shelf)?.([{
        target: shelf, contentRect: { width, height: 32 },
      } as ResizeObserverEntry], {} as ResizeObserver))
      resize(400)
      expect(screen.queryByTestId('composer-model-chip-harness-name')).toBeNull()
      expect(screen.getByTestId('composer-model-chip-harness')).toHaveAttribute('title', 'Runs on Claude Code')
      expect(chip).toHaveAttribute('aria-label', expect.stringMatching(/^Runs on Claude Code · /))
      expect(chip).toHaveTextContent(/^opus$/)
      resize(460)
      expect(screen.getByTestId('composer-model-chip-harness-name')).toHaveTextContent('Claude Code')
      // Below 340px the agent and project chips show their icons only, so the name has room.
      resize(320)
      expect(screen.getByTestId('composer-model-chip-harness-name')).toHaveTextContent('Claude Code')
    } finally {
      vi.unstubAllGlobals()
    }
  })
})

describe("a Bot's own chat on the Bots page", () => {
  it('keeps its composer free of a toolbar line: the profile names its harness', () => {
    // rfc-crewmate-profile-settings.md: the Crewmates page's composer has no toolbar line.
    renderWithProviders(<CrewComposer {...defaultProps} modelName="opus" onModelClick={vi.fn()} harnessBackend="claude" />)
    expect(screen.queryByTestId('composer-context-shelf')).toBeNull()
    expect(screen.queryByTestId('composer-model-chip-harness')).toBeNull()
  })
})

describe('sessionHarnessOf', () => {
  it('names the harness only from a read that did not fail', () => {
    expect(sessionHarnessOf({ isError: false, data: { backend: 'kas' } })).toBe('kas')
    // A failed re-read keeps the old answer in `data`; it is not shown.
    expect(sessionHarnessOf({ isError: true, data: { backend: 'kas' } })).toBeUndefined()
    expect(sessionHarnessOf({ isError: false, data: undefined })).toBeUndefined()
  })
})
