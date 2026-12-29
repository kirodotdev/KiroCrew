/**
 * A file tab holding unsaved edits asks before a reload or tab close.
 *
 * The side panel's tab store keeps a dirty buffer in memory only: `serializeBucket`
 * drops `content` and `savedContent` before localStorage, so a reload restores the
 * tab as a bare path and the edit is gone. The Files tab of a remote chat
 * (`RemoteFilesPanel`) and the file pop-out window both arm `beforeunload` while
 * they hold unsaved text; the in-app file tab did not.
 */
import { describe, it, expect, beforeEach, afterEach, vi, onTestFinished } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { usePanelTabs, __resetPanelTabs } from '../hooks/usePanelTabs'

/** Fire `beforeunload` the way the browser does and report whether it asks. */
function unloadAsks(): boolean {
  const event = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(event)
  return event.defaultPrevented
}

beforeEach(() => { __resetPanelTabs() })
afterEach(() => { act(() => { __resetPanelTabs() }) })

describe('file tab unsaved edits and a document unload', () => {
  it('asks while a file tab holds an unsaved edit', () => {
    const { result } = renderHook(() => usePanelTabs('s1', []))
    act(() => result.current.openFile('/proj/notes.md', 'one', 's1'))
    expect(unloadAsks()).toBe(false)
    act(() => result.current.patchTab('file:/proj/notes.md', { content: 'one two' }))
    expect(unloadAsks()).toBe(true)
  })

  it('asks for an edit in a chat other than the one on screen', () => {
    const { result } = renderHook(() => usePanelTabs('s2', []))
    const other = renderHook(() => usePanelTabs('s1', []))
    act(() => other.result.current.openFile('/proj/a.md', 'a', 's1'))
    act(() => other.result.current.patchTab('file:/proj/a.md', { content: 'a!' }))
    expect(result.current.tabs).toEqual([])
    expect(unloadAsks()).toBe(true)
  })

  it('stops asking once the edit is saved (baseline restamped)', () => {
    const { result } = renderHook(() => usePanelTabs('s1', []))
    act(() => result.current.openFile('/proj/notes.md', 'one', 's1'))
    act(() => result.current.patchTab('file:/proj/notes.md', { content: 'two' }))
    expect(unloadAsks()).toBe(true)
    act(() => result.current.patchTab('file:/proj/notes.md', { savedContent: 'two' }))
    expect(unloadAsks()).toBe(false)
  })

  it('stops asking once the dirty tab is closed', () => {
    const { result } = renderHook(() => usePanelTabs('s1', []))
    act(() => result.current.openFile('/proj/notes.md', 'one', 's1'))
    act(() => result.current.patchTab('file:/proj/notes.md', { content: 'two' }))
    act(() => result.current.closeTab('file:/proj/notes.md'))
    expect(unloadAsks()).toBe(false)
  })

  it('does not ask for an untouched file tab', () => {
    const { result } = renderHook(() => usePanelTabs('s1', []))
    act(() => result.current.openFile('/proj/notes.md', 'one', 's1'))
    expect(unloadAsks()).toBe(false)
  })

  it('never asks for diff, working-tree diff or artifact tabs', () => {
    const { result } = renderHook(() => usePanelTabs('s1', []))
    act(() => result.current.openDiff('/proj/a.md', 'new', 'old'))
    act(() => result.current.openWorkingTreeDiff('/proj/b.md', 'text', 's1'))
    act(() => result.current.openArtifact({ slug: 'report', kind: 'markdown' }, '# hi', 's1'))
    act(() => result.current.patchTab('wtdiff:/proj/b.md', { content: 'edited' }))
    expect(unloadAsks()).toBe(false)
  })

  it('adds the listener once and removes it with the last dirty tab', () => {
    const add = vi.spyOn(window, 'addEventListener')
    const remove = vi.spyOn(window, 'removeEventListener')
    onTestFinished(() => { add.mockRestore(); remove.mockRestore() })
    const count = (spy: typeof add) => spy.mock.calls.filter(([type]) => type === 'beforeunload').length
    const { result } = renderHook(() => usePanelTabs('s1', []))
    act(() => result.current.openFile('/proj/a.md', 'a', 's1'))
    act(() => result.current.openFile('/proj/b.md', 'b', 's1'))
    act(() => result.current.patchTab('file:/proj/a.md', { content: 'a1' }))
    act(() => result.current.patchTab('file:/proj/a.md', { content: 'a2' }))
    act(() => result.current.patchTab('file:/proj/b.md', { content: 'b1' }))
    expect(count(add)).toBe(1)
    act(() => result.current.closeTab('file:/proj/a.md'))
    expect(count(remove)).toBe(0)
    expect(unloadAsks()).toBe(true)
    act(() => result.current.patchTab('file:/proj/b.md', { savedContent: 'b1' }))
    expect(count(remove)).toBe(1)
    expect(unloadAsks()).toBe(false)
  })
})
