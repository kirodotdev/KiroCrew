import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import type { RefObject } from 'react'
import '../i18n/all'

import ComputerUseLiveCard, { isComputerUseToolMessage } from '../pages/chat/ComputerUseLiveCard'
import TurnBlock from '../pages/chat/TurnBlock'
import ChatMessageList from '../app-sdk/ChatMessageList'
import { CREWMATE_COMPUTER_USE_ROLE, crewmateLiveCardRenderers, filterCrewmateChatWithLiveCards } from '../components/chat/crewmateLiveCards'
import { useChatPaneRenderers } from '../components/ChatPaneTranscript'
import type { CrewmateIdentity } from '../pages/chat/CrewmateMessage'
import type { DisplayItem, TurnItem } from '../pages/chat/types'
import { api } from '../api/client'
import { encodeLiveFrame } from '../live/liveFrame'
import { computerUseLiveStore } from '../hooks/useComputerUseLive'
import { useVirtualChat } from '../hooks/virtualizer/useVirtualChat'
import { fmtTimeNumeric } from '../i18n/format'
import { relaySessionKey } from '../hooks/useComputerUseFrame'
import { dashboardAutomationSlotKey } from '../monitoring/automation'
import { TOP_OVERLAY_ATTR } from '../pages/chat/browserLiveClearance'
import { renderWithProviders } from './helpers'
import { useDesktopAgentOffered } from '../hooks/useDesktopAgent'
import { SETTINGS_REGISTRY } from '../components/commandPalette/settingsRegistry.gen'
import { settingsRoute } from '../components/commandPalette/settingsRoute'
import { COMPUTER_USE_SETTING_ID, LIVE_VIEW_SETTING_ID } from '../pages/chat/computerUseLiveCaption'
import { COMPUTER_USE_STATUS_HIGHLIGHT_ANCHOR, DESKTOP_AGENT_SCREENSHOTS_HIGHLIGHT_ANCHOR } from '../hooks/settingHighlightIds'

// The desktop agent's setup shows only in its Mac app, which this page is not unless a test says so.
vi.mock('../hooks/useDesktopAgent', async importOriginal => ({
  ...await importOriginal<typeof import('../hooks/useDesktopAgent')>(),
  useDesktopAgentOffered: vi.fn(() => false),
}))

/**
 * The live desktop card in the chat: where TurnBlock puts it (in the transcript, at
 * the turn's Computer Use calls, the width of the message column; no floating
 * window), the face each state shows, the big view and its way back, and which
 * pictures a card may show (its own session's, its own turn's).
 */

/** The Settings search's own entry for the live view switch, the row its hit opens. */
function liveViewSetting() {
  const hit = SETTINGS_REGISTRY.find(e => e.configKey === 'computer_use.live.enabled')
  if (!hit) throw new Error('no Settings entry for computer_use.live.enabled')
  expect(hit.id).toBe(LIVE_VIEW_SETTING_ID)
  return hit
}

const KEY = 'dashboard:s1'
const LIVE_KEY = 's1'
const ANCHOR = 'call:tc-1'

const liveFrame = (seq: number, over: Record<string, unknown> = {}) =>
  encodeLiveFrame(
    { type: 'computer_use_live_frame', session_key: LIVE_KEY, stream: 'st1', seq, w: 640, h: 400, app: 'TextEdit', ...over },
    new Uint8Array([0xff, 0xd8, seq]),
  )

function pushRelayFrame(sessionKey = KEY, app = 'TextEdit', ts?: number) {
  window.dispatchEvent(new CustomEvent('kirocrew-computer-use-frame', { detail: { data: 'QUJD', format: 'jpeg', session_key: sessionKey, app, ts } }))
}

/** The observer the card uses for on-screen; tests fire it by hand. */
let observed: { cb: IntersectionObserverCallback; el: Element }[] = []
class FakeIO {
  constructor(private cb: IntersectionObserverCallback) {}
  observe(el: Element) { observed.push({ cb: this.cb, el }) }
  disconnect() { observed = observed.filter(o => o.cb !== this.cb) }
  unobserve() {}
  takeRecords() { return [] }
  root = null
  rootMargin = ''
  thresholds = []
}
function intersect(visible: boolean) {
  for (const o of observed) o.cb([{ isIntersecting: visible, target: o.el } as IntersectionObserverEntry], o as unknown as IntersectionObserver)
}

let ctx: { drawImage: ReturnType<typeof vi.fn> }
let visibility: ReturnType<typeof vi.fn>

