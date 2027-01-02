/**
 * A command to run oneself, in the tray: it is told as a reply's text, it runs only after today's
 * confirm dialog, and its card goes once the owner's terminal took it.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { createTestStore, renderWithProviders } from '../test/helpers'
import { sseSlots } from '../store/dashboardSlice'
import { stateWithApproval } from '../test/approvalCardFixtures'
import { CommandCards, commandOf, useCommandCards } from './useCommandCards'
import { CommandCardBody } from './CommandCardBody'

const held = vi.hoisted(() => ({ terminal: true, copied: vi.fn(), fail: (_reqId: unknown, _message: string, _beside?: boolean) => {} }))
vi.mock('../hooks/useRunInTerminalBridge', () => ({
  useRunInTerminalRefs: () => ({}),
  useRunInTerminalBridge: (o: { onRunError: (reqId: unknown, message: string, beside?: boolean) => void }) => { held.fail = o.onRunError; return 'tray' },
}))
vi.mock('../components/sessionEnvironmentHooks', async original => ({ ...await original<object>(), useSlotRunsHere: () => true }))
vi.mock('../hooks/sharedCrew/useOwnerOnlyAction', () => ({ useOwnerOnlyAction: () => false }))
vi.mock('../utils/terminalRegistry', async original => ({ ...await original<object>(), useTerminalEnabled: () => held.terminal }))
vi.mock('../utils/clipboard', async original => ({ ...await original<object>(), copyCode: held.copied }))

const finish = vi.fn(), tell = vi.fn(), host = { current: { finish, tell } }
const RUN = { commands: [{ code: '$ npm test' }], reply: '```run-yourself summary="Runs the tests."\n$ npm test\n```', ts: '2026-12-31T21:00:00Z' }
const LATER = { commands: [{ code: 'npm run build' }], reply: '```run-yourself\nnpm run build\n```', ts: '2026-12-31T22:00:00Z' }

let seen: ReturnType<typeof useCommandCards>
function Tray({ open }: { open: string | null }) {
  seen = useCommandCards(true, open, host)
  const card = seen.cards.find(c => c.card_id === open)
  return (
    <CommandCards.Provider value={{ ...seen, finish, tell }}>
      {card && <CommandCardBody card={card} command={commandOf(card)!} botName={card.owner_kind === 'bot' ? 'Ada' : card.owner_name} titleId="t" front />}
    </CommandCards.Provider>
  )
}
const FIRST = `run:slot-1:${RUN.ts}:0`, SECOND = `run:slot-2:${LATER.ts}:0`
function draw(open: string | null = FIRST, row: Record<string, unknown> = {}) {
  const state = stateWithApproval(), slots = state.dashboard!.slots
  Object.assign(slots[0], { pending_approval_info: null, run_yourself: RUN })
  slots.push({ ...slots[0], key: 'slot-2', run_yourself: LATER })
  Object.assign(slots[0], row)
  return renderWithProviders(<Tray open={open} />, { store: createTestStore(state) })
}
const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
const sent: Record<string, unknown>[] = []
/** The button, then the confirm dialog's own. */
async function run() {
  const before = sent.length
  press('Run in terminal')
  expect(sent).toHaveLength(before)
  const dialog = await screen.findByRole('dialog')
  fireEvent.click([...dialog.querySelectorAll('button')].find(b => b.textContent?.includes('Run'))!)
  await waitFor(() => expect(sent).toHaveLength(before + 1))
  return sent[before]
}
const ends = (detail: Record<string, unknown>, asked = 0) => act(() => { window.dispatchEvent(new CustomEvent('mc:run-in-terminal-result', { detail: { reqId: sent[asked].reqId, ...detail } })) })

