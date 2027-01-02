/**
 * The Voice panel's two-level shape, and the disclosure primitive under it.
 *
 * The panel used to render about nineteen equally-weighted rows, each with its own
 * one-to-three lines of explanation. Nothing was broken and nothing was missing --
 * that WAS the problem: a reader had no way to tell which rows carried a decision
 * from which ones carried a default that already worked.
 *
 * So the contract these tests pin is a shape, not a behaviour: the surface holds
 * only the decisions a user has to make, and everything else is reachable but not
 * spending their attention. A regression here does not throw or misread -- it just
 * quietly puts a knob back on the surface, which is exactly the kind of change a
 * diff review waves through.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor, cleanup, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'

import { store } from '../store'
import { initI18n } from '../i18n'
import { MemoryRouter } from 'react-router-dom'
import {
  SettingsSection, SettingsToggle, setSettingsDeepLinkTarget as publishDeepLink, useSettingsDeepLinkTarget,
} from '../components/settings'
import { useSettingHighlight } from '../hooks/useSettingHighlight'
import SttSettings from '../pages/settings/SttSettings'
import { api } from '../api/client'

vi.mock('../api/client', () => ({
  api: {
    sttConfig: vi.fn(),
    saveSttConfig: vi.fn(),
    sttStatus: vi.fn(),
    sttPrepare: vi.fn(),
  },
}))

const mockApi = api as unknown as {
  sttConfig: ReturnType<typeof vi.fn>
  saveSttConfig: ReturnType<typeof vi.fn>
  sttStatus: ReturnType<typeof vi.fn>
}

/** Publishes the deep-link signal the way the probe does, but in act(): every mounted group re-renders on it. */
const setSettingsDeepLinkTarget = (sel: string | null) => { act(() => { publishDeepLink(sel) }) }

/** The selector the probe is still looking for, empty once it has withdrawn it: lets a test wait for the probe to finish. */
function PendingLink() {
  return <span data-testid="pending-link">{useSettingsDeepLinkTarget() ?? ''}</span>
}

function mountPanel(over: Record<string, unknown> = {}) {
  const cfg = {
    enabled: true,
    provider: 'local',
    model: 'base',
    streaming: true,
    endpointing: true,
    dictation_panel: true,
    language_code: 'en-US',
    providers: ['local', 'transcribe'],
    streaming_providers: ['local'],
    language_codes: ['auto', 'en-US'],
    prereqs: [],
    ...over,
  }
  mockApi.sttConfig.mockResolvedValue(cfg)
  mockApi.saveSttConfig.mockImplementation(async (p: Record<string, unknown>) => ({ ...cfg, ...p }))
  mockApi.sttStatus.mockResolvedValue({
    available: true,
    code: '',
    detail: '',
    provider: 'local',
    model: 'base',
    models: [{ name: 'base', size_bytes: 147951465, present: true }],
    download: { step: 'idle', model: '', downloaded_bytes: 0, total_bytes: 0, error: '' },
    backend: {
      name: 'cpu',
      accelerated: false,
      encoder_only: false,
      detail: 'NEON',
      cpu_features: ['NEON'],
      requested: 'auto',
      honoured: true,
      threads: 8,
    },
    timings: { loads: 1, hashes: 1, last_load: null, last_final: null, partials: 0, partials_aborted: 0, decodes: [] },
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <Provider store={store}>
      <QueryClientProvider client={qc}><SttSettings /></QueryClientProvider>
    </Provider>,
  )
}

/**
 * The same panel, but reached the way a deep link reaches it: under a router
 * carrying the url, with the REAL `useSettingHighlight` mounted above it.
 *
 * The Voice tab is the surface that makes ownership testable, because it holds TWO
 * collapsible groups and one is NESTED inside the other -- `PushToTalkConfig`'s
 * "Dictation key" renders as the last child of "Fine-tuning". A reveal
 * that is not scoped to the group actually holding the target opens both.
 */
async function mountPanelAt(entry: string, over: Record<string, unknown> = {}) {
  // Seed BOTH reads and freeze them, so the panel commits its rows on the first
  // render rather than one round-trip later. That is not a convenience: the probe
  // strips its own parameter once it finds the row, so a panel that arrives a
  // round-trip later makes every assertion here a statement about load latency
  // instead of about ownership. Seeding pins the ordering the defect lives in -- the
  // group opens, its children mount, and the signal is still up when they do.
  const view = mountPanel(over)
  view.unmount()
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  })
  qc.setQueryData(['sttConfig'], await mockApi.sttConfig())
  qc.setQueryData(['sttStatus'], await mockApi.sttStatus())
  function Probe() {
    useSettingHighlight()
    return <SttSettings />
  }
  const tree = (
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={[entry]}><Probe /><PendingLink /></MemoryRouter>
      </QueryClientProvider>
    </Provider>
  )
  // A group that opened to be searched and does not hold the target closes again in a microtask queued from this render,
  // which runs when the caller first awaits. Render in act() so that update lands inside it.
  let mounted!: ReturnType<typeof render>
  await act(async () => { mounted = render(tree) })
  return mounted
}

