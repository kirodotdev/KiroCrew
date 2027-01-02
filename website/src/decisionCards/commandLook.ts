/**
 * How a command card is painted, and which of the Bot's words are its title.
 *
 * The card stands in its Bot's page colours, else in the two sets below. The command stands on
 * one dark ground in every theme, which no Bot's colours reach: only the accent carries over,
 * made lighter until it reads there.
 */
import type { CSSProperties } from 'react'
import type { CardLook } from '../api/decisionCards'
import { showInvisible } from '../utils/invisibleText'
import { CARD_INKS, COMMAND_CARD, COMMAND_STRIP } from '../utils/sessionColors'
import { cardLook, contrast, inkOn, mix } from './cardLook'

const DARK: CardLook = { ...COMMAND_CARD.dark, radius: 16 }
const LIGHT: CardLook = { ...COMMAND_CARD.light, radius: 16 }
export const ownLook = (dark: boolean): CardLook => (dark ? DARK : LIGHT)

const { surface: STRIP, ink: STRIP_INK, muted: STRIP_MUTED } = COMMAND_STRIP, ON_STRIP = 5.5
/** *accent*, as light as it must be to read on the command's ground. */
export function onStrip(accent: string): string {
  // The dashboard's own green has a bright twin for a dark ground.
  if (accent === LIGHT.accent) return DARK.accent
  for (let share = 1; share > 0; share -= 0.05) {
    const c = mix(accent, CARD_INKS.light, share)
    if (contrast(c, STRIP) >= ON_STRIP) return c
  }
  return CARD_INKS.light
}

/** The command's own ground: the dashboard's colours for all that stands on it. *plain*: under the
 *  Bot's picture the command is black and white, so nothing of the Bot's colours is on it. */
export function stripLook(accent: string, plain = false): CSSProperties {
  const lit = onStrip(accent)
  return {
    ...cardLook({ look: { surface: STRIP, ink: STRIP_INK, muted: STRIP_MUTED, accent: lit } }),
    ...(plain
      ? { '--command': STRIP_INK, '--command-lead': CARD_INKS.light, '--command-mark': STRIP_MUTED }
      : { '--command': mix(lit, CARD_INKS.light, 0.25), '--command-lead': mix(lit, CARD_INKS.light, 0.88), '--command-mark': mix(lit, STRIP, 0.6) }),
  } as CSSProperties
}

/** Allow once in the dashboard's own green on every card, never in the Bot's: a colour the Bot chose would read as how
 *  risky the command is. *ground* is what it stands on, the command's own when left out. */
export function allowLook(ground: string = STRIP): CSSProperties {
  const [go] = [DARK.accent, LIGHT.accent].sort((a, b) => contrast(b, ground) - contrast(a, ground)), ink = inkOn(go)
  return { '--accent': go, '--accent-fg': ink, '--accent-hover': mix(go, ink, 0.88) } as CSSProperties
}

const LINE = 34, TITLE_MAX = 60
const wide = (s: string) => [...s].reduce((n, c) => n + (c > '\u2e7f' ? 2 : 1), 0)
const FIRST = /^(.+?)(?:[。！？!?]+|\.(?=\s|$)|\n+)\s*([\s\S]*)$/

/** The Bot's words as a card's title and the rest of them; nothing when they do not start with a
 *  sentence short enough for one. No word is dropped: what is not the title is the rest. */
export function headline(said: string): { title: string; rest: string } | null {
  const words = showInvisible(said.trim())
  const cut = FIRST.exec(words)
  let title = cut ? cut[1].trim() : words, rest = cut ? cut[2].trim() : ''
  const comma = title.indexOf('，')
  if (wide(title) > LINE && comma > 0) {
    rest = words.slice(comma + 1).trim()
    title = title.slice(0, comma)
  }
  return title && wide(title) <= TITLE_MAX ? { title, rest } : null
}

const LEAD = /^[A-Za-z_][\w./+-]*(?: [a-z][\w:-]*){0,2}(?=\s|$)/
/** The program and its subcommand, drawn heavier. Only on a single plain command: in one that
 *  holds more, no part may look like the whole. */
export function leadOf(command: string): string {
  return /[\n;&|`$<>(){}]/.test(command) ? '' : LEAD.exec(command)?.[0] ?? ''
}
