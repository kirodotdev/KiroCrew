/**
 * The two editor link builders the paged diff's "Open in <editor>" reuses:
 * `remoteEditorUrl` with a line (it replaces the file link's `:1`, and every
 * existing path refusal still holds) and `editorFileUrl` for either local
 * scheme, each checked against the desktop app's own editor-link allowlist.
 */
import { describe, expect, it } from 'vitest'
import { createRequire } from 'node:module'
import { editorFileUrl, localEditorPathLinkable, remoteEditorUrl } from '../utils/remoteEditorUrl'
import { vscodeFileUrl } from '../components/DiffBlock'

// The desktop shell's own allowlist: every link the diff builds must pass it.
const { isEditorLink } = createRequire(import.meta.url)('../../electron/external-scheme.js') as {
  isEditorLink: (url: string) => boolean
}

describe('remoteEditorUrl with a line', () => {
  it('replaces the :1 suffix with the line', () => {
    expect(remoteEditorUrl('kiro', 'box', '/a/b.ts')).toBe('kiro://vscode-remote/ssh-remote+box/a/b.ts:1')
    expect(remoteEditorUrl('kiro', 'box', '/a/b.ts', 'file', 42)).toBe('kiro://vscode-remote/ssh-remote+box/a/b.ts:42')
    expect(remoteEditorUrl('vscode', 'box', '/a/b.ts', 'dir', 42)).toBe('vscode://vscode-remote/ssh-remote+box/a/b.ts?windowId=_blank')
  })

  it('keeps every path refusal, and refuses a line that is not a positive integer', () => {
    expect(remoteEditorUrl('kiro', 'box', '/a/../../ssh-remote+other/x', 'file', 3)).toBeNull()
    expect(remoteEditorUrl('kiro', 'box', 'relative/x', 'file', 3)).toBeNull()
    expect(remoteEditorUrl('kiro', 'box', '/a\\b', 'file', 3)).toBeNull()
    expect(remoteEditorUrl('kiro', '', '/a/b', 'file', 3)).toBeNull()
    expect(remoteEditorUrl('emacs', 'box', '/a/b', 'file', 3)).toBeNull()
    expect(remoteEditorUrl('kiro', 'box', '/a/b', 'file', 0)).toBeNull()
    expect(remoteEditorUrl('kiro', 'box', '/a/b', 'file', 1.5)).toBeNull()
  })
})

describe('editorFileUrl', () => {
  it('builds the local link for either scheme, with the line', () => {
    expect(editorFileUrl('kiro', '/a/b c.ts', 7)).toBe('kiro://file/a/b%20c.ts:7')
    expect(editorFileUrl('vscode', 'C:\\x\\y.ts', 2)).toBe('vscode://file/C:/x/y.ts:2')
    expect(vscodeFileUrl('/a/b.ts', 3)).toBe(editorFileUrl('vscode', '/a/b.ts', 3))
  })
})

describe('localEditorPathLinkable', () => {
  it('takes an absolute path and refuses what the link check or the encoder would refuse', () => {
    expect(localEditorPathLinkable('/a/b c.ts')).toBe(true)
    expect(localEditorPathLinkable('C:\\x\\y.ts')).toBe(true)
    expect(localEditorPathLinkable('relative/x.ts')).toBe(false)
    expect(localEditorPathLinkable('/a/../b.ts')).toBe(false)
    expect(localEditorPathLinkable('/a\\b.ts')).toBe(false)
    expect(localEditorPathLinkable('/a/\u0007.ts')).toBe(false)
    // A lone surrogate (a non-UTF-8 file name) would throw inside editorFileUrl during render.
    expect(localEditorPathLinkable('/a/\udc80.ts')).toBe(false)
  })
})

describe('the desktop app accepts the links the diff builds', () => {
  it.each([
    remoteEditorUrl('kiro', 'dev-box', '/repo/big.ts', 'file', 120),
    remoteEditorUrl('vscode', 'dev-box', '/repo/big.ts', 'file', 9),
    editorFileUrl('kiro', '/repo/big.ts', 120),
  ])('%s', url => {
    expect(url).not.toBeNull()
    expect(isEditorLink(url ?? '')).toBe(true)
  })
})
