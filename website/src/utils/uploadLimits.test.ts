import { onlineManager, QueryClient } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import { loadUploadLimits, oversizeHint, oversizeRefusal, type ServedUploadLimits } from './uploadLimits'

const MB = 1024 * 1024
const served: ServedUploadLimits = { upload_max_mb: 100, video_upload_max_mb: 512, upload_anyway_max_mb: 512, video_upload_anyway_max_mb: 4096 }

function file(name: string, bytes: number): File {
  const f = new File(['x'], name)
  Object.defineProperty(f, 'size', { value: bytes })
  return f
}

afterEach(() => { vi.restoreAllMocks() })

describe('oversizeRefusal', () => {
  it('passes a set where every file fits its own limit', () => {
    expect(oversizeRefusal([file('a.png', 100 * MB), file('b.mp4', 512 * MB)], served)).toBeNull()
  })

  it('holds a video to the video limit and anything else to the document limit', () => {
    expect(oversizeRefusal([file('clip.mov', 300 * MB)], served)).toBeNull()
    expect(oversizeRefusal([file('notes.zip', 300 * MB)], served)).toEqual({ name: 'notes.zip', maxMb: 100, pastCeiling: false, anyway: true })
  })

  it('refuses the reported 512.02 MB recording against 512 MB, not the 100 MB document limit', () => {
    expect(oversizeRefusal([file('rec.mp4', 536_892_409)], served)).toEqual({ name: 'rec.mp4', maxMb: 512, pastCeiling: false, anyway: true })
  })

  it('names the first file over its limit, and offers Upload anyway only when every one fits its ceiling', () => {
    expect(oversizeRefusal([file('ok.png', MB), file('a.zip', 130 * MB), file('b.mp4', 600 * MB)], served))
      .toEqual({ name: 'a.zip', maxMb: 100, pastCeiling: false, anyway: true })
    // No button can send this set, so the hint names the file that stops it, and the ceiling.
    expect(oversizeRefusal([file('a.zip', 130 * MB), file('huge.zip', 513 * MB)], served))
      .toEqual({ name: 'huge.zip', maxMb: 512, pastCeiling: true, anyway: false })
    expect(oversizeRefusal([file('long.mp4', 4097 * MB)], served))
      .toEqual({ name: 'long.mp4', maxMb: 4096, pastCeiling: true, anyway: false })
  })

  it('words the hint as one sentence naming the file and the figure that applies', () => {
    expect(oversizeHint({ name: 'notes.zip', maxMb: 100, pastCeiling: false, anyway: true }))
      .toBe('notes.zip is larger than the 100 MB upload limit.')
    expect(oversizeHint({ name: 'huge.zip', maxMb: 512, pastCeiling: true, anyway: false }))
      .toBe('huge.zip is larger than 512 MB, the most that can be uploaded here.')
  })

  it('holds a video to the document limit when asked to, as the Files panel does', () => {
    expect(oversizeRefusal([file('clip.mov', 300 * MB)], served, { video: false })).toEqual({ name: 'clip.mov', maxMb: 100, pastCeiling: false, anyway: true })
  })

  it('checks nothing against a limit the gateway did not serve, and offers no Upload anyway without a ceiling', () => {
    expect(oversizeRefusal([file('a.mp4', 900 * MB)], { upload_max_mb: 100 })).toBeNull()
    expect(oversizeRefusal([file('a.zip', 900 * MB)], undefined)).toBeNull()
    expect(oversizeRefusal([file('a.zip', 150 * MB)], { upload_max_mb: 100 })).toEqual({ name: 'a.zip', maxMb: 100, pastCeiling: false, anyway: false })
  })
})

describe('loadUploadLimits', () => {
  it('waits for a config read that has not answered yet', async () => {
    let answer: (v: unknown) => void = () => {}
    vi.spyOn(api, 'dashboardConfig').mockReturnValue(new Promise(r => { answer = r }) as never)
    const pending = loadUploadLimits(new QueryClient())
    answer(served)
    await expect(pending).resolves.toEqual(served)
  })

  it('answers undefined when the config cannot be read, or does not answer in time', async () => {
    vi.spyOn(api, 'dashboardConfig').mockRejectedValueOnce(new Error('HTTP 502'))
    await expect(loadUploadLimits(new QueryClient())).resolves.toBeUndefined()
    vi.spyOn(api, 'dashboardConfig').mockReturnValue(new Promise(() => {}) as never)
    await expect(loadUploadLimits(new QueryClient(), 10)).resolves.toBeUndefined()
  })

  it('answers stale cached limits when the refresh fails', async () => {
    const qc = new QueryClient()
    qc.setQueryData(['dashboardConfig'], served, { updatedAt: 1 })
    vi.spyOn(api, 'dashboardConfig').mockRejectedValueOnce(new Error('HTTP 502'))
    await expect(loadUploadLimits(qc)).resolves.toEqual(served)
  })

  it('answers stale cached limits when the refresh times out', async () => {
    const qc = new QueryClient()
    qc.setQueryData(['dashboardConfig'], served, { updatedAt: 1 })
    vi.spyOn(api, 'dashboardConfig').mockReturnValue(new Promise(() => {}) as never)
    await expect(loadUploadLimits(qc, 10)).resolves.toEqual(served)
  })

  it('uses cached limits without a request', async () => {
    const spy = vi.spyOn(api, 'dashboardConfig')
    const qc = new QueryClient()
    qc.setQueryData(['dashboardConfig'], served)
    await expect(loadUploadLimits(qc)).resolves.toEqual(served)
    expect(spy).not.toHaveBeenCalled()
  })

  it('does not wait for a read the offline browser has paused', async () => {
    const spy = vi.spyOn(api, 'dashboardConfig').mockResolvedValue(served as never)
    onlineManager.setOnline(false)
    try {
      await expect(loadUploadLimits(new QueryClient(), 60_000)).resolves.toBeUndefined()
      const qc = new QueryClient()
      qc.setQueryData(['dashboardConfig'], served, { updatedAt: 1 })
      await expect(loadUploadLimits(qc, 60_000)).resolves.toEqual(served)
      expect(spy).not.toHaveBeenCalled()
    } finally {
      onlineManager.setOnline(true)
    }
  })
})
