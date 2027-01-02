import { expect, type Page, type Response } from '@playwright/test'

/**
 * Settle the phone top bar before a tap on its left group (the sessions toggle,
 * the chat title). Await it together with the navigation:
 * `await Promise.all([phoneTopBarSettled(page), page.goto('/chat')])`. It arms
 * both response waits before its first await, so they exist before the page loads.
 *
 * The crew switcher (components/TeamCrewsGroup.tsx) mounts at the bar's left end
 * and moves the sessions toggle right, so a tap aimed before that lands on its
 * Local dashboard chip instead. The instances read can mount it from the core
 * bundle. The Team Crews read can mount it through a lazy chunk
 * (shell/topbar/shellHeader.tsx) that can arrive after the read, so this also
 * waits for the switcher whenever that answer mounts it. The offline E2E gateway
 * cannot reach the relay and answers that read 502, which does.
 */
export async function phoneTopBarSettled(page: Page): Promise<void> {
  // 20 s: a cold load, then one control-plane call the gateway bounds at 15 s.
  const read = (path: string) => page.waitForResponse(r =>
    r.request().method() === 'GET' && new URL(r.url()).pathname === path, { timeout: 20000 })
  const [instances, crews] = await Promise.all([read('/api/instances'), read('/api/relay-viewer/crews')])
  await Promise.all([instances.finished(), crews.finished()])
  if (await teamCrewsGroupShows(instances, crews)) {
    await expect(page.getByRole('group', { name: 'Remote crews' })).toBeVisible({ timeout: 15000 })
  }
}

type ResponseBody = {
  code?: unknown
  crews?: unknown
  offDomain?: unknown
  account?: { accountType?: unknown; startUrl?: unknown } | null
}

/** Whether the Team Crews answer mounts the switcher. This mirrors `showGroup` in
 *  components/TeamCrewsGroup.tsx and the failed and hidden rules in
 *  hooks/useRelayViewerCrews.ts, so a change there must change this. */
async function teamCrewsGroupShows(instances: Response, crews: Response): Promise<boolean> {
  const status = crews.status()
  if (status >= 500 || status === 429) return true

  if (status >= 400) {
    if (status === 404) return false
    const body = await crews.json().catch(() => null) as ResponseBody | null
    return body?.code === 'NOT_SET_UP'
  }

  // A 2xx body the app cannot parse fails its read, and a failed read mounts it.
  let body: ResponseBody | null
  try { body = await crews.json() as ResponseBody | null } catch { return true }
  if (Array.isArray(body?.crews) && body.crews.length > 0) return true
  if (typeof body?.offDomain === 'number' && body.offDomain > 0) return true

  // An account mounts it while the bar can name it (components/kasProviderLabel.ts)
  // and the instances feature is on (utils/instancesDisabled.ts).
  const account = body?.account
  if (!account) return false
  const hasAccountType = typeof account.accountType === 'string' && account.accountType.trim() !== ''
  let hasStartUrlHost = false
  if (typeof account.startUrl === 'string') {
    try { hasStartUrlHost = new URL(account.startUrl).host !== '' } catch { /* no account label */ }
  }
  if (!hasAccountType && !hasStartUrlHost) return false

  if (instances.status() !== 403) return true
  const instancesBody = await instances.json().catch(() => null) as ResponseBody | null
  return instancesBody?.code !== 'instances_disabled'
}
