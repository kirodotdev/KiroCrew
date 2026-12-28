/**
 * A key typed into a step's description before the panel's first effects have run is
 * kept. A page that is not inside act() commits the panel in one task and runs its
 * effects in a later one, so the first keystroke can land in between; a
 * MutationObserver types at that moment, right after the commit.
 */
import { useEffect } from 'react'
import { afterEach, beforeEach, expect, it } from 'vitest'
import { createRoot, type Root } from 'react-dom/client'
import { fireEvent, waitFor } from '@testing-library/react'
import TaskDetailPanel from '../pages/aidlc/TaskDetailPanel'
import { i18nT } from '../i18n/t'
import type { TaskDetail } from '../types'

const step: TaskDetail = {
  index: 2, title: 'Pick', description: 'do 2', status: 'pending', error: '', result: '',
  attempts: 0, depends_on: [], requires_approval: false,
}

type ActFlag = { IS_REACT_ACT_ENVIRONMENT?: boolean }
let wasAct: boolean | undefined
let root: Root | null = null
let host: HTMLElement | null = null
beforeEach(() => {
  wasAct = (globalThis as ActFlag).IS_REACT_ACT_ENVIRONMENT
  ;(globalThis as ActFlag).IS_REACT_ACT_ENVIRONMENT = false
})
afterEach(() => {
  root?.unmount()
  host?.remove()
  root = null
  host = null
  ;(globalThis as ActFlag).IS_REACT_ACT_ENVIRONMENT = wasAct
})

/** Its effect runs only after a commit that also holds every update queued before it. */
function Committed({ onCommit }: { onCommit: () => void }) {
  useEffect(onCommit, [onCommit])
  return null
}

it('keeps what was typed before the panel ran its first effects', async () => {
  host = document.body.appendChild(document.createElement('div'))
  const selector = `textarea[aria-label="${i18nT('pages.aidlc.taskDetailPanel.task_description')}"]`
  const panel = <TaskDetailPanel task={step} onClose={() => {}} editable />
  let typed = false
  const watch = new MutationObserver(() => {
    const field = host!.querySelector<HTMLTextAreaElement>(selector)
    if (!field || typed) return
    typed = true
    watch.disconnect()
    fireEvent.change(field, { target: { value: 'half an answer' } })
  })
  watch.observe(host, { childList: true, subtree: true })
  root = createRoot(host)
  root.render(<>{panel}{null}</>)
  await waitFor(() => expect(typed).toBe(true))
  // The panel's own first effect queued its update before this render, so the
  // marker's effect runs only once that update is on screen too.
  let settled = false
  const onCommit = () => { settled = true }
  root.render(<>{panel}<Committed onCommit={onCommit} /></>)
  await waitFor(() => expect(settled).toBe(true))
  expect(host.querySelector<HTMLTextAreaElement>(selector)!.value).toBe('half an answer')
})