describe('a command to run oneself, in the tray', () => {
  beforeEach(() => {
    localStorage.clear(); sent.length = 0; held.terminal = true
    finish.mockReset(); tell.mockReset(); held.copied.mockReset()
    // As the tray does: a card that is over leaves it.
    finish.mockImplementation(card => seen.drop(card))
    const hear = (e: Event) => { sent.push((e as CustomEvent).detail) }
    window.addEventListener('mc:run-in-terminal', hear)
    return () => window.removeEventListener('mc:run-in-terminal', hear)
  })

  it('is told as a reply\'s text, never as the gateway\'s record, and has no approval choice', () => {
    draw()
    expect(screen.getByTestId('command-card-run')).toHaveTextContent('For you to run, from Untitled session')
    expect(screen.getByTestId('command-card-written')).toHaveTextContent('Command from a reply in the chat “Untitled session”')
    expect(screen.queryByTestId('command-card-locked')).toBeNull()
    expect([...document.querySelectorAll('[data-decision-actions] button')].map(b => b.textContent)).toEqual(['Copy', 'Run in terminal'])
  })

  it('names the chat its command is from, on the card and in the dialog, since the tray stands on every page', async () => {
    draw(FIRST, { title: 'Fix the login' })
    expect(screen.getByTestId('command-card-text')).toHaveAccessibleName('Command from a reply in the chat “Fix the login”')
    press('Run in terminal')
    expect(await screen.findByRole('dialog')).toHaveTextContent('in the working directory of the chat it comes from')
    expect(document.body).not.toHaveTextContent(/this chat/i)
  })

  it('cuts a chat\'s name that is a whole message, under its command alone', () => {
    draw(FIRST, { title: 'word '.repeat(40) })
    expect(screen.getByTestId('command-card-written')).toHaveTextContent(`Command from a reply in the chat “${'word '.repeat(5)}word…”`)
  })

  it('names a Bot\'s chat by the Bot', async () => {
    draw(`run:member-ada:${RUN.ts}:0`, { key: 'member-ada' })
    expect(await screen.findByTestId('command-card-text')).toHaveAccessibleName("Command from a reply in Ada's chat")
  })

  it('runs only after the confirm dialog, from its own chat, and then goes', async () => {
    draw()
    expect(await run()).toMatchObject({ code: 'npm test', source: 'run_yourself', scope: 'tray', originSlot: 'slot-1' })
    expect(finish).not.toHaveBeenCalled()
    ends({ ok: true })
    expect(finish).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ card_id: FIRST }), { label: 'Sent to your terminal', as: 'taken' })
    expect(tell).not.toHaveBeenCalled()
  })

  it('stays when the command was only copied', async () => {
    draw()
    await run()
    ends({ ok: true, copied: true })
    expect(finish).not.toHaveBeenCalled()
    expect(seen.cards).toHaveLength(2)
    expect(screen.getByRole('button', { name: 'Copied — paste it into the terminal' })).toBeInTheDocument()
  })

  it('says why a run did not start on its own card alone', async () => {
    const { rerender } = draw()
    await run()
    rerender(<Tray open={SECOND} />)
    act(() => held.fail(sent[0].reqId, 'The terminal did not open.'))
    ends({ ok: false })
    expect(screen.queryByText('The terminal did not open.')).toBeNull()
    rerender(<Tray open={FIRST} />)
    expect(screen.getByText('The terminal did not open.')).toBeInTheDocument()
    expect(finish).not.toHaveBeenCalled()
  })

  it('hears nothing more of a run that said why before it was over', async () => {
    draw()
    await run()
    act(() => held.fail(sent[0].reqId, 'The terminal did not open.'))
    ends({ ok: false })
    act(() => held.fail(sent[0].reqId, 'Too late.'))
    expect(screen.getByRole('alert')).toHaveTextContent('The terminal did not open.')
  })

  it('always says that a run was not sent, and then why once that is known', async () => {
    draw()
    await run()
    expect(screen.queryByRole('alert')).toBeNull()
    ends({ ok: false })
    expect(screen.getByRole('alert')).toHaveTextContent("Couldn't run in terminal")
    expect(finish).not.toHaveBeenCalled()
    act(() => held.fail(sent[0].reqId, 'The terminal did not open.'))
    expect(screen.getByRole('alert')).toHaveTextContent('The terminal did not open.')
    expect(screen.queryByText("Couldn't run in terminal")).toBeNull()
  })

  it('says so in the tray when its card is gone by then', async () => {
    draw()
    await run()
    act(() => seen.drop(seen.cards[0]))
    ends({ ok: false })
    expect(tell).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ card_id: FIRST }), "Couldn't run in terminal")
  })

  it('hears nothing more of a run that is over', async () => {
    draw()
    await run()
    ends({ ok: false })
    await run()
    act(() => held.fail(sent[0].reqId, 'The first run was late.'))
    expect(screen.queryByRole('alert')).toBeNull()
    ends({ ok: true }, 1)
    act(() => held.fail(sent[1].reqId, 'The second run was late.'))
    expect(seen.runErrors.size).toBe(0)
    expect(tell).not.toHaveBeenCalled()
  })

  it('leaves what went wrong beside a run to the tray, since the card goes', async () => {
    draw()
    await run()
    act(() => held.fail(sent[0].reqId, 'The setting could not be read.', true))
    expect(screen.queryByRole('alert')).toBeNull()
    ends({ ok: true })
    expect(tell).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ card_id: FIRST }), 'The setting could not be read.')
    expect(finish).toHaveBeenCalledTimes(1)
  })

  it.each(['shown', 'gone'])('still says that a run was not sent after something went wrong beside it, with its card %s', async card => {
    draw()
    await run()
    act(() => held.fail(sent[0].reqId, 'The setting could not be read.', true))
    if (card === 'gone') act(() => seen.drop(seen.cards[0]))
    ends({ ok: false })
    expect(tell).toHaveBeenNthCalledWith(1, expect.objectContaining({ card_id: FIRST }), 'The setting could not be read.')
    if (card === 'shown') expect(screen.getByRole('alert')).toHaveTextContent("Couldn't run in terminal")
    else expect(tell).toHaveBeenNthCalledWith(2, expect.objectContaining({ card_id: FIRST }), "Couldn't run in terminal")
    expect(tell).toHaveBeenCalledTimes(card === 'shown' ? 1 : 2)
  })

  it('tells it once when its card was gone by then', async () => {
    draw()
    await run()
    act(() => seen.drop(seen.cards[0]))
    act(() => held.fail(sent[0].reqId, 'The setting could not be read.', true))
    ends({ ok: true })
    expect(tell).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ card_id: FIRST }), 'The setting could not be read.')
  })

  it('goes too when it was closed before the terminal took the command', async () => {
    const { rerender } = draw()
    await run()
    rerender(<Tray open={null} />)
    ends({ ok: true })
    expect(seen.cards.map(c => c.card_id)).toEqual([SECOND])
  })

  it('goes too when it was closed and opened again before the terminal took the command', async () => {
    const { rerender } = draw()
    await run()
    rerender(<Tray open={null} />)
    rerender(<Tray open={FIRST} />)
    ends({ ok: true })
    expect(finish).toHaveBeenCalledTimes(1)
    expect(seen.cards.map(c => c.card_id)).toEqual([SECOND])
  })

  it('does not come back when its chat went on working before the terminal took the command', async () => {
    const { store } = draw()
    await run()
    const given = (run_yourself?: typeof RUN) => act(() => { store.dispatch(sseSlots(store.getState().dashboard.slots.map(row => (row.key === 'slot-1' ? { ...row, run_yourself } : row)))) })
    given()
    expect(seen.cards.map(c => c.card_id)).toEqual([SECOND])
    ends({ ok: true })
    given(RUN)
    expect(seen.cards.map(c => c.card_id)).toEqual([SECOND])
  })

  it('forgets why it did not start once it is run again', async () => {
    draw()
    await run()
    act(() => held.fail(sent[0].reqId, 'The terminal did not open.'))
    ends({ ok: false })
    expect(screen.getByText('The terminal did not open.')).toBeInTheDocument()
    await run()
    expect(screen.queryByText('The terminal did not open.')).toBeNull()
    ends({ ok: true }, 1)
    expect(finish).toHaveBeenCalledTimes(1)
    expect(tell).not.toHaveBeenCalled()
  })

  it('tells two runs apart when both are on the way', async () => {
    const { rerender } = draw()
    await run()
    rerender(<Tray open={SECOND} />)
    await run()
    act(() => { held.fail(sent[0].reqId, 'The first one failed.'); held.fail(sent[1].reqId, 'The second one failed.') })
    expect(Object.fromEntries(seen.runErrors)).toEqual({ [FIRST]: 'The first one failed.', [SECOND]: 'The second one failed.' })
    expect(screen.getByText('The second one failed.')).toBeInTheDocument()
    expect(screen.queryByText('The first one failed.')).toBeNull()
  })

  it('leaves an error that comes after its card is gone to the tray, and another host\'s to nobody', async () => {
    draw()
    await run()
    ends({ ok: false })
    act(() => seen.drop(seen.cards[0]))
    act(() => { held.fail('not-ours', 'Another one failed.'); held.fail(sent[0].reqId, 'The folder is missing.') })
    expect(tell).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ card_id: FIRST }), 'The folder is missing.')
  })

  it('tells why a run was refused when its chat went on working before it was asked', async () => {
    const { store } = draw()
    act(() => { store.dispatch(sseSlots(store.getState().dashboard.slots.map(row => (row.key === 'slot-1' ? { ...row, run_yourself: undefined } : row)))) })
    act(() => {
      window.dispatchEvent(new CustomEvent('mc:run-in-terminal', { detail: { reqId: 'late', scope: 'tray', code: 'npm test', originSlot: 'slot-1' } }))
      held.fail('late', 'This chat is not ready.')
      // As the bridge does: the reason first, then that nothing was sent.
      window.dispatchEvent(new CustomEvent('mc:run-in-terminal-result', { detail: { reqId: 'late', ok: false } }))
    })
    expect(tell).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ card_id: FIRST }), 'This chat is not ready.')
  })

  it('goes when another tab of this browser put it away', () => {
    draw(null)
    expect(seen.cards).toHaveLength(2)
    localStorage.setItem('kirocrew.commandCards.dismissed.v1', JSON.stringify([FIRST]))
    act(() => { window.dispatchEvent(new StorageEvent('storage', { key: 'kirocrew.commandCards.dismissed.v1' })) })
    expect(seen.cards.map(c => c.card_id)).toEqual([SECOND])
  })

  it('says when the copy did not work', async () => {
    held.copied.mockResolvedValue(false)
    draw()
    press('Copy')
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Copied!' })).toBeNull()
  })

  it('offers a copy alone where commands cannot run', async () => {
    held.terminal = false
    held.copied.mockResolvedValue(true)
    draw()
    expect(screen.queryByRole('button', { name: 'Run in terminal' })).toBeNull()
    expect(screen.getByText(/Running commands isn't available here/)).toBeInTheDocument()
    press('Copy')
    expect(await screen.findByRole('button', { name: 'Copied!' })).toBeInTheDocument()
    expect(held.copied).toHaveBeenCalledExactlyOnceWith('$ npm test')
  })
})
