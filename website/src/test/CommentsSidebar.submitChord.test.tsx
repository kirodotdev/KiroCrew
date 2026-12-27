import { beforeEach, describe, expect, it, vi } from 'vitest'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { useRef } from 'react'
import { fireEvent, render, screen } from '@testing-library/react'
import { CommentsSidebar } from '../components/CommentsSidebar'
import { CommentThreadPopover } from '../components/CommentThreadPopover'
import { ImageCommentComposer } from '../components/ImageCommentComposer'
import { SubmitBar } from '../components/ArtifactSubmitBar'
import { IS_MAC } from '../hooks/useKeyboardShortcuts'
import type { ArtifactComment } from '../types'
import '../i18n'

// happy-dom has no layout, so the submit chord's hit test of its list is
// stubbed: on screen, unless a test draws something over the list.
vi.mock('../hooks/paneVisibility', async importOriginal => ({ ...(await importOriginal<typeof import('../hooks/paneVisibility')>()), elementOnScreen: vi.fn(() => true) }))

const root: ArtifactComment = {
  id: 'r', origin: 'local', scope: 'private', author: 'alex', is_agent: false,
  body: 'a pending comment', thread_id: 'r', status: 'open', sync_state: 'local_only',
  created_at: '2026-06-10T00:00:00Z', updated_at: '2026-06-10T00:00:00Z',
}

const press = (field: HTMLElement) => fireEvent.keyDown(field, {
  key: 'Enter', code: 'Enter', ...(IS_MAC ? { metaKey: true } : { ctrlKey: true }),
})

beforeEach(() => { localStorage.clear() })

describe('comment boxes hand the submit chord to the pending batch', () => {
  it.each(['add', 'sidebar reply', 'popover reply'] as const)('%s sends an empty box but adds a draft without sending the batch', kind => {
    const onSubmit = vi.fn()
    const onAdd = vi.fn()
    const onReply = vi.fn()
    const actions = {
      onReply, onClose: vi.fn(), onResolve: vi.fn(), onMarkReview: vi.fn(),
      onReopen: vi.fn(), onDelete: vi.fn(),
    }
    render(<>
      <CommentsSidebar
        comments={[root]} onAdd={onAdd} onRefresh={vi.fn()} {...actions}
        submitBar={<SubmitBar count={1} submitting={false} onSubmit={onSubmit} shortcut />}
      />
      {kind === 'popover reply' && <CommentThreadPopover
        comments={[root]} rootId={root.id} rect={{ x: 10, y: 10, w: 10, h: 10 }} {...actions}
      />}
    </>)
    if (kind !== 'popover reply') {
      fireEvent.click(screen.getByRole('button', { name: kind === 'add' ? 'Add comment' : 'Reply' }))
    }
    const field = screen.getByRole('textbox', { name: kind === 'add' ? 'Add comment' : 'Reply' })
    field.focus()
    expect(press(field)).toBe(false)
    expect(onSubmit).toHaveBeenCalledTimes(1)
    expect(onAdd).not.toHaveBeenCalled()
    expect(onReply).not.toHaveBeenCalled()
    // A pointer press on Submit lands outside the thread card and closes it; so does the key.
    expect(actions.onClose).toHaveBeenCalledTimes(kind === 'popover reply' ? 1 : 0)
    onSubmit.mockClear()

    fireEvent.change(field, { target: { value: 'keep this draft' } })
    expect(press(field)).toBe(false)
    expect(onSubmit).not.toHaveBeenCalled()
    if (kind === 'add') {
      expect(onAdd).toHaveBeenCalledExactlyOnceWith('keep this draft')
      expect(onReply).not.toHaveBeenCalled()
    } else {
      expect(onReply).toHaveBeenCalledExactlyOnceWith(root.id, 'keep this draft')
      expect(onAdd).not.toHaveBeenCalled()
    }
  })

  it('a thread card holding an unsent reply stays open when the chord is pressed on the page', () => {
    const onSubmit = vi.fn()
    const onClose = vi.fn()
    render(<>
      <SubmitBar count={1} submitting={false} onSubmit={onSubmit} shortcut />
      <CommentThreadPopover
        comments={[root]} rootId={root.id} rect={{ x: 10, y: 10, w: 10, h: 10 }}
        onReply={vi.fn()} onClose={onClose} onResolve={vi.fn()} onMarkReview={vi.fn()} onReopen={vi.fn()} onDelete={vi.fn()}
      />
    </>)
    fireEvent.change(screen.getByRole('textbox', { name: 'Reply' }), { target: { value: 'not posted yet' } })
    press(document.body)
    expect(onSubmit).toHaveBeenCalledTimes(1)
    expect(onClose).not.toHaveBeenCalled()
    expect(screen.getByRole('textbox', { name: 'Reply' })).toHaveValue('not posted yet')
  })

  it('an empty image comment box sends the batch and closes; a typed one keeps its key and stays', () => {
    const onSubmit = vi.fn()
    const onCancel = vi.fn()
    const onComment = vi.fn()
    function Host() {
      const scrollRef = useRef<HTMLDivElement | null>(null)
      return (
        <div ref={scrollRef}>
          <ImageCommentComposer x={100} y={100} onSubmit={onComment} onCancel={onCancel} scrollRef={scrollRef} />
          <SubmitBar count={1} submitting={false} onSubmit={onSubmit} shortcut />
        </div>
      )
    }
    render(<Host />)
    const field = screen.getByLabelText('Comment on the boxed area')
    fireEvent.change(field, { target: { value: 'crop this corner' } })
    press(field)
    expect(onComment).toHaveBeenCalledExactlyOnceWith('crop this corner')
    expect(onSubmit).not.toHaveBeenCalled()
    expect(onCancel).not.toHaveBeenCalled()

    fireEvent.change(field, { target: { value: '' } })
    press(field)
    expect(onSubmit).toHaveBeenCalledTimes(1)
    expect(onCancel).toHaveBeenCalledTimes(1)
  })

  it('a typed image comment is not closed by the chord pressed on the page', () => {
    const onCancel = vi.fn()
    const onSubmit = vi.fn()
    function Host() {
      const scrollRef = useRef<HTMLDivElement | null>(null)
      return (
        <div ref={scrollRef}>
          <ImageCommentComposer x={100} y={100} onSubmit={vi.fn()} onCancel={onCancel} scrollRef={scrollRef} initialText="kept" />
          <SubmitBar count={1} submitting={false} onSubmit={onSubmit} shortcut />
        </div>
      )
    }
    render(<Host />)
    press(document.body)
    expect(onSubmit).toHaveBeenCalledTimes(1)
    expect(onCancel).not.toHaveBeenCalled()
  })

  // A pointer press on a submit button lands outside these surfaces and
  // dismisses them; the chord has no pointer, so each must listen for its press.
  it('every comment surface that an outside pointer press dismisses also listens for the chord press', () => {
    const dir = join(__dirname, '..', 'components')
    const missing = readdirSync(dir)
      .filter(name => name.endsWith('.tsx') && !name.includes('.test.'))
      .filter(name => {
        const source = readFileSync(join(dir, name), 'utf8')
        const holdsCommentBox = /data-comment-box|<ComposerBox\b/.test(source)
        const dismissedByOutsidePress = /document\.addEventListener\('(mousedown|pointerdown)'/.test(source)
        return holdsCommentBox && dismissedByOutsidePress && !source.includes('SUBMIT_COMMENTS_PRESS_EVENT')
      })
    expect(missing).toEqual([])
  })
})
