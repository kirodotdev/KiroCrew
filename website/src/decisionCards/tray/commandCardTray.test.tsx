/** A command card in the real tray: answered there, it leaves, though the list still has its request. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { createTestStore, renderWithProviders } from '../../test/helpers'
import { NATIVE, stateWithApproval } from '../../test/approvalCardFixtures'
import { body } from '../../test/decisionCardFixtures'
import { DECLINED_ANSWER_ID, TYPED_ANSWER_ID } from '../../api/decisionCards'
import { COMMAND_OVER, COMMAND_REFUSED, COMMAND_TAKEN } from '../useCommandCards'
import DecisionTray from './DecisionTray'
import { DoneFace } from './DoneFace'

const { list, decideApproval, approveChatSlot, createLesson } = vi.hoisted(() => ({ list: vi.fn(), decideApproval: vi.fn(), approveChatSlot: vi.fn(), createLesson: vi.fn() }))
vi.mock('@radix-ui/react-dropdown-menu', async () => await import('../../test/__mocks__/@radix-ui/react-dropdown-menu'))
vi.mock('../../api/apiTransport', async (importOriginal) => {
  const get = () => list()
  return {
    ...(await importOriginal<typeof import('../../api/apiTransport')>()),
    apiTransport: { get, getWithSignal: get, post: get, postWithSignal: get, j: (r: Response) => r.json() },
  }
})
vi.mock('../../api/client', async (importOriginal) => {
  const real = await importOriginal<typeof import('../../api/client')>()
  return { ...real, api: { ...real.api, decideApproval, approveChatSlot, createLesson } }
})
vi.mock('../../hooks/usePreviewFlag', () => ({ usePreviewFlag: () => true }))
vi.mock('../../hooks/usePreviewFlagServerSync', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../hooks/usePreviewFlagServerSync')>()),
  whenPreviewFlagSaved: () => Promise.resolve(),
}))
// A second press on the bin counts at once.
vi.mock('./constants', async original => ({ ...await original<object>(), ASK_AGAIN_MS: 0 }))
vi.mock('../../hooks/useReducedMotion', () => ({ useReducedMotion: () => true }))

const openIt = async (meta: Record<string, unknown> = {}, row: Record<string, unknown> = {}) => {
  const state = stateWithApproval()
  Object.assign(state.chat!.messages[1].meta!, meta)
  Object.assign(state.dashboard!, { slotsLoaded: true })
  Object.assign(state.dashboard!.slots[0], {
    pending_approval_info: { origin: 'native', request_id: 'ap-123', request_mid: 'mid-123', tool: '', tool_input: '{"command":"ls /tmp"}', tool_kind: 'execute', is_shell: '1' },
    ...row,
  })
  renderWithProviders(<DecisionTray />, { store: createTestStore(state) })
  fireEvent.click(await screen.findByTestId('decision-bar-icon'))
  const name = (await screen.findByRole('article')).getAttribute('aria-label')!
  fireEvent.click(screen.getByRole('button', { name }))
  return name
}
const answerOnCard = async () => {
  await openIt()
  fireEvent.click(await screen.findByRole('button', { name: 'Allow once' }))
  await waitFor(() => expect(decideApproval).toHaveBeenCalledExactlyOnceWith(NATIVE, 'approve', expect.any(String)))
}
beforeEach(() => {
  decideApproval.mockReset(); approveChatSlot.mockReset(); createLesson.mockReset()
  list.mockReset().mockImplementation(() => Promise.resolve(new Response(JSON.stringify(body([], 1)))))
})

it('leaves the tray once its answer is taken', async () => {
  decideApproval.mockResolvedValue({})
  await answerOnCard()
  expect(await screen.findByTestId('decision-done-face')).toHaveTextContent(/^AllowedSent to/)
  await waitFor(() => expect(screen.queryByRole('article')).toBeNull(), { timeout: 5000 })
})

it('says why, and never that an answer went, when the request was over before it', async () => {
  const { ApiError } = await import('../../api/client')
  decideApproval.mockRejectedValue(new ApiError(404, 'gone', '{}'))
  await answerOnCard()
  const face = await screen.findByTestId('decision-done-face')
  expect(face).toHaveTextContent(/^This approval expired/)
  expect(face).not.toHaveTextContent('Sent to')
  expect(screen.queryByTestId('decision-done-tick')).toBeNull()
  expect(screen.getByTestId('decision-tray-said')).toHaveTextContent(/^This approval expired/)
  await waitFor(() => expect(screen.queryByRole('article')).toBeNull(), { timeout: 5000 })
  expect(document.body).not.toHaveTextContent(/All answered|Sent to/)
})

it('says what a grant covers once, not under a second word for it', () => {
  renderWithProviders(<DoneFace answer="Trusted" botName="Site Bot" reduced receipt={<>Trusted <span>npm test</span> until this chat ends</>} />)
  expect(screen.getByTestId('decision-done-face')).toHaveTextContent(/^Trusted npm test until this chat ends$/)
})

it('keeps the line on which chat a grant is for when the grant itself is cut', () => {
  renderWithProviders(<DoneFace answer="Trusted" botName="Site Bot" reduced receipt="Trusted all tools until this chat ends" chatNote="This chat: Site Bot" />)
  const note = screen.getByTestId('decision-done-chat')
  expect(note).toHaveTextContent("This chat: Site Bot")
  expect(note.closest('[class*=line-clamp]')).toBeNull()
})

describe('a command to run oneself', () => {
  beforeEach(() => localStorage.clear())

  it('is put away by the bin for good, and nothing says that a Bot was told', async () => {
    await openIt({}, { pending_approval_info: null, run_yourself: { commands: [{ code: 'npm test' }], reply: '```run-yourself summary="Runs the tests."\nnpm test\n```', ts: '2026-12-31T21:00:00Z' } })
    await screen.findByTestId('command-card-run')
    // The bin asks at the first press.
    fireEvent.click(screen.getByTestId('decision-card-decline'))
    fireEvent.click(screen.getByTestId('decision-card-decline'))
    const face = await screen.findByTestId('decision-done-face')
    expect(face).not.toHaveTextContent('Sent to')
    expect(screen.getByTestId('decision-tray-said')).not.toHaveTextContent(/Sent to|answered/)
    await waitFor(() => expect(screen.queryByRole('article')).toBeNull(), { timeout: 5000 })
    expect(localStorage.getItem('kirocrew.commandCards.dismissed.v1')).toContain('2026-12-31T21:00:00Z')
    expect(decideApproval).not.toHaveBeenCalled()
  })

  it('says once that it went to the terminal, and to nobody else', () => {
    renderWithProviders(<DoneFace answer="Sent to your terminal" botName="Site Bot" reduced own />)
    expect(screen.getByTestId('decision-done-face')).toHaveTextContent(/^Sent to your terminal$/)
  })
})

describe('a rejection whose lesson was not saved', () => {
  const reject = async () => {
    approveChatSlot.mockResolvedValue({})
    const name = await openIt({ rejection_reason_accepted: '1' })
    fireEvent.click(await screen.findByRole('button', { name: 'Reject' }))
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'list the project folder instead' } })
    fireEvent.click(screen.getByRole('checkbox', { name: 'Remember this' }))
    fireEvent.click(screen.getAllByRole('menuitem').find(i => i.textContent?.startsWith('Reject once'))!)
    await waitFor(() => expect(createLesson).toHaveBeenCalledTimes(1))
    return name
  }

  it('is still told after its card is gone, until it is dismissed', async () => {
    createLesson.mockResolvedValue({ ok: false, reason: 'the store is full' })
    const name = await reject()
    expect(await screen.findByTestId('decision-done-face')).toHaveTextContent(/^Rejected/)
    await waitFor(() => expect(screen.queryByRole('article')).toBeNull(), { timeout: 5000 })
    const notice = screen.getByTestId('decision-tray-notices')
    expect(notice).toHaveTextContent(name)
    expect(notice).toHaveTextContent('the store is full')
    fireEvent.click(within(notice).getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByTestId('decision-tray-notices')).toBeNull()
  })

  it('stands in one box with a list that could not be read, once the tray is minimized', async () => {
    list.mockRejectedValue(new Error('offline'))
    createLesson.mockResolvedValue({ ok: false, reason: 'the store is full' })
    await reject()
    await waitFor(() => expect(screen.queryByRole('article')).toBeNull(), { timeout: 5000 })
    await waitFor(() => expect(screen.getAllByTestId('decision-tray-notices')).toHaveLength(1))
    expect(screen.getByTestId('decision-tray-notices')).toHaveTextContent(/the store is full.*could not be loaded/)
  })

  it('is told though the card was closed before the save ended', async () => {
    let fail = (_: Error) => {}
    createLesson.mockReturnValue(new Promise((_, no) => { fail = no }))
    await reject()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('command-card-text')).toBeNull())
    await act(async () => { fail(new Error('the store is full')) })
    expect(await screen.findByTestId('decision-tray-notices')).toHaveTextContent('the store is full')
  })
})

it('has no end of its own that a Bot could use as the id of an answer', () => {
  // The gateway's rule for an answer's id (`_ANSWER_ID_RE`).
  for (const id of [COMMAND_TAKEN, COMMAND_REFUSED, COMMAND_OVER, DECLINED_ANSWER_ID, TYPED_ANSWER_ID]) expect(id).not.toMatch(/^[a-z0-9][a-z0-9_-]{0,31}$/)
})
