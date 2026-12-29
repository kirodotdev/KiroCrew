/**
 * A comment write settles on the artifact it was made on.
 *
 * The route element is reused when only `:slug` changes, and the query library hands a
 * pending write the latest options on every render, so a write made on artifact A that
 * settles after the page shows artifact B must still act on A: invalidate and announce
 * A, reopen the resolved thread the reply was made on, and keep A's failure notice off
 * B. Every write below is started on A with the starting call awaited, so its request
 * goes to A; only its settle callbacks resolve late, once the hook holds B.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useCallback, type ReactNode } from 'react'

vi.mock('../api/client', async (importOriginal) => {
  const orig = await importOriginal<Record<string, unknown>>()
  return {
    ...orig,
    api: {
      postArtifactComment: vi.fn(), replyArtifactComment: vi.fn(), reopenComment: vi.fn(),
      resolveComment: vi.fn(), markCommentReview: vi.fn(), deleteArtifactComment: vi.fn(),
      editArtifactComment: vi.fn(),
    },
  }
})
vi.mock('../utils/artifactCommentsSync', async (importOriginal) => {
  const orig = await importOriginal<Record<string, unknown>>()
  return { ...orig, announceCommentsChanged: vi.fn() }
})

import { api } from '../api/client'
import { announceCommentsChanged } from '../utils/artifactCommentsSync'
import {
  useArtifactDetailPageComments, useArtifactDetailPageComposer, type ArtifactDetailPageCommentsRead,
  type PendingAnchor,
} from '../pages/useArtifactDetailPageComments'
import type { ArtifactComment } from '../types'

const A_THREAD = [{ id: 'c1', status: 'resolved', parent_id: null }] as unknown as ArtifactComment[]
const B_THREAD = [{ id: 'z9', status: 'open', parent_id: null }] as unknown as ArtifactComment[]

function deferred<T>() {
  let resolve!: (v: T) => void
  let reject!: (e: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

function setup() {
  const queryClient = new QueryClient({ defaultOptions: { mutations: { retry: false }, queries: { retry: false } } })
  // The page's own query keeps this cache; seed it the same way for artifact A.
  queryClient.setQueryData(['artifact-comments', 'artifact-a'], { comments: A_THREAD })
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  const hook = renderHook(({ slug }: { slug: string }) => {
    const stateRead = { slug, queryClient, editing: false, confirm: vi.fn(async () => true) } as never
    const documentRead = { previewRef: { current: null }, isCurrent: true, artifact: { kind: 'markdown', content: '' } } as never
    const comments = useArtifactDetailPageComments({
      stateRead, documentRead, durableComments: slug === 'artifact-a' ? A_THREAD : B_THREAD,
    })
    const submitAnchored = useCallback((text: string, pending: PendingAnchor): Promise<boolean> =>
      comments.postAnchoredMut.mutateAsync({ text, scope: 'private', anchor: { quote: pending.anchor } }).then(() => true, () => false),
    [comments.postAnchoredMut])
    const composer = useArtifactDetailPageComposer({ stateRead, documentRead, commentsRead: comments, submitAnchored, popout: false })
    return { comments, composer }
  }, { initialProps: { slug: 'artifact-a' }, wrapper })
  return { ...hook, queryClient }
}

const invalidatedSlugs = (spy: { mock: { calls: unknown[][] } }) =>
  spy.mock.calls.map(c => (c[0] as { queryKey: string[] }).queryKey[1])

beforeEach(() => { vi.clearAllMocks() })

describe('a write that settles after the page moved from artifact A to artifact B', () => {
  it('keeps the refusal of a composer post made on A off B', async () => {
    const d = deferred<unknown>()
    vi.mocked(api.postArtifactComment).mockReturnValue(d.promise as never)
    const { result, rerender } = setup()
    act(() => { result.current.composer.selectionComposer.onOpen('the passage typed on A') })
    let outcome: Promise<boolean | void> | undefined
    await act(async () => { outcome = result.current.composer.selectionComposer.onSubmit('my comment') as Promise<boolean> })
    rerender({ slug: 'artifact-b' })
    expect(result.current.comments.commentActionError).toBeNull()
    await act(async () => { d.reject(new Error('server said no')); await outcome })
    expect(result.current.comments.commentActionError).toBeNull()
  })

  it('keeps the refusal of a document comment made on A off B', async () => {
    const d = deferred<unknown>()
    vi.mocked(api.postArtifactComment).mockReturnValue(d.promise as never)
    const { result, rerender } = setup()
    await act(async () => { result.current.comments.addDocComment('a note on A') })
    rerender({ slug: 'artifact-b' })
    await act(async () => { d.reject(new Error('server said no')); await d.promise.catch(() => undefined) })
    expect(result.current.comments.commentActionError).toBeNull()
  })

  it('invalidates and announces A, not B, when a document comment made on A succeeds', async () => {
    const d = deferred<unknown>()
    vi.mocked(api.postArtifactComment).mockReturnValue(d.promise as never)
    const { result, rerender, queryClient } = setup()
    const spy = vi.spyOn(queryClient, 'invalidateQueries')
    await act(async () => { result.current.comments.addDocComment('a note on A') })
    rerender({ slug: 'artifact-b' })
    await act(async () => { d.resolve({}); await d.promise })
    expect(vi.mocked(api.postArtifactComment).mock.calls.map(c => c[0])).toEqual(['artifact-a'])
    expect(invalidatedSlugs(spy)).toEqual(['artifact-a'])
    expect(vi.mocked(announceCommentsChanged).mock.calls).toEqual([['artifact-a']])
  })

  it('reopens the resolved thread a reply was made on in A', async () => {
    const reply = deferred<unknown>()
    vi.mocked(api.replyArtifactComment).mockReturnValue(reply.promise as never)
    vi.mocked(api.reopenComment).mockResolvedValue({} as never)
    const { result, rerender } = setup()
    await act(async () => { result.current.comments.replyComment('c1', 'a reply on A') })
    rerender({ slug: 'artifact-b' })
    await act(async () => { reply.resolve({}); await reply.promise })
    expect(vi.mocked(api.replyArtifactComment).mock.calls.map(c => [c[0], c[1]])).toEqual([['artifact-a', 'c1']])
    expect(vi.mocked(api.reopenComment).mock.calls).toEqual([['artifact-a', 'c1']])
  })

  const singleIdWrites: Array<{
    name: string
    start: (comments: ArtifactDetailPageCommentsRead) => void
    stub: (settles: Promise<unknown>) => void
  }> = [
    { name: 'resolve', start: c => c.resolveComment('c1'), stub: p => vi.mocked(api.resolveComment).mockReturnValue(p as never) },
    { name: 'mark for review', start: c => c.markReviewComment('c1'), stub: p => vi.mocked(api.markCommentReview).mockReturnValue(p as never) },
    { name: 'reopen', start: c => c.reopenComment('c1'), stub: p => vi.mocked(api.reopenComment).mockReturnValue(p as never) },
    { name: 'delete', start: c => c.removeComment('c1'), stub: p => vi.mocked(api.deleteArtifactComment).mockReturnValue(p as never) },
    { name: 'edit', start: c => c.editComment('c1', 'reworded'), stub: p => vi.mocked(api.editArtifactComment).mockReturnValue(p as never) },
  ]

  it.each(singleIdWrites)('invalidates and announces A when a $name made on A succeeds', async ({ start, stub }) => {
    const d = deferred<unknown>()
    stub(d.promise)
    const { result, rerender, queryClient } = setup()
    const spy = vi.spyOn(queryClient, 'invalidateQueries')
    await act(async () => { start(result.current.comments) })
    rerender({ slug: 'artifact-b' })
    await act(async () => { d.resolve({}); await d.promise })
    expect(invalidatedSlugs(spy)).toEqual(['artifact-a'])
    expect(vi.mocked(announceCommentsChanged).mock.calls).toEqual([['artifact-a']])
  })

  it.each(singleIdWrites)('keeps the refusal of a $name made on A off B', async ({ start, stub }) => {
    const d = deferred<unknown>()
    stub(d.promise)
    const { result, rerender, queryClient } = setup()
    const spy = vi.spyOn(queryClient, 'invalidateQueries')
    await act(async () => { start(result.current.comments) })
    rerender({ slug: 'artifact-b' })
    await act(async () => { d.reject(new Error('server said no')); await d.promise.catch(() => undefined) })
    expect(result.current.comments.commentActionError).toBeNull()
    expect(invalidatedSlugs(spy)).toEqual(['artifact-a'])
  })
})

describe('a write that settles while the page still shows its artifact', () => {
  it('shows the notice naming the passage when a composer post is refused with its box closed', async () => {
    const d = deferred<unknown>()
    vi.mocked(api.postArtifactComment).mockReturnValue(d.promise as never)
    const { result } = setup()
    act(() => { result.current.composer.selectionComposer.onOpen('the passage on A') })
    let outcome: Promise<boolean | void> | undefined
    await act(async () => { outcome = result.current.composer.selectionComposer.onSubmit('my comment') as Promise<boolean> })
    act(() => { result.current.composer.selectionComposer.onClose() })
    await act(async () => { d.reject(new Error('server said no')); await outcome })
    expect(result.current.comments.commentActionError).toContain('the passage on A')
  })

  it('shows the server reason when a document comment is refused', async () => {
    const d = deferred<unknown>()
    vi.mocked(api.postArtifactComment).mockReturnValue(d.promise as never)
    const { result } = setup()
    await act(async () => { result.current.comments.addDocComment('a note on A') })
    await act(async () => { d.reject(new Error('server said no')); await d.promise.catch(() => undefined) })
    expect(result.current.comments.commentActionError).toBe('server said no')
  })

  it('reopens the resolved thread a reply was made on', async () => {
    const reply = deferred<unknown>()
    vi.mocked(api.replyArtifactComment).mockReturnValue(reply.promise as never)
    vi.mocked(api.reopenComment).mockResolvedValue({} as never)
    const { result } = setup()
    await act(async () => { result.current.comments.replyComment('c1', 'a reply on A') })
    await act(async () => { reply.resolve({}); await reply.promise })
    expect(vi.mocked(api.reopenComment).mock.calls).toEqual([['artifact-a', 'c1']])
  })
})
