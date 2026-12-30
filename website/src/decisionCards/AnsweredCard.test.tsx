import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { screen, within } from '@testing-library/react'
import { api } from '../api/client'
import { renderWithProviders } from '../test/helpers'
import UserMessage from '../pages/chat/UserMessage'
import { answeredPageQuery, decisionCardsApi } from '../api/decisionCards'
import { answeredFaceOf } from './AnsweredCard'

const LINE = '[Decision card: Ship it?] Ship it now.'
const FACE = {
  title: 'Ship it?', subtitle: 'All green.', owner_name: 'Release-Bot', chosen: 'b',
  answers: [{ id: 'a', label: 'Ship', recommended: true }, { id: 'b', label: 'Wait' }],
  body_html: '<p>Checked at noon.</p>',
}
const row = (meta: Record<string, unknown>) => renderWithProviders(<UserMessage content={LINE} meta={meta} renderContent={c => c} />)

describe('an answered decision card in the chat', () => {
  it('shows the card it answered, with the picked answer marked and nothing to answer with', () => {
    row({ decisionCardId: 'c1', decisionCardFace: FACE })
    const card = screen.getByRole('group', { name: 'Ship it?' })
    expect(card).toHaveTextContent('All green.')
    expect(card).toHaveTextContent('Checked at noon.')
    expect([...card.querySelectorAll('li')].map(e => e.textContent)).toEqual(['ShipRecommended', 'WaitChosen'])
    expect(card.querySelector('[data-chosen]')).toHaveTextContent('Wait')
    expect(card.querySelector('[role=radio], [data-decision-send]')).toBeNull()
    expect(screen.queryByText(LINE)).toBeNull()
  })

  it('shows the line of a Later pressed while cards had one', () => {
    row({ decisionCardId: 'c1', decisionCardFace: { ...FACE, chosen: 'later', has_later: true } })
    expect(screen.getByText(LINE)).toBeInTheDocument()
    expect(document.querySelector('li')).toBeNull()
  })

  describe('with the parts a card draws', () => {
    const DRAWN = {
      ...FACE,
      big: { name: 'Failed runs a day', now: '120', to: '4' },
      chart: { type: 'changes', rows: [{ name: 'Retries', now: '1', to: '3' }] },
      answers: [{ id: 'a', label: 'Ship', effect: 'It is live today.', recommended: true }, { id: 'b', label: 'Wait', effect: 'Nothing changes.' }],
      body_html: '<p>From the last week.</p><p>Checked 09:40.</p>',
    }

    it('draws them as the open card did: the big reading, the table, and what each answer does', () => {
      row({ decisionCardId: 'c1', decisionCardFace: DRAWN })
      expect(screen.getByTestId('decision-card-big')).toHaveTextContent(/Failed runs a day.*120.*4/)
      expect(screen.getByRole('rowheader', { name: 'Retries' }).closest('tr')).toHaveTextContent('Retries13')
      expect([...document.querySelectorAll('li')].map(e => e.textContent)).toEqual(['ShipRecommendedIt is live today.', 'WaitChosenNothing changes.'])
      expect(document.querySelector('li[data-chosen]')).toHaveTextContent('Wait')
      // When it was checked stands at the top, once.
      expect(screen.getByTestId('decision-card-checked')).toHaveTextContent('Checked 09:40')
      expect(screen.getAllByText(/Checked 09:40/)).toHaveLength(1)
      expect(screen.queryByRole('radio')).toBeNull()
    })

    it('puts plain words under the answers when the answers are the evidence', () => {
      const { big: _big, chart: _chart, ...face } = DRAWN
      row({ decisionCardId: 'c1', decisionCardFace: face })
      const note = screen.getByTestId('decision-card-note-text')
      expect(note).toHaveTextContent('From the last week.')
      expect(document.querySelector('ul')!.compareDocumentPosition(note)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
      expect(document.querySelector('[data-card-band]')).toBeNull()
    })

    it('shows the line instead when a part is not one it can draw', () => {
      expect(answeredFaceOf({ decisionCardFace: DRAWN })).not.toBeNull()
      for (const bad of [{ big: null }, { big: { name: 'x', now: 1, to: '2' } }, { answers: [{ id: 'a', label: 'Ship', effect: { x: 1 } }] }]) {
        expect(answeredFaceOf({ decisionCardFace: { ...DRAWN, ...bad } })).toBeNull()
      }
    })
  })

  it('shows a reply the owner typed as text under the answers, none of which is marked', () => {
    row({ decisionCardId: 'c1', decisionCardFace: { ...FACE, chosen: '_typed', reply: 'Only to <b>Ann</b>.\nThen all.' } })
    expect([...document.querySelectorAll('li')].map(e => e.textContent)).toEqual(['ShipRecommended', 'Wait'])
    expect(document.querySelector('li[data-chosen]')).toBeNull()
    const reply = screen.getByTestId('decision-card-reply')
    expect(reply).toHaveTextContent('Your reply')
    expect(reply.querySelector('p')!.textContent).toBe('Only to <b>Ann</b>.\nThen all.')
  })

  it('is one line when the owner would not answer it, with no answer shown', () => {
    row({ decisionCardId: 'c1', decisionCardFace: { title: 'Ship it?', owner_name: 'Release-Bot', answers: [], chosen: '_declined' } })
    expect(screen.getByTestId('decision-card-not-answered').textContent).toBe('Not answered: Ship it?')
    expect(document.querySelector('li')).toBeNull()
    expect(screen.queryByText(LINE)).toBeNull()
  })

  describe('whose long page the chat came without', () => {
    afterEach(() => { vi.restoreAllMocks() })
    const { body_html: _page, ...face } = FACE
    const held = (meta: object = {}) => renderWithProviders(
      <UserMessage content={LINE} slotKey="member-ada" messageTs="2026-11-01T10:00:00Z" meta={{ mid: 'm1', decisionCardId: 'c1', decisionCardFace: { ...face, page_held: true, ...meta } }} renderContent={c => c} />,
    )

    it('reads it as it is drawn, and shows all of it with nothing to press and no box that scrolls', async () => {
      const read = vi.spyOn(decisionCardsApi, 'answeredPage').mockResolvedValue({ html: '<p>The long page.</p>' })
      held()
      expect(await screen.findByText('The long page.')).toBeInTheDocument()
      expect(read).toHaveBeenCalledExactlyOnceWith({ slot: 'member-ada', cardId: 'c1', mid: 'm1', ts: '2026-11-01T10:00:00Z' })
      const card = screen.getByRole('group', { name: 'Ship it?' })
      expect(within(card).queryByRole('button')).toBeNull()
      expect(card.querySelector('[data-card-evidence], [data-card-answers]')).toBeNull()
    })

    it('reads its own page when its card\'s id was used before, also with no row id yet', () => {
      const key = (ts: string) => answeredPageQuery({ slot: 'member-ada', cardId: 'c1', ts }).queryKey
      expect(key('2026-11-01T10:00:00Z')).not.toEqual(key('2026-11-01T11:00:00Z'))
    })

    it('says so when it could not be read', async () => {
      vi.spyOn(decisionCardsApi, 'answeredPage').mockRejectedValue(new Error('no'))
      held()
      expect(await screen.findByText(/could not be loaded/)).toBeInTheDocument()
    })
  })

  describe('that its Bot designed', () => {
    afterEach(() => { vi.restoreAllMocks() })
    const LOOK = { surface: '#f4efe3', ink: '#1b1916', muted: '#5c5546', accent: '#1b1916', radius: 3, title: 'serif' }
    const DESIGNED = {
      ...FACE, look: LOOK, drawn: true, body_html: '<svg aria-label="Two bars"></svg><p style="color:red">Up a third.</p>',
      media: { art: '<svg xmlns="http://www.w3.org/2000/svg"></svg>', pictures: { a: 'data:image/png;base64,AA==', b: 'data:image/png;base64,BB==' } },
      answers: [{ id: 'a', label: 'Ship', hint: 'small', recommended: true }, { id: 'b', label: 'Wait', hint: 'large' }],
    }

    it('keeps its colours, its backdrop, its drawing and its answers\u2019 pictures', async () => {
      vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/x' })
      row({ decisionCardId: 'c1', decisionCardFace: DESIGNED })
      const card = screen.getByRole('group', { name: 'Ship it?' })
      expect(card.closest<HTMLElement>('.message-bubble')!.style.getPropertyValue('--card')).toBe(LOOK.surface)
      expect(within(card).getByTestId('decision-card-art')).toHaveAttribute('src', expect.stringMatching(/^data:image\/svg\+xml/))
      expect(await within(card).findByTitle('Ship it?')).toHaveAttribute('src', expect.stringContaining('/sandbox-doc/x'))
      const answers = [...card.querySelectorAll('li')]
      expect(answers.map(e => e.textContent)).toEqual(['RecommendedShipsmall', 'WaitChosenlarge'])
      expect(answers.map(e => e.querySelector('img')!.getAttribute('src'))).toEqual(Object.values(DESIGNED.media.pictures))
      expect(answers[1]).toHaveAttribute('data-chosen')
    })

    // Without it the chat is cut shorter for a moment as the card is put in, and may stop above its end.
    it('tells its drawing that it stands in the chat, so it has the greatest height from its first render on', () => {
      vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/x' })
      const heights: string[] = []
      vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockImplementation(function (this: HTMLElement) {
        if (this.dataset.testid === 'decision-card-drawing') heights.push(this.style.height)
        return 317
      })
      row({ decisionCardId: 'c1', decisionCardFace: DESIGNED })
      expect(heights[0]).toBe('2000px')
    })

    it('is a little darker in a dark dashboard, but not one half of its avatar', () => {
      vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/x' })
      localStorage.setItem('mc-theme', 'dark')
      onTestFinished(() => { localStorage.removeItem('mc-theme') })
      row({ decisionCardId: 'c1', decisionCardFace: DESIGNED })
      const layer = (id: string) => Number(/(?:^|\s)z-\[(\d+)\]/.exec(screen.getByTestId(id).className)?.[1])
      expect(layer('decision-card-rider')).toBeGreaterThan(layer('decision-card-shade'))
    })

    it('shows the line instead when a picture is an address', () => {
      expect(answeredFaceOf({ decisionCardFace: DESIGNED })).not.toBeNull()
      expect(answeredFaceOf({ decisionCardFace: { ...DESIGNED, media: { pictures: { a: 'https://example.com/x.png' } } } })).toBeNull()
    })

    it('shows its pictures once they are read, when the chat came without', async () => {
      const { body_html: html, media, ...face } = DESIGNED
      vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/x' })
      vi.spyOn(decisionCardsApi, 'answeredPage').mockResolvedValue({ html, ...media })
      renderWithProviders(<UserMessage content={LINE} slotKey="member-ada" messageTs="2026-11-01T10:00:00Z" meta={{ mid: 'm2', decisionCardId: 'c1', decisionCardFace: { ...face, page_held: true } }} renderContent={c => c} />)
      expect(document.querySelector('li img')).toBeNull()
      expect(await screen.findByTestId('decision-card-art')).toBeInTheDocument()
      expect(document.querySelectorAll('li img')).toHaveLength(2)
    })
  })

  it('shows the line as before when the row carries no card, or one it cannot read', () => {
    row({ decisionCardId: 'c1' })
    expect(screen.getByText(LINE)).toBeInTheDocument()
    expect(answeredFaceOf({ decisionCardFace: { ...FACE, answers: 'x' } })).toBeNull()
  })
})
