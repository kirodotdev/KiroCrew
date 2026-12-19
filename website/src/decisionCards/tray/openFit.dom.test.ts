import { afterEach, describe, expect, it } from 'vitest'
import { TRAY_SIDE } from './constants'
import { pinTray } from './trayMotion'

// The tray inside its wrapper inside the area, as `DecisionTray` draws them. The wrapper
// shrink-wraps the tray, so its box is the tray's own; only the area says where the tray may go.
function box(el: HTMLElement, left: number, width: number) {
  el.getBoundingClientRect = () => ({ left, right: left + width, width, top: 0, bottom: 100, height: 100, x: left, y: 0, toJSON: () => ({}) }) as DOMRect
}
afterEach(() => { document.body.replaceChildren() })

describe('the tray\'s pin is bounded by the tray\'s area, not by its wrapper', () => {
  it('holds an offset inside the area although the wrapper is no wider than the tray', () => {
    const area = document.createElement('section'), wrap = document.createElement('div'), tray = document.createElement('div')
    area.dataset.testid = 'decision-tray-area'
    area.appendChild(wrap); wrap.appendChild(tray); document.body.appendChild(area)
    box(area, 360, 920); box(wrap, 500, 640); box(tray, 500, 640)
    // Keep the tray's left edge 87 px left of where it stands centred.
    pinTray(tray, 413)
    expect(Number(tray.dataset.pin)).toBe(-87)
    expect(tray.style.transform).toBe('translateX(-87.00px)')
    // Drawn where the pin put it; then never past the area's inner edge.
    box(tray, 413, 640)
    pinTray(tray, 0)
    expect(Number(tray.dataset.pin)).toBe(360 + TRAY_SIDE - 500)
  })
})