beforeEach(() => {
  computerUseLiveStore.__resetForTests()
  vi.mocked(useDesktopAgentOffered).mockReturnValue(false)
  observed = []
  vi.stubGlobal('IntersectionObserver', FakeIO)
  ctx = { drawImage: vi.fn() }
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(ctx as unknown as CanvasRenderingContext2D)
  vi.stubGlobal('createImageBitmap', vi.fn(async () => ({ close: vi.fn() })))
  visibility = vi.fn(async (_key: string, visible: boolean) => ({ ok: true, session_key: LIVE_KEY, visible, heartbeat_s: 10 }))
  // Each card's own client id is checked in `computerUseLive.test.tsx`; here the posts
  // read as (session, visible).
  vi.spyOn(api, 'computerUseLiveVisibility').mockImplementation(((key: string, visible: boolean) => visibility(key, visible)) as typeof api.computerUseLiveVisibility)
  vi.spyOn(api, 'computerUseLiveAck').mockImplementation(async () => ({ ok: true, acked: true }) as Awaited<ReturnType<typeof api.computerUseLiveAck>>)
})
afterEach(() => {
  computerUseLiveStore.__resetForTests()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

const settle = () => act(async () => { for (let i = 0; i < 20; i += 1) await Promise.resolve() })
const at = (seconds: number) => Date.UTC(2026, 0, 1, 9, 0, seconds)
const card = (running = true, sessionKey = KEY, anchorKey = ANCHOR, anchorTs: number | null = null) =>
  <ComputerUseLiveCard sessionKey={sessionKey} anchorKey={anchorKey} anchorTs={anchorTs} running={running} />
async function show(ui = card()) {
  const view = renderWithProviders(ui)
  await act(async () => { intersect(true) })
  await settle()
  return view
}
const state = () => screen.getByTestId('computer-use-live-card').getAttribute('data-state')
const inlineCanvas = () => screen.getByTestId('cu-live-canvas') as HTMLCanvasElement
/** The empty picture: "No picture yet." alone, and the password rule in the info tip beside it. */
function expectNoPictureYet() {
  const empty = screen.getByTestId('cu-live-empty')
  expect(within(empty).getByTestId('cu-live-empty-line')).toHaveTextContent(/^No picture yet\.$/)
  expect(empty).toHaveTextContent(/^No picture yet\.$/)
  expect(within(empty).getByRole('button', { name: 'More information' })).toHaveAttribute('title', 'Windows with a password field are never shown.')
}

describe('TurnBlock places the card in the transcript', () => {
  const row = (id: string, tool: string): TurnItem => ({ kind: 'single', msg: { role: 'tool', content: `🔧 ${tool}`, cls: '', meta: { tool_call_id: `tc-${id}`, tool_name: tool } }, idx: Number(id) })
  const turn = (items: TurnItem[], complete = false): Extract<DisplayItem, { kind: 'turn' }> => ({ kind: 'turn', items, complete })
  const renderItem = (it: TurnItem) => <div data-testid={`row-${it.kind === 'single' ? (it.msg.meta?.tool_call_id as string) ?? it.msg.role : 'group'}`} />

  it('once per turn, after its last Computer Use row, inside the message column', async () => {
    const { container } = renderWithProviders(
      <TurnBlock turn={turn([row('1', 'read'), row('2', 'computer_get_state'), row('3', 'computer_click'), row('4', 'shell'), row('5', 'computer_end_turn')])} renderItem={renderItem} browserLiveSessionKey={KEY} />,
    )
    // The card loads with the first turn that draws one (lazyLiveCards.tsx).
    expect(await screen.findAllByTestId('computer-use-live-card', undefined, { timeout: 5_000 })).toHaveLength(1)
    const order = Array.from(container.querySelectorAll('[data-testid^="row-"], [data-testid="computer-use-live-card"]')).map(e => e.getAttribute('data-testid'))
    expect(order).toEqual(['row-tc-1', 'row-tc-2', 'row-tc-3', 'computer-use-live-card', 'row-tc-4', 'row-tc-5'])
    // A row of the transcript at the column's width, not a window over the page.
    const cardEl = screen.getByTestId('computer-use-live-card')
    const column = cardEl.parentElement as HTMLElement
    expect(column.style.maxWidth).toBe('var(--mc-content-width, 900px)')
    for (let el: HTMLElement | null = cardEl; el; el = el.parentElement) {
      expect(el.className, el.tagName).not.toMatch(/\bfixed\b/)
      expect(el.style.position, el.tagName).not.toBe('fixed')
    }
  })

  it('anchors on the first Computer Use call, so the card keeps its identity as calls arrive', async () => {
    const { rerender } = renderWithProviders(<TurnBlock turn={turn([row('2', 'computer_get_state')])} renderItem={renderItem} browserLiveSessionKey={KEY} />)
    const first = await screen.findByTestId('computer-use-live-card', undefined, { timeout: 5_000 })
    rerender(<TurnBlock turn={turn([row('2', 'computer_get_state'), row('3', 'computer_click')])} renderItem={renderItem} browserLiveSessionKey={KEY} />)
    expect(screen.getByTestId('computer-use-live-card')).toBe(first)
  })

  it('draws the loading frame only for a running turn, so a past turn that draws nothing never shifts the rows', () => {
    const view = renderWithProviders(<TurnBlock turn={turn([row('2', 'computer_click')], true)} renderItem={renderItem} browserLiveSessionKey={KEY} />)
    expect(screen.queryByTestId('live-card-loading')).toBeNull()
    view.unmount()
    renderWithProviders(<TurnBlock turn={turn([row('2', 'computer_click')])} renderItem={renderItem} browserLiveSessionKey={KEY} />)
    expect(screen.queryByTestId('live-card-loading') ?? screen.queryByTestId('computer-use-live-card')).not.toBeNull()
  })

  it('not without a session key, nor for a turn whose only call ends the turn', () => {
    renderWithProviders(<TurnBlock turn={turn([row('2', 'computer_click')])} renderItem={renderItem} />)
    expect(screen.queryByTestId('computer-use-live-card')).toBeNull()
    renderWithProviders(<TurnBlock turn={turn([row('1', 'read'), row('5', 'computer_end_turn')])} renderItem={renderItem} browserLiveSessionKey={KEY} />)
    expect(screen.queryByTestId('computer-use-live-card')).toBeNull()
  })

  it('a turn that settles keeps its card as the ended row', async () => {
    const view = renderWithProviders(<TurnBlock turn={turn([row('2', 'computer_click')])} renderItem={renderItem} browserLiveSessionKey={KEY} />)
    await act(async () => { pushRelayFrame() })
    await settle()
    view.rerender(<TurnBlock turn={turn([row('2', 'computer_click')], true)} renderItem={renderItem} browserLiveSessionKey={KEY} />)
    await settle()
    expect(state()).toBe('ended')
    expect(screen.getByTestId('cu-live-relayed')).toBeInTheDocument()
  })

  it('a past turn with no picture, as in a reopened chat, draws no card', () => {
    renderWithProviders(<TurnBlock turn={turn([row('2', 'computer_click')], true)} renderItem={renderItem} browserLiveSessionKey={KEY} />)
    expect(screen.queryByTestId('computer-use-live-card')).toBeNull()
    expect(screen.queryByText("Agent's window")).toBeNull()
    expect(screen.queryByText(/Ended/)).toBeNull()
  })

  it('reads a Computer Use call only by its own tool name', () => {
    expect(isComputerUseToolMessage({ role: 'tool', content: '🔧 computer_type_text', cls: '' })).toBe(true)
    expect(isComputerUseToolMessage({ role: 'tool', content: '🔧 shell: echo computer_click', cls: '', meta: { tool_name: 'shell' } })).toBe(false)
    expect(isComputerUseToolMessage({ role: 'assistant', content: 'computer_click', cls: '' })).toBe(false)
  })

  it('draws no card for a shell call whose title mentions a tool, in a chat or a crewmate\'s', () => {
    // As Claude Code, Codex and opencode shells arrive: no stamped name, the command as the title.
    const shell = (id: string, command: string) => ({ role: 'tool', content: `Tool: ${command}`, cls: '', meta: { tool_call_id: id } })
    const rows = [shell('a', 'grep -rn computer_click src'), shell('b', 'pytest -k computer_get_state')]
    renderWithProviders(<TurnBlock turn={turn(rows.map((msg, idx) => ({ kind: 'single', msg, idx })))} renderItem={renderItem} browserLiveSessionKey={KEY} />)
    renderWithProviders(<ChatMessageList messages={filterCrewmateChatWithLiveCards(rows)} running renderers={crewmateLiveCardRenderers(KEY)} />)
    expect(screen.queryByTestId('computer-use-live-card')).toBeNull()
    // The tool's own call, as Claude titles it, draws one in each.
    const own = [...rows, shell('c', 'kirocrew-computer: computer_click')]
    renderWithProviders(<TurnBlock turn={turn(own.map((msg, idx) => ({ kind: 'single', msg, idx })))} renderItem={renderItem} browserLiveSessionKey={KEY} />)
    renderWithProviders(<ChatMessageList messages={filterCrewmateChatWithLiveCards(own)} running renderers={crewmateLiveCardRenderers(KEY)} />)
    expect(screen.getAllByTestId('computer-use-live-card')).toHaveLength(2)
  })

  it('leaves no floating desktop window: the old picture-in-picture modules are gone', () => {
    expect(Object.keys(import.meta.glob('../components/*ComputerUseLiveView*.tsx'))).toEqual([])
  })
})

describe('the card\'s faces', () => {
  it('live: the badge, the app and the painted frame, the box at the frame\'s ratio', async () => {
    await show()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    expect(state()).toBe('live')
    expect(screen.getByTestId('cu-live-badge')).toHaveTextContent('Live')
    expect(screen.getByTestId('cu-live-app')).toHaveTextContent(/^TextEdit$/)
    expect(inlineCanvas().className).not.toContain('hidden')
    expect(screen.getByTestId('cu-live-frame-box').style.aspectRatio).toBe('640 / 400')
    expect(screen.getByTestId('cu-live-status')).toHaveTextContent(/^Live view, read-only$/)
  })

  it('paused: the frame stays, the badge goes, and the line says why', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(0))
    await show()
    now.mockReturnValue(at(30))
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'paused', reason: 'screen_locked' })
    })
    expect(state()).toBe('paused')
    expect(screen.queryByTestId('cu-live-badge')).toBeNull()
    expect(inlineCanvas().className).not.toContain('hidden')
    expect(screen.getByTestId('cu-live-status')).toHaveTextContent('Live view paused: screen locked')
    expect(screen.getByTestId('cu-live-time')).toHaveTextContent(`Last live picture ${fmtTimeNumeric(at(30))}`)
  })

  it('waiting for another window: the frame stays, the badge goes, and the line says so', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(0))
    await show()
    now.mockReturnValue(at(30))
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'paused', reason: 'another_window' })
    })
    expect(state()).toBe('paused')
    expect(screen.queryByTestId('cu-live-badge')).toBeNull()
    expect(inlineCanvas().className).not.toContain('hidden')
    expect(screen.getByTestId('cu-live-status')).toHaveTextContent(/^Live view paused: another window is busy\. Resumes by itself\.$/)
    expect(screen.getByTestId('cu-live-time')).toHaveTextContent(`Last live picture ${fmtTimeNumeric(at(30))}`)
    // Its own next tick returned: live again on the same stream.
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'live', reason: '' })
    })
    expect(state()).toBe('live')
    expect(screen.getByTestId('cu-live-status')).toHaveTextContent(/^Live view, read-only$/)
  })

  it('off: the relayed screenshots, a line that says the view is off, and the way to turn it on', async () => {
    visibility.mockImplementation(async () => ({ ok: false, code: 'live_off' }))
    await show()
    await act(async () => { pushRelayFrame() })
    await settle()
    expect(state()).toBe('off')
    expect(screen.getByTestId('cu-live-relayed')).toBeInTheDocument()
    // The view never started, so the line says it is off, not that it stopped.
    expect(screen.getByTestId('cu-live-status')).toHaveTextContent(/^Live view is off$/)
    // The link opens the live view switch itself, flashed as a Settings search hit is.
    const link = screen.getByTestId('cu-live-settings')
    expect(link).toHaveTextContent(/^Turn on in Settings$/)
    expect(link).toHaveAttribute('href', settingsRoute(liveViewSetting()))
    expect(link).toHaveAttribute('href', '/settings/computer-use?highlight=computer-use.live-view-of-the-agent-s-window')
  })

  it('off before the first screenshot: the empty picture, the off line and the link, and nothing relayed', async () => {
    visibility.mockImplementation(async () => ({ ok: false, code: 'live_off' }))
    await show()
    await settle()
    expect(state()).toBe('off')
    expectNoPictureYet()
    expect(screen.queryByTestId('cu-live-relayed')).toBeNull()
    expect(screen.getByTestId('cu-live-status')).toHaveTextContent(/^Live view is off$/)
    expect(screen.getByTestId('cu-live-settings')).toHaveTextContent(/^Turn on in Settings$/)
    expect(screen.getByTestId('computer-use-live-card')).not.toHaveTextContent(/relayed|screenshot/i)
  })

  it.each([
    ['live_off', 'Live view stopped: turned off in Settings', LIVE_VIEW_SETTING_ID, 'Turn on in Settings'],
    ['disabled', 'Live view stopped: Computer Use off', COMPUTER_USE_SETTING_ID, 'Turn on Computer Use in Settings'],
  ])('a stream that ran and stopped as a switch went off (%s) links to that switch, over its last frame', async (reason, line, setting, words) => {
    await show()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    await act(async () => { computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'ended', reason }) })
    expect(screen.getByTestId('cu-live-status')).toHaveTextContent(line)
    // The words name Computer Use where that is the switch: it allows more than a live view.
    expect(screen.getByTestId('cu-live-settings').textContent).toBe(words)
    const row = SETTINGS_REGISTRY.find(r => r.id === setting)!
    expect(screen.getByTestId('cu-live-settings')).toHaveAttribute('href', settingsRoute(row))
    expect(screen.getByTestId('cu-live-time')).toHaveTextContent(/^Last live picture /)
  })

  it('relay and waiting: the relayed screenshot, else the line that says when one comes', async () => {
    visibility.mockImplementation(async () => ({ ok: false, code: 'unknown_session' }))
    await show()
    expect(state()).toBe('waiting')
    expectNoPictureYet()
    expect(screen.queryByTestId('cu-live-settings')).toBeNull()
    // No picture yet: the footer claims no screenshot it does not show.
    expect(screen.getByTestId('cu-live-status')).toHaveTextContent(/^Read-only$/)
    await act(async () => { pushRelayFrame() })
    await settle()
    expect(state()).toBe('relay')
    // The picture says all there is: whose look it is, and when.
    expect(screen.queryByTestId('cu-live-status')).toBeNull()
    expect(screen.getByTestId('cu-live-time')).toHaveTextContent(/^Agent's screenshot \d/)
  })

  it('screenshots denied links to that switch, by name, only in the app that shows it', async () => {
    const denied = async () => {
      const view = await show()
      await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
      await settle()
      await act(async () => {
        computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'paused', reason: 'observation_withheld' })
      })
      await settle()
      expect(screen.getByTestId('cu-live-status')).toHaveTextContent(/^Live view stopped: screenshots denied$/)
      return view
    }
    const browser = await denied()
    expect(screen.queryByTestId('cu-live-settings')).toBeNull()
    expect(screen.getByTestId('cu-live-where')).toHaveTextContent(/^Allow screenshots in the Mac app's Settings$/)
    browser.unmount()
    vi.mocked(useDesktopAgentOffered).mockReturnValue(true)
    await denied()
    const link = screen.getByTestId('cu-live-settings')
    expect(link).toHaveTextContent(/^Allow screenshots in Settings$/)
    expect(screen.queryByTestId('cu-live-where')).toBeNull()
    const to = new URL(link.getAttribute('href')!, 'http://x')
    expect(to.pathname).toBe('/settings/computer-use')
    // The setup's own switch, never the page's "Automatic screenshots in chats" (`DesktopAgentCard.test.tsx`
    // holds the anchor to that row, `useSettingHighlight.test.ts` waits for it to mount).
    expect(to.searchParams.get('highlight')).toBe(`key:${DESKTOP_AGENT_SCREENSHOTS_HIGHLIGHT_ANCHOR}`)
  })

  it.each([
    ['observation_withheld', /^Live view stopped: /],
    ['no_desktop_session', /^Live view stopped: /],
    ['unsupported', /^Live view not available here$/],
  ])('%s before any picture: no "yet" and no password tip', async (reason, says) => {
    await show()
    await act(async () => { computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: '', state: 'ended', reason }) })
    const empty = screen.getByTestId('cu-live-empty')
    expect(empty).toHaveTextContent(/^No picture\.$/)
    expect(within(empty).queryByRole('button')).toBeNull()
    expect(screen.getByTestId('cu-live-status')).toHaveTextContent(says)
    await act(async () => { screen.getByTestId('cu-live-expand').click() })
    await settle()
    const sheet = within(screen.getByTestId('cu-live-sheet'))
    expect(sheet.getByTestId('cu-live-empty')).toHaveTextContent(/^No picture\.$/)
    expect(sheet.getByTestId('cu-live-status')).toHaveTextContent(says)
  })

  it.each([
    ['no_screen_recording', /^Allow Screen Recording in Settings$/],
    ['check_pending', /^Run check in Settings$/],
  ])('%s: the line is the step, and the link to where it is taken', async (reason, step) => {
    await show()
    await act(async () => { computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: '', state: 'ended', reason }) })
    // None can come before it.
    expect(screen.getByTestId('cu-live-empty')).toHaveTextContent(/^No picture\.$/)
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    expect(inlineCanvas()).not.toHaveClass('opacity-50')
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: 'st1', state: 'paused', reason })
    })
    await settle()
    const link = screen.getByTestId('cu-live-settings')
    expect(link).toHaveTextContent(step)
    // The picture from before is still there, dimmed.
    expect(inlineCanvas()).toHaveClass('opacity-50')
    expect(inlineCanvas()).not.toHaveClass('hidden')
    // Once: the line is not said beside the link too.
    expect(screen.queryByTestId('cu-live-status')).toBeNull()
    const to = new URL(link.getAttribute('href')!, 'http://x')
    expect(to.pathname).toBe('/settings/computer-use')
    // `ComputerUsePanel.test.tsx` holds the anchor to the setup status, and what it says then.
    expect(to.searchParams.get('highlight')).toBe(`key:${COMPUTER_USE_STATUS_HIGHLIGHT_ANCHOR}`)
  })

  it('waiting with the live view on: the empty picture over a footer that names no screenshot', async () => {
    await show()
    expect(state()).toBe('waiting')
    expectNoPictureYet()
    expect(screen.queryByTestId('cu-live-relayed')).toBeNull()
    expect(screen.getByTestId('cu-live-status')).toHaveTextContent(/^Read-only$/)
    expect(screen.getByTestId('computer-use-live-card')).not.toHaveTextContent(/relayed|screenshot/i)
  })

  it('ended: the turn over, the card folds to the done row with the same canvas as its thumbnail', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(0))
    const view = await show()
    now.mockReturnValue(at(30))
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    const canvas = inlineCanvas()
    const calls = visibility.mock.calls.length
    view.rerender(card(false))
    await settle()
    expect(state()).toBe('ended')
    expect(inlineCanvas()).toBe(canvas)
    expect(canvas.width).toBe(640)
    expect(canvas.className).not.toContain('hidden')
    expect(screen.getByTestId('cu-live-done-meta')).toHaveTextContent(`Ended · Last live picture ${fmtTimeNumeric(at(30))}`)
    // It wraps in a narrow card, as the footer does, so the time is never cut.
    expect(screen.getByTestId('cu-live-done-meta').className).not.toMatch(/truncate|nowrap/)
    expect(screen.queryByTestId('cu-live-badge')).toBeNull()
    // It stopped watching, and watches no more.
    expect(visibility.mock.calls.slice(calls)).toEqual([[KEY, false]])
  })

  it('a finished turn\'s card never says it watches, and with no picture draws nothing', async () => {
    await show(card(false))
    expect(visibility).not.toHaveBeenCalled()
    expect(screen.queryByTestId('computer-use-live-card')).toBeNull()
  })

  it('a turn that ends with no picture folds away, its watch ended', async () => {
    const view = await show()
    expect(state()).toBe('waiting')
    view.rerender(card(false))
    await settle()
    expect(screen.queryByTestId('computer-use-live-card')).toBeNull()
    expect(visibility.mock.calls.at(-1)).toEqual([KEY, false])
  })

  it('busy: with no picture yet, one line in the picture\'s place says when it starts', async () => {
    await show()
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: '', state: 'ended', reason: 'busy' })
    })
    expect(state()).toBe('paused')
    expect(screen.getByTestId('cu-live-empty')).toHaveTextContent("Live view starts when another one ends.")
    expect(screen.getAllByText("Live view starts when another one ends.")).toHaveLength(1)
    expect(screen.queryByText(/No picture yet/)).toBeNull()
    // The line stands alone: no tip about password windows beside it.
    expect(within(screen.getByTestId('cu-live-empty')).queryByRole('button', { name: 'More information' })).toBeNull()
    expect(screen.queryByTestId('cu-live-status')).toBeNull()
    // The big view says the same one line.
    fireEvent.click(screen.getByTestId('cu-live-expand'))
    await settle()
    const sheet = screen.getByTestId('cu-live-sheet')
    expect(sheet).toHaveTextContent("Live view starts when another one ends.")
    expect(sheet).not.toHaveTextContent(/No picture yet/)
    expect(screen.queryByTestId('cu-live-status')).toBeNull()
  })

  it('busy with a relayed screenshot: the picture, and the same line under it', async () => {
    await show()
    await act(async () => { pushRelayFrame() })
    await act(async () => {
      computerUseLiveStore.applyEvent({ session_key: LIVE_KEY, stream: '', state: 'ended', reason: 'busy' })
    })
    await settle()
    expect(screen.getByTestId('cu-live-relayed')).toBeInTheDocument()
    expect(screen.getByTestId('cu-live-status')).toHaveTextContent("Live view starts when another one ends.")
    expect(screen.queryByTestId('cu-live-empty')).toBeNull()
  })
})

