import { describe, it, expect } from 'vitest'
import { mdImageDest, normalizeWindowsPath, prepareSendPayload } from '../utils/fileTokens'

// A data home spelled `\\?\D:\crew` keeps that prefix through `Path.resolve()`,
// so the upload endpoint returns picture paths carrying it.
describe('normalizeWindowsPath: the extended-length prefix', () => {
  it.each([
    ['extended drive', '\\\\?\\C:\\pics\\shot.png', 'C:/pics/shot.png', 'C:/pics/shot.png'],
    // The server's UNC gate matches a share by text against a data home that
    // keeps its `\\?\UNC\` spelling, so a share keeps that spelling here too.
    ['extended share', '\\\\?\\UNC\\nas\\team\\shot.png', '//?/UNC/nas/team/shot.png', '<//?/UNC/nas/team/shot.png>'],
    ['plain drive', 'C:\\pics\\shot.png', 'C:/pics/shot.png', 'C:/pics/shot.png'],
    ['plain share', '\\\\server\\share\\shot.png', '//server/share/shot.png', '//server/share/shot.png'],
  ])('writes the %s path in its forward-slash form', (_case, raw, slashed, dest) => {
    expect(normalizeWindowsPath(raw)).toBe(slashed)
    expect(mdImageDest(raw)).toBe(dest)
  })

  it('names the file in the picture line a send writes', () => {
    const { txt } = prepareSendPayload('look', ['\\\\?\\D:\\crew\\uploads\\0123456789abcdef0123456789abcdef_shot.png'])
    expect(txt).toContain('![image](D:/crew/uploads/0123456789abcdef0123456789abcdef_shot.png)')
    expect(txt).not.toContain('//?/')
  })

  it('leaves a POSIX path with a backslash untouched', () => {
    expect(normalizeWindowsPath('/tmp/we\\ird.png')).toBe('/tmp/we\\ird.png')
  })
})
