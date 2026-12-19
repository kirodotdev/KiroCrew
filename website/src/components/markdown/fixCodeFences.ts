/**
 * Apply the renderer's repairs for malformed or ambiguous fenced-code syntax.
 *
 * This is pure and intentionally independent of React so the file Preview and
 * the Edit outline worker can prepare source with the same rules.
 */
export function fixCodeFences(source: string): string {
  // Escape bare "N." lines so markdown doesn't render them as ordered lists.
  // CommonMark: 0-3 leading spaces = list item, 4+ = indented code block.
  // Tracks backtick and tilde fences with length matching per CommonMark spec.
  let inFence = false
  let fenceMarker = ''
  source = source.replace(/^( {0,3}(```+|~~~+)[\w+#-]*.*|( {0,3}\d+)\.([ \t\r]*))$/gm, (match, _, fence, num, trail) => {
    if (fence) {
      if (!inFence) { inFence = true; fenceMarker = fence }
      else if (
        fence[0] === fenceMarker[0] &&
        fence.length >= fenceMarker.length &&
        /^[ \t\r]*$/.test(match.slice(match.indexOf(fence) + fence.length))
      ) { inFence = false }
      return match
    }
    if (inFence || num === undefined) return match
    return num + '\\.' + trail
  })
  // Ensure blank line before opening fences that are glued to preceding text.
  // The info string may be a tag (FENCE_OPEN's tag rule in useBlockAssembler,
  // after optional whitespace) plus an optional `{...}` attribute block, and
  // nothing more: a ``` run followed by more words is a mid-sentence mention,
  // and moving it onto its own line would open a fence over the prose after it.
  // Indentation alone is not glued text: it is how a list item holds its fence,
  // and moving that fence to column 0 would take it out of the item.
  source = source.replace(/([^\n])(\n?)(```(?:[ \t]*[^`\s]+)?(?:[ \t]+\{[^`\n]*\})?[ \t\r]*\n)/g, (match, pre, nl, fence, at: number, input: string) =>
    nl || /^[ \t]*$/.test(input.slice(input.lastIndexOf('\n', at) + 1, at + 1)) ? match : pre + '\n\n' + fence
  )
  // Split closing fences glued to trailing text: ```358KB → ```\n358KB
  // Preserves valid opening fences (```diff, ``` python, ```c++, ```asp.net)
  // via negative lookahead: optional info-string whitespace may precede a tag
  // that starts with a letter and continues as a backtick-free info string,
  // while a size like ```358KB still splits.
  // An indented fence (inside a list item) splits too, with the split line at
  // the fence's indentation so both stay in the item. An indented line whose
  // rest holds another ``` run is inline code (```npm i``` then ...), left alone.
  source = source.replace(/^([ \t]*)(```)(?!\s*[a-zA-Z][^`]*$)(.+)$/gm, (line, indent: string, fence: string, rest: string) =>
    indent && rest.includes('```') ? line : indent + fence + '\n' + indent + rest
  )
  // Split opening fences glued to uppercase text. The split line keeps the
  // fence's indentation, so a fence inside a list item stays in that item.
  source = source.replace(/(^[ \t]*)?```([A-Z])/gm, (_, indent: string | undefined, c: string) =>
    indent === undefined ? '```\n' + c : indent + '```\n' + indent + c
  )
  return source
}