describe('the turn ends in a transcript that follows its tail', () => {
  // The chat transcript's own virtualizer, over rows of a fixed height, with the
  // turn as its tail. A prompt sent from another tab or device lands in the
  // transcript above the turn after the turn began, and the turn ends after it.
  type Row = { id: string; complete?: boolean }
  const ROW_H = 100
  const CLIENT = 400
  const cuRow: TurnItem = { kind: 'single', msg: { role: 'tool', content: '🔧 computer_type_text', cls: '', meta: { tool_call_id: 'tc-1', tool_name: 'computer_type_text' } }, idx: 11 }
  const renderItem = () => <div />
  const turnOf = (complete: boolean): Extract<DisplayItem, { kind: 'turn' }> => ({ kind: 'turn', items: [cuRow], complete })
  const fillers: Row[] = Array.from({ length: 10 }, (_, i) => ({ id: `f${i}` }))

  function Transcript({ rows, scrollerRef }: { rows: Row[]; scrollerRef: RefObject<HTMLDivElement | null> }) {
    const v = useVirtualChat<Row>({ items: rows, sessionId: 'cu-turn-end', getKey: r => r.id, overscan: 2, externalScrollerRef: scrollerRef, estimatedHeight: ROW_H })
    return (
      <div ref={scrollerRef as RefObject<HTMLDivElement>}>
        <div ref={v.topSentinelRef} />
        <div style={{ height: v.offsetBefore }} />
        {v.virtualItems.map(it => (
          <div key={it.key} data-index={it.index} ref={v.measureRef(it.index)}>
            {it.data.complete !== undefined && <TurnBlock turn={turnOf(it.data.complete)} renderItem={renderItem} browserLiveSessionKey={KEY} />}
          </div>
        ))}
        <div style={{ height: v.offsetAfter }} />
        <div ref={v.bottomSentinelRef} />
      </div>
    )
  }

  let frames: FrameRequestCallback[] = []
  let undoLayout: (() => void) | null = null
  beforeEach(() => {
    localStorage.clear()
    frames = []
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => frames.push(cb))
    vi.stubGlobal('cancelAnimationFrame', () => {})
  })
  afterEach(() => {
    undoLayout?.()
    undoLayout = null
  })
  const flushFrames = () => act(() => { frames.splice(0).forEach(cb => cb(0)) })

  /** Rows are ROW_H tall and stack in the scroller; the spacers are their inline height. */
  function fakeLayout(scroller: HTMLElement): () => number {
    const proto = HTMLElement.prototype
    const rect = proto.getBoundingClientRect
    const offsetHeight = Object.getOwnPropertyDescriptor(proto, 'offsetHeight')
    const heightOf = (el: Element) => (el.getAttribute('data-index') !== null ? ROW_H : parseFloat((el as HTMLElement).style.height) || 0)
    const box = (top: number, height: number) => ({ top, bottom: top + height, height, left: 0, right: 0, width: 0, x: 0, y: top, toJSON: () => ({}) }) as DOMRect
    proto.getBoundingClientRect = function (this: HTMLElement) {
      if (this === scroller) return box(0, CLIENT)
      if (this.parentElement !== scroller) return rect.call(this)
      let y = 0
      for (const sib of Array.from(scroller.children)) {
        if (sib === this) break
        y += heightOf(sib)
      }
      return box(y - scroller.scrollTop, heightOf(this))
    }
    Object.defineProperty(proto, 'offsetHeight', { configurable: true, get(this: HTMLElement) { return this.getAttribute('data-index') !== null ? ROW_H : 0 } })
    undoLayout = () => {
      proto.getBoundingClientRect = rect
      if (offsetHeight) Object.defineProperty(proto, 'offsetHeight', offsetHeight)
    }
    return () => Array.from(scroller.children).reduce((sum, c) => sum + heightOf(c), 0)
  }

  /** The transcript opened at its tail, a reader following it, the card on screen. */
  async function openTranscript() {
    const scrollerRef: RefObject<HTMLDivElement | null> = { current: null }
    const rows = (list: Row[]) => <Transcript rows={list} scrollerRef={scrollerRef} />
    const view = renderWithProviders(rows([...fillers, { id: 'turn', complete: false }]))
    const el = scrollerRef.current!
    const content = fakeLayout(el)
    let top = 0
    Object.defineProperty(el, 'scrollTop', { configurable: true, get: () => top, set: (v: number) => { top = Math.max(0, Math.min(v, content() - CLIENT)) } })
    Object.defineProperty(el, 'clientHeight', { configurable: true, get: () => CLIENT })
    Object.defineProperty(el, 'scrollHeight', { configurable: true, get: content })
    act(() => { view.rerender(rows([...fillers, { id: 'turn', complete: false }])) })
    flushFrames()
    act(() => { el.scrollTop = el.scrollHeight; el.dispatchEvent(new Event('scroll')) })
    flushFrames()
    await act(async () => {
      for (const o of observed) if (o.el.matches('[data-testid="computer-use-live-card"]')) o.cb([{ isIntersecting: true, target: o.el } as IntersectionObserverEntry], o as unknown as IntersectionObserver)
    })
    await settle()
    const update = async (list: Row[]) => {
      act(() => { view.rerender(rows(list)) })
      flushFrames()
      await settle()
    }
    return { update }
  }

  it('keeps its canvas and the last live frame, not the first relayed screenshot', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(0))
    const { update } = await openTranscript()
    now.mockReturnValue(at(5))
    await act(async () => { pushRelayFrame() })
    await settle()
    expect(state()).toBe('relay')
    now.mockReturnValue(at(10))
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    now.mockReturnValue(at(20))
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(2, { w: 800, h: 500 })) })
    await settle()
    expect(state()).toBe('live')
    const canvas = inlineCanvas()
    expect(canvas.width).toBe(800)

    now.mockReturnValue(at(30))
    await update([...fillers, { id: 'prompt' }, { id: 'turn', complete: false }])
    await update([...fillers, { id: 'prompt' }, { id: 'turn', complete: true }])

    expect(state()).toBe('ended')
    expect(inlineCanvas()).toBe(canvas)
    expect(canvas.width).toBe(800)
    expect(canvas.className).not.toContain('hidden')
    expect(screen.queryByTestId('cu-live-relayed')).toBeNull()
    expect(screen.getByTestId('cu-live-done-meta')).toHaveTextContent(`Ended · Last live picture ${fmtTimeNumeric(at(20))}`)
  })

  it('shows the turn\'s relayed screenshot when no live frame ever painted', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(0))
    visibility.mockImplementation(async () => ({ ok: false, code: 'computer_use_disabled' }))
    const { update } = await openTranscript()
    now.mockReturnValue(at(5))
    await act(async () => { pushRelayFrame() })
    await settle()

    now.mockReturnValue(at(30))
    await update([...fillers, { id: 'prompt' }, { id: 'turn', complete: false }])
    await update([...fillers, { id: 'prompt' }, { id: 'turn', complete: true }])

    expect(state()).toBe('ended')
    expect(screen.getByTestId('cu-live-relayed')).toBeInTheDocument()
    expect(inlineCanvas().className).toContain('hidden')
    expect(screen.getByTestId('cu-live-done-meta')).toHaveTextContent(`Ended · Agent's screenshot ${fmtTimeNumeric(at(5))}`)
  })
})

