import { readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, it, expect } from 'vitest'

import { ACTIVITY_GLSL, INK_GLSL, LINK_GROW_GLSL, SET_LINK_COLORS_NOW, SET_POINT_ACTIVITY, SEARCH_GLSL, addGraphActivity, cosmosGraphActivityPlugin } from '../../scripts/cosmos-graph-activity.mjs'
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
    // The link colour upload sits before cosmos.gl's own setter, once.
    expect(out.split(SET_LINK_COLORS_NOW)).toHaveLength(2)
    expect(out).toContain(SET_LINK_COLORS_NOW + '  setLinkColors(e) {\n')
    // Each drawn frame and each empty clear calls the tab's after-draw hook, once.
    expect(out).toContain('x.end(), this.device.submit(), this.config.kcAfterDraw && this.config.kcAfterDraw();')
    expect(out).toContain('}).end(), this.device.submit(), this.config.kcAfterDraw && this.config.kcAfterDraw()));')
    expect(out.split('this.config.kcAfterDraw && this.config.kcAfterDraw()')).toHaveLength(3)
    // A finger's blocking pick waits for the tap it serves, not every pan start.
    expect(out.split('this._kcPickOnClick || this.findHoveredItem(!0)')).toHaveLength(2)
    expect(out.split('!this._isDestroyed && ((this.config.onContextMenu || this.config.onPointContextMenu')).toHaveLength(2)
    expect(out.split('this._kcPickOnClick && (this._kcPickOnClick = !1, this.findHoveredItem(!0));')).toHaveLength(2)
    // A finger entering or moving on the canvas is no hover pointer: no hover pick holds a
    // pan's frames. Its entry clears the hover a mouse or pen left. Pinned whole, so any
    // extra condition on either handler shows here.
    const enter = '.on("pointerenter.cosmos", (i) => {\n      i.isPrimary && (this._isPointerOnCanvas = i.pointerType !== "touch", this._lastMouseX = i.clientX, this._lastMouseY = i.clientY, i.pointerType === "touch" && (this.currentEvent = i, this.processHoverResult(null, null)), this.requestRender());\n    })'
    const move = '        if (this._isPointerOnCanvas = i.pointerType !== "touch", this._lastMouseX = i.clientX, this._lastMouseY = i.clientY, this.currentEvent = i, this.updateMousePosition(i),'
    expect(out.split(enter)).toHaveLength(2)
    expect(out.split(move)).toHaveLength(2)
    expect(out.split('this._isPointerOnCanvas = i.pointerType !== "touch"')).toHaveLength(3)
    expect(out).not.toContain('this._isPointerOnCanvas = !0')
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
    // A mark packed KEPT_NO_HIT (-2), a clicked memory's own set, is not dimmed by the search.
    expect(SEARCH_GLSL).toContain('* step(-1.5, imageIndex);')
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

  it('stages the lights with positions of a new count instead of dropping them', () => {
    type Fake = {
      _isDestroyed: boolean
      graph: Record<string, unknown> & { pointsNumber: number }
      points: { updateImageIndices: () => void; updateImageSizes: () => void }
      uploads: number
      requestRender: () => void
      isPointImageIndicesUpdateNeeded?: boolean
      isPointImageSizesUpdateNeeded?: boolean
      setPointActivity: (at: Float32Array, strength: Float32Array) => void
    }
    const Graph = new Function(`return class { ${SET_POINT_ACTIVITY} }`)() as new () => Fake
    const make = (pointsNumber: number) => {
      const g = new Graph()
      Object.assign(g, {
        _isDestroyed: false, uploads: 0, graph: { pointsNumber },
        points: { updateImageIndices: () => { g.uploads++ }, updateImageSizes: () => {} },
        requestRender: () => {},
      })
      return g
    }
    const at = new Float32Array([0, -1, -1]), strength = new Float32Array([1.5, 0, 0])
    // The positions for three marks wait for the next render; cosmos.gl still counts two.
    const staged = make(2)
    staged.setPointActivity(at, strength)
    expect(staged.graph.inputPointImageIndices).toBe(at)
    expect(staged.graph.inputPointImageSizes).toBe(strength)
    expect(staged.isPointImageIndicesUpdateNeeded && staged.isPointImageSizesUpdateNeeded).toBe(true)
    expect(staged.uploads).toBe(0)
    // The same count uploads at once.
    const now = make(3)
    now.setPointActivity(at, strength)
    expect(now.graph.pointImageIndices).toBe(at)
    expect(now.uploads).toBe(1)
  })

  it('uploads colours for the drawn links at once, and keeps nothing when it cannot', () => {
    type Held = { held: Float32Array; destroyed: boolean; write: (c: Float32Array) => void }
    type Fake = {
      graph: { linksNumber?: number; inputLinkColors?: Float32Array; linkColors?: Float32Array }
      lines?: { sourceColorBuffer: Held; targetColorBuffer: Held; updateColor: () => void }
      isLinkColorUpdateNeeded: boolean
      calls: string[]
      setLinkColorsNow: (colors: Float32Array) => boolean
    }
    const Graph = new Function(`return class { ${SET_LINK_COLORS_NOW} }`)() as new () => Fake
    const was = new Float32Array([1, 1, 1, 1, 1, 1, 1, 1]), before = new Float32Array(8)
    const make = (over: Record<string, unknown> = {}) => {
      const g = new Graph()
      const buffer = (held: Float32Array): Held => ({ held, destroyed: false, write(c) { this.held = c } })
      Object.assign(g, {
        _isDestroyed: false, isLinksUpdateNeeded: false, isLinkColorUpdateNeeded: false, calls: [],
        graph: { linksNumber: 2 },
        lines: {
          sourceColorBuffer: buffer(before), targetColorBuffer: buffer(was),
          // As cosmos.gl: the new colours go into the old start, and what was drawn becomes the start.
          updateColor() {
            const target = this.sourceColorBuffer
            target.write(g.graph.linkColors as Float32Array)
            this.sourceColorBuffer = this.targetColorBuffer
            this.targetColorBuffer = target
            g.calls.push('upload')
          },
        },
        requestRender: () => { g.calls.push('draw') },
        // A motion that is running ends when any of these runs.
        render: () => { g.calls.push('render') },
        setLinkColors: () => { g.calls.push('stage') },
        transition: new Proxy({}, { get: (_, name) => { g.calls.push(`transition.${String(name)}`); return () => {} } }),
        ...over,
      })
      return g
    }
    const colors = new Float32Array(8)
    const now = make()
    expect(now.setLinkColorsNow(colors)).toBe(true)
    expect(now.graph.inputLinkColors).toBe(colors)
    expect(now.graph.linkColors).toBe(colors)
    expect(now.calls).toEqual(['upload', 'draw'])
    expect(now.isLinkColorUpdateNeeded).toBe(false)
    // Both ends of a colour tween hold the new colours: no frame mixes in the ones replaced.
    expect(now.lines?.targetColorBuffer.held).toBe(colors)
    expect(now.lines?.sourceColorBuffer.held).toBe(colors)
    // Colours cosmos.gl's own setter staged are replaced, and its pending render stays pending.
    const pending = make({ isLinkColorUpdateNeeded: true, graph: { linksNumber: 2, inputLinkColors: was } })
    expect(pending.setLinkColorsNow(colors)).toBe(true)
    expect(pending.graph.inputLinkColors).toBe(colors)
    expect(pending.isLinkColorUpdateNeeded).toBe(true)
    expect(pending.calls).toEqual(['upload', 'draw'])
    expect(pending.lines?.targetColorBuffer.held).toBe(colors)
    expect(pending.lines?.sourceColorBuffer.held).toBe(colors)
    // A start buffer that is gone is left alone: the upload still counts.
    const gone = make()
    const lost = gone.lines?.targetColorBuffer as Held
    Object.assign(lost, { destroyed: true, write: () => { throw new Error('written after destroy') } })
    expect(gone.setLinkColorsNow(colors)).toBe(true)
    expect(gone.calls).toEqual(['upload', 'draw'])
    // No links: an empty array uploads, as cosmos.gl's own setter does.
    expect(make({ graph: { linksNumber: 0 } }).setLinkColorsNow(new Float32Array(0))).toBe(true)
    // Destroyed, links waiting for a render, another count, no count yet.
    for (const over of [{ _isDestroyed: true }, { isLinksUpdateNeeded: true }, { graph: { linksNumber: 3 } }, { graph: {} }]) {
      const g = make(over)
      expect(g.setLinkColorsNow(colors)).toBe(false)
      expect(g.calls).toEqual([])
      expect(g.graph.inputLinkColors).toBeUndefined()
      expect(g.graph.linkColors).toBeUndefined()
      expect(g.isLinkColorUpdateNeeded).toBe(false)
      expect(g.lines?.sourceColorBuffer.held).toBe(before)
      expect(g.lines?.targetColorBuffer.held).toBe(was)
    }
    // No device yet.
    const early = make({ lines: undefined })
    expect(early.setLinkColorsNow(colors)).toBe(false)
    expect(early.calls).toEqual([])
    expect(early.graph.inputLinkColors).toBeUndefined()
  })

  it('touches only cosmos.gl', () => {
    const plugin = cosmosGraphActivityPlugin()
    expect(plugin.transform('x', '/repo/node_modules/other/dist/index.js')).toBeNull()
    expect(() => plugin.transform('x', '/repo/node_modules/@cosmos.gl/graph/dist/index.js')).toThrow()
  })
})

describe('a clicked memory\'s lines grow in cosmos.gl\'s line shader', () => {
  it('scales the curve parameter of lines from the clicked point, and reads the growth in every line draw', () => {
    const out = addGraphActivity(roundMarks(readFileSync(COSMOS, 'utf8')))
    expect(out.split(LINK_GROW_GLSL)).toHaveLength(2)
    // Only lines from its first own line on: a topic link it is the hub of comes before them.
    expect(LINK_GROW_GLSL).toContain('linkIndices >= kcGrow.w && all(equal(pointA, kcGrow.xy)) ? kcGrow.z : 1.0')
    expect(LINK_GROW_GLSL).toContain('float t = position.x * kcG;')
    expect(out).not.toContain('  float t = position.x;\n')
    expect(out).toContain('  float pixelRatio;\n  vec4 kcGrow;\n} drawLine;')
    expect(out).toContain('uniform vec4 kcGrow;')
    // The defaults, the picking pass and the drawn pass each send it.
    expect(out.split('.kcGrow.uniform(')).toHaveLength(4)
    expect(addGraphActivity(out)).toBe(out)
  })
})
