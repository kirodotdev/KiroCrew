/**
 * A folder's project-hooks row is never folded away with the steps of the turn it
 * lands in: the gateway writes it before the turn's tool rows, and under the default
 * `collapseAllSteps` every untagged row there folds into the steps pane, where its
 * Turn on / Turn off cannot be found.
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import TurnBlock from '../pages/chat/TurnBlock'
import { groupDisplayItems, applyRunningState } from '../pages/chat/groupDisplayItems'
import type { TurnItem } from '../pages/chat/types'
import type { ChatMessage } from '../types'

const renderTurnItem = (it: TurnItem): ReactNode => (
  it.kind === 'single'
    ? <div key={`m${it.msg.ts}`} data-testid={`row-${it.msg.role}`}>{it.msg.content}</div>
    : <div key={`g${it.startIdx}`} data-testid="row-group" />
)

let seq = 0
const tool = (): ChatMessage => ({ role: 'tool', content: '🔧 Running: execute_bash', ts: `${++seq}` })
const hooksRow = (state: string): ChatMessage => ({
  role: 'notice',
  content: 'HOOKS-ROW',
  cls: 'msg msg-info',
  ts: `${++seq}`,
  meta: { kind: 'spec_hooks', project_hooks: state, project_hooks_folder: '/work/repo' },
})

function collapsedTurn(rows: ChatMessage[]) {
  const messages: ChatMessage[] = [{ role: 'user', content: 'List the hooks.', ts: 'u' }, ...rows]
  const turn = applyRunningState(groupDisplayItems(messages), false).find(i => i.kind === 'turn')
  expect(turn).toBeTruthy()
  return render(<TurnBlock turn={turn as never} renderItem={renderTurnItem} collapseAll disclosureKey="t" />)
}

describe('a collapsed turn', () => {
  it.each(['off', 'on', 'kiro_cli', 'blocked'])('keeps the %s project-hooks row out of the steps', (state) => {
    seq = 0
    const { container } = collapsedTurn([
      hooksRow(state), tool(), tool(), { role: 'assistant', content: 'Done.', ts: '90' },
    ])
    expect(screen.getByTestId('row-notice').closest('[data-collapsed="true"]')).toBeNull()
    expect(container.querySelectorAll('[data-collapsed="true"]')).toHaveLength(2)
  })
})
