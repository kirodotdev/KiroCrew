import { fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ReadingBody from './ReadingBody'
import { ReadingView } from './ReadingView'
import { whyText } from './words'
import type { ApprovalReading } from './types'

let reading: ApprovalReading | undefined
vi.mock('./useReading', () => ({ useReading: () => reading }))

const ok = (extra: object = {}) => ({ ok: true, raw: 'cat notes.txt', steps: [{ title: { k: 's.show', a: { path: 'notes.txt' } }, lines: [] }], losses: [], unchecked: false, ...extra }) as unknown as ApprovalReading
const args = JSON.stringify({ command: 'cat notes.txt', description: 'Read the notes', working_dir: '/tmp' })
const draw = (props: object = {}) => render(<ReadingBody id="r1" args={args} title="Read the notes" fallback={<p>as sent</p>} {...props} />)

describe('the reading on the card', () => {
  beforeEach(() => { reading = ok() })

  it('shows the command as sent until the view has loaded, then the view', async () => {
    render(<ReadingView id="r1" args={args} fallback={<p>as sent</p>} />)
    expect(screen.queryByText('as sent')).not.toBeNull()
    expect(await screen.findByTestId('approval-reading')).toBeTruthy()
    expect(screen.queryByText('as sent')).toBeNull()
  })

  it('lists only the arguments the heading and code do not show', () => {
    draw()
    const rows = screen.getByTestId('approval-args')
    expect(rows.textContent).toBe('working_dir/tmp')
  })

  it('keeps a description that differs from the heading', () => {
    draw({ title: 'Something else' })
    expect(screen.getByTestId('approval-args').textContent).toContain('Read the notes')
  })

  it('shows the command and every other argument under Raw', () => {
    draw()
    fireEvent.click(screen.getByRole('button', { name: 'Raw' }))
    expect(screen.getByTestId('approval-raw').textContent).toBe('cat notes.txt\ndescription: Read the notes\nworking_dir: /tmp')
    expect(screen.queryByTestId('approval-args')).toBeNull()
  })

  it('does not repeat input that is the command and nothing else', () => {
    draw({ args: 'cat notes.txt' })
    expect(screen.queryByTestId('approval-args')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Raw' }))
    expect(screen.getByTestId('approval-raw').textContent).toBe('cat notes.txt')
  })

  it('adds no line of its own about what was not read', () => {
    reading = ok({ unchecked: true })
    draw()
    expect(screen.queryByTestId('approval-unchecked')).toBeNull()
  })

  it('puts the kind and time on the row of the switch', () => {
    draw({ meta: 'Shell command' })
    expect(screen.getByTestId('approval-meta').parentElement?.textContent).toContain('Raw')
  })

  it('leaves the hint out of a list row', () => {
    draw({ meta: 'Shell command', metaRow: true })
    const hint = /a part/
    expect(screen.queryByText(hint)).not.toBeNull()
    draw({ meta: 'Shell command', metaRow: true, noHint: true })
    expect(screen.getAllByText(hint)).toHaveLength(1)
  })

  it('says why it is asking again, naming each file', () => {
    reading = ok({ changed: [{ path: '/tmp/a.sh', how: 'changed' }, { path: '/tmp/b.sh', how: 'gone' }, { path: '/tmp/c.sh', how: 'unread' }] })
    draw({ foldSteps: true })
    expect(screen.getAllByRole('alert').map(p => p.textContent)).toEqual([
      '/tmp/a.sh changed after this card opened. Check the new text.',
      "/tmp/b.sh changed after this card opened and can't be read now",
      '/tmp/c.sh is gone or can no longer be read.',
    ])
    expect(screen.queryByRole('button', { name: 'Show steps' })).toBeNull()
  })

  it("draws a script's red line on a teammate's copy, which has no script text", () => {
    reading = ok({ steps: [{ title: { k: 's.run_script', a: { name: 'clean.sh' } }, lines: [], bad: true, warnings: [{ k: 's.delete_found' }] }] })
    draw()
    expect(screen.getByTestId('approval-script-loss').textContent).toBeTruthy()
  })

  it('gives a reason only when a rule made the card', () => {
    expect(['soft_confirm', 'deny_override', 'rule'].every(why => whyText(why).length > 0)).toBe(true)
    expect(['yolo_off', 'unknown', ''].map(whyText)).toEqual(['', '', ''])
  })
})