describe('SettingsSection disclosure', () => {
  afterEach(() => cleanup())

  /* A collapsed group is not merely hidden -- it is ABSENT from the document that
   * a settings deep link searches. `useSettingHighlight` resolves
   * `/settings/<tab>?highlight=<id>` by querying the DOM for the row's
   * `data-setting-label` / `data-setting-key`, so a group that renders no rows
   * makes its settings unreachable from the command palette and from every
   * `SettingRef` chip. Six of the Voice tab's twenty-six registry entries sit
   * inside one. */
  function Probe({ children }: { children: React.ReactNode }) {
    useSettingHighlight()
    return <>{children}</>
  }

  /** The row the deep links below name, with the `data-setting-key` that makes it
   *  findable. `Show words while I speak` is `stt.streaming` in the registry. */
  function TargetRow() {
    return <SettingsToggle label="Show words while I speak" checked onChange={() => {}} configKey="stt.streaming" />
  }

  it('reveals the group holding the target, and only that group', async () => {
    // Two SIBLING groups, one holding the row the link names. A reveal driven by
    // "a link is pending" rather than by WHICH row it wants opens both, which
    // trades the hidden target for unrelated groups left standing open.
    // In act(), as in mountPanelAt: the bystander's close is queued in a microtask from this render.
    await act(async () => {
      render(
        <MemoryRouter initialEntries={['/settings/voice?highlight=voice.show-words-while-i-speak']}>
          <Probe>
            <SettingsSection title="Owner" collapsible><TargetRow /></SettingsSection>
            <SettingsSection title="Bystander" collapsible><p>elsewhere</p></SettingsSection>
          </Probe>
        </MemoryRouter>,
      )
    })

    await waitFor(() => expect(screen.getByText('Show words while I speak')).toBeTruthy())
    expect(screen.getByRole('button', { name: 'Owner' }).getAttribute('aria-expanded')).toBe('true')
    expect(screen.queryByText('elsewhere')).toBeNull()
    expect(screen.getByRole('button', { name: 'Bystander' }).getAttribute('aria-expanded')).toBe('false')
  })

  it('reveals a NESTED group only when the target is inside it', async () => {
    // The shape the Voice tab actually has: one collapsible group as the last child
    // of another. The outer one must open either way -- the inner cannot exist
    // otherwise -- and the inner must answer for itself. In act() for the inner group's queued close, as above.
    await act(async () => {
      render(
        <MemoryRouter initialEntries={['/settings/voice?highlight=voice.show-words-while-i-speak']}>
          <Probe>
            <SettingsSection title="Outer" collapsible>
              <TargetRow />
              <SettingsSection title="Inner" collapsible><p>nested</p></SettingsSection>
            </SettingsSection>
          </Probe>
        </MemoryRouter>,
      )
    })

    await waitFor(() => expect(screen.getByText('Show words while I speak')).toBeTruthy())
    expect(screen.queryByText('nested')).toBeNull()
  })

  it('keeps the owning group open once the link has finished looking', async () => {
    // The probe strips its own parameter the moment it has rung the row, so a group
    // whose openness merely MIRRORED the signal would close on that same tick and
    // take the ringed row off screen. Latched for the owner; a group mounted after
    // the withdrawal gets nothing.
    render(
      <MemoryRouter initialEntries={['/settings/voice?highlight=voice.show-words-while-i-speak']}>
        <Probe>
          <SettingsSection title="Owner" collapsible><TargetRow /></SettingsSection>
          <PendingLink />
        </Probe>
      </MemoryRouter>,
    )
    await waitFor(() => expect(screen.getByText('Show words while I speak')).toBeTruthy())

    // Once the probe has rung the row, wait for it to withdraw the signal. The first tree stays MOUNTED on purpose, so its
    // unmount cleanup cannot be what clears the signal: only the withdrawal can.
    await waitFor(() => expect(screen.getByTestId('pending-link')).toBeEmptyDOMElement())
    render(<SettingsSection title="Later" collapsible><p>later</p></SettingsSection>)

    expect(screen.queryByText('later')).toBeNull()
    expect(screen.getByText('Show words while I speak')).toBeTruthy()
  })

  it('leaves a group the USER opened alone when the link points elsewhere', async () => {
    // The reader expands a group by hand, THEN follows a deep link to a row that is
    // not inside it. The group was already open before the probe touched it, so the
    // probe must not collapse it: closing it would take away something the reader
    // chose to see. Without the `revealed` guard the effect stamps `answered` on an
    // already-open group and the microtask collapses it, since the target is absent.
    setSettingsDeepLinkTarget(null)
    render(
      <MemoryRouter initialEntries={['/settings/voice']}>
        <SettingsSection title="UserOpened" collapsible><p>hand-opened</p></SettingsSection>
      </MemoryRouter>,
    )
    // The user opens it. Its body is now in the DOM.
    fireEvent.click(screen.getByRole('button', { name: 'UserOpened' }))
    expect(screen.getByText('hand-opened')).toBeTruthy()

    // Now a deep link rings a row that lives in a DIFFERENT group.
    setSettingsDeepLinkTarget('[data-setting-key="stt.streaming"]')

    // Past the microtask that would collapse a probe-opened group. The group the
    // user opened is still open.
    await new Promise(r => setTimeout(r, 0))
    expect(screen.getByText('hand-opened')).toBeTruthy()
    expect(
      screen.getByRole('button', { name: 'UserOpened' }).getAttribute('aria-expanded'),
    ).toBe('true')

    setSettingsDeepLinkTarget(null)
  })

  it('reveals the owning group again when the SAME link is used a second time', async () => {
    // Follow a link, let the group collapse again (as it would once the user leaves
    // and comes back), then follow the IDENTICAL link. The hook republishes the same
    // selector string; without clearing `answered` on withdrawal the effect returns
    // early on the stale stamp and the row never mounts the second time -- the very
    // defect this PR fixes, returning on the second use.
    setSettingsDeepLinkTarget(null)
    render(
      <MemoryRouter initialEntries={['/settings/voice']}>
        <SettingsSection title="Owner" collapsible><TargetRow /></SettingsSection>
      </MemoryRouter>,
    )

    const sel = '[data-setting-key="stt.streaming"]'

    // First use: the group reveals and the row is on the page.
    setSettingsDeepLinkTarget(sel)
    await waitFor(() => expect(screen.getByText('Show words while I speak')).toBeTruthy())

    // The signal is withdrawn (the probe strips its parameter), which clears the
    // group's `answered` stamp so the identical selector is not seen as stale.
    setSettingsDeepLinkTarget(null)
    await new Promise(r => setTimeout(r, 0))

    // The user collapses the group again, the way leaving and returning to the tab
    // would. The row is back out of the DOM.
    fireEvent.click(screen.getByRole('button', { name: 'Owner' }))
    expect(screen.queryByText('Show words while I speak')).toBeNull()

    // Second use of the identical link: the row must be revealed again. Without
    // clearing `answered` on withdrawal, the stale stamp makes the effect return
    // before `setOpen(true)` and the row never comes back.
    setSettingsDeepLinkTarget(sel)
    await waitFor(() => expect(screen.getByText('Show words while I speak')).toBeTruthy())
    expect(
      screen.getByRole('button', { name: 'Owner' }).getAttribute('aria-expanded'),
    ).toBe('true')

    setSettingsDeepLinkTarget(null)
  })

  it('does not collapse a group the user re-opened after an earlier link revealed it', async () => {
    // The ownership-leak GPT and Opus both flagged: a probe reveals a group, the
    // signal is withdrawn, the user collapses and re-opens the SAME group by hand,
    // then a LATER link points at a row elsewhere. If `revealed` is not cleared on
    // withdrawal it stays latched true, so the second link's effect treats the
    // now-user-owned group as still probe-owned and the microtask collapses it.
    setSettingsDeepLinkTarget(null)
    render(
      <MemoryRouter initialEntries={['/settings/voice']}>
        <SettingsSection title="Owner" collapsible><TargetRow /></SettingsSection>
      </MemoryRouter>,
    )
    const sel = '[data-setting-key="stt.streaming"]'

    // First link reveals the group (probe-owned) and the row is on the page.
    setSettingsDeepLinkTarget(sel)
    await waitFor(() => expect(screen.getByText('Show words while I speak')).toBeTruthy())

    // Link withdrawn, then the user collapses and re-opens the group by hand. From
    // here the group is the reader's, not the probe's.
    setSettingsDeepLinkTarget(null)
    await new Promise(r => setTimeout(r, 0))
    fireEvent.click(screen.getByRole('button', { name: 'Owner' })) // collapse
    expect(screen.queryByText('Show words while I speak')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Owner' })) // re-open by hand
    expect(screen.getByText('Show words while I speak')).toBeTruthy()

    // A later deep link rings a row that is NOT in this group.
    setSettingsDeepLinkTarget('[data-setting-key="stt.some-other-row"]')
    await new Promise(r => setTimeout(r, 0))

    // The group the user re-opened must stay open.
    expect(screen.getByText('Show words while I speak')).toBeTruthy()
    expect(
      screen.getByRole('button', { name: 'Owner' }).getAttribute('aria-expanded'),
    ).toBe('true')

    setSettingsDeepLinkTarget(null)
  })

  it('reveals nothing for an id the registry does not know', async () => {
    // The unknown-id branch strips the parameter and returns WITHOUT a cleanup, so
    // it is the one path where the withdrawal cannot ride the effect teardown. It
    // also resolves to no selector at all, so no group has anything to answer for.
    render(
      <MemoryRouter initialEntries={['/settings/voice?highlight=voice.no-such-row']}>
        <Probe>
          <SettingsSection title="Owner" collapsible><TargetRow /></SettingsSection>
        </Probe>
      </MemoryRouter>,
    )
    await new Promise(r => setTimeout(r, 250))

    expect(screen.queryByText('Show words while I speak')).toBeNull()
    render(<SettingsSection title="Later" collapsible><p>later</p></SettingsSection>)
    expect(screen.queryByText('later')).toBeNull()
  })

  it.each([
    ['a registry id', '/settings/voice?highlight=voice.show-words-while-i-speak'],
    ['a config key', '/settings/voice?highlight=key:stt.streaming'],
  ])('withdraws when the page is torn down mid-probe (%s)', async (_name, entry) => {
    // Leaving Settings before the probe finishes is the ordinary way out of it,
    // whichever url form named the row.
    const view = render(
      <MemoryRouter initialEntries={[entry]}>
        <Probe>
          <SettingsSection title="Owner" collapsible><TargetRow /></SettingsSection>
        </Probe>
      </MemoryRouter>,
    )
    await waitFor(() => expect(screen.getByText('Show words while I speak')).toBeTruthy())
    view.unmount()

    render(<SettingsSection title="Later" collapsible><p>later</p></SettingsSection>)
    expect(screen.queryByText('later')).toBeNull()
  })

  it('stays closed when the navigation carries no deep link', () => {
    // The other half, or the fix would just be "never collapse": an ordinary visit
    // to the tab must still cost the reader nothing.
    render(
      <MemoryRouter initialEntries={['/settings/voice']}>
        <Probe>
          <SettingsSection title="Group" collapsible><p>inside</p></SettingsSection>
        </Probe>
      </MemoryRouter>,
    )
    expect(screen.queryByText('inside')).toBeNull()
  })

  it('renders its rows immediately when it is a plain heading', () => {
    // The regression guard for the other half of the prop: a section that never
    // asked to collapse must not start hidden, or every existing settings tab
    // loses its content at once.
    render(<SettingsSection title="Plain"><p>inside</p></SettingsSection>)
    expect(screen.getByText('inside')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Plain' })).toBeNull()
  })

  it('starts closed and keeps its rows out of the DOM until asked', () => {
    render(<SettingsSection title="Group" collapsible><p>inside</p></SettingsSection>)
    const header = screen.getByRole('button', { name: 'Group' })
    expect(header.getAttribute('aria-expanded')).toBe('false')
    // Unmounted, not merely invisible: a hidden subtree still costs a
    // screen-reader user their place, which defeats the point of collapsing it.
    expect(screen.queryByText('inside')).toBeNull()

    fireEvent.click(header)
    expect(header.getAttribute('aria-expanded')).toBe('true')
    expect(screen.getByText('inside')).toBeTruthy()

    fireEvent.click(header)
    expect(screen.queryByText('inside')).toBeNull()
  })

  it('names the group as a heading, so the document outline is unchanged', () => {
    render(<SettingsSection title="Group" collapsible><p>inside</p></SettingsSection>)
    expect(screen.getByRole('heading', { name: 'Group' })).toBeTruthy()
  })
})

describe('a settings deep link reveals the group that OWNS its target', () => {
  beforeEach(async () => {
    vi.clearAllMocks()
    await initI18n('en')
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { enumerateDevices: async () => [] },
    })
  })
  afterEach(() => cleanup())
  // After-hooks run last-defined first: let the probe strip its parameter and withdraw the signal before cleanup.
  afterEach(() => waitFor(() => expect(screen.getByTestId('pending-link')).toBeEmptyDOMElement()))

  it('opens Fine-tuning for Show words while I speak and leaves Push-to-talk closed', async () => {
    // The real Voice tab, reached the way the command palette reaches it. `Show words while I speak`
    // lives directly in "Fine-tuning"; "Dictation key" is a SEPARATE
    // collapsible group nested inside it and owns none of this. Revealing it too
    // trades "the target stays hidden" for "unrelated groups open and stay open",
    // which is a different wrong answer rather than a fix.
    await mountPanelAt('/settings/voice?highlight=voice.show-words-while-i-speak')

    // The owner opened and the target is on the page.
    await waitFor(() => expect(screen.getByText('Show words while I speak')).toBeTruthy())

    // The unrelated group did not. Asserted by the LABEL of a row only it holds,
    // which is what a reader actually pays for, and on a row the registry lists
    // under its own id (`voice.shortcut-key`).
    expect(screen.queryByText('Shortcut key')).toBeNull()
    expect(screen.queryByText('How the key works')).toBeNull()
    expect(
      screen.getByRole('button', { name: /dictation key/i }).getAttribute('aria-expanded'),
    ).toBe('false')
  })

  it('opens Push-to-talk when the target is the one IT owns', async () => {
    // The mirror image, so the first case cannot be satisfied by never revealing a
    // nested group: `Shortcut key` is inside "Dictation key", which is
    // inside "Fine-tuning", and a deep link to it has to open BOTH.
    await mountPanelAt('/settings/voice?highlight=voice.shortcut-key')

    await waitFor(() => expect(screen.getByText('Shortcut key')).toBeTruthy())
    expect(screen.getByText('Show words while I speak')).toBeTruthy()
  })
})

