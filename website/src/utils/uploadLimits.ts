import { onlineManager, type QueryClient } from '@tanstack/react-query'

import { fetchDashboardConfig } from '../api/dashboardConfigQuery'
import { i18nT } from '../i18n/t'
import { servedUploadMb, VIDEO_EXT } from './fileTokens'

/** The upload limits `GET /api/dashboard/config` serves, in MB. A chat video
 *  (`VIDEO_EXT`) is held to `video_upload_max_mb`, any other file to
 *  `upload_max_mb`. Each `_anyway_` figure is the most an "Upload anyway"
 *  accepts for that kind of file. */
export interface ServedUploadLimits {
  upload_max_mb?: number
  video_upload_max_mb?: number
  upload_anyway_max_mb?: number
  video_upload_anyway_max_mb?: number
}

/** A file set refused before upload because a file is over its limit. */
export interface OversizeRefusal {
  /** The file the hint names: the first one too large even for "Upload anyway",
   *  or else the first one over its limit. */
  name: string
  /** The figure the hint names, in MB: that file's "Upload anyway" ceiling
   *  when `pastCeiling`, its configured limit otherwise. */
  maxMb: number
  /** The named file is past the most "Upload anyway" accepts. */
  pastCeiling: boolean
  /** Whether "Upload anyway" can send the set: every file over its limit is
   *  within the most an "Upload anyway" accepts for it. */
  anyway: boolean
}

const MB = 1024 * 1024

/**
 * The size check every composer runs before sending anything: which file of
 * `files` is over its limit, and whether "Upload anyway" can send them all.
 * Null when every file fits, including a file whose limit the gateway has not
 * served: then there is nothing to check against and the server's own 413 is
 * the only check.
 *
 * `video` false holds every file, video included, to `upload_max_mb`, as the
 * Files panel's upload does.
 */
export function oversizeRefusal(files: File[], limits: ServedUploadLimits | undefined, { video = true }: { video?: boolean } = {}): OversizeRefusal | null {
  const isVideo = (f: File) => video && VIDEO_EXT.test(f.name)
  const limitOf = (f: File) => servedUploadMb(isVideo(f) ? limits?.video_upload_max_mb : limits?.upload_max_mb)
  const anywayOf = (f: File) => servedUploadMb(isVideo(f) ? limits?.video_upload_anyway_max_mb : limits?.upload_anyway_max_mb)
  const over = files.filter(f => {
    const max = limitOf(f)
    return max !== null && f.size > max * MB
  })
  if (!over.length) return null
  const tooBig = over.find(f => {
    const ceiling = anywayOf(f)
    return ceiling === null || f.size > ceiling * MB
  })
  if (!tooBig) return { name: over[0].name, maxMb: limitOf(over[0]) as number, pastCeiling: false, anyway: true }
  // No button can send this set, so the hint names the file that stops it.
  const ceiling = anywayOf(tooBig)
  return ceiling === null
    ? { name: tooBig.name, maxMb: limitOf(tooBig) as number, pastCeiling: false, anyway: false }
    : { name: tooBig.name, maxMb: ceiling, pastCeiling: true, anyway: false }
}

/** The hint for a refused set: the file and its limit, or, for a file too large
 *  even for "Upload anyway", the most that can be uploaded. */
export function oversizeHint(refusal: OversizeRefusal): string {
  const values = { name: refusal.name, max: refusal.maxMb }
  return refusal.pastCeiling
    ? i18nT('pages.chatPage.file_over_upload_ceiling', values)
    : i18nT('pages.chatPage.file_over_upload_limit', values)
}

/**
 * The served limits, waiting for the dashboard config when it has not answered
 * yet, so a file picked or dropped right after a page load is still checked
 * before it is sent. Cached figures are used without a request. If a stale
 * cache refresh fails or times out, the last cached figures are used. Undefined
 * only when the config cannot be read and no figures were ever cached: the
 * server's own check is then the only one.
 */
export async function loadUploadLimits(queryClient: QueryClient, timeoutMs = LIMITS_WAIT_MS): Promise<ServedUploadLimits | undefined> {
  // Offline, the read is paused until the browser is back, so waiting for it
  // would only hold every upload for the whole timeout.
  if (!onlineManager.isOnline()) return queryClient.getQueryData<ServedUploadLimits>(['dashboardConfig'])
  let timer: ReturnType<typeof setTimeout> | undefined
  try {
    return await Promise.race([
      queryClient.fetchQuery<ServedUploadLimits>({ queryKey: ['dashboardConfig'], queryFn: fetchDashboardConfig, staleTime: 30_000, retry: false }),
      // A config read that never answers must not hold the upload forever.
      new Promise<ServedUploadLimits | undefined>(resolve => {
        timer = setTimeout(() => resolve(queryClient.getQueryData<ServedUploadLimits>(['dashboardConfig'])), timeoutMs)
      }),
    ])
  } catch {
    return queryClient.getQueryData<ServedUploadLimits>(['dashboardConfig'])
  } finally {
    clearTimeout(timer)
  }
}

/** How long an upload waits for the limits before the server checks it alone. */
const LIMITS_WAIT_MS = 5_000
