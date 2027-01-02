/**
 * A step that a link opened has the caret in its description the moment it is in the page.
 * It is set before the browser paints: a probe looks at the panel in a layout effect, which
 * runs in that same step.
 */
import { useLayoutEffect } from 'react'
import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import TaskDetailPanel from '../pages/aidlc/TaskDetailPanel'
import type { TaskDetail } from '../types'

const step = (index: number): TaskDetail => ({
  index, title: `Step ${index}`, description: `do ${index}`, status: 'pending', error: 'Which fruit?', result: '', attempts: 0, depends_on: [], requires_approval: false,
} as TaskDetail)
const field = () => screen.getByLabelText<HTMLTextAreaElement>('Task description')
const ANSWER = {}

/** Looks as the panel appears. */
function Look({ at }: { at: () => void }) {
  // eslint-disable-next-line react-hooks/exhaustive-deps -- looks once
  useLayoutEffect(() => { at() }, [])
  return null
}

const panel = (index: number) => <TaskDetailPanel task={step(index)} editable answer={ANSWER} onClose={() => {}} onEdit={() => {}} />

describe('the step panel in its first moment', () => {
  it('has the caret in the description of a step a link opened', () => {
    let focused = false
    render(<>{panel(1)}<Look at={() => { focused = document.activeElement === field() }} /></>)
    expect(focused).toBe(true)
  })
})
