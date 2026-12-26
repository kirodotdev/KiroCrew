import { describe, expect, it, vi } from 'vitest'
import { openOffOriginLink } from './paneLinkOpen'

// The test document is served on http://localhost:6776 (vite.config.ts).
const OFF_ORIGIN = 'https://example.com/x'

/** A click on a fresh link, handed to the listener as the document would. */
function click(attrs: Record<string, string>, init: MouseEventInit = {}, taken = false, parent?: Element) {
  const link = document.createElement('a')
  for (const [k, v] of Object.entries(attrs)) link.setAttribute(k, v)
  const label = document.createElement('span')
  link.append(label)
  parent?.append(link)
  const event = new MouseEvent('click', { bubbles: true, cancelable: true, button: 0, ...init })
  Object.defineProperty(event, 'target', { value: label })
  if (taken) event.preventDefault()
  openOffOriginLink(event)
  return event
}

describe('openOffOriginLink', () => {
  it('opens a plain click on a link to another origin like a target=_blank link, and keeps the pane', () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    expect(click({ href: OFF_ORIGIN }).defaultPrevented).toBe(true)
    expect(click({ href: 'http://localhost:7778/chat', target: '_self' }).defaultPrevented).toBe(true)
    expect(click({ href: OFF_ORIGIN, target: '_SELF' }).defaultPrevented).toBe(true)
    expect(open.mock.calls).toEqual([
      [OFF_ORIGIN, '_blank', 'noopener,noreferrer'],
      ['http://localhost:7778/chat', '_blank', 'noopener,noreferrer'],
      [OFF_ORIGIN, '_blank', 'noopener,noreferrer'],
    ])
  })

  it("leaves the pane's own links, targeted, download and non-web links to the browser", () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    for (const attrs of [
      { href: '/settings' },
      { href: 'http://localhost:6776/chat?x=1' },
      { href: OFF_ORIGIN, target: '_blank' },
      { href: OFF_ORIGIN, target: '_top' },
      { href: OFF_ORIGIN, download: '' },
      { href: 'mailto:a@example.com' },
      { href: 'vscode://file/Users/me/a.ts' },
    ]) {
      expect(click(attrs).defaultPrevented).toBe(false)
    }
    expect(open).not.toHaveBeenCalled()
  })

  it('leaves a click a handler already took, a modified or non-primary click, and one in editable content', () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    click({ href: OFF_ORIGIN }, {}, true)
    for (const init of [{ ctrlKey: true }, { metaKey: true }, { shiftKey: true }, { altKey: true }, { button: 1 }]) {
      expect(click({ href: OFF_ORIGIN }, init).defaultPrevented).toBe(false)
    }
    const editable = document.createElement('div')
    editable.setAttribute('contenteditable', 'true')
    expect(click({ href: OFF_ORIGIN }, {}, false, editable).defaultPrevented).toBe(false)
    expect(open).not.toHaveBeenCalled()
  })
})
