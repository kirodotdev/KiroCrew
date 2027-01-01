import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, screen, within } from '@testing-library/react'
import { renderWithProviders } from '../test/helpers'
import UserMessage from '../pages/chat/UserMessage'
import { Lightbox } from '../components/markdown/Lightbox'
import { answerPictures, cardImages, openPictureUrl } from '../api/decisionCards'
import { CardImages } from './CardImages'

const FILE = `${'a'.repeat(32)}.webp`
const WIDE = { file: FILE, width: 2000, height: 1000 }
const at = openPictureUrl('c1')

/** What a browser lays out and jsdom does not. */
function layout(img: HTMLElement, o: { offsetWidth: number; offsetHeight?: number; naturalWidth?: number }) {
  for (const [k, value] of Object.entries(o)) Object.defineProperty(img, k, { configurable: true, value })
}

function screenOf(width: number, height: number) {
  const before = window.innerWidth
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: width })
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: /max-width/.test(query) && width < 768, media: query, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }))
  const tall = vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(height)
  onTestFinished(() => { vi.unstubAllGlobals(); tall.mockRestore(); Object.defineProperty(window, 'innerWidth', { configurable: true, value: before }) })
}

/** Opens the card's picture, *shown* wide on the card and *fitted* wide in the viewer: its scale there. */
function open(shown: number, fitted: number, plain = false) {
  renderWithProviders(<><CardImages images={[WIDE]} src={at} title="Is this it?" /><Lightbox /></>)
  const small = screen.getByRole('img', { name: 'Is this it?' })
  layout(small, { offsetWidth: shown })
  if (plain) small.removeAttribute('data-lightbox-enlarge')
  fireEvent.click(screen.getByRole('button', { name: 'Enlarge picture: Is this it?' }))
  const large = document.querySelector('[data-picture-viewer] img') as HTMLImageElement
  layout(large, { offsetWidth: fitted, offsetHeight: fitted / 2, naturalWidth: 2000 })
  act(() => { fireEvent.load(large) })
  return Number(/scale\(([\d.]+)\)/.exec(large.style.transform)?.[1])
}

describe('the real pictures of a decision card', () => {
  afterEach(() => { act(() => { window.dispatchEvent(new CustomEvent('lightbox')) }) })

  it('shows one whole, from its own address, with its room kept', () => {
    renderWithProviders(<CardImages images={[WIDE]} src={at} title="Is this it?" />)
    const img = screen.getByRole('img', { name: 'Is this it?' })
    expect(img).toHaveAttribute('src', `/api/decision-cards/c1/picture/${FILE}`)
    expect(img.style.aspectRatio).toBe('2000 / 1000')
    // Nothing stands under it: the button's own name says that it opens.
    expect(screen.getByRole('button', { name: 'Enlarge picture: Is this it?' })).toContainElement(img)
    expect(screen.getByTestId('decision-card-images').children).toHaveLength(1)
  })

  it('puts the words of one under it', () => {
    renderWithProviders(<CardImages images={[{ ...WIDE, caption: 'Tonight' }]} src={at} title="Is this it?" />)
    expect(screen.getByTestId('decision-card-images').lastElementChild).toHaveTextContent(/^Tonight$/)
  })

  it('names two under them, and says when one cannot be loaded', () => {
    renderWithProviders(<CardImages images={[{ ...WIDE, caption: 'Old' }, { ...WIDE, caption: 'New' }]} src={at} title="Which?" />)
    expect([...document.querySelectorAll('figcaption')].map(e => e.textContent)).toEqual(['Old', 'New'])
    fireEvent.error(screen.getByRole('img', { name: 'Old' }))
    expect(within(screen.getByTestId('decision-card-image-gone')).getByRole('status')).toHaveTextContent('no longer available')
    expect(screen.queryByRole('button', { name: 'Enlarge picture: Old' })).toBeNull()
  })

  it('opens a wide one as tall as a phone, since fitted it would be no larger than on the card', () => {
    screenOf(390, 700)
    expect(open(390, 350)).toBeCloseTo(4)
  })

  it('opens a tall one whole on a phone, and any on a computer', () => {
    screenOf(390, 700)
    expect(open(120, 350)).toBe(1)
  })

  it('leaves a computer as it was', () => {
    screenOf(1400, 900)
    expect(open(420, 500)).toBe(1)
  })

  it('leaves a picture opened from the chat as it was', () => {
    screenOf(390, 700)
    expect(open(390, 350, true)).toBe(1)
  })

  it('stay on the answered card, read from its chat', () => {
    renderWithProviders(<UserMessage content="[Decision card: Which?] Old" slotKey="member-ada" meta={{ decisionCardId: 'c1', decisionCardFace: { title: 'Which?', owner_name: 'ada', chosen: 'a', answers: [{ id: 'a', label: 'Old' }], images: [WIDE] } }} renderContent={c => c} />)
    expect(screen.getByRole('img', { name: 'Which?' })).toHaveAttribute('src', `/api/chat/slots/member-ada/card-picture/${FILE}`)
  })

  it('say where they are, and ask for nothing, in a view that does not know the chat', () => {
    renderWithProviders(<UserMessage content="[Decision card: Which?] Old" meta={{ decisionCardId: 'c1', decisionCardFace: { title: 'Which?', owner_name: 'ada', chosen: 'a', answers: [{ id: 'a', label: 'Old' }], images: [WIDE] } }} renderContent={c => c} />)
    expect(screen.getByTestId('decision-card-image-gone')).toHaveTextContent('Open this chat itself')
    expect(screen.queryByRole('img', { name: 'Which?' })).toBeNull()
  })

  it('take no name but a kept file\'s', () => {
    expect(cardImages([WIDE, { ...WIDE, file: '../x.webp' }, { ...WIDE, width: 0 }, null])).toEqual([WIDE])
    expect(answerPictures({ a: `file:${FILE}`, b: 'file:../x', c: 'https://e.com/x.png', d: 'data:image/png;base64,AA' }, at)).toEqual({ a: at(FILE), d: 'data:image/png;base64,AA' })
  })
})
