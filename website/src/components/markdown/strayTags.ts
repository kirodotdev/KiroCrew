import { maskInlineCode } from '../../hooks/useBlockAssembler'

export const MCWIDGET_STRIP_RE = /<mcwidget[\s\S]*?<\/mcwidget>|<mcwidget[\s\S]*$/g

// Anthropic tool-use protocol markup occasionally leaks into the visible
// text stream (model emits a literal `<tool_use>...</tool_use>` block alongside
// the real ACP tool call). The wrapper element is unknown to the markdown
// renderer, so the JSON body — including its escaped `\n` literals — collapses
// into a single unbroken paragraph, fragmenting the surrounding markdown.
// Mirror MCWIDGET_STRIP_RE: catch complete tag pairs and unclosed openers
// (mid-stream).
export const TOOL_USE_STRIP_RE = /<tool_use[\s\S]*?<\/tool_use>|<tool_use[\s\S]*$/g

/**
 * The `[start, end)` ranges of stray protocol tags (`<mcwidget>`, `<tool_use>`)
 * that leak through to a markdown block, leaving any tag mentions that appear
 * inside inline-code spans (e.g. when the agent is documenting the syntax).
 *
 * Builds a per-line inline-code mask and runs the strip regex against the
 * masked text. The mask preserves offsets, so match indices are valid against
 * the original.
 *
 * `openMarker` is a fast-path substring check to skip work when the tag is
 * not present at all. `stripRe` is the actual matcher; it must be a global
 * regex with sticky-safe semantics (advance lastIndex on zero-length match).
 */
export function strayTagRanges(content: string, openMarker: string, stripRe: RegExp): Array<[number, number]> {
  if (!content.includes(openMarker)) return []
  const masked = content.split('\n').map(l => maskInlineCode(l)).join('\n')
  if (!masked.includes(openMarker)) return []
  const ranges: Array<[number, number]> = []
  stripRe.lastIndex = 0
  let m: RegExpExecArray | null
  while ((m = stripRe.exec(masked)) !== null) {
    ranges.push([m.index, m.index + m[0].length])
    if (m[0].length === 0) stripRe.lastIndex++
  }
  return ranges
}

/** `content` with the stray tags of one kind cut out (see `strayTagRanges`). */
export function stripStrayTags(content: string, openMarker: string, stripRe: RegExp): string {
  const ranges = strayTagRanges(content, openMarker, stripRe)
  if (ranges.length === 0) return content
  let out = ''
  let pos = 0
  for (const [start, end] of ranges) {
    out += content.slice(pos, start)
    pos = end
  }
  return out + content.slice(pos)
}
