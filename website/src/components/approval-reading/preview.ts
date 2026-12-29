/**
 * Looking at a file the command names. Only the dashboard's own routes are asked,
 * and only when the preview is opened: nothing loads with the card, and each open
 * reads again.
 */
import { createContext } from 'react'
import { api } from '../../api/client'
import { fetchFileRead } from '../../utils/fileReadQuery'
import { chatSlotParam, fileDownloadUrl, fileReadUrl } from '../../utils/fileReadUrl'

/** What the card's host offers for a path. With none, a path is plain text. */
export interface PreviewHost {
  slot: string
  onFileOpen: (path: string) => void
  onFolderOpen?: (path: string) => void
}

export const PreviewHostCtx = createContext<PreviewHost | null>(null)

export const PREVIEW_LINES = 10
export const PREVIEW_NAMES = 10

export type Preview =
  | { type: 'file'; size?: number; lines: string[] }
  | { type: 'image'; size?: number; src: string }
  | { type: 'binary'; size?: number }
  | { type: 'dir'; names: string[]; total: number; more: boolean }
  | { type: 'missing' }
  | { type: 'refused' }

const IMAGE = /\.(png|jpe?g|gif|webp|svg|bmp|ico|avif)$/i

/** The whole file's size, where a read's body is not the file (binary, cut, redacted). */
async function sizeOf(path: string, signal?: AbortSignal): Promise<number | undefined> {
  const res = await fetch(fileDownloadUrl(path), { method: 'HEAD', signal })
  const header = res.ok ? res.headers.get('X-File-Size') : null
  return header === null ? undefined : Number(header)
}

export async function loadPreview(path: string, slot: string, signal?: AbortSignal): Promise<Preview> {
  // Asked first, with the chat: it says file, folder or neither, and refuses a
  // chat that runs on another machine before anything here is listed or shown.
  const head = await fetch(fileReadUrl(path, slot), { method: 'HEAD', signal })
  const kind = head.headers.get('X-Path-Kind')
  if (head.status === 404 && kind === 'missing') return { type: 'missing' }
  if (head.status === 404 && kind === 'dir') {
    // Any failure to list is a refusal to preview, not an error card.
    const body = await api.peekDir(path, signal).catch(() => null)
    if (!body) return { type: 'refused' }
    const names = [...body.dirs.map(d => `${d.name}/`), ...body.files.map(f => f.name)]
    return { type: 'dir', names: names.slice(0, PREVIEW_NAMES), total: names.length, more: !!body.truncated }
  }
  if (!head.ok) return { type: 'refused' }
  if (IMAGE.test(path)) {
    return { type: 'image', size: await sizeOf(path, signal), src: `/api/file-raw?path=${encodeURIComponent(path)}${chatSlotParam(slot)}` }
  }
  const read = await fetchFileRead(path, signal, slot)
  if (!read.ok) return { type: 'refused' }
  if (read.binary) return { type: 'binary', size: await sizeOf(path, signal) }
  const whole = !read.truncated && !read.redacted && !read.lossy
  const size = whole ? new TextEncoder().encode(read.text).length : await sizeOf(path, signal)
  const lines = read.text.split('\n')
  if (lines[lines.length - 1] === '') lines.pop()
  return { type: 'file', size, lines: lines.slice(0, PREVIEW_LINES) }
}

export const previewQuery = (path: string, slot: string) => ({
  queryKey: ['approval-preview', slot, path],
  queryFn: ({ signal }: { signal?: AbortSignal }) => loadPreview(path, slot, signal),
  staleTime: 0,
  gcTime: 0,
  retry: false,
})
