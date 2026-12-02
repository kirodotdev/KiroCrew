/**
 * `page.screenshot`, taken once more when Chromium answers the capture with
 * `Unable to capture screenshot`.
 *
 * That answer comes from the browser's capture, not from the page: it has
 * turned up after every check of the frame had passed, while the same step
 * passed on other heads in the same hour. Any other error, or the same one a
 * second time, still throws, so a page that cannot be photographed stays red.
 */
const CAPTURE_FAILED = 'Protocol error (Page.captureScreenshot): Unable to capture screenshot'

export async function screenshotRetryingCaptureFailure(page, opts) {
  try {
    return await page.screenshot(opts)
  } catch (err) {
    if (!String(err?.message).includes(CAPTURE_FAILED)) throw err
    console.log('screenshot: Chromium could not capture the frame; taking it once more')
    return await page.screenshot(opts)
  }
}