describe('Voice panel keeps only the necessary decisions on its surface', () => {
  beforeEach(async () => {
    vi.clearAllMocks()
    await initI18n('en')
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { enumerateDevices: async () => [] },
    })
  })
  afterEach(() => cleanup())

  it('shows the six decisions and nothing else', async () => {
    mountPanel()
    await waitFor(() => expect(screen.getByRole('combobox', { name: /model/i })).toBeTruthy())

    // On the surface: what a user came here to decide.
    for (const name of [/microphone/i, /provider/i, /model/i, /language/i]) {
      expect(screen.getByRole('combobox', { name })).toBeTruthy()
    }
    expect(screen.getByText('Enabled')).toBeTruthy()
    expect(screen.getByText('Tidy up transcripts with AI')).toBeTruthy()

    // Behind the disclosure: real, adjustable, and defaulted. Asserted absent by
    // LABEL, because that is what a row costs a reader even when its explanation
    // has already moved into a tip.
    expect(screen.queryByText('Show words while I speak')).toBeNull()
    expect(screen.queryByText('Animation while recording')).toBeNull()
    expect(screen.queryByText('Shortcut key')).toBeNull()
  })

  it('offers Codex with hosted-audio disclosure and no ineffective language or model picker', async () => {
    mountPanel({
      provider: 'codex',
      providers: ['local', 'codex'],
      streaming_providers: ['local', 'codex'],
    })
    await waitFor(() => expect(screen.getByTestId('stt-retention-note').textContent).toContain('OpenAI'))
    expect(screen.getByRole('combobox', { name: /provider/i }).textContent).toContain('Codex')
    expect(screen.queryByRole('combobox', { name: /^language$/i })).toBeNull()
    expect(screen.queryByRole('combobox', { name: /model/i })).toBeNull()
    expect(screen.queryByText('Transcribe (AWS)')).toBeNull()
  })

  it('offers no millisecond dial anywhere, on the surface or under it', async () => {
    mountPanel()
    await waitFor(() => expect(screen.getByRole('button', { name: /fine-tuning/i })).toBeTruthy())
    fireEvent.click(screen.getByRole('button', { name: /fine-tuning/i }))

    // Both duration steppers are gone by measurement, not by taste: a decode costs
    // a large fixed amount plus a small term in the audio length, so the cadence a
    // user could dial was unreachable, and nobody can tell 700 ms from 750 ms by
    // feel. Both keys are still honoured from config.json.
    expect(screen.queryByText(/pause that ends a phrase/i)).toBeNull()
    expect(screen.queryByText(/live transcript refresh/i)).toBeNull()
  })

  it('keeps Status to one word and says what the engine runs on under Fine-tuning > Advanced', async () => {
    mountPanel()
    const more = await screen.findByRole('button', { name: /fine-tuning/i })
    await waitFor(() => expect(screen.getByText('ready')).toBeTruthy())
    fireEvent.click(more)
    const advanced = await screen.findByRole('button', { name: 'Advanced' })
    expect(screen.queryByText(/no GPU in this build/)).toBeNull()
    fireEvent.click(advanced)
    // The MEANING, not the old label. A blind reader on "CPU only" said "I don't
    // really know what it means for me, whether it's good or bad", so the badge now
    // carries the explanation instead of deferring it to a hover target.
    await waitFor(() =>
      expect(screen.getByText('Runs on CPU — no GPU in this build')).toBeTruthy()
    )
    expect(screen.getByText('Engine')).toBeTruthy()
  })

  it.each([[32, '8 decode threads'], [8, '']])('with %i threads stored and 8 in use, reads "%s" beside the engine', async (threads, reading) => {
    mountPanel({ threads, thread_options: [0, 8, 32], threads_auto: 4 })
    fireEvent.click(await screen.findByRole('button', { name: /fine-tuning/i }))
    fireEvent.click(await screen.findByRole('button', { name: 'Advanced' }))
    await screen.findByText(/no GPU in this build/)
    expect(screen.queryByText(/decode threads$/)?.textContent ?? '').toBe(reading)
  })

  it('says at the Auto-submit switch that the text goes to the AI model', async () => {
    mountPanel()
    fireEvent.click(await screen.findByRole('button', { name: /fine-tuning/i }))
    expect(await screen.findByRole('switch', { name: 'Auto-submit when I finish speaking' })).toBeTruthy()
    expect(screen.getByText('Sends the text to AI as you speak.')).toBeTruthy()
  })

  it('keeps "Tell the agent this was dictated" under Fine-tuning > Advanced, off by default, and saves it on toggle', async () => {
    mountPanel()
    await waitFor(() => expect(screen.getByRole('button', { name: /fine-tuning/i })).toBeTruthy())
    fireEvent.click(screen.getByRole('button', { name: /fine-tuning/i }))
    const advanced = await screen.findByRole('button', { name: 'Advanced' })
    expect(screen.queryByText('Tell the agent this was dictated')).toBeNull()

    fireEvent.click(advanced)
    const toggle = await screen.findByRole('switch', { name: /tell the agent this was dictated/i })
    expect(toggle.getAttribute('aria-checked')).toBe('false')

    fireEvent.click(toggle)
    await waitFor(() => expect(mockApi.saveSttConfig).toHaveBeenCalledWith({ dictation_note: true }))
    await waitFor(() => expect(toggle.getAttribute('aria-checked')).toBe('true'))
  })

  it('says under Fine-tuning only where text goes: every other row is its name and its control', async () => {
    mountPanel()
    fireEvent.click(await screen.findByRole('button', { name: /fine-tuning/i }))
    await screen.findByRole('switch', { name: 'Show words while I speak' })
    const words = (label: string) => document.querySelector(`[data-setting-label="${label}"]`)?.textContent
    for (const label of ['Show words while I speak', 'Send when I stop recording', 'Slide to send on the phone', 'Animation while recording']) {
      expect(words(label)).toBe(label)
    }
    expect(words('Auto-submit when I finish speaking')).toBe('Auto-submit when I finish speakingSends the text to AI as you speak.')
  })

  it('has the microphone test and where the audio goes in the row they belong to', async () => {
    mountPanel()
    const row = (label: string) => within(document.querySelector<HTMLElement>(`[data-setting-label="${label}"]`)!)
    await screen.findByRole('combobox', { name: 'Microphone' })
    expect(row('Microphone').getByRole('button', { name: 'Test microphone' })).toHaveTextContent(/^\s*Test$/)
    expect(row('Provider').getByText('Audio goes only to the Crew’s computer and is not kept there.')).toBeTruthy()
  })

  it('reaches the key binding through its own group, two levels down', async () => {
    mountPanel()
    await waitFor(() => expect(screen.getByRole('button', { name: /fine-tuning/i })).toBeTruthy())
    expect(screen.queryByRole('button', { name: /dictation key/i })).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: /fine-tuning/i }))
    const ptt = await screen.findByRole('button', { name: /dictation key/i })
    expect(screen.queryByText('Shortcut key')).toBeNull()

    fireEvent.click(ptt)
    expect(await screen.findByText('Shortcut key')).toBeTruthy()
  })
})
