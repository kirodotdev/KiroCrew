import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { OwnerActionList } from './OwnerActionList'
import { declaredOwnerActions } from './ownerActions'
import { trustGrants } from './trustGrants'
import { i18nT } from '../../i18n/t'

const risk = (k: string) => i18nT(`components.appstore.ownerActions.risk_${k}`)

const ROWS = [
  { kind: 'host.attach', performer: 'core', words: '', risk: 'high', entry: 'host.attach@aa' },
  { kind: 'main.pull_build', performer: 'app', words: 'pull and build main in its checkout', risk: 'low', entry: 'main.pull_build@bb' },
  { kind: 'worktree.discard', performer: 'app', words: 'discard a worktree', risk: 'high', entry: 'worktree.discard@cc' },
  { kind: 'host.check', performer: 'core', words: '', risk: 'no_question', entry: 'host.check@ee' },
]

describe('owner actions on the install card', () => {
  it('keeps only rows with a kind and an entry, and an unknown class reads as high', () => {
    const rows = declaredOwnerActions([...ROWS, { kind: 'x.y' }, { kind: 'a.b', entry: 'a.b@dd', risk: 'none' }, null])
    expect(rows.map(r => r.kind)).toEqual(['host.attach', 'main.pull_build', 'worktree.discard', 'host.check', 'a.b'])
    expect(rows[3].risk).toBe('no_question')
    expect(rows[4].risk).toBe('high')
    expect(declaredOwnerActions('nope')).toEqual([])
  })

  it('reaches the card through trustGrants', () => {
    expect(trustGrants(undefined, undefined, ROWS).ownerActions?.map(a => a.entry))
      .toEqual(['host.attach@aa', 'main.pull_build@bb', 'worktree.discard@cc', 'host.check@ee'])
    expect(trustGrants(undefined).ownerActions).toBeUndefined()
  })

  it('shows each kind, an app kind\'s words and who may answer it', () => {
    render(<OwnerActionList actions={declaredOwnerActions(ROWS)} testId="t" />)
    expect(screen.getByTestId('t-main.pull_build').textContent).toContain('pull and build main in its checkout')
    expect(screen.getByTestId('t-main.pull_build').textContent).toContain(risk('low'))
    expect(screen.getByTestId('t-worktree.discard').textContent).toContain(risk('high'))
    expect(screen.getByTestId('t-host.attach').textContent).toContain('High risk')
    expect(screen.getByTestId('t-host.check').textContent).toContain('Runs without asking')
    expect(screen.getByTestId('t-host.check').textContent).not.toContain('YOLO')
  })

  it('names a core kind in words and an app kind by its id', () => {
    render(<OwnerActionList actions={declaredOwnerActions(ROWS)} testId="t" />)
    expect(screen.getByTestId('t-host.attach').textContent).toContain('Attach a machine')
    expect(screen.getByTestId('t-host.attach').textContent).not.toContain('host.attach')
    expect(screen.getByTestId('t-main.pull_build').textContent).toContain('main.pull_build')
  })

  it('shows the key the owner types as answered by no mode', () => {
    render(<OwnerActionList actions={declaredOwnerActions([{ kind: 'pod_sign_in.set_key', performer: 'core', words: '', risk: 'owner_types', entry: 'k@ff' }])} testId="t" />)
    expect(screen.getByTestId('t-pod_sign_in.set_key').textContent).toContain(risk('owner_types'))
  })

  it('shows nothing when no owner action is declared', () => {
    const { container } = render(<OwnerActionList actions={[]} testId="t" />)
    expect(container.innerHTML).toBe('')
  })
})