describe('the big view', () => {
  it.each([['running', true], ['ended', false]])('closing the sheet puts keyboard focus on the card\'s expand button: %s', async (_name, running) => {
    const view = await show()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    if (!running) view.rerender(card(false))
    await settle()
    const opener = screen.getByTestId('cu-live-expand')
    act(() => opener.focus())
    fireEvent.click(opener)
    const sheet = await screen.findByTestId('cu-live-sheet')
    expect(screen.queryByTestId('cu-live-expand')).toBeNull()
    fireEvent.keyDown(sheet, { key: 'Escape' })
    await waitFor(() => expect(screen.getByTestId('cu-live-expand')).toHaveFocus())
    expect(screen.queryByTestId('cu-live-sheet')).toBeNull()
  })

  it('Expand moves the picture to a full-screen sheet, and closing it brings the picture back', async () => {
    await show()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    const inline = inlineCanvas()
    fireEvent.click(screen.getByTestId('cu-live-expand'))
    await settle()
    const sheet = screen.getByTestId('cu-live-sheet')
    const big = screen.getByTestId('cu-live-sheet-canvas') as HTMLCanvasElement
    expect(screen.getByTestId('computer-use-live-card')).toHaveAttribute('data-expanded', 'true')
    expect(screen.getByTestId('cu-live-staged')).toHaveTextContent('Showing full screen')
    // The sheet's canvas takes the card's frame at once.
    expect(big.width).toBe(640)
    expect(ctx.drawImage).toHaveBeenLastCalledWith(inline, 0, 0)
    // The stream paints there while it is open; the card still watches though scrolled off.
    await act(async () => { intersect(false) })
    await settle()
    expect(visibility.mock.calls.at(-1)).toEqual([KEY, true])
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(2, { w: 800, h: 500 })) })
    await settle()
    expect(big.width).toBe(800)
    expect(inline.width).toBe(640)
    expect(sheet).toBeInTheDocument()
    fireEvent.keyDown(sheet, { key: 'Escape' })
    await settle()
    expect(screen.queryByTestId('cu-live-sheet')).toBeNull()
    expect(screen.getByTestId('computer-use-live-card')).not.toHaveAttribute('data-expanded')
    expect(inlineCanvas()).toBe(inline)
    expect(inline.width).toBe(800)
    expect(ctx.drawImage).toHaveBeenLastCalledWith(big, 0, 0)
    // Back in the chat and scrolled off, it stops watching.
    expect(visibility.mock.calls.at(-1)).toEqual([KEY, false])
  })

  it('an ended card opens its last frame big too, with View full screen', async () => {
    const view = await show()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    view.rerender(card(false))
    expect(screen.getByTestId('cu-live-expand')).toHaveTextContent('View full screen')
    fireEvent.click(screen.getByTestId('cu-live-expand'))
    await settle()
    expect((screen.getByTestId('cu-live-sheet-canvas') as HTMLCanvasElement).width).toBe(640)
  })
})

