/**
 * A press with a duration on every control the arm guards (`usePressArm`). The
 * app's buttons shrink to .97 of their size about their center while they are
 * held down, so the box a browser reads at the release is not the one it read
 * before the press. That is the button's own press, never a move of the card:
 * each of these takes it. A card that did move while the button was held still
 * takes nothing. The same presses in a real browser, held up to a second, are
 * the harness's (`check-arm-held-press`).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { ARM_MS } from '../components/pressArm'
import CompactQuestionCard from '../components/CompactQuestionCard'
import { ApprovalCard, type Approval } from '../pages/desktop-agent/DesktopAgentApproval'
import PermissionsCard from '../pages/desktop-agent/PermissionsCard'
import type { DesktopAgentPanel } from '../pages/desktop-agent/useDesktopAgentPanel'
import { renderWithProviders } from './helpers'

const took = vi.fn()
/** The button held down, and how far the card moved. */
let held: Element | null = null
let moved = 0

beforeEach(() => {
  vi.useFakeTimers()
  held = null
  moved = 0
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    const shrunk = this === held ? 1 : 0
    const [left, top, right, bottom] = [100 + shrunk, 100 + moved + shrunk, 200 - shrunk, 128 + moved - shrunk]
    return { left, top, right, bottom, x: left, y: top, width: right - left, height: bottom - top, toJSON: () => ({}) } as DOMRect
  })
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  took.mockReset()
  delete (window as { computerUseGrantAPI?: unknown }).computerUseGrantAPI
  delete (window as { updateAPI?: unknown }).updateAPI
})

const approval = (over: Record<string, unknown> = {}) => ({
  pendingApproval: { role: 'permission', content: '' }, approvalLabel: 'Type milk in Notes', approvalSubmitting: false, approvalDenyRule: '', approvalDenyFamily: '', approvalDenyDetail: '',
  approvalDenyCommand: '', approvalNotice: null, approvalNoticeKind: 'status', handleApprovalAction: took, setApprovalNotice: () => {}, ...over,
}) as unknown as Approval
const panel = { stopping: false, cardsOpen: () => true } as unknown as DesktopAgentPanel
const rule = { approvalDenyRule: 'rm -rf .*', approvalDenyFamily: 'wipe', approvalDenyCommand: 'rm -rf ~/old' }
const oneAnswer = (over: Record<string, unknown>) => () => { render(<ApprovalCard approval={approval({ ...rule, ...over })} panel={panel} />) }
const scopes = () => {
  render(<ApprovalCard approval={approval(rule)} panel={panel} />)
  fireEvent.click(screen.getByTestId('deny-override-trigger'))
}
const questions = [{ question: 'Which note?', options: [{ label: 'Groceries' }] }, { question: 'Which list?', options: [{ label: 'Today' }] }]
const question = (count: number) => {
  render(<CompactQuestionCard questions={questions.slice(0, count)} askId="ask-1" onSubmit={took} />)
  fireEvent.click(screen.getByRole('button', { name: 'Groceries' }))
  // The pick turned the page: back to the first, whose Next now takes a press.
  if (count > 1) fireEvent.click(screen.getByRole('button', { name: 'Previous question' }))
}
const grant = (screenRecording: string) => {
  Object.assign(window, { computerUseGrantAPI: { ask: async () => { took(); return 'asked' }, state: async () => ({ accessibility: 'granted', screen_recording: screenRecording }), onChanged: () => () => {} }, updateAPI: { relaunch: async () => { took(); return { ok: true } } } })
  renderWithProviders(<PermissionsCard compact />)
}

const BUTTONS: [string, string, () => void][] = [
  ['Allow', 'desktop-agent-allow', () => { render(<ApprovalCard approval={approval()} panel={panel} />) }],
  ['Allow once', 'deny-override-once', scopes],
  ['Allow for this session', 'deny-override-session', scopes],
  ['a rule\'s one answer, once', 'deny-override-once', oneAnswer({ approvalDenyOnly: 'once', approvalDenySession: '' })],
  ['a rule\'s one answer, for the session', 'deny-override-session', oneAnswer({ approvalDenyOnly: 'session', approvalDenySession: '1' })],
  ['Submit', 'compact-question-submit', () => question(1)],
  ['Next', 'compact-question-next', () => question(2)],
  ['a grant\'s Allow', 'permissions-allow-screen_recording', () => grant('missing')],
  ['Restart', 'permissions-restart-screen_recording', () => grant('restart')],
]

/** Down, held, up, and the click: *during* is what happens while it is held. */
function press(el: HTMLElement, during: () => void = () => {}) {
  fireEvent.mouseDown(el, { detail: 1 })
  held = el
  during()
  fireEvent.mouseUp(el, { detail: 1 })
  fireEvent.click(el, { detail: 1 })
  held = null
}

const after = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

/** The control *show* brings, ready for a press: it waited, and its time ran out. */
async function ready(id: string, show: () => void): Promise<HTMLElement> {
  show()
  // A grant's control comes once its state was read.
  await after(1)
  const button = screen.getByTestId(id)
  expect(button).toHaveAttribute('aria-disabled', 'true')
  await after(ARM_MS)
  expect(button).not.toHaveAttribute('aria-disabled')
  return button
}

describe('a press that is held on a control the arm guards', () => {
  // Next commits by turning its page; the others by what they call.
  const committed = () => took.mock.calls.length + (screen.queryByText('Which list?') ? 1 : 0)

  it.each(BUTTONS)('%s takes it, though the button shrinks under it', async (_name, id, show) => {
    press(await ready(id, show))
    await act(async () => {})
    expect(committed()).toBe(1)
  })

  it.each(BUTTONS)('%s refuses it when the card moved while it was held', async (_name, id, show) => {
    const button = await ready(id, show)
    press(button, () => { moved = 40 })
    await act(async () => {})
    expect(committed()).toBe(0)
    // The move alone refused it: the same press, once the time ran out again, is taken.
    await after(ARM_MS)
    press(button)
    await act(async () => {})
    expect(committed()).toBe(1)
  })
})
