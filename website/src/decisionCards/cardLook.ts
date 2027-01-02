/**
 * A decision card in its own colours: the dashboard's colour variables, set on the card for
 * everything the dashboard draws in it (who asks, the title, the answers, the reply).
 *
 * The gateway checked the look as the card opened (`decision_card_look`): the ink, the small text
 * and the accent read on the ground. What it does not send is worked out here from those four
 * colours, so a card reads the same in every dashboard theme. A card with no look sets nothing.
 */
import type { CSSProperties } from 'react'
import type { CardLook } from '../api/decisionCards'
import { contrastRatio, relativeLuminance } from '../lib/iconContrast'
import { CARD_INKS, CARD_STATUS_HUES } from '../utils/sessionColors'
import { SERIF } from './cardPaint'

type Rgb = readonly [number, number, number]

const HEX = /^#[0-9a-f]{6}$/i
const channels = (hex: string): Rgb => [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16)) as unknown as Rgb
const hex = (c: Rgb) => `#${c.map(v => Math.round(v).toString(16).padStart(2, '0')).join('')}`
/** *share* of *a* over *b*. */
export const mix = (a: string, b: string, share: number) => { const x = channels(a), y = channels(b); return hex([0, 1, 2].map(i => x[i] * share + y[i] * (1 - share)) as unknown as Rgb) }
export const contrast = (a: string, b: string) => contrastRatio(relativeLuminance(...channels(a)), relativeLuminance(...channels(b)))

/** Text on a ground of *under*: black or white, whichever reads better. */
export const inkOn = (under: string): string => (contrast(CARD_INKS.dark, under) >= contrast(CARD_INKS.light, under) ? CARD_INKS.dark : CARD_INKS.light)

const MIN_TEXT = 4.5
/** What passed, what warns and what failed keep their hue on any ground, and go toward the ink until they read there. */
function readable(hue: string, ink: string, surface: string): string {
  for (let share = 1; share > 0; share -= 0.1) {
    const c = mix(hue, ink, share)
    // Also on its own tint, which the card draws under it.
    if (contrast(c, surface) >= MIN_TEXT && contrast(c, mix(c, surface, 0.14)) >= MIN_TEXT) return c
  }
  return ink
}

/** *look* when this tab can draw it. */
export function lookOf(card: { look?: CardLook }): CardLook | null {
  const l = card.look
  return l && [l.surface, l.ink, l.muted, l.accent].every(c => typeof c === 'string' && HEX.test(c)) ? l : null
}

/** The variables *card*'s look sets on the element that holds the card; none without a look. */
export function cardLook(card: { look?: CardLook }): CSSProperties {
  const l = lookOf(card)
  if (!l) return {}
  const { surface, ink, muted, accent } = l
  const vars: Record<string, string> = {
    '--card': surface, '--bg': surface, '--bg-elevated': surface,
    '--bg-hover': mix(ink, surface, 0.08),
    '--card-fg': ink, '--text': ink, '--text-strong': ink,
    '--muted': muted, '--muted-strong': muted,
    '--border': mix(ink, surface, 0.14), '--border-strong': mix(ink, surface, 0.3),
    '--accent': accent, '--accent-fg': inkOn(accent), '--accent-hover': mix(accent, inkOn(accent), 0.88),
    '--accent-subtle': mix(accent, surface, 0.14), '--accent-glow': 'transparent', '--ring': accent,
    '--minor-link': ink, '--notice-btn-border': mix(ink, surface, 0.3), '--notice-btn-border-hover': ink, '--notice-ring': ink,
  }
  for (const [name, hue] of Object.entries(CARD_STATUS_HUES)) {
    const c = readable(hue, ink, surface)
    vars[`--${name}`] = vars[`--${name}-text`] = c
    vars[`--${name}-fg`] = surface
    vars[`--${name}-subtle`] = mix(c, surface, 0.14)
  }
  for (const name of ['--danger-ink', '--danger-ink-nested']) vars[name] = vars['--danger']
  for (const name of ['--danger-body', '--danger-body-nested']) vars[name] = ink
  if (typeof l.radius === 'number') vars['--card-radius'] = `${l.radius}px`
  if (l.title === 'serif') vars['--card-title-font'] = SERIF
  return vars as CSSProperties
}
