import { describe, it, expect } from 'vitest'

import { ACTIVITY_GLSL, RECALL_CHROMA_GAIN, SEARCH_GLSL, capRecallChroma } from '../../scripts/cosmos-graph-activity.mjs'
import { oklchToRgb, type Rgb } from '../pages/overview/memoryGraph/graphColors'

/** sRGB 0-1 to OKLCH (L, C, hue in degrees). */
function oklch([r, g, b]: Rgb) {
  const lin = (x: number) => (x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4)
  const [R, G, B] = [lin(r), lin(g), lin(b)]
  const l = Math.cbrt(0.4122214708 * R + 0.5363325363 * G + 0.0514459929 * B)
  const m = Math.cbrt(0.2119034982 * R + 0.6806995451 * G + 0.1073969566 * B)
  const s = Math.cbrt(0.0883024619 * R + 0.2817188376 * G + 0.6299787005 * B)
  const a = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s
  const bb = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s
  return { L: 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s, C: Math.hypot(a, bb), H: ((Math.atan2(bb, a) * 180) / Math.PI + 360) % 360 }
}

/** The recall light's colour on dark before the cap: its topic's hue at full saturation (ACTIVITY_GLSL's darkLit). */
function darkLit(rest: Rgb): Rgb {
  const low = Math.min(...rest), high = Math.max(...rest)
  return rest.map(x => 0.03 + 0.97 * ((x - low) / (high - low))) as Rgb
}

/** The recall light's colour on light before the cap: the dot's HSL lightness at 98% saturation (ACTIVITY_GLSL's lightLit). */
function lightLit(rest: Rgb): Rgb {
  const low = Math.min(...rest), high = Math.max(...rest), l = (high + low) / 2
  return rest.map(x => l + (1 - Math.abs(2 * l - 1)) * 0.98 * ((x - low) / (high - low) - 0.5)) as Rgb
}

const hueGap = (a: number, b: number) => Math.min(Math.abs(a - b), 360 - Math.abs(a - b))

describe('a recalled memory lights with its chroma capped', () => {
  it('stops at the gain times the resting chroma and keeps the lit colour lightness and hue', () => {
    for (let hue = 0; hue < 360; hue += 30) {
      // The graph's resting dot on dark (graphColors DOT.dark).
      const rest = oklchToRgb(0.72, 0.1, hue)
      const lit = darkLit(rest)
      const before = oklch(lit), after = oklch(capRecallChroma(rest, lit))
      const cap = oklch(rest).C * RECALL_CHROMA_GAIN
      expect(after.C).toBeLessThanOrEqual(cap + 0.005)
      // A hue whose full saturation passed the cap lands on it, not below.
      if (before.C > cap) expect(after.C).toBeGreaterThan(cap - 0.01)
      else expect(after.C).toBeCloseTo(before.C, 3)
      expect(Math.abs(after.L - before.L)).toBeLessThan(0.01)
      expect(hueGap(after.H, before.H)).toBeLessThan(3)
    }
  })

  it('brings the dark recall light down from full saturation (mean chroma 0.23 over the topic hues)', () => {
    let sum = 0
    for (let hue = 0; hue < 360; hue += 30) { const rest = oklchToRgb(0.72, 0.1, hue); sum += oklch(capRecallChroma(rest, darkLit(rest))).C }
    expect(sum / 12).toBeLessThan(0.17)
  })

  it('leaves a lit colour already under the cap as it is', () => {
    const rest = oklchToRgb(0.66, 0.11, 200)
    const near = oklchToRgb(0.7, 0.12, 200)
    expect(capRecallChroma(rest, near)).toEqual(near)
  })

  it('brings the light theme\'s recall light (98% HSL saturation) under the cap too, at its lightness', () => {
    for (let hue = 0; hue < 360; hue += 30) {
      const rest = oklchToRgb(0.66, 0.11, hue), lit = lightLit(rest)
      const before = oklch(lit), after = oklch(capRecallChroma(rest, lit))
      expect(after.C).toBeLessThanOrEqual(oklch(rest).C * RECALL_CHROMA_GAIN + 0.005)
      expect(Math.abs(after.L - before.L)).toBeLessThan(0.01)
    }
  })

  it('converts in the shader with the row-major OKLab products the JS copy uses', () => {
    // A product written the other way round, or a lost cube root or gamma, would leave the JS copy right and the shader wrong.
    expect(ACTIVITY_GLSL).toContain('#define KC_LAB(c) (pow(max(KC_LIN(c) * mat3(0.4122214708, 0.5363325363, 0.0514459929,')
    expect(ACTIVITY_GLSL).toContain('vec3(0.0)), vec3(1.0 / 3.0)) * mat3(0.2104542553, 0.793617785, -0.0040720468,')
    expect(ACTIVITY_GLSL).toContain('KC_SRGB(KC_CUBE((lab) * mat3(1.0, 0.3963377774, 0.2158037573,')
    expect(ACTIVITY_GLSL).toContain(')) * mat3(4.0767416621, -3.3077115913, 0.2309699292,')
    expect(ACTIVITY_GLSL).toContain('#define KC_CUBE(v) (sign(v) * pow(abs(v), vec3(3.0)))')
    expect(ACTIVITY_GLSL).toContain('1.055 * pow(max(lin, vec3(0.0)), vec3(1.0 / 2.4)) - 0.055')
    expect(ACTIVITY_GLSL).toContain('pow(((c) + 0.055) / 1.055, vec3(2.4)), step(vec3(0.04045), (c))')
  })

  it('caps the held light and the flash in the recall shader, and nothing in the search shader', () => {
    const gain = ACTIVITY_GLSL.match(/float kcCap = length\(KC_LAB\(pointColor\.rgb\)\.yz\) \* ([\d.]+);/)
    expect(Number(gain?.[1])).toBe(RECALL_CHROMA_GAIN)
    expect(ACTIVITY_GLSL).toContain('if (kcC > kcCap) lit = KC_RGB(')
    expect(ACTIVITY_GLSL).toContain('if (kcC > kcCap) flashLit = KC_RGB(')
    // The cap runs after each colour is made and before it is mixed in.
    expect(ACTIVITY_GLSL.indexOf('if (kcC > kcCap) lit')).toBeLessThan(ACTIVITY_GLSL.indexOf('pointColor.rgb = mix(pointColor.rgb, lit, kcA)'))
    expect(ACTIVITY_GLSL.indexOf('if (kcC > kcCap) flashLit')).toBeLessThan(ACTIVITY_GLSL.indexOf('pointColor.rgb = mix(pointColor.rgb, flashLit'))
    expect(SEARCH_GLSL).not.toContain('kcCap')
    expect(SEARCH_GLSL).not.toContain('KC_LAB')
  })
})
