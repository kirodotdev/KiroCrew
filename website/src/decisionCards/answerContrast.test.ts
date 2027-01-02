/** The small text of a decision card's answers and evidence is read at 4.5:1 in every built-in palette. */
import { describe, expect, it } from 'vitest'
import { contrastRatio } from '../lib/iconContrast'
import { effectInk, recommendedInk } from './AnswerChoice'
import { THEMES } from '../test/themePalette'
import { LIGHT_THEMES, MIN_TEXT, lightShare, lightText, lum, mix, subtleShare, tokenRgb, type Rgb } from '../test/statusTextTint'

/** *base* as *ink*'s own class mixes it toward the strong text. */
const inked = (ink: string, token: string, base: (t: string) => Rgb) => {
  const share = Number(new RegExp(`color-mix\\(in_srgb,var\\(${token}\\)_(\\d+)%,var\\(--text-strong\\)\\)`).exec(ink)![1]) / 100
  return (t: string) => mix(base(t), tokenRgb(t, '--text-strong'), share)
}
const okText = inked(recommendedInk, '--ok-text', t => (LIGHT_THEMES.includes(t) ? lightText(t, 'ok', lightShare('ok')) : tokenRgb(t, '--ok')))
const effect = inked(effectInk, '--muted', t => tokenRgb(t, '--muted'))
const okTint = (t: string, under: Rgb) => mix(tokenRgb(t, '--ok'), under, subtleShare(t, 'ok'))
const card = (t: string) => tokenRgb(t, '--card')
const picked = (t: string) => mix(tokenRgb(t, '--accent'), card(t), 0.1)

describe('a decision card\u2019s small text', () => {
  it.each<[string, (t: string) => Rgb, (t: string) => Rgb]>([
    ['Recommended on an answer\u2019s row', okText, t => okTint(t, card(t))],
    ['Recommended on the picked row', okText, t => okTint(t, picked(t))],
    ['Recommended on a chip', okText, card],
    ['Recommended on the picked chip', okText, picked],
    ['what an answer does', effect, card],
    ['what the picked answer does', effect, picked],
    ['the words under the evidence\u2019s picture', t => tokenRgb(t, '--muted'), t => tokenRgb(t, '--bg')],
    ['the words that will be sent', t => tokenRgb(t, '--muted'), card],
  ])('%s', (_name, ink, under) => {
    const low = THEMES.map(t => [t, contrastRatio(lum(ink(t)), lum(under(t)))] as const).filter(([, r]) => r < MIN_TEXT)
    expect(low.map(([t, r]) => `${t} ${r.toFixed(2)}`)).toEqual([])
  })
})
