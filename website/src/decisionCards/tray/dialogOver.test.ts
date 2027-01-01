import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { afterEach, describe, expect, it } from 'vitest'
import { watchDialogs } from './dialogOver'

describe('a dialog in the shell', () => {
  afterEach(() => { document.body.replaceChildren() })
  /** The observer tells what changed in a microtask. */
  const told = async () => { for (let i = 0; i < 3; i++) await Promise.resolve() }

  it('is told to the tray while it is there, however it comes and goes', async () => {
    const shell = document.createElement('div'), page = document.createElement('main'), dialog = document.createElement('div')
    shell.append(page)
    document.body.append(shell)
    const stop = watchDialogs(shell), over = () => shell.hasAttribute('data-dialog-over')
    expect(over()).toBe(false)
    dialog.setAttribute('aria-modal', 'true')
    page.append(dialog)
    await told()
    expect(over()).toBe(true)
    dialog.removeAttribute('aria-modal')
    await told()
    expect(over()).toBe(false)
    dialog.setAttribute('aria-modal', 'true')
    await told()
    stop()
    expect(over()).toBe(false)
    // One that stands there already when the tray comes.
    watchDialogs(shell)()
    const again = watchDialogs(shell)
    expect(over()).toBe(true)
    again()
  })

  it('is asked for by no rule on the shell, which would have the whole page styled again for every node that comes', () => {
    const css = readFileSync(join(__dirname, 'tray.css'), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '')
    expect(css).toContain('[data-dialog-over] [data-tray-floats]')
    expect(css).not.toContain(':has(')
  })
})