describe('which pictures a card shows', () => {
  it('only its own session\'s relayed screenshots', async () => {
    await show()
    await act(async () => { pushRelayFrame('dashboard:s2') })
    await settle()
    expect(screen.queryByTestId('cu-live-relayed')).toBeNull()
    await act(async () => { pushRelayFrame(LIVE_KEY) })
    await settle()
    expect(screen.getByTestId('cu-live-relayed')).toBeInTheDocument()
  })

  it('a chat a channel started meets its screenshots under the slot fold both sides use', async () => {
    // The gateway names the session as the channel does; the chat's slot folds the
    // colon away, as the live registry's `_normalize_slot_key` does.
    expect(relaySessionKey('slack:C1:1700.1')).toBe(relaySessionKey('slack_C1_1700.1'))
    expect(relaySessionKey('dashboard:slack_C1_1700.1')).toBe(dashboardAutomationSlotKey('slack:C1:1700.1'))
    await show(card(true, 'slack_C1_1700.1'))
    await act(async () => { pushRelayFrame('slack:C1:1700.2') })
    await settle()
    expect(screen.queryByTestId('cu-live-relayed')).toBeNull()
    await act(async () => { pushRelayFrame('slack:C1:1700.1') })
    await settle()
    expect(screen.getByTestId('cu-live-relayed')).toBeInTheDocument()
  })

  /** The gateway's clock, in the relay's seconds; the browser's runs 90 s behind or ahead of it. */
  const gateway = (seconds: number) => at(seconds) / 1000
  it.each([['the same clock', 0], ['a browser clock 90 s behind', -90], ['a browser clock 90 s ahead', 90]])('a card first mounted mid-turn shows this turn\'s screenshot, never an earlier one\'s: %s', async (_name, skew) => {
    const now = vi.spyOn(Date, 'now')
    const relayAt = async (seconds: number, app: string) => {
      now.mockReturnValue(at(seconds + skew))
      await act(async () => { pushRelayFrame(KEY, app, gateway(seconds)) })
    }
    // The earlier turn's screenshot, then the person is in another chat as this turn starts at 10.
    await relayAt(5, 'Notes')
    now.mockReturnValue(at(12 + skew))
    const early = renderWithProviders(card(true, KEY, 'call:mid', at(10)))
    await settle()
    expect(screen.queryByTestId('cu-live-relayed')).toBeNull()
    early.unmount()
    await relayAt(15, 'TextEdit')
    now.mockReturnValue(at(20 + skew))
    // Back in the chat: a card that never saw the turn, and the one that was here before.
    const view = renderWithProviders(<>{card(true, KEY, 'call:mid', at(10))}{card(true, KEY, 'call:new', at(10))}</>)
    await settle()
    for (const el of screen.getAllByTestId('computer-use-live-card')) {
      expect(within(el).getByTestId('cu-live-relayed')).toBeInTheDocument()
      expect(within(el).getByTestId('cu-live-app')).toHaveTextContent(/^TextEdit$/)
    }
    // Ended, it keeps that picture while the next turn's comes in.
    view.rerender(<>{card(false, KEY, 'call:mid', at(10))}{card(true, KEY, 'call:next', at(30))}</>)
    await relayAt(35, 'Calculator')
    await settle()
    const [ended, running] = screen.getAllByTestId('computer-use-live-card')
    expect(ended).toHaveAttribute('data-state', 'ended')
    expect(within(ended).getByTestId('cu-live-app')).toHaveTextContent(/^TextEdit$/)
    expect(within(running).getByTestId('cu-live-app')).toHaveTextContent(/^Calculator$/)
  })

  it('a relay or a row with no time falls back to when the card first saw the turn run', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(15))
    await act(async () => { pushRelayFrame(KEY, 'Notes') })
    now.mockReturnValue(at(20))
    renderWithProviders(<>{card(true, KEY, 'call:no-relay-ts', at(10))}{card(true, KEY, 'call:no-row-ts', null)}</>)
    await settle()
    expect(screen.queryByTestId('cu-live-relayed')).toBeNull()
    now.mockReturnValue(at(25))
    await act(async () => { pushRelayFrame(KEY, 'TextEdit', gateway(25)) })
    await settle()
    expect(screen.getAllByTestId('cu-live-relayed')).toHaveLength(2)
  })

  it('a chat reopened from history shows no picture on its past turn, whatever the store holds', async () => {
    await act(async () => { pushRelayFrame(KEY, 'TextEdit', gateway(15)) })
    renderWithProviders(card(false, KEY, 'call:past', at(10)))
    await settle()
    expect(screen.queryByTestId('computer-use-live-card')).toBeNull()
  })

  it('TurnBlock and the crewmate row hand the card the time its anchor row was written', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(15))
    await act(async () => { pushRelayFrame(KEY, 'TextEdit', gateway(15)) })
    now.mockReturnValue(at(20))
    const msg = { role: 'tool', content: '🔧 computer_click', cls: '', ts: new Date(at(10)).toISOString(), meta: { tool_call_id: 'tc-ts', tool_name: 'computer_click' } }
    const { unmount } = renderWithProviders(<TurnBlock turn={{ kind: 'turn', items: [{ kind: 'single', msg, idx: 0 }], complete: false }} renderItem={() => null} browserLiveSessionKey={KEY} />)
    expect(screen.getByTestId('cu-live-relayed')).toBeInTheDocument()
    unmount()
    const crew = { ...msg, meta: { ...msg.meta, tool_call_id: 'tc-crew' } }
    renderWithProviders(<ChatMessageList messages={filterCrewmateChatWithLiveCards([crew])} running renderers={crewmateLiveCardRenderers(KEY)} />)
    expect(screen.getByTestId('cu-live-relayed')).toBeInTheDocument()
  })

  it('no screenshot of an earlier turn in a new card, and none of a later turn in an ended one', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(at(0))
    await act(async () => { pushRelayFrame(KEY, 'Notes') })
    now.mockReturnValue(at(10))
    const view = renderWithProviders(<>{card(true, KEY, 'call:first')}</>)
    await act(async () => { intersect(true) })
    await settle()
    expect(screen.queryByTestId('cu-live-relayed')).toBeNull()
    now.mockReturnValue(at(20))
    await act(async () => { pushRelayFrame(KEY, 'TextEdit') })
    await settle()
    expect(screen.getByTestId('cu-live-app')).toHaveTextContent(/^TextEdit$/)
    // The turn ends; the next one's card follows the session's later screenshots.
    now.mockReturnValue(at(30))
    view.rerender(<>{card(false, KEY, 'call:first')}{card(true, KEY, 'call:second')}</>)
    await act(async () => { intersect(true) })
    now.mockReturnValue(at(40))
    await act(async () => { pushRelayFrame(KEY, 'Calculator') })
    await settle()
    const [ended, running] = screen.getAllByTestId('computer-use-live-card')
    expect(ended).toHaveAttribute('data-state', 'ended')
    expect(within(ended).getByTestId('cu-live-app')).toHaveTextContent(/^TextEdit$/)
    expect(within(running).getByTestId('cu-live-app')).toHaveTextContent(/^Calculator$/)
  })
})

