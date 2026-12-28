import { describe, it, expect, vi } from 'vitest'
import { uploadComposerFiles } from '../utils/composerUpload'
import { i18nT } from '../i18n/t'

/** A file the browser lists but cannot open, as Android reports one shared
 *  from another profile: every read of its bytes rejects. */
function unreadableFile(name: string): File {
  const file = new File(['x'], name, { type: 'image/jpeg' })
  const fail = () => Promise.reject(new DOMException('The requested file could not be read.', 'NotReadableError'))
  Object.defineProperty(file, 'slice', { value: () => ({ arrayBuffer: fail }) })
  Object.defineProperty(file, 'arrayBuffer', { value: fail })
  return file
}

const ok = (paths: string[]) => new Response(JSON.stringify({ paths }), { status: 200 })

describe('uploadComposerFiles with a file the browser cannot read', () => {
  it('returns an error naming the file and posts nothing', async () => {
    const post = vi.fn()
    const res = await uploadComposerFiles([new File(['a'], 'notes.md'), unreadableFile('IMG_0042.jpg')], post)
    expect(post).not.toHaveBeenCalled()
    expect(res).toEqual({
      paths: [],
      error: i18nT('utils.composerUpload.unreadable', { name: 'IMG_0042.jpg' }),
      resized: [],
      resizedByPath: {},
    })
  })

  it('still posts an empty file', async () => {
    const post = vi.fn(async () => ok(['/u/empty.txt']))
    const res = await uploadComposerFiles([new File([], 'empty.txt', { type: 'text/plain' })], post)
    expect(post).toHaveBeenCalledTimes(1)
    expect(res.error).toBeUndefined()
    expect(res.paths).toEqual(['/u/empty.txt'])
  })

  it('ends with an AbortError when Cancel lands while the read runs', async () => {
    const file = new File(['x'], 'slow.txt')
    Object.defineProperty(file, 'slice', { value: () => ({ arrayBuffer: () => new Promise(() => {}) }) })
    const controller = new AbortController()
    const post = vi.fn()
    const upload = uploadComposerFiles([file], post, controller.signal)
    controller.abort()
    await expect(upload).rejects.toMatchObject({ name: 'AbortError' })
    expect(post).not.toHaveBeenCalled()
  })
})
