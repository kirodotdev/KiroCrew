import { describe, it, expect, afterEach } from 'vitest'
import { makeRelative } from '../components/FilePickerMenu'
import { classifyDrop } from '../utils/dropClassify'

/* Fixture helpers — classifyDrop only touches items[].kind /
 * .webkitGetAsEntry() / .getAsFile() and dt.files, so plain objects cast to
 * the DOM types are a faithful stand-in for a real drop event's payload. */

function fileOf(name: string): File {
  return new File(['x'], name, { type: 'text/plain' })
}

interface ItemSpec {
  kind?: string
  entry?: { isDirectory: boolean } | null
  /** `false` drops webkitGetAsEntry from the item entirely (non-Chromium). */
  hasEntryApi?: boolean
  file?: File | null
}

function dt(items: ItemSpec[], files: File[] = []): DataTransfer {
  return {
    items: items.map(spec => ({
      kind: spec.kind ?? 'file',
      ...(spec.hasEntryApi === false ? {} : { webkitGetAsEntry: () => spec.entry ?? null }),
      getAsFile: () => (spec.file === undefined ? null : spec.file),
    })),
    files,
  } as unknown as DataTransfer
}

/** Install/remove the desktop shell's path bridge. */
function stubBridge(impl: ((f: File) => string) | null) {
  const w = window as { kirocrew?: { getPathForFile?: (f: File) => string } }
  if (impl) w.kirocrew = { getPathForFile: impl }
  else delete w.kirocrew
}

afterEach(() => stubBridge(null))

