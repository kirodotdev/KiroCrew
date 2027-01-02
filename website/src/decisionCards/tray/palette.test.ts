import { describe, it, expect } from 'vitest'
import { contrastRatio, flightPalette, oklchToRgb, rgbToOklch, type Rgb } from './palette'

const hue = (c: Rgb) => rgbToOklch(c)[2]
const light = (c: Rgb) => rgbToOklch(c)[0]
const chroma = (c: Rgb) => rgbToOklch(c)[1]
const turn = (a: number, b: number) => ((b - a + 540) % 360) - 180

describe('flight palette', () => {
  it('round-trips OKLCH', () => {
    for (const c of [[122, 63, 240], [20, 140, 120], [230, 120, 30]] as Rgb[]) {
      const [L, C, H] = rgbToOklch(c)
      oklchToRgb(L, C, H).forEach((v, i) => expect(Math.abs(v - c[i])).toBeLessThanOrEqual(1))
    }
  })

  it.each([
    ['purple', [122, 63, 240]],
    ['teal', [20, 140, 120]],
    ['orange', [230, 120, 30]],
  ] as Array<[string, Rgb]>)('derives the roles from a %s accent, not from a fixed colour', (_n, accent) => {
    const p = flightPalette(accent, [239, 231, 254])
    expect(p.main).toEqual(accent)
    expect(Math.abs(light(p.neighbour) - light(accent))).toBeGreaterThanOrEqual(0.079)
    expect(Math.abs(turn(hue(accent), hue(p.neighbour)) - 30)).toBeLessThan(12)
    expect(Math.abs(turn(hue(accent), hue(p.contrast)) - 150)).toBeLessThan(15)
    expect(light(p.highlight)).toBeGreaterThan(0.88)
  })

  it('gives a grey accent a cool and a warm side, never four greys', () => {
    const p = flightPalette([128, 128, 128], [235, 235, 235])
    expect(chroma(p.neighbour)).toBeGreaterThan(0.05)
    expect(chroma(p.contrast)).toBeGreaterThan(0.05)
    expect(turn(hue(p.neighbour), hue(p.contrast))).not.toBe(0)
  })

  it.each([
    ['a light page', [239, 231, 254]],
    ['a dark page', [48, 36, 76]],
  ] as Array<[string, Rgb]>)('keeps the count at 4.5:1 on its chip on %s', (_n, subtle) => {
    for (const accent of [[122, 63, 240], [20, 140, 120], [128, 128, 128]] as Rgb[]) {
      expect(contrastRatio(flightPalette(accent, subtle).countFg, subtle)).toBeGreaterThanOrEqual(4.5)
    }
  })
})