const rect = (top: number, bottom: number) => ({ top, bottom, left: 0, right: 800, width: 800, height: bottom - top, x: 0, y: top, toJSON: () => ({}) }) as DOMRect

/** Lay out the card in a scroller, with one row under it: the card's row at 80 to 580,
 *  the card 500 px tall and its frame box 420. Their own rects read as in the middle of
 *  the card's layout spring, scaled to 0.8, so a cap taken from them is wrong. An
 *  element that is no longer in the page measures 0, as in a browser. */
function placeCard(rowBelow: HTMLElement) {
  const id = (el: Element | null) => el?.getAttribute('data-testid')
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    if (!this.isConnected) return rect(0, 0)
    if (id(this) === 'computer-use-live-card') return rect(80, 480)
    if (id(this) === 'cu-live-frame-box') return rect(115, 451)
    if (id(this.firstElementChild) === 'computer-use-live-card') return rect(80, 580)
    if (this === rowBelow) return rect(580, 640)
    return rect(0, 0)
  })
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) {
    if (!this.isConnected) return 0
    return id(this) === 'computer-use-live-card' ? 500 : id(this) === 'cu-live-frame-box' ? 420 : 0
  })
}

/** A scrolling transcript under the title row's overlay, with the card inside. */
function mountInScroller(ui = card(), overlayBottom = 64) {
  const overlay = document.createElement('div')
  overlay.setAttribute(TOP_OVERLAY_ATTR, '')
  document.body.appendChild(overlay)
  vi.spyOn(overlay, 'getBoundingClientRect').mockReturnValue(rect(0, overlayBottom))
  const scroller = document.createElement('div')
  scroller.style.overflowY = 'auto'
  Object.defineProperty(scroller, 'clientHeight', { value: 800 })
  vi.spyOn(scroller, 'getBoundingClientRect').mockReturnValue(rect(0, 800))
  document.body.appendChild(scroller)
  const view = renderWithProviders(ui, { container: scroller })
  return { overlay, scroller, view, cleanup: () => { view.unmount(); overlay.remove(); scroller.remove() } }
}

