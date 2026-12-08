import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, waitFor, fireEvent, render, screen } from '@testing-library/react'
import type { RefObject } from 'react'
import { renderWithProviders } from './helpers'
import { useFileArtifactComments } from '../components/FileArtifactComments'
import { CommentThreadPopover } from '../components/CommentThreadPopover'
import { api } from '../api/client'
import type { ArtifactComment } from '../types'

vi.mock('../api/client')

type CommentsResponse = { comments: ArtifactComment[]; remote_sync_error?: string | null }

const root: ArtifactComment = {
  id: 'r1', origin: 'local', scope: 'private', author: 'alex', is_agent: false,
  body: 'first thought', thread_id: 'r1', status: 'open', sync_state: 'local_only',
  created_at: '2026-06-10T00:00:00Z', updated_at: '2026-06-10T00:00:00Z',
}

function Host() {
  const previewRef = { current: null } as RefObject<HTMLDivElement | null>
  const scrollRef = { current: null } as RefObject<HTMLElement | null>
  const { sidebar } = useFileArtifactComments({ slug: 'doc', previewRef, scrollRef })
  return <div>{sidebar}</div>
}

beforeEach(() => { vi.resetAllMocks() })
afterEach(() => { vi.restoreAllMocks() })

describe('the sidebar keeps what a person typed when the write fails', () => {
  beforeEach(() => {
    vi.mocked(api.artifactComments).mockResolvedValue({ comments: [root] } as CommentsResponse)
  })

  it('keeps a reply in its box when the reply request is refused', async () => {
    vi.mocked(api.replyArtifactComment).mockRejectedValue(new Error('network down'))
    renderWithProviders(<Host />)
    await screen.findByText('first thought')
    fireEvent.click(screen.getAllByRole('button', { name: 'Reply' })[0])
    fireEvent.change(screen.getByPlaceholderText('Reply…'), { target: { value: 'a long considered reply' } })
    fireEvent.click(screen.getAllByRole('button', { name: 'Reply' }).slice(-1)[0])
    await waitFor(() => expect(api.replyArtifactComment).toHaveBeenCalledTimes(1))
    await screen.findByText(/network down/)
    expect((screen.getByPlaceholderText('Reply…') as HTMLTextAreaElement).value).toBe('a long considered reply')
  })

  it('keeps a new comment in the add box when the post is refused', async () => {
    vi.mocked(api.postArtifactComment).mockRejectedValue(new Error('network down'))
    renderWithProviders(<Host />)
    await screen.findByText('first thought')
    fireEvent.click(screen.getByRole('button', { name: /Add comment/ }))
    const box = screen.getByPlaceholderText('Add a comment on the whole artifact…')
    fireEvent.change(box, { target: { value: 'a long considered note' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(api.postArtifactComment).toHaveBeenCalledTimes(1))
    await screen.findByText(/network down/)
    expect((screen.getByPlaceholderText('Add a comment on the whole artifact…') as HTMLTextAreaElement).value).toBe('a long considered note')
  })

  it('closes the add box once the post lands, and a second Enter while it is pending posts once', async () => {
    let land: (v: unknown) => void = () => undefined
    vi.mocked(api.postArtifactComment).mockImplementation(() => new Promise(res => { land = res }) as ReturnType<typeof api.postArtifactComment>)
    renderWithProviders(<Host />)
    await screen.findByText('first thought')
    fireEvent.click(screen.getByRole('button', { name: /Add comment/ }))
    const box = screen.getByPlaceholderText('Add a comment on the whole artifact…')
    const big = 'a long considered note'
    fireEvent.change(box, { target: { value: big } })
    fireEvent.keyDown(box, { key: 'Enter' })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(api.postArtifactComment).toHaveBeenCalledTimes(1))
    expect((screen.getByPlaceholderText('Add a comment on the whole artifact…') as HTMLTextAreaElement).value).toBe(big)
    land({ ok: true })
    await waitFor(() => expect(screen.queryByPlaceholderText('Add a comment on the whole artifact…')).toBeNull())
    expect(api.postArtifactComment).toHaveBeenCalledTimes(1)
  })

  it('holds a pending reply read-only, and a late success does not close a box reopened after Cancel', async () => {
    let land: (v: unknown) => void = () => undefined
    vi.mocked(api.replyArtifactComment).mockImplementation(() => new Promise(res => { land = res }) as ReturnType<typeof api.replyArtifactComment>)
    renderWithProviders(<Host />)
    await screen.findByText('first thought')
    fireEvent.click(screen.getAllByRole('button', { name: 'Reply' })[0])
    fireEvent.change(screen.getByPlaceholderText('Reply…'), { target: { value: 'a long considered reply' } })
    fireEvent.click(screen.getAllByRole('button', { name: 'Reply' }).slice(-1)[0])
    await waitFor(() => expect(api.replyArtifactComment).toHaveBeenCalledTimes(1))
    expect((screen.getByPlaceholderText('Reply…') as HTMLTextAreaElement).readOnly).toBe(true)
    expect(screen.getAllByRole('button', { name: 'Reply' }).slice(-1)[0].getAttribute('aria-busy')).toBe('true')
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    fireEvent.click(screen.getAllByRole('button', { name: 'Reply' })[0])
    fireEvent.change(screen.getByPlaceholderText('Reply…'), { target: { value: 'a second reply' } })
    await act(async () => { land({ ok: true }) })
    expect((screen.getByPlaceholderText('Reply…') as HTMLTextAreaElement).value).toBe('a second reply')
  })

  it('frees the add box at once when it is cancelled mid-post, and the late answer does not close the reopened box', async () => {
    let land: (v: unknown) => void = () => undefined
    vi.mocked(api.postArtifactComment).mockImplementation(() => new Promise(res => { land = res }) as ReturnType<typeof api.postArtifactComment>)
    renderWithProviders(<Host />)
    await screen.findByText('first thought')
    fireEvent.click(screen.getByRole('button', { name: /Add comment/ }))
    const first = screen.getByPlaceholderText('Add a comment on the whole artifact…')
    fireEvent.change(first, { target: { value: 'a long considered note' } })
    fireEvent.keyDown(first, { key: 'Enter' })
    await waitFor(() => expect(api.postArtifactComment).toHaveBeenCalledTimes(1))
    fireEvent.keyDown(first, { key: 'Escape' })
    fireEvent.click(screen.getByRole('button', { name: /Add comment/ }))
    const box = screen.getByPlaceholderText('Add a comment on the whole artifact…') as HTMLTextAreaElement
    expect(box.readOnly).toBe(false)
    fireEvent.change(box, { target: { value: 'a second note' } })
    await act(async () => { land({ ok: true }) })
    expect((screen.getByPlaceholderText('Add a comment on the whole artifact…') as HTMLTextAreaElement).value).toBe('a second note')
  })

  it('does not close an edit box reopened after Cancel when the earlier edit lands', async () => {
    let land: (v: unknown) => void = () => undefined
    vi.mocked(api.editArtifactComment).mockImplementation(() => new Promise(res => { land = res }) as ReturnType<typeof api.editArtifactComment>)
    renderWithProviders(<Host />)
    await screen.findByText('first thought')
    fireEvent.click(screen.getByRole('button', { name: /Edit/ }))
    const first = screen.getByPlaceholderText('Edit comment…')
    fireEvent.change(first, { target: { value: 'a rewritten comment' } })
    fireEvent.keyDown(first, { key: 'Enter' })
    await waitFor(() => expect(api.editArtifactComment).toHaveBeenCalledTimes(1))
    fireEvent.keyDown(first, { key: 'Escape' })
    fireEvent.click(screen.getByRole('button', { name: /Edit/ }))
    fireEvent.change(screen.getByPlaceholderText('Edit comment…'), { target: { value: 'a second rewrite' } })
    await act(async () => { land({ ok: true }) })
    expect((screen.getByPlaceholderText('Edit comment…') as HTMLTextAreaElement).value).toBe('a second rewrite')
  })

  it('keeps an edit in its box when the edit request is refused', async () => {
    vi.mocked(api.editArtifactComment).mockRejectedValue(new Error('network down'))
    renderWithProviders(<Host />)
    await screen.findByText('first thought')
    fireEvent.click(screen.getByRole('button', { name: /Edit/ }))
    const box = screen.getByPlaceholderText('Edit comment…')
    fireEvent.change(box, { target: { value: 'a rewritten comment' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(api.editArtifactComment).toHaveBeenCalledTimes(1))
    await screen.findByText(/network down/)
    expect((screen.getByPlaceholderText('Edit comment…') as HTMLTextAreaElement).value).toBe('a rewritten comment')
  })
})

describe('the thread popover keeps what a person typed when the write fails', () => {
  const other: ArtifactComment = { ...root, id: 'r2', thread_id: 'r2', body: 'second thought' }
  const props = { onClose: vi.fn(), onResolve: vi.fn(), onMarkReview: vi.fn(), onReopen: vi.fn(), onDelete: vi.fn() }

  it('keeps a reply in its box when the reply is refused, and clears it once one lands', async () => {
    const onReply = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true)
    render(<CommentThreadPopover comments={[root]} rootId="r1" onReply={onReply} {...props} />)
    const box = screen.getByPlaceholderText('Reply…') as HTMLTextAreaElement
    fireEvent.change(box, { target: { value: 'a long considered reply' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(onReply).toHaveBeenCalledTimes(1))
    await act(async () => { await onReply.mock.results[0].value })
    expect(box.value).toBe('a long considered reply')
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(box.value).toBe(''))
    expect(onReply).toHaveBeenCalledTimes(2)
  })

  it('frees the reply box when the host\'s promise rejects, keeping the text', async () => {
    const onReply = vi.fn().mockRejectedValueOnce(new Error('network down'))
    render(<CommentThreadPopover comments={[root]} rootId="r1" onReply={onReply} {...props} />)
    const box = screen.getByPlaceholderText('Reply…') as HTMLTextAreaElement
    fireEvent.change(box, { target: { value: 'a long considered reply' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(box.readOnly).toBe(false))
    expect(box.value).toBe('a long considered reply')
  })

  it('keeps an edit in its box when the edit is refused, and closes it once one lands', async () => {
    const onEditComment = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true)
    render(<CommentThreadPopover comments={[root]} rootId="r1" onReply={vi.fn()} onEditComment={onEditComment} {...props} />)
    fireEvent.click(screen.getByRole('button', { name: /Edit/ }))
    const box = screen.getByPlaceholderText('Edit comment…') as HTMLTextAreaElement
    fireEvent.change(box, { target: { value: 'a rewritten comment' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onEditComment).toHaveBeenCalledTimes(1))
    await act(async () => { await onEditComment.mock.results[0].value })
    expect((screen.getByPlaceholderText('Edit comment…') as HTMLTextAreaElement).value).toBe('a rewritten comment')
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(screen.queryByPlaceholderText('Edit comment…')).toBeNull())
    expect(onEditComment).toHaveBeenCalledWith('r1', 'a rewritten comment')
  })

  it('holds a pending reply read-only across a thread switch, and clears the text it posted once it lands', async () => {
    let land: (ok: boolean) => void = () => undefined
    const onReply = vi.fn(() => new Promise<boolean>(res => { land = res }))
    const { rerender } = render(<CommentThreadPopover comments={[root, other]} rootId="r1" onReply={onReply} {...props} />)
    const box = screen.getByPlaceholderText('Reply…') as HTMLTextAreaElement
    fireEvent.change(box, { target: { value: 'a reply on the first thread' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(onReply).toHaveBeenCalledTimes(1))
    rerender(<CommentThreadPopover comments={[root, other]} rootId="r2" onReply={onReply} {...props} />)
    expect(box.readOnly).toBe(true)
    expect(screen.getAllByRole('button', { name: 'Reply' }).slice(-1)[0].getAttribute('aria-busy')).toBe('true')
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(onReply).toHaveBeenCalledTimes(1)
    await act(async () => { land(true) })
    expect(box.value).toBe('')
    expect(box.readOnly).toBe(false)
    expect(screen.getAllByRole('button', { name: 'Reply' }).slice(-1)[0].hasAttribute('aria-busy')).toBe(false)
  })
})
