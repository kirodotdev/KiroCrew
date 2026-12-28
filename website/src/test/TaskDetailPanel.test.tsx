import { describe, it, expect, onTestFinished, vi } from 'vitest'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import TaskDetailPanel from '../pages/aidlc/TaskDetailPanel'
import { i18next } from '../i18n/all'
import type { TaskDetail } from '../types'
import { __resetSmartNotificationForTests, keepSmartNotification } from '../utils/smartNotification'

const task = (overrides: Partial<TaskDetail> = {}): TaskDetail => ({
  index: 3, title: 'Deploy', description: 'Deploy to prod', status: 'pending',
  error: '', result: '', attempts: 1, depends_on: [1, 2], requires_approval: false,
  ...overrides,
})

const allTasks: TaskDetail[] = [
  { index: 1, title: 'Setup', description: '', status: 'passed', error: '', result: '', attempts: 1, depends_on: [], requires_approval: false },
  { index: 2, title: 'Build', description: '', status: 'in_progress', error: '', result: '', attempts: 1, depends_on: [], requires_approval: false },
  task(),
]

describe('TaskDetailPanel', () => {
  it('shows blocked banner when pending with unfinished deps', () => {
    render(<TaskDetailPanel task={task()} allTasks={allTasks} onClose={() => {}} />)
    expect(screen.getByText(/Blocked/)).toBeInTheDocument()
    expect(screen.getByText(/Build/)).toBeInTheDocument()
    // The blocking task's status reads as the DAG legend's word, not the raw value.
    expect(screen.getByText('Running')).toBeInTheDocument()
  })

  it('shows dependency list when not blocked', () => {
    const doneTasks = allTasks.map(t => ({ ...t, status: 'passed' }))
    render(<TaskDetailPanel task={task({ status: 'passed' })} allTasks={doneTasks} onClose={() => {}} />)
    expect(screen.queryByText(/Blocked/)).not.toBeInTheDocument()
    expect(screen.getByText(/Depends on/)).toBeInTheDocument()
  })

  it('shows approval notice when requires_approval', () => {
    render(<TaskDetailPanel task={task({ requires_approval: true })} allTasks={allTasks} onClose={() => {}} />)
    expect(screen.getByText(/Requires approval/)).toBeInTheDocument()
  })

  it('shows retry button for failed tasks', () => {
    const onRetry = () => {}
    render(<TaskDetailPanel task={task({ status: 'failed', error: 'timeout' })} allTasks={[]} onClose={() => {}} onRetry={onRetry} />)
    expect(screen.getByText(/Retry Task/)).toBeInTheDocument()
    expect(screen.getByText('timeout')).toBeInTheDocument()
  })

  it('renders input fields when editable', () => {
    render(<TaskDetailPanel task={task()} allTasks={allTasks} onClose={() => {}} editable />)
    expect(screen.getByDisplayValue('Deploy')).toBeInTheDocument()
    expect(screen.getByDisplayValue('Deploy to prod')).toBeInTheDocument()
    // Dependency checkboxes for other tasks
    expect(screen.getByLabelText(/Task 1: Setup/)).toBeInTheDocument()
    expect(screen.getByLabelText(/Task 2: Build/)).toBeInTheDocument()
  })

  describe('opened by a link to answer the step', () => {
    const asked = task({ error: 'Waiting on input: Which fruit? [Apple | Banana]' })
    const panel = (t: TaskDetail, answer: object | null, editable = true) =>
      <TaskDetailPanel task={t} allTasks={allTasks} onClose={() => {}} editable={editable} answer={answer} />

    it('puts the caret at the end of the description, with the question above it', () => {
      const { rerender } = render(panel(asked, {}))
      const field = screen.getByLabelText('Task description') as HTMLTextAreaElement
      expect(field).toHaveFocus()
      expect(field.selectionStart).toBe('Deploy to prod'.length)
      const question = screen.getByTestId('task-question')
      expect(question).toHaveTextContent('Which fruit?')
      expect(question.compareDocumentPosition(field) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
      expect(screen.getAllByText(/Which fruit/)).toHaveLength(1)
      // The same link followed again.
      field.blur()
      rerender(panel(asked, {}))
      expect(field).toHaveFocus()
    })

    it('leaves a step opened by hand as it was', () => {
      render(panel(asked, null))
      expect(screen.getByLabelText('Task description')).not.toHaveFocus()
      expect(screen.queryByTestId('task-question')).toBeNull()
      expect(screen.getByRole('alert')).toHaveTextContent('Which fruit?')
    })

    it('reads an error the step met after it was answered as a failure', () => {
      render(panel(task({ status: 'failed', error: 'timeout' }), {}))
      expect(screen.queryByTestId('task-question')).toBeNull()
      expect(screen.getByRole('alert')).toHaveTextContent('timeout')
    })
  })

  it('does not render input fields when not editable', () => {
    render(<TaskDetailPanel task={task()} allTasks={allTasks} onClose={() => {}} />)
    expect(screen.queryByDisplayValue('Deploy')).not.toBeInTheDocument()
    expect(screen.getByText('Deploy to prod')).toBeInTheDocument()
  })

  it('shows Save button only when dirty', () => {
    render(<TaskDetailPanel task={task()} allTasks={allTasks} onClose={() => {}} editable onSave={() => {}} />)
    expect(screen.queryByText(/Save/)).not.toBeInTheDocument()
    fireEvent.change(screen.getByDisplayValue('Deploy'), { target: { value: 'Deploy v2' } })
    expect(screen.getByText(/Save/)).toBeInTheDocument()
  })

  it('calls onSave with updated values', async () => {
    const onSave = vi.fn()
    render(<TaskDetailPanel task={task()} allTasks={allTasks} onClose={() => {}} editable onSave={onSave} />)
    fireEvent.change(screen.getByDisplayValue('Deploy'), { target: { value: 'Deploy v2' } })
    fireEvent.click(screen.getByText(/Save/))
    expect(onSave).toHaveBeenCalledWith(3, expect.objectContaining({ title: 'Deploy v2' }))
    await waitFor(() => expect(screen.queryByText(/Save/)).not.toBeInTheDocument())
  })

  it('restores from pendingEdits on mount', () => {
    const pending = { 3: { title: 'Edited Title', description: 'Edited desc', depends_on: [1] } }
    render(<TaskDetailPanel task={task()} allTasks={allTasks} onClose={() => {}} editable pendingEdits={pending} />)
    expect(screen.getByDisplayValue('Edited Title')).toBeInTheDocument()
    expect(screen.getByDisplayValue('Edited desc')).toBeInTheDocument()
    // Save button visible immediately since pending edits = dirty
    expect(screen.getByText(/Save/)).toBeInTheDocument()
  })

  it('calls onEdit to persist changes to parent', () => {
    const onEdit = vi.fn()
    render(<TaskDetailPanel task={task()} allTasks={allTasks} onClose={() => {}} editable onEdit={onEdit} />)
    fireEvent.change(screen.getByDisplayValue('Deploy'), { target: { value: 'New' } })
    expect(onEdit).toHaveBeenCalledWith(3, expect.objectContaining({ title: 'New' }))
  })

  it('keeps dirty=true and shows error on save failure', async () => {
    const onSave = vi.fn().mockRejectedValue(new Error('fail'))
    render(<TaskDetailPanel task={task()} allTasks={allTasks} onClose={() => {}} editable onSave={onSave} />)
    fireEvent.change(screen.getByDisplayValue('Deploy'), { target: { value: 'Deploy v2' } })
    await act(async () => { fireEvent.click(screen.getByText(/Save/)) })
    await waitFor(() => expect(screen.getByText(/Save failed/)).toBeInTheDocument())
    expect(screen.getByText(/Save/, { selector: 'button' })).toBeInTheDocument()
  })

  it('keeps the text of the step now open when the save of another one ends', async () => {
    keepSmartNotification(true)
    onTestFinished(__resetSmartNotificationForTests)
    let saved = (_: { title: string; description: string; depends_on: number[] }) => {}
    const onSave = vi.fn(() => new Promise<{ title: string; description: string; depends_on: number[] }>(r => { saved = r }))
    const panel = (open: TaskDetail) => <TaskDetailPanel task={open} allTasks={allTasks} onClose={() => {}} editable onSave={onSave} />
    const { rerender } = render(panel(task()))
    fireEvent.change(screen.getByDisplayValue('Deploy to prod'), { target: { value: 'Deploy to beta' } })
    fireEvent.click(screen.getByText('Save'))
    rerender(panel(task({ index: 4, title: 'Announce', description: 'Tell the team' })))
    await act(async () => { saved({ title: 'Deploy', description: 'Deploy to beta', depends_on: [1, 2] }) })
    expect(screen.getByLabelText('Task description')).toHaveValue('Tell the team')
    expect(screen.getByLabelText('Task title')).toHaveValue('Announce')
  })

  it.each([true, false])('shows a save that failed on the step it was for (step opened before it failed: %s)', async before => {
    keepSmartNotification(true)
    onTestFinished(__resetSmartNotificationForTests)
    let refuse = () => {}
    const onSave = vi.fn(() => new Promise<void>((_, no) => { refuse = () => no(new Error('409')) }))
    const typed = { 3: { title: '', description: 'Deploy to prod', depends_on: [1, 2] } }
    const panel = (open: TaskDetail) => <TaskDetailPanel task={open} allTasks={allTasks} onClose={() => {}} editable onSave={onSave} pendingEdits={typed} />
    const other = task({ index: 4, title: 'Announce', description: 'Tell the team' })
    const { rerender } = render(panel(task()))
    fireEvent.click(screen.getByText('Save'))
    if (before) rerender(panel(other))
    await act(async () => { refuse() })
    rerender(panel(other))
    expect(screen.queryByText(/Save failed/)).toBeNull()
    rerender(panel(task()))
    expect(screen.getByText(/Save failed/)).toBeInTheDocument()
  })

  it('disables inputs during save', async () => {
    let resolve: () => void
    const onSave = vi.fn().mockImplementation(() => new Promise<void>(r => { resolve = r }))
    render(<TaskDetailPanel task={task()} allTasks={allTasks} onClose={() => {}} editable onSave={onSave} />)
    fireEvent.change(screen.getByDisplayValue('Deploy'), { target: { value: 'Deploy v2' } })
    fireEvent.click(screen.getByText(/Save/))
    expect(screen.getByDisplayValue('Deploy v2')).toBeDisabled()
    await act(async () => { resolve!() })
    await waitFor(() => expect(screen.queryByText(/Save/)).not.toBeInTheDocument())
    expect(screen.getByDisplayValue('Deploy v2')).not.toBeDisabled()
  })

  it('names each status in the reader\'s language, not with the raw backend value', async () => {
    await act(async () => { await i18next.changeLanguage('ja') })
    try {
      const { unmount } = render(<TaskDetailPanel task={task({ status: 'failed', error: 'timeout' })} allTasks={[]} onClose={() => {}} />)
      expect(screen.getByText('失敗')).toBeInTheDocument()
      expect(screen.queryByText('failed')).not.toBeInTheDocument()
      unmount()
      // The blocked banner names each blocking task's status the same way.
      render(<TaskDetailPanel task={task()} allTasks={allTasks} onClose={() => {}} />)
      expect(screen.getByText('実行中')).toBeInTheDocument()
      expect(screen.queryByText(/in progress/)).not.toBeInTheDocument()
    } finally {
      await act(async () => { await i18next.changeLanguage('en') })
    }
  })
})
