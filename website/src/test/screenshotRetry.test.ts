import { describe, it, expect, vi } from 'vitest'
import { screenshotRetryingCaptureFailure } from '../../scripts/lib/screenshot-retry.mjs'

/**
 * `scripts/lib/screenshot-retry.mjs` — the screenshot call of the CI-run
 * MCP-App message rows harness. A capture Chromium could not take is taken
 * once more; every other failure still fails the harness.
 */

const CAPTURE_FAILED = new Error(
  'page.screenshot: Protocol error (Page.captureScreenshot): Unable to capture screenshot\n'
  + 'Call log:\n  - taking page screenshot\n  - waiting for fonts to load...\n  - fonts loaded',
)

const fakePage = (...answers: Array<Error | string>) => {
  const screenshot = vi.fn()
  for (const answer of answers) {
    if (answer instanceof Error) screenshot.mockRejectedValueOnce(answer)
    else screenshot.mockResolvedValueOnce(answer)
  }
  return { screenshot }
}

const OPTS = { path: 'out/01-dispatched-turn-light.png', fullPage: false }

describe('screenshotRetryingCaptureFailure', () => {
  it('takes the shot once more after Chromium could not capture it', async () => {
    const page = fakePage(CAPTURE_FAILED, 'png')
    await expect(screenshotRetryingCaptureFailure(page, OPTS)).resolves.toBe('png')
    expect(page.screenshot.mock.calls).toEqual([[OPTS], [OPTS]])
  })

  it('throws a second capture failure instead of trying again', async () => {
    const page = fakePage(CAPTURE_FAILED, CAPTURE_FAILED)
    await expect(screenshotRetryingCaptureFailure(page, OPTS)).rejects.toBe(CAPTURE_FAILED)
    expect(page.screenshot).toHaveBeenCalledTimes(2)
  })

  it('throws any other screenshot error at once', async () => {
    const closed = new Error('page.screenshot: Target page, context or browser has been closed')
    const page = fakePage(closed)
    await expect(screenshotRetryingCaptureFailure(page, OPTS)).rejects.toBe(closed)
    expect(page.screenshot).toHaveBeenCalledTimes(1)
  })
})
