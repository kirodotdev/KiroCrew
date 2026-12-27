/**
 * CrewCompanion - SVG Color Customizer
 *
 * Pure functions for SVG color replacement.
 * No Electron or DOM dependencies — safe for both main and renderer processes.
 */

/** Color mapping: source hex → target hex (both #RRGGBB format) */
export type ColorMap = Record<string, string>

/** Validates exactly 3 or 6 hex digits after # */
const HEX_COLOR_RE = /^#(?:[0-9A-Fa-f]{3}){1,2}$/

/** The fill/stroke hex colors in SVG attributes */
const SVG_COLOR_ATTR_RE = /(fill|stroke)="(#(?:[0-9A-Fa-f]{3}){1,2})"/gi

export function isValidHexColor(color: string): boolean {
  return HEX_COLOR_RE.test(color)
}

export function normalizeHexColor(color: string): string {
  if (!isValidHexColor(color)) return color
  const hex = color.slice(1).toUpperCase()
  if (hex.length === 3) return `#${hex[0]}${hex[0]}${hex[1]}${hex[1]}${hex[2]}${hex[2]}`
  return `#${hex}`
}

export function applySvgColorMap(svgContent: string, colorMap: ColorMap): string {
  if (!svgContent || Object.keys(colorMap).length === 0) return svgContent
  const safe = sanitizeColorMap(colorMap)
  if (Object.keys(safe).length === 0) return svgContent
  // Build normalized lookup: uppercase key → target value
  const lookup = new Map<string, string>()
  for (const [src, dst] of Object.entries(safe)) {
    lookup.set(normalizeHexColor(src), dst)
  }
  return svgContent.replace(
    new RegExp(SVG_COLOR_ATTR_RE.source, SVG_COLOR_ATTR_RE.flags),
    (full, attr, color) => {
      const norm = normalizeHexColor(color)
      const target = lookup.get(norm)
      return target ? `${attr}="${target}"` : full
    },
  )
}

export function sanitizeColorMap(colorMap: ColorMap): ColorMap {
  const result: ColorMap = {}
  for (const [k, v] of Object.entries(colorMap)) {
    if (isValidHexColor(k) && isValidHexColor(v)) result[k] = v
  }
  return result
}
