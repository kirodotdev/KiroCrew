/**
 * Paint for a topic name's glow on the memory graph: a CSS `text-shadow` value
 * and nothing else. The module holds only paint data, so it is named in
 * `eslint.i18n.config.js` as copy-free, like `folderColorPaint.ts`.
 */
export type GlowRgb = [number, number, number]

const rgba = ([r, g, b]: GlowRgb, alpha: number) => `rgba(${Math.round(r * 255)}, ${Math.round(g * 255)}, ${Math.round(b * 255)}, ${alpha})`

/** The glow around a name's letters: an edge `edge` px wide in the canvas
 *  colour keeps each letter's shape, and two soft rings of the tint lift it
 *  off the dots. */
export const labelGlow = (tint: GlowRgb, alpha: number, edge: number) =>
  `0 0 ${edge}px var(--bg-elevated), 0 0 ${edge}px var(--bg-elevated), 0 0 ${edge + 4}px ${rgba(tint, alpha)}, 0 0 ${edge + 10}px ${rgba(tint, alpha / 2)}`