describe('classifyDrop', () => {
  it('routes regular files to the upload path', () => {
    const f = fileOf('a.txt')
    const out = classifyDrop(dt([{ entry: { isDirectory: false }, file: f }]))
    expect(out.files).toEqual([f])
    expect(out.dirPaths).toEqual([])
  })

  it('routes a directory to path insertion when the desktop shell resolves a path', () => {
    stubBridge(() => '/Users/me/Projects/demo')
    const out = classifyDrop(dt([{ entry: { isDirectory: true }, file: fileOf('demo') }]))
    expect(out.dirPaths).toEqual(['/Users/me/Projects/demo'])
    expect(out.files).toEqual([])
  })

  it('refuses a resolved folder whose path contains whitespace (untokenizable), not uploading it (#30416)', () => {
    // DIR_TOKEN_RE (shared with the @-picker) cannot carry whitespace: the
    // inserted text would look like a folder token but never parse into a
    // chip or serialize on send. We resolved a real path and know it is a
    // folder, so route it to refusedDirs — nothing uploaded, nothing inserted,
    // the caller shows the folder-refused notice rather than the misleading
    // generic upload-failed banner.
    stubBridge(() => '/Users/me/My Project')
    const f = fileOf('My Project')
    const out = classifyDrop(dt([{ entry: { isDirectory: true }, file: f }]))
    expect(out.refusedDirs).toEqual(['/Users/me/My Project'])
    expect(out.files).toEqual([])
    expect(out.dirPaths).toEqual([])
  })

  it('refuses a resolved folder whose path contains @ (untokenizable), not uploading it', () => {
    stubBridge(() => '/Users/alice@team/work')
    const f = fileOf('work')
    const out = classifyDrop(dt([{ entry: { isDirectory: true }, file: f }]))
    expect(out.refusedDirs).toEqual(['/Users/alice@team/work'])
    expect(out.files).toEqual([])
    expect(out.dirPaths).toEqual([])
  })

  it('refuses a filesystem root (POSIX `/`), not uploading it', () => {
    // parseDirTokens rejects slash-only bodies, so `@/` would be a dead token.
    stubBridge(() => '/')
    const f = fileOf('root')
    const out = classifyDrop(dt([{ entry: { isDirectory: true }, file: f }]))
    expect(out.refusedDirs).toEqual(['/'])
    expect(out.files).toEqual([])
    expect(out.dirPaths).toEqual([])
  })

  it('refuses a Windows drive root (`C:\\`), not uploading it', () => {
    stubBridge(() => 'C:\\')
    const f = fileOf('C')
    const out = classifyDrop(dt([{ entry: { isDirectory: true }, file: f }]))
    expect(out.refusedDirs).toEqual(['C:\\'])
    expect(out.files).toEqual([])
    expect(out.dirPaths).toEqual([])
  })

  it('falls back to the upload route for a directory with NO resolvable path (browser)', () => {
    // No bridge at all: the folder name alone is not a usable path, and
    // without a path we cannot tell a refused folder from a plain file, so the
    // deliberate decision is to keep today's upload behaviour (#743) — NOT to
    // refuse it like a resolved untokenizable path.
    const f = fileOf('demo')
    const out = classifyDrop(dt([{ entry: { isDirectory: true }, file: f }]))
    expect(out.files).toEqual([f])
    expect(out.dirPaths).toEqual([])
    expect(out.refusedDirs).toEqual([])
  })

  it('falls back to the upload route when the bridge returns an empty path', () => {
    stubBridge(() => '')
    const f = fileOf('demo')
    const out = classifyDrop(dt([{ entry: { isDirectory: true }, file: f }]))
    expect(out.files).toEqual([f])
    expect(out.dirPaths).toEqual([])
    expect(out.refusedDirs).toEqual([])
  })

  it('falls back to the upload route when the bridge throws', () => {
    stubBridge(() => { throw new Error('ipc gone') })
    const f = fileOf('demo')
    const out = classifyDrop(dt([{ entry: { isDirectory: true }, file: f }]))
    expect(out.files).toEqual([f])
    expect(out.dirPaths).toEqual([])
    expect(out.refusedDirs).toEqual([])
  })

  it('splits a mixed drop: files upload, folders insert paths', () => {
    stubBridge(() => '/abs/folder')
    const f = fileOf('a.txt')
    const out = classifyDrop(dt([
      { entry: { isDirectory: false }, file: f },
      { entry: { isDirectory: true }, file: fileOf('folder') },
    ]))
    expect(out.files).toEqual([f])
    expect(out.dirPaths).toEqual(['/abs/folder'])
    expect(out.refusedDirs).toEqual([])
  })

  it('splits a mixed drop three ways: file uploads, plain folder inserts, untokenizable folder is refused', () => {
    // pathForFile reads the folder NAME in these fixtures, so each item gets
    // the path its file carries — a plain folder, and one whose name has a
    // space (untokenizable).
    stubBridge(f => f.name)
    const file = fileOf('a.txt')
    const out = classifyDrop(dt([
      { entry: { isDirectory: false }, file },
      { entry: { isDirectory: true }, file: fileOf('/abs/ok') },
      { entry: { isDirectory: true }, file: fileOf('/abs/My Folder') },
    ]))
    expect(out.files).toEqual([file])
    expect(out.dirPaths).toEqual(['/abs/ok'])
    expect(out.refusedDirs).toEqual(['/abs/My Folder'])
  })

  it('skips non-file items (dragged text) without touching the file routes', () => {
    const f = fileOf('a.txt')
    const out = classifyDrop(dt([
      { kind: 'string', file: null },
      { entry: { isDirectory: false }, file: f },
    ]))
    expect(out.files).toEqual([f])
    expect(out.dirPaths).toEqual([])
  })

  it('treats an item without the entry API as a plain file (non-Chromium)', () => {
    const f = fileOf('a.txt')
    const out = classifyDrop(dt([{ hasEntryApi: false, file: f }]))
    expect(out.files).toEqual([f])
    expect(out.dirPaths).toEqual([])
  })

  it('treats a null entry (non-filesystem drag source) as a plain file', () => {
    const f = fileOf('a.txt')
    const out = classifyDrop(dt([{ entry: null, file: f }]))
    expect(out.files).toEqual([f])
  })

  it('skips a file item whose getAsFile() returns null', () => {
    const out = classifyDrop(dt([{ entry: { isDirectory: false }, file: null }]))
    expect(out.files).toEqual([])
    expect(out.dirPaths).toEqual([])
  })

  it('falls back to dataTransfer.files when there are no file-kind items', () => {
    const f = fileOf('a.txt')
    const out = classifyDrop(dt([{ kind: 'string', file: null }], [f]))
    expect(out.files).toEqual([f])
    expect(out.dirPaths).toEqual([])
  })

  it('falls back to dataTransfer.files when items is empty', () => {
    const f = fileOf('a.txt')
    const out = classifyDrop(dt([], [f]))
    expect(out.files).toEqual([f])
  })

  it('judges a folder by the text inserted for it, so a project path with a space still inserts', () => {
    // A Windows profile such as `Jane Doe` puts a space in every absolute path; the
    // token the chat page inserts is the project-relative `src`.
    stubBridge(() => 'C:\\Users\\Jane Doe\\proj\\src')
    const toToken = (p: string) => makeRelative(p, 'C:\\Users\\Jane Doe\\proj')
    const out = classifyDrop(dt([{ entry: { isDirectory: true }, file: fileOf('src') }]), toToken)
    expect(out.dirPaths).toEqual(['C:\\Users\\Jane Doe\\proj\\src'])
    expect(out.refusedDirs).toEqual([])
  })

  it('still refuses a folder outside the project whose inserted absolute path has a space', () => {
    stubBridge(() => 'C:\\Users\\Jane Doe\\other')
    const toToken = (p: string) => makeRelative(p, 'C:\\Users\\Jane Doe\\proj')
    const out = classifyDrop(dt([{ entry: { isDirectory: true }, file: fileOf('other') }]), toToken)
    expect(out.refusedDirs).toEqual(['C:\\Users\\Jane Doe\\other'])
    expect(out.dirPaths).toEqual([])
  })

  it('still refuses a dropped filesystem root that is also the project root', () => {
    stubBridge(() => 'D:\\')
    const toToken = (p: string) => makeRelative(p, 'D:\\')
    const out = classifyDrop(dt([{ entry: { isDirectory: true }, file: fileOf('D:') }]), toToken)
    expect(out.refusedDirs).toEqual(['D:\\'])
    expect(out.dirPaths).toEqual([])
  })

  it('still refuses a folder inside the project whose relative part has a space', () => {
    stubBridge(() => '/home/me/proj/My Docs')
    const toToken = (p: string) => makeRelative(p, '/home/me/proj')
    const out = classifyDrop(dt([{ entry: { isDirectory: true }, file: fileOf('My Docs') }]), toToken)
    expect(out.refusedDirs).toEqual(['/home/me/proj/My Docs'])
    expect(out.dirPaths).toEqual([])
  })
})
