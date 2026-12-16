/**
 * Screenshots of the chat composer after Option+Left Arrow on the default
 * push-to-talk key (bare right Option), with the local speech model missing
 * (#53821).
 *
 * Drives the ISOLATED capture entry (website/capture/ptt-shortcut-speech-error.html),
 * which mounts the REAL ChatInput and voice hooks against a speech socket that
 * answers `stt_model_missing`. The microphone is Chromium's fake device.
 *
 * The run ASSERTS before writing a frame. Both need the key to have opened a
 * speech socket, so the frame shows the path the report took. `--expect before`
 * needs the "not ready" error and a stopped-dictation sound; `--expect after`
 * needs neither.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6812 --strictPort   # in another shell
 *   node scripts/capture-ptt-shortcut-speech-error.mjs http://127.0.0.1:6812 \
 *        ../temp-screenshots/ptt-shortcut [--expect after|before]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6812'
const OUT = process.argv[3] || '../temp-screenshots/ptt-shortcut'
const expectArg = process.argv.indexOf('--expect')
const EXPECT = expectArg > -1 ? process.argv[expectArg + 1] : 'after'
if (!['after', 'before'].includes(EXPECT)) {
  throw new Error(`--expect must be after|before, got ${EXPECT}`)
}
mkdirSync(OUT, { recursive: true })

const ERROR_TEXT = 'speech model is not ready'

const run = async () => {
  const browser = await chromium.launch({
    ...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE
      ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE }
      : {}),
    args: [
      '--use-fake-device-for-media-stream',
      '--use-fake-ui-for-media-stream',
      '--autoplay-policy=no-user-gesture-required',
    ],
  })
  let failed = 0
  for (const theme of ['dark', 'light']) {
    const ctx = await browser.newContext({
      viewport: { width: 1100, height: 600 },
      deviceScaleFactor: 2,
      colorScheme: theme,
      permissions: ['microphone'],
    })
    const page = await ctx.newPage()
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    await page.goto(`${BASE}/capture/ptt-shortcut-speech-error.html?theme=${theme}`, {
      waitUntil: 'networkidle',
    })
    try {
      await page.waitForSelector('[data-capture-root] textarea', { timeout: 15000 })
    } catch {
      console.error(`  FAIL ${theme}: the composer never rendered` + (errors.length ? ` (${errors[0]})` : ''))
      failed += 1
      await ctx.close()
      continue
    }
    // Let the STT config query settle so the key is armed.
    await page.waitForTimeout(500)
    await page.focus('[data-capture-root] textarea')

    // Option down, a word jump before the 500 ms cutoff, then both keys up.
    const key = (type, code, key, altKey) => page.evaluate(
      ([t, c, k, a]) => {
        const target = document.activeElement || document
        target.dispatchEvent(new KeyboardEvent(t, { code: c, key: k, altKey: a, bubbles: true, cancelable: true }))
      },
      [type, code, key, altKey],
    )
    await key('keydown', 'AltRight', 'Alt', true)
    await page.waitForTimeout(250)
    await key('keydown', 'ArrowLeft', 'ArrowLeft', true)
    await key('keyup', 'ArrowLeft', 'ArrowLeft', true)
    await key('keyup', 'AltRight', 'Alt', false)
    await page.waitForTimeout(1200)

    const shape = await page.evaluate(text => ({
      ...window.__pttCapture,
      error: document.querySelector('[data-capture-root]')?.textContent?.includes(text) ?? false,
    }), ERROR_TEXT)
    const ok = shape.sockets >= 1 && (EXPECT === 'before'
      ? shape.error && shape.sounds >= 1
      : !shape.error && shape.sounds === 0)
    if (!ok) {
      console.error(`  FAIL ${theme}: --expect ${EXPECT} but saw ${JSON.stringify(shape)}` + (errors.length ? ` (${errors[0]})` : ''))
      failed += 1
      await ctx.close()
      continue
    }

    const target = await page.$('[data-capture-root]')
    await target.screenshot({ path: `${OUT}/${EXPECT}-${theme}.png` })
    console.log(`  ${theme}/${EXPECT} -> ${JSON.stringify(shape)}`)
    await ctx.close()
  }
  await browser.close()
  if (failed) {
    console.error(`${failed} frame(s) failed`)
    process.exit(1)
  }
}

run()
