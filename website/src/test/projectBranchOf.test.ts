import { describe, it, expect } from 'vitest'
import { projectBranchOf } from '../hooks/useProjectGit'

describe('projectBranchOf', () => {
  it('shows the jj change and bookmark for a jj workspace', () => {
    expect(projectBranchOf({ jjLabel: 'kmxnxoxp main' }, false)).toBe('kmxnxoxp main')
  })

  it('prefers the jj label over the git branch beside it', () => {
    expect(projectBranchOf({ branch: 'main', jjLabel: 'kmxnxoxp main' }, false)).toBe('kmxnxoxp main')
  })

  it('shows the branch, or the short commit of a detached HEAD, for git', () => {
    expect(projectBranchOf({ branch: 'feat/x' }, false)).toBe('feat/x')
    expect(projectBranchOf({ detached: true, head: 'a1b2c3d' }, false)).toBe('a1b2c3d')
  })

  it('is empty for a non-repo, a pending probe, or a failed one holding stale data', () => {
    expect(projectBranchOf({}, false)).toBe('')
    expect(projectBranchOf(undefined, false)).toBe('')
    expect(projectBranchOf({ jjLabel: 'kmxnxoxp main' }, true)).toBe('')
  })
})
