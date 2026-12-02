import { readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, it, expect } from 'vitest'

import { ACTIVITY_GLSL, INK_GLSL, SEARCH_GLSL, addGraphActivity, cosmosGraphActivityPlugin } from '../../scripts/cosmos-graph-activity.mjs'
import { roundMarks } from '../../scripts/cosmos-rounded-marks.mjs'

const COSMOS = path.resolve(__dirname, '../../node_modules/@cosmos.gl/graph/dist/index.js')

describe('lit marks in cosmos.gl point shader', () => {
  it('adds the clock uniforms to the shader block and to every draw, once', () => {
    const code = readFileSync(COSMOS, 'utf8')
    const out = addGraphActivity(roundMarks(code))
    expect(out).toContain(ACTIVITY_GLSL)
    expect(out).not.toContain('kcBloom')
    expect(out).not.toContain('kcHalo')
    expect(out).toContain('setPointActivity(at, strength)')
    // Each drawn frame and each empty clear calls the tab's after-draw hook, once.
    expect(out).toContain('x.end(), this.device.submit(), this.config.kcAfterDraw && this.config.kcAfterDraw();')
    expect(out).toContain('}).end(), this.device.submit(), this.config.kcAfterDraw && this.config.kcAfterDraw()));')
    expect(out.split('this.config.kcAfterDraw && this.config.kcAfterDraw()')).toHaveLength(3)
    // A finger's blocking pick waits for the tap it serves, not every pan start.
    expect(out.split('this._kcPickOnClick || this.findHoveredItem(!0)')).toHaveLength(2)
    expect(out.split('!this._isDestroyed && ((this.config.onContextMenu || this.config.onPointContextMenu')).toHaveLength(2)
    expect(out.split('this._kcPickOnClick && (this._kcPickOnClick = !1, this.findHoveredItem(!0));')).toHaveLength(2)
    expect(ACTIVITY_GLSL).toContain('flash * 0.45')
    expect(out).toContain('  vec4 kcSearch;\n  float kcInk;\n} drawVertex;')
    expect(out).toContain('uniform vec4 kcClock;')
    expect(out).toContain('kcClock: "vec4<f32>"')
    expect(out).toContain('kcClock: t.kcActivity ? t.kcActivity.clock')
    expect(addGraphActivity(out)).toBe(out)
    // Either transform may run first.
    expect(roundMarks(addGraphActivity(code))).toBe(out)
  })

  it('lights a search hit in the shader by colour alone, at its own size and shape', () => {
    const out = addGraphActivity(roundMarks(readFileSync(COSMOS, 'utf8')))
    expect(out).toContain(SEARCH_GLSL)
    expect(out).toContain('uniform vec4 kcSearch;')
    expect(out).toContain('kcSearch: t.kcActivity ? t.kcActivity.search')
    // A hit changes only its colour and opacity: no size, no sprite grown for a glow.
    expect(SEARCH_GLSL).not.toContain('pointSize')
    expect(SEARCH_GLSL).not.toContain('pointShape')
    expect(out).not.toContain('kcGlowV')
    // Recall yields to a search, and the search runs first.
    expect(ACTIVITY_GLSL).toContain('kcSearch.y < 0.5')
    expect(out.indexOf(SEARCH_GLSL)).toBeLessThan(out.indexOf(ACTIVITY_GLSL))
  })

  it('sends link colours alone when the drawn links match, and stages them otherwise', () => {
    const out = addGraphActivity(roundMarks(readFileSync(COSMOS, 'utf8')))
    expect(out.split('  setLinkColorsNow(colors) {\n')).toHaveLength(2)
    const body = out.slice(out.indexOf('  setLinkColorsNow(colors) {'), out.indexOf('  setLinkColors(e) {'))
    // Links set but not yet drawn, or another count: the stock setter waits for render().
    expect(body).toContain('this.isLinksUpdateNeeded || this.graph.linksNumber * 4 !== colors.length) { this.setLinkColors(colors); return false; }')
    expect(body).toContain('this.lines.updateColor();\n    this.requestRender();\n    return true;')
    expect(body).not.toContain('render(')
  })

  it("inks a point's own alpha from one uniform, before any light reads it", () => {
    const out = addGraphActivity(roundMarks(readFileSync(COSMOS, 'utf8')))
    expect(out).toContain('#define kcInk drawVertex.kcInk')
    expect(out).toContain('uniform float kcInk;')
    expect(out).toContain('kcInk: "f32"')
    expect(out).toContain('          kcInk: 1\n')
    // Without the tab's runner the ink stays full.
    expect(out).toContain('kcInk: t.kcActivity ? t.kcActivity.ink : 1')
    expect(INK_GLSL).toContain('pointColor.a *= kcInk;')
    // Right after the colour is resolved, and before the search and recall code reads its alpha.
    expect(out).toContain('    : resolveColor(targetColor, exit);\n' + INK_GLSL + SEARCH_GLSL)
    expect(out.split(INK_GLSL)).toHaveLength(2)
  })

  it('fails the build when the shader it rewrites moved', () => {
    expect(() => addGraphActivity('void main() {}')).toThrow(/cosmos-graph-activity/)
  })

  it('touches only cosmos.gl', () => {
    const plugin = cosmosGraphActivityPlugin()
    expect(plugin.transform('x', '/repo/node_modules/other/dist/index.js')).toBeNull()
    expect(() => plugin.transform('x', '/repo/node_modules/@cosmos.gl/graph/dist/index.js')).toThrow()
  })
})
