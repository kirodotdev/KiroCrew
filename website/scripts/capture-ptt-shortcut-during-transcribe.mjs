/**
 * Screenshots of the chat composer when a push-to-talk shortcut (right Option,
 * then Left Arrow before the cutoff) is pressed while an earlier dictation is
 * still being transcribed (#53821, part 3).
 *
 * Drives the ISOLATED capture entry
 * (website/capture/ptt-shortcut-during-transcribe.html), which mounts the REAL
 * ChatInput and voice hooks against a fake speech socket that holds its final
 * transcript until this script asks for it. The microphone is Chromium's fake
 * device. Every request to a host other than 127.0.0.1 is aborted and counted.
 *
 * Steps per theme: hold right Option past the cutoff to dictate, release it so
 * the dictation is transcribing, press right Option then Left Arrow, then let
 * the socket deliver the final transcript.
 *
 * The run ASSERTS before writing a frame. Both need the first dictation to
 * have streamed its partial and sent `stop`, and zero off-host requests.
 * `--expect before` needs the page to have closed that socket and the final
 * text missing from the composer; `--expect after` needs the socket left open
 * and the final text in the composer.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6813 --strictPort   # in another shell
 *   node scripts/capture-ptt-shortcut-during-transcribe.mjs http://127.0.0.1:6813 \
 *        ../temp-screenshots/ptt-during-transcribe [--expect after|before]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6813'
const OUT = process.argv[3] || '../temp-screenshots/ptt-during-transcribe'
const expectArg = process.argv.indexOf('--expect')
const EXPECT = expectArg > -1 ? process.argv[expectArg + 1] : 'after'
if (!['after', 'before'].includes(EXPECT)) {
  throw new Error(`--expect must be after|before, got ${EXPECT}`)
}
mkdirSync(OUT, { recursive: true })

const PARTIAL = 'Please list the newest'
const FINAL = 'Please list the newest files.'
const TEXTAREA = '[data-capture-root] textarea'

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
    const offHost = []
    await ctx.route('**/*', route => {
      const host = new URL(route.request().url()).hostname
      if (host === '127.0.0.1') return route.continue()
      offHost.push(route.request().url())
      return route.abort()
    })
    const page = await ctx.newPage()
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    const fail = async why => {
      console.error(`  FAIL ${theme}: ${why}` + (errors.length ? ` (${errors[0]})` : ''))
      failed += 1
      await ctx.close()
    }
    await page.goto(`${BASE}/capture/ptt-shortcut-during-transcribe.html?theme=${theme}`, {
      waitUntil: 'networkidle',
    })
    try {
      await page.waitForSelector(TEXTAREA, { timeout: 15000 })
    } catch {
      await fail('the composer never rendered')
      continue
    }
    // Let the STT config query settle so the key is armed.
    await page.waitForTimeout(500)
    await page.focus(TEXTAREA)

    const key = (type, code, keyName, altKey) => page.evaluate(
      ([t, c, k, a]) => {
        const target = document.activeElement || document
        target.dispatchEvent(new KeyboardEvent(t, { code: c, key: k, altKey: a, bubbles: true, cancelable: true }))
      },
      [type, code, keyName, altKey],
    )
    const state = () => page.evaluate(sel => ({
      sockets: window.__pttCapture.sockets,
      stopFrames: window.__pttCapture.stopFrames,
      clientClosed: window.__pttCapture.clientClosed,
      value: document.querySelector(sel)?.value ?? null,
    }), TEXTAREA)

    // 1. Dictate: hold right Option past the 500 ms cutoff, then release.
    await key('keydown', 'AltRight', 'Alt', true)
    await page.waitForTimeout(900)
    await key('keyup', 'AltRight', 'Alt', false)
    // The worklet flush takes up to 500 ms before `stop` is sent.
    await page.waitForTimeout(900)
    const transcribing = await state()
    if (!(transcribing.sockets === 1 && transcribing.stopFrames === 1 && transcribing.clientClosed === 0 && transcribing.value === PARTIAL)) {
      await fail(`the first dictation is not transcribing: ${JSON.stringify(transcribing)}`)
      continue
    }

    // 2. The shortcut: right Option down, a word jump before the cutoff, both up.
    await key('keydown', 'AltRight', 'Alt', true)
    await page.waitForTimeout(250)
    await key('keydown', 'ArrowLeft', 'ArrowLeft', true)
    await key('keyup', 'ArrowLeft', 'ArrowLeft', true)
    await key('keyup', 'AltRight', 'Alt', false)
    await page.waitForTimeout(400)

    // 3. The backend finishes the earlier transcription.
    await page.evaluate(() => window.__pttCapture.finish())
    await page.waitForTimeout(800)

    const shape = { ...(await state()), offHost: offHost.length }
    const ok = shape.offHost === 0 && (EXPECT === 'before'
      ? shape.clientClosed >= 1 && !(shape.value || '').includes(FINAL)
      : shape.clientClosed === 0 && shape.value === FINAL)
    if (!ok) {
      await fail(`--expect ${EXPECT} but saw ${JSON.stringify(shape)}` + (offHost.length ? ` off-host: ${offHost[0]}` : ''))
      continue
    }

    const target = await page.$('[data-capture-root]')
    await target.screenshot({ path: `${OUT}/${EXPECT}-${theme}.png` })
    console.log(`  ${theme}/${EXPECT} -> transcribing ${JSON.stringify(transcribing)} final ${JSON.stringify(shape)}`)
    await ctx.close()
  }
  await browser.close()
  if (failed) {
    console.error(`${failed} frame(s) failed`)
    process.exit(1)
  }
}

run()
