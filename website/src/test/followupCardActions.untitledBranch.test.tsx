// Two follow-up suggestions whose titles slug to nothing (a Chinese or Japanese
// chat, an emoji title) and that carry no agent-supplied branch: pressing Start in
// new worktree on each asks the worktree route for a DIFFERENT branch, or the
// second start lands on the first suggestion's worktree, which the route refuses
// as in use and points at the session that runs the OTHER follow-up.
//
// The hooks under test are the real `useFollowupCardActions` (the branch
// fallback) and `useFollowupStarts` (the Start in new worktree route).
// `api.createWorktree` is a stand-in that keeps the route's one rule this test
// depends on (dashboard/handlers/worktree.py): a branch whose worktree already
// has a session open in it is refused with the route's own text.
import { describe, it, expect, vi, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { Provider } from 'react-redux'
import type { ReactNode } from 'react'
import { store } from '../store'
import { api } from '../api/client'
import type { FollowupItem } from '../store/chatSlice'
import type { ChatSlot } from '../types'
import { useFollowupCardActions, useFollowupStarts } from '../pages/chat/page/followupCardActions'

const REPO = '/work/app'

function renderStarts(items: FollowupItem[]) {
  const pathByBranch = new Map<string, string>()
  const sessionOpenIn = new Set<string>()
  const asked: string[] = []
  vi.spyOn(api, 'createWorktree').mockImplementation(async (_repo: string, branch: string) => {
    asked.push(branch)
    const existing = pathByBranch.get(branch)
    if (existing && sessionOpenIn.has(existing)) {
      throw new Error(
        `The worktree for ${branch} at ${existing} is already in use (a session is already open in it). `
        + 'Continue in the session working there instead of starting a second one.',
      )
    }
    const path = existing ?? `${REPO}-wt-${branch.split('/').pop()}`
    pathByBranch.set(branch, path)
    return { ok: true, path, branch }
  })
  const landed: { prompt: string; project?: string }[] = []
  const openFollowupSession = vi.fn(async (item: FollowupItem, target: { project?: string }) => {
    landed.push({ prompt: item.prompt, project: target.project })
    if (target.project) sessionOpenIn.add(target.project)
  })
  const currentSlot: ChatSlot = { key: 'chat-1', title: 'chat-1', messages: 3, running: false, project: REPO }
  const wrapper = ({ children }: { children: ReactNode }) => <Provider store={store}>{children}</Provider>
  const { result } = renderHook(() => {
    const actions = useFollowupCardActions({
      dispatch: vi.fn(),
      moveSlotToFolder: vi.fn(),
      activeSlot: 'chat-1',
      folderSuggestion: undefined,
      followupTsBySlot: { 'chat-1': { items, ts: 1000 } },
      inputRef: { current: '' },
    })
    const starts = useFollowupStarts({
      activeSlot: 'chat-1',
      currentSlot,
      followupTsRef: actions.followupTsRef,
      followupBranchFor: actions.followupBranchFor,
      openFollowupSession,
      setActionError: vi.fn(),
    })
    return { ...actions, ...starts }
  }, { wrapper })
  return { result, asked, landed, sessionOpenIn }
}

async function start(result: ReturnType<typeof renderStarts>['result'], item: FollowupItem, index: number, errors: string[]) {
  await act(async () => {
    try { await result.current.followupStartInWorktree(item, index, 'prefill') }
    catch (e) { errors.push(e instanceof Error ? e.message : String(e)) }
  })
}

afterEach(() => { vi.restoreAllMocks() })

describe('Start in new worktree for suggestions whose titles slug to nothing', () => {
  it.each([
    ['Chinese', '为上传接口添加限流', '补充单元测试'],
    ['emoji', '🚀', '🧪✅'],
    ['Japanese', 'アップロードに制限を追加', 'テストを追加'],
    ['Korean', '업로드 속도 제한 추가', '테스트 추가'],
    ['Russian', 'Ограничить загрузку', 'Добавить тесты'],
  ])('asks for one branch per suggestion when two %s titles carry no branch', async (_kind, t1, t2) => {
    const items: FollowupItem[] = [
      { title: t1, description: 'd', prompt: `${t1}: do the first thing.` },
      { title: t2, description: 'd', prompt: `${t2}: do the second thing.` },
    ]
    const { result, asked, landed } = renderStarts(items)
    const errors: string[] = []
    for (const [index, item] of items.entries()) await start(result, item, index, errors)
    // eslint-disable-next-line no-console -- the before-and-after run reads these lines
    console.log(`branches asked: ${JSON.stringify(asked)}\nsessions opened: ${JSON.stringify(landed)}\nerrors: ${JSON.stringify(errors)}`)
    expect(errors).toEqual([])
    expect(new Set(asked).size).toBe(2)
    for (const branch of asked) expect(branch).toMatch(/^followup\/suggestion-[0-9a-f]{16}$/)
    expect(landed.map(l => l.prompt)).toEqual(items.map(i => i.prompt))
    expect(new Set(landed.map(l => l.project)).size).toBe(2)
  })

  it('asks for the same branch again when the same suggestion is started again', async () => {
    const item: FollowupItem = { title: '补充单元测试', description: '缺少测试', prompt: '为上传路径补充单元测试。' }
    const { result, asked, sessionOpenIn } = renderStarts([item])
    const errors: string[] = []
    await start(result, item, 0, errors)
    sessionOpenIn.clear() // the first try's session went away, so its worktree is free again
    await start(result, { ...item }, 0, errors)
    expect(errors).toEqual([])
    expect(asked).toHaveLength(2)
    expect(asked[0]).toBe(asked[1])
  })

  it('leaves an agent-supplied branch, a Latin title and a mixed title as they were, and tells near prompts apart', () => {
    const { result } = renderStarts([])
    const branchFor = result.current.followupBranchFor
    expect(branchFor({ title: '补充测试', description: '', prompt: 'p', branch: 'feat/upload-tests' })).toBe('feat/upload-tests')
    expect(branchFor({ title: 'Add rate limiting to uploads', description: '', prompt: 'p' })).toBe('followup/add-rate-limiting-to-uploads')
    expect(branchFor({ title: '为 upload 加限流', description: '', prompt: 'p' })).toBe('followup/upload')
    // Prompts a 32-bit djb2 digest maps alike, and fields that join alike.
    expect(branchFor({ title: '补充测试', description: '', prompt: '任务 1r' }))
      .not.toBe(branchFor({ title: '补充测试', description: '', prompt: '任务 30' }))
    expect(branchFor({ title: '测试\n一', description: '', prompt: '二' }))
      .not.toBe(branchFor({ title: '测试', description: '', prompt: '一\n二' }))
  })
})
