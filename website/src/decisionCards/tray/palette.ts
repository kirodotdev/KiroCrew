/**
 * The flight's colours, derived from the theme's accent at run time.
 *
 * Four roles, as the approved mock names them (`palette()`):
 *  - main: the accent itself, the body of the glow;
 *  - neighbour: hue +30, lightness raised so it reads on light and dark pages;
 *  - contrast: hue +150 (split-complementary), light, for the sparks;
 *  - highlight: the accent most of the way to white, for the faint parts.
 * A grey or near-black accent has no hue to turn, so its side roles take a cool and a
 * warm hue instead of four greys. Also the count's colour: the accent on its subtle
 * chip, darkened on a light page or lightened on a dark one until it reaches 4.5:1.
 *
 * The maths is plain OKLab / OKLCH (Björn Ottosson's matrices), the same as the mock's.
 */

export type Rgb = readonly [number, number, number]

export interface FlightPalette {
  main: Rgb
  neighbour: Rgb
  contrast: Rgb
  highlight: Rgb
  /** The count's text colour on the accent's subtle chip. */
  countFg: Rgb
  /** The flight's glint, the theme's `--decision-glint`. */
  glint: Rgb
}

const clamp = (v: number, a: number, b: number) => Math.max(a, Math.min(b, v))
const toLin = (c: number) => {
  const x = c / 255
  return x <= 0.04045 ? x / 12.92 : Math.pow((x + 0.055) / 1.055, 2.4)
}
const toSrgb = (c: number) => (c <= 0.0031308 ? 12.92 * c : 1.055 * Math.pow(c, 1 / 2.4) - 0.055) * 255

/** sRGB bytes to OKLCH: [L 0..1, C, H degrees]. */
export function rgbToOklch([r8, g8, b8]: Rgb): [number, number, number] {
  const r = toLin(r8), g = toLin(g8), b = toLin(b8)
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
  const L = 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s
  const A = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s
  const B = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s
  return [L, Math.hypot(A, B), ((Math.atan2(B, A) * 180) / Math.PI + 360) % 360]
}

/** OKLCH to sRGB bytes; a colour outside the gamut loses chroma until it fits. */
export function oklchToRgb(L: number, C: number, H: number): Rgb {
  let c = C
  for (let k = 0; k < 40; k++) {
    const h = (H * Math.PI) / 180, A = c * Math.cos(h), B = c * Math.sin(h)
    const l = Math.pow(L + 0.3963377774 * A + 0.2158037573 * B, 3)
    const m = Math.pow(L - 0.1055613458 * A - 0.0638541728 * B, 3)
    const s = Math.pow(L - 0.0894841775 * A - 1.291485548 * B, 3)
    const lin = [
      4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
      -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
      -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
    ]
    if (lin.every(x => x >= -0.001 && x <= 1.001) || c < 0.005) {
      const [r, g, b] = lin.map(x => Math.round(clamp(toSrgb(clamp(x, 0, 1)), 0, 255)))
      return [r, g, b]
    }
    c *= 0.94
  }
  return [0, 0, 0]
}

function luminance(c: Rgb): number {
  const [r, g, b] = c.map(toLin)
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

/** The WCAG contrast ratio of two colours. */
export function contrastRatio(a: Rgb, b: Rgb): number {
  const p = luminance(a) + 0.05, q = luminance(b) + 0.05
  return p > q ? p / q : q / p
}

/** The four roles and the count's colour for *accent* on a chip of *subtle*. */
export function flightPalette(accent: Rgb, subtle: Rgb): Omit<FlightPalette, 'glint'> {
  const [L, C, H] = rgbToOklch(accent)
  const grey = C < 0.04
  const Cs = grey ? 0.12 : clamp(C, 0.1, 0.24)
  let Ln = clamp(Math.max(L, 0.66), 0.62, 0.8)
  // Keep the neighbour visibly apart from main: at least 0.08 in lightness.
  if (Math.abs(Ln - L) < 0.08) Ln = L + 0.08 <= 0.84 ? L + 0.08 : L - 0.08
  const neighbour = oklchToRgb(Ln, Cs * 0.9, grey ? 250 : H + 30)
  const contrast = oklchToRgb(0.87, clamp(Cs * 0.55, 0.1, 0.14), grey ? 70 : H + 150)
  const highlight = oklchToRgb(0.92, Math.min(Cs * 0.25, 0.05), H)
  const dir = rgbToOklch(subtle)[0] > 0.5 ? -1 : 1
  let fg: Rgb = accent
  let Lf = L
  for (let k = 0; k < 30 && contrastRatio(fg, subtle) < 4.5; k++) {
    Lf = clamp(Lf + dir * 0.02, 0, 1)
    fg = oklchToRgb(Lf, C, H)
  }
  return { main: accent, neighbour, contrast, highlight, countFg: fg }
}

/** *c* (and *alpha*, 0 to 1) as `#rrggbb` or `#rrggbbaa`, a form both the canvas and motion's colour tweens read. */
export const rgbCss = (c: Rgb, alpha?: number) =>
  '#' + [...c, ...(alpha == null ? [] : [alpha * 255])].map(v => Math.round(clamp(v, 0, 255)).toString(16).padStart(2, '0')).join('')

/**
 * A CSS colour as sRGB bytes, drawn over *under* when it is translucent. A canvas
 * pixel reads any colour syntax the browser knows (`oklch()`, `color-mix()`); an
 * engine without a 2D canvas (a test) falls back to the rgb and hex forms only.
 */
export function readColor(value: string, under = 'white'): Rgb | null {
  const cv = typeof document !== 'undefined' ? document.createElement('canvas') : null
  const cx = cv?.getContext?.('2d', { willReadFrequently: true }) ?? null
  if (cx) {
    cv!.width = cv!.height = 1
    cx.fillStyle = under
    cx.fillRect(0, 0, 1, 1)
    cx.fillStyle = value
    cx.fillRect(0, 0, 1, 1)
    const px = cx.getImageData?.(0, 0, 1, 1)?.data
    if (px) return [px[0], px[1], px[2]]
  }
  const hex = /^#([0-9a-f]{6})$/i.exec(value.trim())
  if (hex) return [0, 2, 4].map(i => parseInt(hex[1].slice(i, i + 2), 16)) as unknown as Rgb
  const rgb = /^rgba?\(\s*([\d.]+)[ ,]+([\d.]+)[ ,]+([\d.]+)/i.exec(value.trim())
  return rgb ? [Number(rgb[1]), Number(rgb[2]), Number(rgb[3])] : null
}

/** The palette for the theme on *el* now: its `--accent` on its `--accent-subtle`. */
export function themePalette(el: Element): FlightPalette {
  const cs = getComputedStyle(el)
  const bg = cs.getPropertyValue('--bg-elevated').trim() || 'white'
  // An accent that cannot be read takes the grey path, never a fixed hue.
  const raw = cs.getPropertyValue('--accent').trim()
  const accent = (raw ? readColor(raw, bg) : null) ?? [128, 128, 128]
  const subtle = readColor(cs.getPropertyValue('--accent-subtle').trim() || bg, bg) ?? [255, 255, 255]
  const glint = readColor(cs.getPropertyValue('--decision-glint').trim() || 'white', bg) ?? [255, 255, 255]
  return { ...flightPalette(accent, subtle), glint }
}