describe('the header stays in view while the turn runs', () => {
  it('sticky in the chat\'s scroller, just under the title row, on a card that clips without scrolling', async () => {
    const world = mountInScroller()
    await act(async () => { intersect(true) })
    await settle()
    const head = screen.getByTestId('cu-live-head')
    expect(head.className).toMatch(/\bsticky\b/)
    expect(head.className).toMatch(/\bbg-card\b/)
    expect(head.style.top).toBe('64px')
    // It sticks within the frame's box, so it never comes over the caption, and covers
    // the frame above itself.
    expect(head.parentElement).toContainElement(screen.getByTestId('cu-live-frame-box'))
    expect(head.parentElement).not.toContainElement(screen.getByTestId('cu-live-status'))
    expect(head.className).toMatch(/\bbefore:bottom-full\b.*\bbefore:bg-card\b/)
    // `overflow: hidden` would make the card the header's scroll container.
    const root = screen.getByTestId('computer-use-live-card')
    expect(root.className).toMatch(/\boverflow-clip\b/)
    expect(root.className).not.toMatch(/\boverflow-hidden\b/)
    world.cleanup()
  })

  it('follows the overlay as it grows (the pinned prompt) on the next scroll', async () => {
    const world = mountInScroller()
    await settle()
    vi.spyOn(world.overlay, 'getBoundingClientRect').mockReturnValue(rect(0, 150))
    await act(async () => {
      world.scroller.dispatchEvent(new Event('scroll'))
      await new Promise(done => requestAnimationFrame(() => done(null)))
    })
    expect(screen.getByTestId('cu-live-head').style.top).toBe('150px')
    world.cleanup()
  })

  // Sticky counts from inside the scroller's top padding; the overlay is measured from its edge.
  it.each([
    ['the chat page: no padding, the title row and the pinned prompt', '0px', 90, '90px', 800 - 98 - 16],
    ['a split view\'s pane: 12 px of padding under a pinned prompt', '12px', 41, '29px', 800 - 49 - 16],
    ['a split view\'s pane with no pinned prompt', '12px', 0, '0px', 800 - 12 - 16],
    ['a crewmate\'s chat: the padding alone clears the name row', '120.625px', 0, '0px', 663],
  ])('stops right under what floats over the transcript, and the frame leaves it room, in %s', async (_host, padding, overlayBottom, top, cap) => {
    const world = mountInScroller(card(), overlayBottom)
    world.scroller.style.paddingTop = padding
    await act(async () => {
      world.scroller.dispatchEvent(new Event('scroll'))
      await new Promise(done => requestAnimationFrame(() => done(null)))
    })
    expect(screen.getByTestId('cu-live-head').style.top).toBe(top)
    expect(screen.getByTestId('cu-live-frame-box').style.maxHeight).toBe(`${cap}px`)
    world.cleanup()
  })

  it('caps the frame so the whole card fits above the rows under it and the composer, also while its layout spring runs', async () => {
    const world = mountInScroller()
    // The composer dock's strip and clearance, and one row the turn streamed after the card.
    world.scroller.style.paddingBottom = '120px'
    const rowBelow = document.createElement('div')
    world.scroller.appendChild(rowBelow)
    placeCard(rowBelow)
    await act(async () => {
      world.scroller.dispatchEvent(new Event('scroll'))
      await new Promise(done => requestAnimationFrame(() => done(null)))
    })
    // 800 visible, minus the title row and its gap (72), the row under the card and the
    // dock's padding (60 + 120), the card's own chrome (500 - 420) and the margin (16).
    expect(screen.getByTestId('cu-live-frame-box').style.maxHeight).toBe(`${800 - 72 - 180 - 80 - 16}px`)
    rowBelow.remove()
    world.cleanup()
  })

  it('not once the turn is over', async () => {
    const world = mountInScroller()
    await act(async () => { intersect(true) })
    await settle()
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    world.view.rerender(card(false))
    await settle()
    expect(state()).toBe('ended')
    expect(screen.queryByTestId('cu-live-head')).toBeNull()
    expect(screen.getByTestId('cu-live-done')).not.toHaveAttribute('style')
    world.cleanup()
  })
})

describe('two panes stacked, the lower one\'s prompt pinned', () => {
  /** A pane of a split view: its own pinned prompt and its own 400 px scroller. */
  function pane(top: number, promptBottom: number) {
    const root = document.createElement('div')
    root.setAttribute('data-chat-pane', '')
    const prompt = document.createElement('div')
    prompt.setAttribute('data-testid', 'pinned-prompt')
    const scroller = document.createElement('div')
    scroller.style.overflowY = 'auto'
    Object.defineProperty(scroller, 'clientHeight', { value: 400 })
    root.append(prompt, scroller)
    document.body.appendChild(root)
    vi.spyOn(prompt, 'getBoundingClientRect').mockReturnValue(rect(top, promptBottom))
    vi.spyOn(scroller, 'getBoundingClientRect').mockReturnValue(rect(top, top + 400))
    return { root, scroller }
  }

  it('each card takes its header stop and its height cap from its own pane', async () => {
    const upper = pane(0, 40)
    const lower = pane(400, 460)
    const views = [
      renderWithProviders(card(true, 'dashboard:s1'), { container: upper.scroller }),
      renderWithProviders(card(true, 'dashboard:s2'), { container: lower.scroller }),
    ]
    await settle()
    const fit = (el: HTMLElement) => [within(el).getByTestId('cu-live-head').style.top, within(el).getByTestId('cu-live-frame-box').style.maxHeight]
    // 400 visible, minus the pane's own prompt and its gap (8) and the margin (16).
    expect(fit(upper.root)).toEqual(['40px', `${400 - 48 - 16}px`])
    expect(fit(lower.root)).toEqual(['60px', `${400 - 68 - 16}px`])
    for (const v of views) v.unmount()
    upper.root.remove()
    lower.root.remove()
  })
})

describe('a card whose root comes back', () => {
  /** The card's frame cap in the scroller `placeRows` lays out: 800 visible, minus the
   *  title row and its gap (72), the row under the card and the dock's padding
   *  (60 + 120), the card's own chrome (500 - 420) and the margin (16). */
  const FITTED = `${800 - 72 - 180 - 80 - 16}px`

  /** The card's current root comes into view or leaves it. An observer left on a root
   *  that is no longer in the page hears nothing, as in a browser. */
  function intersectRoot(visible: boolean) {
    const root = screen.getByTestId('computer-use-live-card')
    for (const o of observed) if (o.el === root) o.cb([{ isIntersecting: visible, target: o.el } as IntersectionObserverEntry], o as unknown as IntersectionObserver)
  }

  /** One row under the card and the composer dock's strip. */
  function placeRows(scroller: HTMLElement) {
    scroller.style.paddingBottom = '120px'
    const rowBelow = document.createElement('div')
    scroller.appendChild(rowBelow)
    placeCard(rowBelow)
    return rowBelow
  }

  async function refit(scroller: HTMLElement) {
    await act(async () => {
      scroller.dispatchEvent(new Event('scroll'))
      await new Promise(done => requestAnimationFrame(() => done(null)))
    })
  }

  it('first drawn as nothing, then running (a reload before the turn reads as running): it watches once seen and fits its frame', async () => {
    const world = mountInScroller(card(false))
    const rowBelow = placeRows(world.scroller)
    await settle()
    expect(screen.queryByTestId('computer-use-live-card')).toBeNull()
    world.view.rerender(card(true))
    await settle()
    expect(state()).toBe('waiting')
    await act(async () => { intersectRoot(true) })
    await settle()
    expect(visibility.mock.calls.at(-1)).toEqual([KEY, true])
    expect(screen.getByTestId('cu-live-frame-box').style.maxHeight).toBe(FITTED)
    rowBelow.remove()
    world.cleanup()
  })

  it('running, then not and with no picture, then running again: its new root is seen and fitted', async () => {
    const world = mountInScroller(card(true))
    const rowBelow = placeRows(world.scroller)
    await act(async () => { intersectRoot(true) })
    await settle()
    // Scrolled away, and the turn reads as over for a moment (the running latch drops).
    await act(async () => { intersectRoot(false) })
    await settle()
    expect(visibility.mock.calls.at(-1)).toEqual([KEY, false])
    world.view.rerender(card(false))
    await settle()
    expect(screen.queryByTestId('computer-use-live-card')).toBeNull()
    world.view.rerender(card(true))
    await settle()
    expect(state()).toBe('waiting')
    await act(async () => { intersectRoot(true) })
    await settle()
    expect(visibility.mock.calls.at(-1)).toEqual([KEY, true])
    await refit(world.scroller)
    expect(screen.getByTestId('cu-live-frame-box').style.maxHeight).toBe(FITTED)
    rowBelow.remove()
    world.cleanup()
  })

  it('a root that comes back starts unseen: no watch until its own observer answers', async () => {
    const view = await show()
    expect(visibility.mock.calls.at(-1)).toEqual([KEY, true])
    view.rerender(card(false))
    await settle()
    expect(visibility.mock.calls.at(-1)).toEqual([KEY, false])
    const calls = visibility.mock.calls.length
    view.rerender(card(true))
    await settle()
    expect(visibility.mock.calls.slice(calls)).toEqual([])
    await act(async () => { intersectRoot(true) })
    await settle()
    expect(visibility.mock.calls.slice(calls)).toEqual([[KEY, true]])
  })
})

