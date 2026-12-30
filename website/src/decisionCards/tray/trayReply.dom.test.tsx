/** A reply typed on a card of the tray: what closes first, what keeps its words, and how it goes out. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { ApiError } from '../../api/apiError'

const get = vi.fn((_url: string) => Promise.resolve(new Response('{}')))
const post = vi.fn((_url: string, _body?: object) => Promise.resolve(new Response('{}')))
vi.mock('../../api/apiTransport', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/apiTransport')>()),
  apiTransport: { get: (url: string) => get(url), getWithSignal: (url: string) => get(url), post: (url: string, body?: object) => post(url, body), postWithSignal: (url: string, body: object) => post(url, body), j: (r: Response) => r.json() },
}))
vi.mock('../../hooks/usePreviewFlag', () => ({ usePreviewFlag: () => true }))
vi.mock('../../hooks/usePreviewFlagServerSync', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../hooks/usePreviewFlagServerSync')>()),
  whenPreviewFlagSaved: () => Promise.resolve(),
}))
vi.mock('../../hooks/useReducedMotion', () => ({ useReducedMotion: () => true }))
// It draws on a canvas, which the test page has none of.
vi.mock('./flightLayer', () => ({ launchFlight: () => ({ cancel: () => {} }) }))

import DecisionTray from './DecisionTray'
import { applyDecisionCardsFrame, type DecisionCard } from '../../api/decisionCards'

const card = (n: number): DecisionCard => ({
  card_id: String(n).repeat(32), open_id: `open-${n}`, slot: 'member-ada', owner_kind: 'bot', owner_name: 'ada', kind: 'choose',
  title: `Card ${n}`, answers: [{ id: 'a', label: 'Use A', send: 'A' }, { id: 'b', label: 'Use B', send: 'B' }, { id: 'c', label: 'Use C', send: 'C' }],
} as DecisionCard)
const list = (seq: number, ...ns: number[]) => ({ epoch: 1, seq, cards: ns.map(card) })

const icon = () => screen.findByTestId('decision-bar-icon')
const openTitle = () => document.querySelector('[data-testid=decision-card][data-stage=open]')?.getAttribute('aria-label') ?? null
const face = () => within(screen.getByTestId('decision-card-open'))
const box = () => face().queryByRole<HTMLTextAreaElement>('textbox')
const escape = () => fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
const openCard = (n: number) => { fireEvent.click(screen.getByRole('button', { name: `Card ${n}` })) }
const type = (words: string) => {
  fireEvent.click(face().getByRole('button', { name: 'Type a reply' }))
  fireEvent.change(box()!, { target: { value: words } })
}

async function mount(...ns: number[]) {
  get.mockImplementation(() => Promise.resolve(new Response(JSON.stringify(list(1, ...ns)))))
  const { queryClient } = renderWithProviders(<DecisionTray />)
  fireEvent.click(await icon())
  return queryClient
}

describe('a reply typed on a card of the tray', () => {
  beforeEach(() => { localStorage.clear(); get.mockReset(); post.mockReset(); post.mockImplementation(() => Promise.resolve(new Response('{}'))) })
  afterEach(() => { localStorage.clear() })

  it('Escape closes the box, then the card, then the tray, and the words are there each time it is back', async () => {
    await mount(1, 2)
    openCard(1)
    type('Half a thought')
    escape()
    expect(openTitle()).toBe('Card 1')
    await waitFor(() => expect(box()).toBeNull())
    fireEvent.click(face().getByRole('button', { name: 'Type a reply' }))
    expect(box()).toHaveValue('Half a thought')
    escape()
    escape()
    expect(openTitle()).toBeNull()
    escape()
    fireEvent.click(await icon())
    openCard(1)
    fireEvent.click(face().getByRole('button', { name: 'Type a reply' }))
    expect(box()).toHaveValue('Half a thought')
  })

  it('stays with its card when another one is opened, and with a tray put away while it stands open', async () => {
    await mount(1, 2)
    openCard(1)
    type('For one')
    openCard(2)
    expect(box()).toBeNull()
    type('For two')
    openCard(1)
    expect(box()).toHaveValue('For one')
    fireEvent.click(screen.getByRole('button', { name: 'Minimize decisions' }))
    fireEvent.click(await icon())
    openCard(2)
    expect(box()).toHaveValue('For two')
  })

  it('is not covered or left by a card that comes while it is typed', async () => {
    const qc = await mount(1, 2)
    openCard(1)
    type('Still typing')
    expect(box()).toHaveFocus()
    act(() => applyDecisionCardsFrame(qc, list(2, 1, 2, 3)))
    await waitFor(() => expect(screen.getAllByRole('article')).toHaveLength(3))
    expect(openTitle()).toBe('Card 1')
    expect(box()).toHaveFocus()
    expect(box()).toHaveValue('Still typing')
  })

  it('goes out as the card\'s answer with the words as its message', async () => {
    await mount(1, 2)
    openCard(1)
    type('Only Ann,\nthen all ')
    fireEvent.click(face().getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    expect(post.mock.calls[0][1]).toMatchObject({
      message: 'Only Ann,\nthen all ', origin: 'decision_card', decision: { card_id: card(1).card_id, answer_id: '_typed', open_id: 'open-1' },
    })
  })

  it('is on its card again, words and all, when the gateway refuses it', async () => {
    post.mockImplementation(() => Promise.reject(new ApiError(409, 'refused', JSON.stringify({ code: 'card_send_slot_busy' }))))
    await mount(1, 2)
    openCard(1)
    type('Do not lose me')
    fireEvent.click(face().getByRole('button', { name: 'Send' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Card 1' }))
    expect(openTitle()).toBe('Card 1')
    expect(box()).toHaveValue('Do not lose me')
    expect(face().getByRole('button', { name: 'Send' })).toBeEnabled()
  })
})
