import { fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ReadingView } from './ReadingView'
import { whyText } from './words'
import type { ApprovalReading } from './types'

let reading: ApprovalReading | undefined
vi.mock('./useReading', () => ({ useReading: () => reading }))

const ok = (extra: object = {}) => ({ ok: true, raw: 'cat notes.txt', steps: [{ title: { k: 's.show', a: { path: 'notes.txt' } }, lines: [] }], losses: [], unchecked: false, ...extra }) as unknown as ApprovalReading
const args = JSON.stringify({ command: 'cat notes.txt', description: 'Read the notes', working_dir: '/tmp' })
const draw = (props: object = {}) => render(<ReadingView id="r1" args={args} title="Read the notes" fallback={<p>as sent</p>} {...props} />)

describe('the reading on the card', () => {
  beforeEach(() => { reading = ok() })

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

  it('says what was not read, unless the card already does', () => {
    reading = ok({ unchecked: true })
    const first = draw()
    expect(screen.getByTestId('approval-unchecked')).toBeTruthy()
    first.unmount()
    draw({ hostSaysUnchecked: true })
    expect(screen.queryByTestId('approval-unchecked')).toBeNull()
  })

  it('adds no unchecked line to a command that was read', () => {
    draw()
    expect(screen.queryByTestId('approval-unchecked')).toBeNull()
  })

  it('gives a reason only when a rule made the card', () => {
    expect(['soft_confirm', 'deny_override', 'rule'].every(why => whyText(why).length > 0)).toBe(true)
    expect(['yolo_off', 'unknown', ''].map(whyText)).toEqual(['', '', ''])
  })
})