describe('a chat pane mounts the card for the session it shows', () => {
  const tool = (id: string, name: string) => ({ role: 'tool', content: `🔧 ${name}`, cls: '', meta: { tool_call_id: id, tool_name: name } })
  const user = { role: 'user', content: 'Write the note', cls: '' }
  /** A pane as `ChatPane` draws it: its rows and renderers from `useChatPaneRenderers`. */
  function Pane({ slotKey, crewmate }: { slotKey: string; crewmate?: boolean }) {
    const rows = [user, tool(`a-${slotKey}`, 'computer_get_state'), tool(`b-${slotKey}`, 'computer_click')]
    // As ChatPane hands them over: a crewmate's chat keeps only its card rows of the tool calls.
    const messages = crewmate ? filterCrewmateChatWithLiveCards(rows) : rows
    const { listMessages, renderers, liveSessionKey } = useChatPaneRenderers({
      slotKey,
      busyMode: 'split',
      crewmate: crewmate ? { name: 'helper', label: 'Helper' } as CrewmateIdentity : undefined,
      crewmateTranscript: undefined,
      messages,
      resume: { continuable: false, interrupted: false, continuing: false, onContinue: () => {} },
    })
    return <div data-testid={`pane-${slotKey}`}><ChatMessageList messages={listMessages} renderers={renderers} liveSessionKey={liveSessionKey} running /></div>
  }

  it('each pane of a grid draws its own session\'s card, after the turn\'s last Computer Use call', async () => {
    renderWithProviders(<><Pane slotKey="dashboard:s1" /><Pane slotKey="dashboard:s2" /></>)
    await act(async () => { intersect(true) })
    await settle()
    for (const key of ['dashboard:s1', 'dashboard:s2']) {
      const pane = screen.getByTestId(`pane-${key}`)
      expect(within(pane).getAllByTestId('computer-use-live-card')).toHaveLength(1)
      expect(within(pane).getByTestId('computer-use-live-card').getAttribute('data-state')).not.toBe('ended')
    }
    // Both watch, each its own session.
    expect(new Set(visibility.mock.calls.filter(c => c[1] === true).map(c => c[0]))).toEqual(new Set(['dashboard:s1', 'dashboard:s2']))
  })

  it('not twice in a crewmate\'s chat, which draws its card through its own row', () => {
    renderWithProviders(<Pane slotKey="member-helper" crewmate />)
    expect(screen.getAllByTestId('computer-use-live-card')).toHaveLength(1)
  })

  it('a list with no session named draws no card, as the embedded chat does', () => {
    renderWithProviders(<ChatMessageList messages={[user, tool('b', 'computer_click')]} running />)
    expect(screen.queryByTestId('computer-use-live-card')).toBeNull()
  })
})

describe('a message sent into the running turn', () => {
  const row = (role: string, content: string, meta: Record<string, unknown> = {}) => ({ role, content, cls: '', meta })
  const call = (id: string, name: string) => row('tool', `🔧 ${name}`, { tool_call_id: id, tool_name: name })
  const work = [row('user', 'Fill in the sheet'), call('a', 'computer_get_state')]
  const steer = row('user', 'In euros, please', { steer: true })
  const list = (messages: ReturnType<typeof row>[], running = true) => <ChatMessageList messages={messages} running={running} liveSessionKey={KEY} />

  it('leaves its card live, with no second card until the agent\'s next call', async () => {
    const view = await show(list(work))
    await act(async () => { computerUseLiveStore.applyBinary(liveFrame(1)) })
    await settle()
    const first = screen.getByTestId('computer-use-live-card')
    const watched = visibility.mock.calls.length
    for (const below of [[steer], [steer, call('b', 'shell')]]) {
      view.rerender(list([...work, ...below]))
      await settle()
      expect(screen.getAllByTestId('computer-use-live-card')).toEqual([first])
      expect(state()).toBe('live')
    }
    // The stream never stopped: the card posted nothing.
    expect(visibility.mock.calls).toHaveLength(watched)
    view.rerender(list([...work, steer, call('c', 'computer_click')]))
    await settle()
    const [above, below] = screen.getAllByTestId('computer-use-live-card')
    expect(above).toBe(first)
    expect(above.dataset.state).toBe('ended')
    expect(below.dataset.state).not.toBe('ended')
  })

  it('ends the card with the work', async () => {
    const view = await show(list([...work, steer]))
    await act(async () => { pushRelayFrame() })
    view.rerender(list([...work, steer, row('assistant', 'Done, in euros.')], false))
    await settle()
    expect(state()).toBe('ended')
  })
})

describe('a crewmate chat (tool rows filtered) mounts the card', () => {
  const tool = (id: string, name: string) => ({ role: 'tool', content: `🔧 ${name}`, cls: '', meta: { tool_call_id: id, tool_name: name } })
  const user = { role: 'user', content: 'Write the note', cls: '' }

  it('keeps one card row per turn and kind beside the browser one', () => {
    const rows = filterCrewmateChatWithLiveCards([user, tool('a', 'read'), tool('b', 'computer_get_state'), tool('c', 'browser'), tool('d', 'computer_click'), user, tool('e', 'computer_type_text')])
    expect(rows.map(r => r.role)).toEqual(['user', CREWMATE_COMPUTER_USE_ROLE, 'crewmate_browser_live', 'user', CREWMATE_COMPUTER_USE_ROLE])
    expect(rows[1].meta?.tool_call_id).toBe('b')
    expect(rows[1].meta?.cardTurnOver).toBe(true)
    expect(rows[2].meta?.cardTurnOver).toBe(true)
    expect(rows[4].meta?.cardTurnOver).toBeUndefined()
  })

  it('draws the card through the shared list', () => {
    renderWithProviders(<ChatMessageList messages={filterCrewmateChatWithLiveCards([user, tool('b', 'computer_click')])} running renderers={crewmateLiveCardRenderers(KEY)} />)
    expect(screen.getAllByTestId('computer-use-live-card')).toHaveLength(1)
    expect(state()).not.toBe('ended')
  })
})
