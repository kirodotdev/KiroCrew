/** Shared file-token utilities used by send() and renderUserContent(). */

import { decodeLocalPath } from './urlTransform'
import { WINDOWS_SHAPED_PATH_RE, backslashIsSeparator, pathBasename, uploadDisplayName } from './pathBasename'

export const IMG_EXT = /\.(png|jpe?g|gif|webp|bmp|svg)$/i

/** Video containers the upload boundary accepts, mirroring `_ALLOWED_VIDEO_EXT`
 *  in `dashboard/handlers/files.py`. Kept in sync deliberately: this drives the
 *  client's cap decision, and a client that is more permissive than the server
 *  only produces uploads that die at the door. */
export const VIDEO_EXT = /\.(mp4|m4v|mov|webm)$/i

/** A served MB ceiling (`upload_max_mb`, or `knowledge_upload_max_mb`, which
 *  may be fractional), or null when the gateway did not serve a usable figure.
 *  Null means there is no limit to show or pre-check against -- the server
 *  enforces its own ceiling regardless -- and no default stands in for it. */
export function servedUploadMb(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : null
}

/** Parse file paths from message meta or [attached_file N] patterns in content. */
export function parseFiles(content: string, meta?: Record<string, unknown>): string[] {
  const metaFiles = (meta?.files || []) as string[]
  return metaFiles.length
    ? metaFiles
    : (content.match(/\[attached_file \d+\] (\S+)/g) || []).map(s => s.replace(/\[attached_file \d+\] /, ''))
}

/** Per-path display label: the shortest trailing path segments that make the
 *  label unique across `paths` (e.g. two `report.docx` in different dirs become
 *  `q3/report.docx` and `q4/report.docx`).
 *
 *  Widens until unique rather than stopping at two segments. Two paths that
 *  share their last TWO segments -- `/a/x/report.docx` and `/b/x/report.docx` --
 *  both collapsed to `x/report.docx`, so two distinct attachments rendered with
 *  the same chip label AND the same `mentionMap` key: the second overwrote the
 *  first, and clicking either chip opened whichever path won.
 *
 *  A Windows-shaped path (`C:\a\report.docx`, `\\host\share\x.md`) splits on
 *  both `\` and `/`, so it labels by its file name rather than as one giant
 *  segment; a POSIX path splits on `/` alone, because there `\` is a legal
 *  file-name character. Labels join their segments with `/` either way, the
 *  same spelling the composer shows. Map keys stay the original paths. */
export function buildFileLabels(paths: string[]): Map<string, string> {
  const map = new Map<string, string>()
  const partsOf = new Map(paths.map(p => [p, p.split(backslashIsSeparator(p) ? /[\\/]/ : '/')]))
  const labelAt = (p: string, depth: number) => {
    const parts = partsOf.get(p) ?? [p]
    return parts.slice(Math.max(0, parts.length - depth)).join('/') || p
  }
  const maxDepth = Math.max(1, ...paths.map(p => (partsOf.get(p) ?? []).length))
  for (const p of paths) {
    let depth = 1
    while (depth < maxDepth && paths.some(q => q !== p && labelAt(q, depth) === labelAt(p, depth))) {
      depth += 1
    }
    map.set(p, labelAt(p, depth))
  }
  // A dashboard upload is labelled by the name it was attached as, whatever the
  // widening gave it: its parent segments are the host's upload folder. A name
  // another label already holds gets a counter (`notes.txt (2)`), so every
  // label stays unique.
  const taken = new Set(paths.filter(p => uploadDisplayName(p) === null).map(p => map.get(p)))
  for (const p of new Set(paths)) {
    const name = uploadDisplayName(p)
    if (name === null) continue
    let label = name
    for (let n = 2; taken.has(label); n += 1) label = `${name} (${n})`
    taken.add(label)
    map.set(p, label)
  }
  return map
}

export interface ResolvedFileSegment {
  /** Display text with every attachment reference normalized to an `@label` token (embedded) or stripped (standalone). */
  display: string
  /** `@label` (without the leading @) -> full path, for files referenced inline IN THIS content. */
  mentionMap: Map<string, string>
  /** Standalone-upload paths whose token appears IN THIS content — render as cards. Does NOT include files that are absent from this content (the caller decides those at message level, to avoid per-segment duplication). */
  cardPaths: string[]
  /** Display label per path (basename, disambiguated). */
  labels: Map<string, string>
}

/** The separator `replaceTokens` puts between an inline marker's path and a
 *  trailer the mention boundary accepted (a punctuation run or `:line`), so
 *  the path always ends at whitespace -- and, on the other side, between an
 *  opening wrapper and the marker (`(` + SEP + `[attached_file 1] …`), so the
 *  marker always STARTS after whitespace, which the chat-title stripper
 *  requires before it will replace a marker with its file name (fork Opus
 *  review). A HAIR SPACE (U+200A), not an ASCII
 *  one: every marker reader treats it as whitespace (JS `\s`, Python
 *  `isspace()`), yet it is distinguishable from a space the user typed
 *  (`check @a.txt , please`), so the renderer can drop exactly the
 *  separator and never the user's own spacing (fork GPT review). */
export const MARKER_TRAILER_SEP = String.fromCharCode(0x200a)

/**
 * Normalize a user-message text segment for rendering attachments consistently.
 *
 * Single source of truth for how attachment references become display. Both a
 * file the user wove into a sentence (an @-mention) and a bare upload serialize
 * to the SAME `[attached_file N] /path` plumbing in the persisted message, and
 * the server stores that token form in `content` while ALSO keeping
 * `meta.files` — so we cannot branch on `meta.files`, and the token itself does
 * not say which it was. The distinguishing signal is POSITION:
 *
 *   - A token embedded in a line with other text -> inline `@label` chip.
 *   - A token alone on its line -> standalone upload, stripped from the text and
 *     returned in `cardPaths` for the caller to render as a block card.
 * Path resolution is LOSSLESS: the token's number N is the 1-based index into
 * `orderedFiles`, so `orderedFiles[N-1]` recovers a path even when it contains
 * spaces (the serialized `[attached_file N] path` form is not whitespace-
 * delimited) AND even when earlier attachments are images (N indexes the
 * ORIGINAL list, so an image preceding a spaced-filename document still
 * resolves correctly). The whitespace-bounded `\S+` capture is used only as a
 * fallback when N is out of range (e.g. no-meta history replay where
 * `orderedFiles` was itself parsed from the tokens).
 *
 * SEGMENT-SCOPED: `cardPaths` contains ONLY standalone uploads whose token is
 * present in this `content`. Files in `orderedFiles` that are not referenced
 * here at all are NOT emitted — a message split into multiple segments (paste
 * tokens) would otherwise re-emit every unreferenced attachment in every
 * segment. The caller renders truly-unreferenced attachments exactly once at
 * message level via findUnreferencedAttachments.
 *
 * `orderedFiles` is the ORIGINAL ordered attachment list (as persisted / as
 * `meta.files`, IMAGES INCLUDED) so token indices line up. Images are filtered
 * out of `cardPaths` on OUTPUT only (they render as inline `![image]()`
 * markdown, never as file cards); an image referenced by an embedded token is
 * likewise never added to mentionMap.
 */
export function resolveFileSegment(content: string, orderedFiles: string[]): ResolvedFileSegment {
  const labels = buildFileLabels(orderedFiles)
  const mentionMap = new Map<string, string>()
  const cardPaths: string[] = []
  const seen = new Set<string>()

  const markerRe = /\[attached_file (\d+)\]([^\S\n]+)/g
  let display = ''
  let lastIdx = 0
  let m: RegExpExecArray | null
  while ((m = markerRe.exec(content)) !== null) {
    const n = parseInt(m[1], 10)
    const pathStart = m.index + m[0].length
    const indexed = n >= 1 && n <= orderedFiles.length ? orderedFiles[n - 1] : undefined
    let path: string
    let pathEnd: number
    if (indexed && content.startsWith(indexed, pathStart)) {
      // Lossless: the real path (possibly with spaces) sits verbatim at pathStart.
      path = indexed
      pathEnd = pathStart + indexed.length
    } else {
      // Fallback: whitespace-bounded capture (no-meta replay / index mismatch).
      const rest = content.slice(pathStart)
      const wsIdx = rest.search(/\s/)
      path = wsIdx === -1 ? rest : rest.slice(0, wsIdx)
      pathEnd = pathStart + path.length
    }

    // Embedded when non-whitespace text sits on the SAME line as the token.
    const beforeSlice = content.slice(0, m.index)
    const afterSlice = content.slice(pathEnd)
    const lineBefore = beforeSlice.slice(beforeSlice.lastIndexOf('\n') + 1)
    const nlAfter = afterSlice.indexOf('\n')
    const lineAfter = nlAfter === -1 ? afterSlice : afterSlice.slice(0, nlAfter)
    const embedded = lineBefore.trim().length > 0 || lineAfter.trim().length > 0
    // A path missing from `orderedFiles` falls back to its file name; when that
    // name already labels a different path's chip, the full path labels this
    // one so each chip keeps its own mentionMap entry.
    const shortLabel = labels.get(path) || pathBasename(path) || path
    const taken = mentionMap.get(shortLabel)
    const label = taken !== undefined && taken !== path ? path : shortLabel
    const isImage = IMG_EXT.test(path)

    // A separator right before the marker is `replaceTokens`' own (after an
    // opening wrapper); drop exactly it so `(@a.txt)` reads as typed.
    const before = content.slice(lastIdx, m.index)
    display += before.endsWith(MARKER_TRAILER_SEP) ? before.slice(0, -MARKER_TRAILER_SEP.length) : before
    if (embedded && !isImage) {
      mentionMap.set(label, path)
      display += `@${label}`
      // `replaceTokens` separates a path from a punctuation / `:line` trailer
      // with MARKER_TRAILER_SEP to keep the marker whitespace-terminated; drop
      // exactly that character so `@a.txt, please` reads as typed, while a
      // space the user typed before punctuation stays.
      if (content.startsWith(MARKER_TRAILER_SEP, pathEnd)) pathEnd += MARKER_TRAILER_SEP.length
    } else if (!embedded && !isImage) {
      cardPaths.push(path)
      // Drop a trailing newline the standalone token owns so it leaves no blank
      // line; if it had a leading newline instead, drop that from the output.
      if (afterSlice.startsWith('\n')) pathEnd += 1
      else if (content[m.index - 1] === '\n') display = display.slice(0, -1)
    } else {
      // Image token: drop it silently (images render via ![image]() markdown).
      if (afterSlice.startsWith('\n')) pathEnd += 1
      else if (content[m.index - 1] === '\n') display = display.slice(0, -1)
    }
    seen.add(path)
    lastIdx = pathEnd
    markerRe.lastIndex = pathEnd
  }
  display += content.slice(lastIdx)

  // Recover any `@relative` mentions already present (fresh optimistic bubble),
  // for non-image files not already resolved from a token above. A label a
  // marker already claimed keeps its marker's path, so recovery cannot point
  // that chip at a different file with the same name.
  const notSeen = orderedFiles.filter(p => !seen.has(p) && !IMG_EXT.test(p))
  buildRelMap(notSeen, display).forEach((fullPath, suffix) => {
    if (!mentionMap.has(suffix)) mentionMap.set(suffix, fullPath)
  })

  return { display, mentionMap, cardPaths, labels }
}

/**
 * Message-level companion to resolveFileSegment: given the full (paste-collapsed)
 * message text and the ORIGINAL ordered attachment list (as persisted / as
 * `meta.files`, images included), return the non-image attachments that are not
 * referenced anywhere in the text — neither by an `[attached_file N]` token nor
 * by an `@relative` mention. The caller renders these exactly once as cards, so
 * a message split into multiple segments (paste tokens) can't duplicate them.
 *
 * CRITICAL: token number N indexes `orderedFiles` (the original list) — the same
 * list resolveFileSegment indexes with files[N-1]. It is NOT the image-filtered
 * list, so a mixed image+file upload probes the correct token. Non-image
 * filtering is applied only to the RESULT.
 */
export function findUnreferencedAttachments(text: string, orderedFiles: string[]): string[] {
  const referenced = new Set<string>()
  // ONE rel map over ALL files (fork GPT review): probing each path alone
  // gives the prefix-sibling rule an empty candidate set, so `report`
  // matched a staged sibling `report,`'s own mention via the punctuation
  // boundary, was counted referenced, and its attachment card was hidden.
  // The single map is the same shape the send path uses, so rendering and
  // serialization agree about which file a mention binds to.
  const mentionReferenced = new Set(buildRelMap(orderedFiles, text).values())
  orderedFiles.forEach((p, i) => {
    const n = i + 1
    if (text.includes(`[attached_file ${n}]`)) { referenced.add(p); return }
    if (mentionReferenced.has(p)) referenced.add(p)
  })
  return orderedFiles.filter(p => !IMG_EXT.test(p) && !referenced.has(p))
}

/**
 * Image companion to findUnreferencedAttachments, applied to the CONTENT rather
 * than returned as a list: every image on `meta.files` that the text never
 * shows is re-emitted as a producer-form `![image](dest)` line ahead of it, so
 * the bubble renders the picture the way a main-chat send always has.
 *
 * Exists for rows already on disk. Until ChatPane adopted prepareSendPayload
 * it shipped the typed text verbatim and parked every attachment — images
 * included — on `meta.files`, a shape the renderer reads for FILE cards only
 * (resolveFileSegment drops image tokens on the promise that images arrive as
 * markdown). Those member-DM and split-pane rows carry no such markdown, so
 * their screenshots rendered as nothing. A main-chat row is untouched: its
 * `meta.files` never holds an image (prepareSendPayload keeps `filePaths`
 * image-free), and a row whose markdown already names the path is left alone,
 * so a healed row and a freshly sent one draw identically.
 */
// Characters that break CommonMark's UNWRAPPED destination grammar: ASCII
// whitespace/control, and `(`/`)` (an unbalanced paren ends the destination
// early). A literal `%` is NOT in this set -- `%` is an ordinary destination
// character to the parser (confirmed: `remark-parse` returns
// `/a%20copy.png` untouched as the image `url`), and the real img-src sink
// (ImgWithFallback) keys its decode on whether the SOURCE TEXT was
// `<...>`-wrapped, not on `%`'s presence -- so an unwrapped `%` destination
// already resolves to the exact, byte-identical on-disk path today. Only
// this grammar-breaking subset makes a raw `](path)` spelling unparseable
// and in need of repair; `mdImageDest` itself still escapes `%` (to `%25`)
// for freshly-produced wrapped destinations, which is a separate concern
// from what already renders.
const BREAKS_UNWRAPPED_DEST_RE = /[\s()]/

/** Whether `p`'s raw, unwrapped `](p)` spelling is NOT a destination
 *  CommonMark can parse -- the condition restoreUnreferencedImages repairs.
 *  Narrower than "mdImageDest(p) !== p": a path whose only escape-worthy
 *  character is `%` still parses fine unwrapped and must be left alone. */
function needsDestRepair(p: string): boolean {
  return BREAKS_UNWRAPPED_DEST_RE.test(normalizeWindowsPath(p))
}

export function restoreUnreferencedImages(content: string, meta?: Record<string, unknown>): string {
  const files = Array.isArray(meta?.files) ? (meta.files as unknown[]).filter((p): p is string => typeof p === 'string') : []
  let out = content
  // A path needs wrapping when its raw spelling breaks CommonMark's unwrapped
  // destination grammar (a space, `(`, `)`): then its RAW `](path)` spelling is
  // not a destination CommonMark can parse, so a stored `![image](/a b.png)`
  // line renders as the literal markdown source instead of the picture (issue
  // #22401 - a data home or uploads dir with a space in it is the common
  // trigger). An older surface that emitted the raw path (before mdImageDest),
  // or any content that reached us unwrapped, leaves exactly such a broken
  // line. Repair it in place to the wrapped form the renderer draws, so the
  // fix also heals rows already on disk. A path whose only unsafe character is
  // `%` is deliberately excluded (needsDestRepair) -- it already renders.
  for (const p of files) {
    if (!IMG_EXT.test(p) || !needsDestRepair(p)) continue
    const dest = mdImageDest(p)
    if (dest === p) continue // already a safe, renderable destination
    out = out.split(`](${p})`).join(`](${dest})`)
  }
  // "Named" means a RENDERABLE `](dest)` destination is present. Two spellings
  // can legitimately be in `out` for the same path, and both must count:
  //  - the wrapped `mdImageDest(p)` form -- what every live producer writes
  //    for any path outside the safe subset (non-ASCII, `+`, `,`, `'`, `&`,
  //    `%`, a space, parens, ...), and what the repair loop above rewrites a
  //    broken grammar-breaking line to;
  //  - the raw unwrapped `p` form -- correct for a safe path (mdImageDest(p)
  //    === p, so the two spellings coincide), and for a %-only path, which
  //    the repair loop deliberately leaves unwrapped because it already
  //    renders (see needsDestRepair above). A grammar-breaking path never
  //    reaches this unwrapped check as "named", because any broken raw
  //    occurrence was already rewritten to the wrapped form above.
  //  Checking ONLY the unwrapped form (as a prior revision of this fix did)
  //  missed every producer-wrapped non-%-only path (café.png, a+b.png, ...)
  //  and duplicated the image on every render (Design Review BLOCK). A bare
  //  substring test is deliberately avoided: a caption that merely mentions
  //  the path in prose ("compare with /tmp/a.png") must not suppress it.
  const named = (p: string) => out.includes(`](${mdImageDest(p)})`) || (!needsDestRepair(p) && out.includes(`](${p})`))
  const missing = files.filter(p => IMG_EXT.test(p) && !named(p))
  if (!missing.length) return out
  const imgMd = missing.map(p => `![image](${mdImageDest(p)})`).join('\n')
  return [imgMd, out].filter(Boolean).join('\n\n')
}

/** Every `@rel` spelling the send path accepts for `p`: its trailing path
 *  suffixes, LONGEST first (`/repo/src/a.ts` -> `repo/src/a.ts`, `src/a.ts`,
 *  `a.ts`). `buildRelMap` tries them in this order, and the queued-cancel
 *  restore picks one from the same set, so a mention the restore writes is one
 *  the next send resolves. */
function pathSuffixes(p: string): string[] {
  const segs = p.split('/')
  return segs.slice(1).map((_, i) => segs.slice(i + 1).join('/'))
}

/** `p` relative to the project root `project`, or undefined when `p` is not
 *  under it. The same strip `makeRelative` (FilePickerMenu) applies to the
 *  normalized project root, which is the spelling the picker inserts and the
 *  only one the composer revives a chip for after its mention is deleted and
 *  brought back (undo). Kept here rather than imported so this module stays
 *  free of component imports. */
function projectRelative(p: string, project?: string): string | undefined {
  if (!project) return undefined
  const root = normalizeWindowsPath(project)
  const r = /[/\\]$/.test(root) ? root : root + (root.includes('\\') && !root.includes('/') ? '\\' : '/')
  return p.startsWith(r) ? p.slice(r.length) : undefined
}

/** Walk path segments to find the shortest @suffix present in text.
 *  Matching uses `mentionTokenRegex` -- the SAME boundary contract the
 *  reconciliation uses -- so a mention the reconciliation counts by its
 *  boundaries is one the send path finds too (fork GPT review: a punctuated
 *  mention, ordinary prose, was retained by reconciliation but missed by
 *  `tokenRegex`'s whitespace-only trailing boundary, so `prepareSendPayload`
 *  classified the file unreferenced and appended a duplicate standalone
 *  `[attached_file N]` marker while the mention text sat unreplaced).
 *  Separator spellings are NOT folded here (as on main): a Windows mention
 *  spelled with `\` stays staged by the reconciliation but is not replaced
 *  inline, so the file is still attached, as its own marker line. */
export function buildRelMap(paths: string[], text: string): Map<string, string> {
  const map = new Map<string, string>()
  const suffixesOf = pathSuffixes
  for (const p of paths) {
    // Sibling candidate set for the prefix rule: every OTHER path's own
    // suffixes. A suffix of p that a longer sibling suffix literally extends
    // then gets the strict boundary and cannot claim the sibling's mention.
    const others = paths.filter(q => q !== p).flatMap(suffixesOf)
    for (const suffix of suffixesOf(p)) {
      if (mentionTokenRegex(suffix, '', others).test(text) && !map.has(suffix)) { map.set(suffix, p); break }
    }
  }
  return map
}

/** THE prefix-sibling rule, defined once: when another candidate alias
 *  literally EXTENDS the one under test
 *  (`report` vs `report,` -- both legal filenames), a trailing punctuation
 *  character can be the LONGER sibling's own name, so the shorter alias falls
 *  back to the strict whitespace/end-only boundary and can never bind text
 *  that belongs to the sibling. Works on bare rels and on `@`-prefixed
 *  aliases alike -- callers just pass one form consistently per call. Used by
 *  ChatPage's reconciliation/strip (via its `boundaryFor` delegate) AND the
 *  send path below, so the composer, the staleness check and the sent payload
 *  can never disagree about which file a mention binds to. */
export function mentionBoundaryFor(fullAlias: string, others?: ReadonlySet<string> | readonly string[]): string {
  // The hazard exists only when the sibling's EXTRA characters could
  // themselves be read as the shorter alias's trailing boundary (`report`
  // vs `report,`, `report` vs `report:1`). A sibling that extends with
  // characters the permissive boundary can never consume (`.env` vs
  // `.env.local`, `main.ts` vs `main.tsx`) can never donate its mention to
  // the shorter alias -- forcing strict there protected nothing and cost
  // the attachment: an ordinary `@.env,` stopped matching and the still-
  // intended file silently unstaged and dropped from the send (fork Opus
  // review).
  // The sibling's extra characters are hazardous exactly when the PERMISSIVE
  // boundary would consume them as the shorter alias's trailer: a punctuation
  // run to the end of the name (`report,`), or `:digits` followed by nothing,
  // or by such a run (`report:42`, `report:42,`). These are `mentionBoundary`'s
  // two non-whitespace alternatives, anchored -- a `:digits` tail the boundary
  // cannot finish consuming (`report:42.md`, `report:4x`) protects nothing,
  // and forcing strict there only cost the shorter file its attachment (fork
  // GPT review; completes the consumability rule above).
  const unsafe = others && [...others].some(o => extendsConsumably(fullAlias, o))
  return unsafe ? strictMentionBoundary : mentionBoundary
}

/** True when `longer` extends `shorter` with characters the PERMISSIVE
 *  boundary could consume as `shorter`'s trailer -- a punctuation run to the
 *  end of the name (`report` -> `report,`), or `:digits` ending the name or
 *  followed by such a run (`report:42`, `report:42,`). This is the one
 *  hazard test behind the prefix-sibling rule: `mentionBoundaryFor` uses it
 *  to force the strict boundary onto the SHORTER staged alias, and the
 *  revival guard uses it in the opposite direction -- a LONGER unstaged
 *  candidate whose occurrence is explainable as a staged file's own mention
 *  plus typed punctuation is not unambiguous evidence and must not revive
 *  (fork GPT review): without it, typing a comma after a staged `@report`
 *  silently re-attached the deleted sibling `report,`. */
export function extendsConsumably(shorter: string, longer: string): boolean {
  return longer.length > shorter.length && longer.startsWith(shorter) &&
    /^(?:[,.!?;:)\]}`"']+(?=\s|$)|:\d+(?=\s|$|[,.!?;:)\]}`"']+(?:\s|$)))/.test(longer.slice(shorter.length))
}

/** Boundary-parity matcher for `@token` mentions: matches under the shared
 *  `leadingMentionBoundary` / `mentionBoundary` contract (see their
 *  definitions below), so the reconciliation, the remove-chip strip and
 *  send serialization can never disagree about
 *  what is a mention. The left boundary is a CAPTURE GROUP, not a
 *  lookbehind: lookbehind is a `SyntaxError` at `new RegExp` time on
 *  Safari < 16.4, and this is a runtime `new RegExp` from a string that no
 *  bundler down-levels, so it would take the render/send path down on a
 *  supported browser. Consumers that REPLACE must therefore re-emit group 1
 *  -- see `replaceTokens`, which follows this convention; `.test()` callers
 *  are unaffected. `others`
 *  is the sibling candidate set for the prefix rule (`mentionBoundaryFor`):
 *  without it a `g`-flag replace of `report` would also rewrite the HEAD of
 *  a staged sibling `report,`'s own mention, binding that text -- and its
 *  attachment -- to the wrong file. */
export function mentionTokenRegex(token: string, flags = '', others?: ReadonlySet<string> | readonly string[]): RegExp {
  const escaped = token.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return new RegExp(`(${leadingMentionBoundary})@${escaped}(?=${mentionBoundaryFor(token, others)})`, flags)
}

/** Replace @rel tokens in text using a replacer function. */
export function replaceTokens(
  text: string, paths: string[], relMap: Map<string, string>,
  replacer: (fullPath: string, idx: number) => string,
): string {
  let result = text
  paths.forEach((p, i) => {
    const rel = [...relMap.entries()].find(([, v]) => v === p)?.[0]
    if (!rel) return
    // Re-emit group 1 (the captured leading boundary): mentionTokenRegex
    // matches the whitespace/start (plus an optional opening wrapper) before
    // `@`, so dropping it would eat the separator. The sibling rels in
    // `relMap` ride along as the prefix-rule candidate set -- a `g`-flag
    // replace of `report` must never rewrite the head of a staged sibling
    // `report,`'s own mention. Same boundary contract as buildRelMap above,
    // so a mention found there is always replaced here, and only there.
    const others = [...relMap.keys()].filter(r => r !== rel)
    const rep = replacer(p, i)
    if (rep !== '') {
      // A marker's path must END at whitespace or end of text: that is the
      // wire contract every reader of `[attached_file N] <path>` holds -- the
      // queue-edit pruner's span match, the text-only `parseFiles` fallback
      // (steer rows), the renderer's no-index fallback. A mention accepted
      // with a punctuation or `:line` trailer (`@a.txt, please`) would
      // otherwise glue that trailer to the path (`/repo/a.txt,`), so the
      // pruner keeps an attachment an edit deleted and a fallback resolves a
      // file that does not exist (fork Opus review). MARKER_TRAILER_SEP
      // separates them; `resolveFileSegment` drops exactly one on each side.
      // That drop is exact because a separator is ALSO emitted when the
      // neighbouring character is itself a hair space the user typed or
      // pasted (fork GPT review): the wire then carries theirs plus ours,
      // the renderer removes only ours, and a lone separator beside a marker
      // is always a generated one.
      const needsSep = (ch: string | undefined) => ch !== undefined && (ch === MARKER_TRAILER_SEP || !/\s/.test(ch))
      result = result.replace(mentionTokenRegex(rel, 'g', others), (m: string, pre: string, ...rest: unknown[]) => {
        const at = (rest[rest.length - 2] as number) + m.length
        const whole = rest[rest.length - 1] as string
        return pre + (needsSep(pre.at(-1)) ? MARKER_TRAILER_SEP : '') + rep + (needsSep(whole[at]) ? MARKER_TRAILER_SEP : '')
      })
      return
    }
    // Empty replacement = the mention is DROPPED from the text (an image is
    // inlined as markdown instead of embedded as a marker). Drop it the way
    // the remove-chip strip does (fork Opus review): a wrapping pair goes
    // with it -- `(@shot.png)` must not leave a stray `()` as message text --
    // and so does a `:line` suffix, but the suffix only under the permissive
    // boundary, since under the strict one a longer sibling alias may own
    // those digits (same gate as the strip). An unpaired or mismatched
    // wrapper is re-emitted, same fallback as the strip: left in place like
    // any other punctuation.
    const boundary = mentionBoundaryFor(rel, others)
    // Regex literals' `.source`, not string constants -- the same AST-shape
    // i18n exemption the shared boundary constants rely on. Both alternatives
    // carry exactly one capture group so the replacement callback's arity is
    // stable whichever fires.
    const lineSuffix = boundary === mentionBoundary ? /(:\d+)?/.source : /()/.source
    const esc = rel.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    result = result.replace(
      new RegExp(`(^|\\s)([($[{\`"']?)@${esc}${lineSuffix}([)\\]}\`"']?)(?=${boundary})`, 'g'),
      (_m, ws: string, open: string, _sfx: string, close: string) =>
        ws + (open && WRAPPER_CLOSER[open] === close ? '' : open + close),
    )
  })
  return result
}

export const WRAPPER_CLOSER: Record<string, string> = { '(': ')', '[': ']', '{': '}', '`': '`', '"': '"', "'": "'" }

/** Build send payload from raw input text and pending files. */
export interface SendPayload {
  txt: string        // LLM-facing content
  displayTxt: string // UI-facing content
  filePaths: string[]
  imgPaths: string[]
}

/** Windows path shapes the PRODUCER normalizes to forward slashes: drive
 *  letters and UNC shares. Deliberately WIDER than the consumer-side
 *  `WINDOWS_ABS_PATH_RE` (urlTransform.ts), and that asymmetry is the security
 *  design, not drift: this regex only ever sees paths returned by our own
 *  upload endpoint (trusted), while the consumer predicate classifies
 *  attacker-authorable markdown `src` values and must never admit a
 *  host-naming UNC shape. A UNC upload is emitted as `//host/share/…`, which
 *  reaches the renderer as a scheme-less relative URL and is validated against
 *  the gateway's trusted attachment roots server-side. */
const WIN_PRODUCER_PATH_RE = WINDOWS_SHAPED_PATH_RE

/** Windows' extended-length prefix on a drive path (`\\?\C:\…`).
 *  `Path.resolve()` keeps a prefix its input had, so a data home spelled with
 *  one hands back prefixed upload paths. Only the drive form is folded, as the
 *  server's own `_fold_extended_length_local` does: a share keeps its
 *  `\\?\UNC\` spelling (`//?/UNC/host/…`), because the server's UNC gate
 *  compares it by text against the data home, which keeps that spelling too. */
const EXTENDED_DRIVE_PREFIX_RE = /^\\\\\?\\(?=[A-Za-z]:\\)/

/** Forward-slash form of a Windows-shaped absolute path (drive letter / UNC),
 *  written without an extended-length drive prefix: kept, the prefix would read
 *  as a share whose host is `?` (`//?/C:/…`), which names no file.
 *  A path that is not Windows-shaped is returned untouched: on POSIX `\` is a
 *  legal filename character, so a blanket backslash rewrite would corrupt a
 *  real name (`weird\name.txt`) into a nonexistent nested path. */
export function normalizeWindowsPath(p: string): string {
  const plain = p.replace(EXTENDED_DRIVE_PREFIX_RE, '')
  return WIN_PRODUCER_PATH_RE.test(plain) ? plain.replace(/\\/g, '/') : p
}

/** Whether `p` carries a drive-letter or UNC prefix, checked directly against
 *  the path itself rather than via `normalizeWindowsPath(p) !== p` (fork GPT
 *  review) -- that comparison is false for a Windows-shaped path already
 *  spelled with forward slashes (`C:/repo` has nothing for the backslash
 *  rewrite to change), silently misclassifying it as POSIX and disabling
 *  every separator-fold gated on it. */
export function isWindowsShapedPath(p: string): boolean {
  return WIN_PRODUCER_PATH_RE.test(p) || WIN_FWD_UNC_RE.test(p)
}

/** Separator identity for mention matching (fork GPT review). On a
 *  Windows-shaped project every separator spelling of a rel names the SAME
 *  file (`\` cannot appear in a Windows filename), including mixed ones
 *  (`src\foo/bar.ts`), so matching folds `\` -> `/` on the text, the rel and
 *  the sibling aliases alike instead of enumerating spellings. The fold is a
 *  1:1 character substitution: an index in the folded text is the same index
 *  in the original, so a caller that edits text matches on the folded copy
 *  and cuts the original at the same positions. On POSIX `\` is a legal
 *  filename character, so the fold is the identity there. */
export const foldWinSep = (winShaped: boolean) => (s: string): string =>
  winShaped ? s.replace(/\\/g, '/') : s

/** Forward-slash spelling of a UNC prefix (`//host/`), recognized by
 *  `isWindowsShapedPath` only (fork GPT review). Deliberately NOT folded into
 *  WIN_PRODUCER_PATH_RE: that regex drives normalizeWindowsPath, whose job is
 *  `\` -> `/` on a PRODUCER path, and a `//`-spelled path is already in that
 *  form -- admitting it there would only start rewriting backslashes inside a
 *  POSIX filename (`//a/weird\name.txt`). Same "host plus a separator" shape
 *  the producer regex requires of `\\host`. */
const WIN_FWD_UNC_RE = /^\/\/[^\\/]+[\\/]/

/** Append a picked file to the pending-attachment list, deduped by canonical
 *  Windows path identity. The `@`-picker stages a native `C:\…` path while the
 *  tree context menu stages the normalized `C:/…` form of the SAME file; an
 *  exact-string check treats those as two files and the send carries duplicate
 *  attachment markers.
 *
 *  A matching entry that is NOT already canonical (a restored draft or a
 *  failed-send restore predating canonical staging) is REPLACED with the
 *  canonical form, not merely kept: token bookkeeping and remove-chip lookups
 *  key on the staged string, so a retained legacy `C:\…` entry would miss the
 *  `C:/…` token key and strand the `@` mention in the composer. POSIX paths
 *  are untouched either way. */
export function addPendingFile(prev: string[], path: string): string[] {
  const canon = normalizeWindowsPath(path)
  const idx = prev.findIndex(p => normalizeWindowsPath(p) === canon)
  if (idx === -1) return [...prev, canon]
  if (prev[idx] === canon) return prev
  const next = prev.slice()
  next[idx] = canon
  return next
}

/** Trailing boundary for a recorded `@rel` mention: whitespace, end-of-
 *  string, a RUN of one-or-more punctuation characters that is ITSELF
 *  followed by whitespace/end (`?!`, `).`  -- ordinary sentence-ending
 *  punctuation clusters, fork Opus review), or a colon-number suffix
 *  followed by whitespace/end (`:42`, a file:line reference, same
 *  review). A punctuation run is not enough on its own unless the WHOLE
 *  run is immediately followed by whitespace/end -- `.` is a legal,
 *  common mid-filename character (`README.md`), so treating it as a
 *  sufficient boundary by itself would match `@README` as a PREFIX of
 *  the unrelated, longer `@README.md` mention (fork GPT review). The
 *  `:line` suffix may itself sit against a closing wrapper --
 *  `(@src/main.ts:42)` is ordinary prose -- so the digit run also counts
 *  when a punctuation run (then whitespace/end) follows it (fork GPT
 *  review); a sibling file literally named with the `:digits` tail is
 *  protected by the prefix-sibling rule, not by this boundary. Shared
 *  between the reconciliation staleness check, the remove-chip strip
 *  and send serialization so they can never disagree about what counts as
 *  a boundary.
 *
 *  A REGEX LITERAL's `.source`, not a string constant: `no-literal-string`
 *  only inspects `Literal` nodes whose value is a string, and a regex
 *  literal's value is a RegExp, so this is exempt by AST shape rather than
 *  needing a content exclusion in the shared `eslint.i18n.config.js` (fork
 *  GPT review) -- the pattern itself has no natural-language words for a
 *  content-shape exemption to key on either way. */
export const mentionBoundary = /(?:\s|$|[,.!?;:)\]}`"']+(?=\s|$)|:\d+(?=\s|$|[,.!?;:)\]}`"']+(?:\s|$)))/.source

/** The strict, punctuation-free fallback boundary (`boundaryFor`, fork GPT
 *  review round 18) -- same `.source` construction and the same i18n-gate
 *  reasoning as `mentionBoundary` above. */
const strictMentionBoundary = /(?:\s|$)/.source

/** Leading boundary for a recorded `@rel` mention: start-of-string,
 *  whitespace, or either of those immediately followed by ONE opening-
 *  punctuation character -- `(@src/main.ts)`, a mention wrapped in
 *  parens, is an entirely ordinary way to reference a file inline, but
 *  the plain `(^|\s)` boundary this shared with `tokenRegex` never
 *  recognized it (fork GPT review, round 19), silently unstaging a
 *  still-intended attachment the moment its wrapping parenthesis made
 *  the leading boundary fail -- the same "nothing acted on this before
 *  the reconciliation effect existed" gap round 15 found on the
 *  trailing side. Quote and backtick wrappers (`` `@src/main.ts` ``,
 *  `"@src/main.ts"`) are admitted for the same reason as brackets
 *  (fork GPT review): code-formatting or quoting a still-valid mention
 *  is ordinary prose, and rejecting it silently unstaged the
 *  attachment; the trailing halves live in `mentionBoundary`'s
 *  punctuation class. Same `.source` construction as `mentionBoundary`
 *  above, for the same i18n-gate reason. */
export const leadingMentionBoundary = /(?:^|\s)[($[{`"']?/.source

/** Trailing `file:line` suffix the remove-chip strip consumes with a mention,
 *  so no bare `:42` is left behind. Same lookahead class as
 *  `mentionBoundary`'s punctuation run, so a wrapped `(@a.ts:42)` counts. */
export const MENTION_LINE_SUFFIX = /^:\d+(?=\s|$|[,.!?;:)\]}`"'])/

/** Markdown-safe destination for a local image path.
 *
 *  Raw paths break `![image](path)` in several ways (issue #3497):
 *  - CommonMark treats `\` before ASCII punctuation as an escape, so
 *    `C:\Users\me\.kiro\…` parses with `\.` collapsed to `.` — a mangled
 *    path. Windows accepts `/` in every file API, so drive-letter and UNC
 *    paths are emitted in forward-slash form (`\\host\share` → `//host/share`).
 *  - Whitespace or `(`/`)` ends a plain destination, and `<`, `>`, `\`
 *    terminate or escape inside CommonMark's `<…>` form.
 *
 *  The `<…>` wrap is also the PROVENANCE MARKER consumers key their decode
 *  on: a destination is emitted either as a conservative passthrough-safe
 *  subset (micromark leaves it byte-identical, decode is the identity) or
 *  wrapped — with `%` escaped to `%25` and `\`, `<`, `>` backslash-escaped —
 *  so exactly the wrapped form is percent-decoded after parsing. An unwrapped
 *  destination outside the safe subset can only be pre-existing history,
 *  which consumers must preserve verbatim (a legacy file literally named
 *  `photo%20copy.png` must not decode to `photo copy.png`).
 */
export function mdImageDest(p: string): string {
  const normalized = normalizeWindowsPath(p)
  if (/^[\w/.@:~-]*$/.test(normalized) && !normalized.includes('%')) return normalized
  const escaped = normalized.replace(/%/g, '%25').replace(/[\\<>]/g, c => '\\' + c)
  return `<${escaped}>`
}

/** Syntactic inverse of mdImageDest's `<…>` wrap: unwrap the angle brackets
 *  and undo the `\`, `<`, `>` escapes. Does NOT percent-decode — use
 *  mdImageDestToPath for the full inverse. */
export function unwrapMdImageDest(dest: string): string {
  const m = dest.match(/^<([\s\S]*)>$/)
  return m ? m[1].replace(/\\([\\<>])/g, '$1') : dest
}

/** Full inverse of mdImageDest for consumers that read the RAW markdown
 *  (pinned-prompt thumbnails, Mochi's sent-bubble parser): a `<…>`-wrapped
 *  destination is producer-emitted, so unwrap and percent-decode it; an
 *  unwrapped destination is either the passthrough-safe subset (decode is
 *  the identity, so skipping it changes nothing) or pre-existing history
 *  that must be preserved VERBATIM — a legacy file literally named
 *  `photo%20copy.png` must not decode to `photo copy.png`. */
export function mdImageDestToPath(dest: string): string {
  if (!/^<[\s\S]*>$/.test(dest)) return dest
  return decodeLocalPath(unwrapMdImageDest(dest))
}

export function prepareSendPayload(raw: string, pendingFiles: string[]): SendPayload {
  // All pending files (uploaded via button/drag-drop) are always included.
  // The @-token in text is used for display replacement, not as a gate.
  const files = [...new Set(pendingFiles)]
  const imgPaths = files.filter(p => IMG_EXT.test(p))
  const filePaths = files.filter(p => !IMG_EXT.test(p))
  const imgMd = imgPaths.map(p => `![image](${mdImageDest(p)})`).join('\n')
  const relMap = buildRelMap(files, raw)

  // Assign sequential indices to all non-image files, ordered by upload order.
  // Referenced files get lower indices, unreferenced get higher — but indices
  // may not be monotonically increasing in the rendered text if @-mentions
  // appear in a different order than the upload order.
  const referencedPaths = new Set([...relMap.values()])
  // Keep metadata in the same order as token numbers so backend consumers can
  // resolve [attached_file N] directly without scanning every path.
  const indexedFilePaths = [
    ...filePaths.filter(p => referencedPaths.has(p)),
    ...filePaths.filter(p => !referencedPaths.has(p)),
  ]
  const idxMap = new Map(indexedFilePaths.map((p, i) => [p, i + 1]))

  const llmRaw = replaceTokens(
    replaceTokens(raw, imgPaths, relMap, () => ''),
    filePaths, relMap, (p) => `[attached_file ${idxMap.get(p) ?? 0}] ${p}`,
  )
  const unreferenced = filePaths.filter(p => !referencedPaths.has(p))
  const unreferencedTokens = unreferenced.map(p => `[attached_file ${idxMap.get(p) ?? 0}] ${p}`).join('\n')
  const displayRaw = replaceTokens(raw, imgPaths, relMap, () => '')

  // Separate the pasted-image markdown from the typed text with a blank line
  // (a Markdown paragraph break) so the image renders in its own block and the
  // text drops to the next line, instead of flowing inline after the image (a
  // single '\n' is only a soft break). Applied to BOTH the LLM-facing `txt`
  // and the UI-facing `displayTxt`, so the *persisted* message keeps the break
  // on every surface that replays stored content — dashboard re-render after a
  // turn, gateway restart, Slack replay, exports — not just the in-memory
  // optimistic bubble. The extra blank line is safe for image attachment: the
  // ACP path (kiro-cli) extracts images in AcpClient._send_prompt by matching
  // the absolute file path and inlines them as a base64 `image` content block.
  // It is newline-agnostic and pulls the image into its own content block, so
  // the surrounding whitespace never changes what the model receives. The
  // caption keeps a single '\n' to its appended [attached_file N] tokens.
  const textBody = [llmRaw, unreferencedTokens].filter(Boolean).join('\n')
  return {
    txt: [imgMd, textBody].filter(Boolean).join('\n\n'),
    displayTxt: [imgMd, displayRaw].filter(Boolean).join('\n\n'),
    filePaths: indexedFilePaths,
    imgPaths,
  }
}

/** Producer-form image markdown line: `![image](dest)` alone on its line,
 *  where `dest` is exactly what mdImageDest emits — the conservative
 *  passthrough-safe subset, or the `<…>`-wrapped escaped form. Anchored to
 *  whole lines so an image the user wove into a sentence is left alone. */
/** One producer image line, sans anchors — a regex LITERAL so the word-bearing
 *  pattern text never sits in a string constant (i18n strict gate). */
const IMG_LINE_INNER = /!\[image\]\(((?:<(?:\\.|[^\\>])*>)|[\w/.@:~-]+)\)/
/** One producer image line, anchored to the whole string (per-line re-exec). */
const IMG_LINE_RE = new RegExp(`^${IMG_LINE_INNER.source}$`)
/** The producer's whole image block: `txt = [imgMd, textBody].join('\n\n')`
 *  puts every image line at the very START of the content, one per line,
 *  terminated by the join's blank line (or end of content when the body is
 *  empty). The terminator is consumed by the match so removing the block
 *  leaves the body byte-exact — including a body that itself begins with a
 *  newline (an expanded paste). */
const IMG_BLOCK_RE = new RegExp(`^(?:${IMG_LINE_INNER.source})(?:\n(?:${IMG_LINE_INNER.source}))*(?:\n\n|$)`)

/** Split the producer's leading image block off a sent message: `images` is
 *  the block's `![image](dest)` lines (no terminator), `body` the rest,
 *  byte-exact. A message that does not open with the block returns it whole
 *  as `body`. The inline paste-chip renderer draws plain spans, so it needs
 *  the images handed to the markdown renderer separately (#22401). */
export function splitLeadingImageBlock(content: string): { images: string; body: string } {
  const block = IMG_BLOCK_RE.exec(content)
  if (!block) return { images: '', body: content }
  return { images: block[0].replace(/\n+$/, ''), body: content.slice(block[0].length) }
}

/** A path shape the send path could actually have serialized: absolute POSIX
 *  (which also covers the producer's forward-slashed UNC form) or a Windows
 *  drive-letter path. Upload and picker paths are absolute, so a marker whose
 *  path is relative cannot be producer output — it is foreign text (a pasted
 *  transcript, a knowledge block) and must be left verbatim. */
const RESTORABLE_PATH_RE = /^(?:[/\\]|[A-Za-z]:[/\\])/

/** Composer state recovered from a queued message's serialized content. */
export interface RestoredComposerState {
  /** The typed text, with provably-lossless attachment markers stripped. */
  text: string
  /** Attachment paths (images included) to re-stage into pendingFiles. */
  files: string[]
  /** Path -> the `@rel` mention(s) the restore wrote back for it, in the
   *  shape the composer's alias bookkeeping records for a picked file, so a
   *  restored mention and its chip stay reconciled (deleting the mention
   *  unstages the chip; removing the chip strips the mention). Present only
   *  when an inline marker was restored. */
  aliases?: Record<string, string[]>
}

/** Every occurrence of the exact marker text `marker` in `text` that the send
 *  path could have written: it starts at the start of the text or after
 *  whitespace, and ends at whitespace or the end. MARKER_TRAILER_SEP is
 *  whitespace here, as it is for every marker reader. `inline` is true when
 *  other text shares the marker's line (the same position rule
 *  `resolveFileSegment` uses to tell a mention from a bare upload). */
function markerOccurrences(text: string, marker: string): Array<{ at: number; end: number; inline: boolean }> {
  const out: Array<{ at: number; end: number; inline: boolean }> = []
  for (let at = text.indexOf(marker); at !== -1; at = text.indexOf(marker, at + 1)) {
    const end = at + marker.length
    if (at > 0 && !/\s/.test(text[at - 1])) continue
    if (end < text.length && !/\s/.test(text[end])) continue
    const lineStart = text.lastIndexOf('\n', at - 1) + 1
    const nl = text.indexOf('\n', end)
    const rest = text.slice(lineStart, at) + text.slice(end, nl === -1 ? text.length : nl)
    out.push({ at, end, inline: rest.trim().length > 0 })
  }
  return out
}

/**
 * FALLBACK inverse of prepareSendPayload's attachment serialization, for
 * restoring a cancelled queued message into the composer.
 *
 * The PRIMARY restore path is ChatPage's send-side stash: `send()` records
 * the pre-serialization composer state ({typed text, staged files}) keyed by
 * the exact queued content, and `handleCancelQueued` restores from it
 * losslessly for every path shape. This parser covers the cases the stash
 * cannot — a reload, another tab, or a queue entry edited after send — and
 * its contract is strict: claim ONLY what is provably lossless, leave
 * everything else verbatim (never worse than the verbatim restore the base
 * behavior was).
 *
 * Provably lossless claims, and nothing more:
 *  - The producer's LEADING image block — `![image](dest)` lines at the very
 *    start of the content, one per line, ending at the `\n\n` paragraph
 *    break `prepareSendPayload` joins with (or at end of content). Claimed
 *    all-or-nothing: every line must recover an absolute image path, since
 *    the producer never emits anything else there. mdImageDest's `<…>` wrap
 *    makes each destination boundary exact, spaces included. An own-line
 *    image ANYWHERE ELSE is the user's own markdown and stays verbatim —
 *    position alone distinguishes producer output from user content.
 *  - An own-line `[attached_file N] <token>` whose remainder is a single
 *    whitespace-free token, with N ≥ 1 (the producer indexes from 1) and N
 *    unclaimed (the producer emits each index once) and the path absolute.
 *    Both possible readings — whole-line path vs path-plus-prose — are
 *    identical for this shape, so stripping the line and re-staging the path
 *    cannot corrupt either. The line vanishes; the path re-stages.
 *
 * Deliberately left VERBATIM, because their path boundary is not provable
 * from the wire text alone (any whitespace-bounded capture can truncate a
 * spaced path, staging a nonexistent file and re-sending the wrong one):
 *  - embedded (@-mention) markers sitting inline in prose, when the entry
 *    carries no attachment list (see `files` below);
 *  - own-line markers whose remainder contains whitespace — equally a spaced
 *    bare-upload path and a line-start mention followed by prose;
 *  - `[attached_dir N]` markers (always inline in prose);
 *  - marker-shaped text with relative paths, N ≤ 0, or duplicate N.
 * Claims are held in a list, never an N-indexed array, so malformed marker
 * text cannot build a sparse structure that throws mid-cancel and breaks
 * cancel entirely. Expanded paste blocks, knowledge blocks, and session-ref
 * links also stay in the text — their collapsed forms lived in drafts that
 * were cleared on send.
 *
 * The shape rules are only CANDIDATE generators. The final arbiter is a
 * byte-exact round trip: the claim stands only when re-serializing the
 * restored state (`prepareSendPayload(text, files).txt`) reproduces the
 * original content exactly; otherwise everything stays verbatim. That is
 * the literal definition of lossless, and it rejects what shape rules
 * cannot see locally — e.g. an own-line @-mention marker mid-text, which
 * would re-serialize as an appended token and reorder the user's words
 * around the attachment.
 *
 * `files` is the entry's own ORDERED non-image attachment list when the
 * server echoed one (slot-detail `queue[]` item or `queue_push` frame),
 * the same list `[attached_file N]` indexes on a user row: marker N names
 * `files[N-1]`. With it every claim is matched by EXACT text, so a path's
 * boundary is known, spaces included:
 *  - an own-line marker is a bare upload: the line goes, the path re-stages
 *    (`/tmp/My Report.pdf` whole — the shape the wire text alone could
 *    never prove);
 *  - a marker with other text on its line is an @-mention: every occurrence
 *    of it, with the MARKER_TRAILER_SEP the send put on either side, becomes
 *    `@<suffix>` and the path re-stages. The suffix is one of the path's
 *    trailing suffixes, the set `buildRelMap` resolves, that no other staged
 *    path shares: the path relative to `project` (the composer's own
 *    spelling, `@src/a.ts` for `src/a.ts` in the project, and the only one
 *    whose chip comes back when the mention is deleted and undone) when it
 *    qualifies, else the shortest that does. "Other staged paths" includes
 *    `alsoStaged`, the files already staged in the composer this restore
 *    merges into, so two cancelled cards naming `x/a.txt` and `y/a.txt`
 *    cannot both come back as `@a.txt` and bind to one file. A suffix another
 *    staged suffix extends with boundary-consumable characters (`report`
 *    beside `report,`, either way round) is refused as well, since
 *    `@report, please` would read as the longer file's mention. A path with
 *    no usable suffix is not claimed; its marker stays verbatim. Any suffix
 *    that resolves back to the same file sends the same bytes, which the
 *    arbiter checks.
 * `[attached_dir N]` markers stay verbatim either way. An entry without a
 * list (a legacy entry, an older gateway) takes the shape rules above
 * unchanged. The round-trip arbiter gates both paths.
 */
export function restoreQueuedContent(
  content: string, files?: readonly string[], alsoStaged?: readonly string[], project?: string,
): RestoredComposerState {
  const staged: string[] = []
  let text = content

  // Image lines are claimed ONLY as the producer's leading block, and only
  // all-or-nothing: prepareSendPayload never emits an image line anywhere
  // else, and never emits one with a relative or non-image path — so a block
  // failing either test is foreign text (the user's own markdown) and stays
  // verbatim, as does an own-line image later in the content. The block match
  // consumes its own `\n\n` terminator, so nothing is stripped afterwards.
  const block = IMG_BLOCK_RE.exec(content)
  if (block) {
    const lines = block[0].replace(/\n+$/, '').split('\n')
    const paths = lines.map((l) => mdImageDestToPath(IMG_LINE_RE.exec(l)?.[1] ?? ''))
    if (paths.every((p) => IMG_EXT.test(p) && RESTORABLE_PATH_RE.test(p))) {
      staged.push(...paths)
      text = content.slice(block[0].length)
    }
  }

  const claims: Array<{ path: string; matched: string; mention?: string }> = []
  if (files?.length) {
    // The list names each marker's exact path, so the claim is the exact
    // token `[attached_file N] files[N-1]` — whitespace in the path
    // included. A marker the list does not account for is not claimed.
    // Mention spelling: a suffix no OTHER staged path shares -- this entry's
    // own (list or image block) and `alsoStaged`, the files the composer this
    // restore merges into already holds. `buildRelMap` binds a mention by
    // exact suffix, so a suffix no other staged path has can only bind back
    // here on the next send. A suffix that another staged suffix extends
    // with boundary-consumable characters, in either direction (`report`
    // beside `report,`), is refused too: that is the prefix-sibling hazard
    // `extendsConsumably` names, where `@report, please` reads as the longer
    // file's mention. Of the usable suffixes, the project-relative one comes
    // first: the composer revives a chip only for that spelling, so any other
    // left a deleted-then-undone mention without its file on the next send.
    // Otherwise the shortest. A path with no usable suffix is not claimed and
    // its marker stays verbatim.
    const all = [...staged, ...files, ...(alsoStaged ?? [])]
    files.forEach((path, i) => {
      const line = `[attached_file ${i + 1}] ${path}`
      if (markerOccurrences(text, line).some((o) => o.inline)) {
        const others = all.filter((q) => q !== path).flatMap(pathSuffixes)
        const shared = new Set(others)
        const clashes = (s: string) =>
          shared.has(s) || others.some((o) => extendsConsumably(s, o) || extendsConsumably(o, s))
        const suffixes = pathSuffixes(path)
        const projectRel = projectRelative(path, project)
        const preferred = projectRel !== undefined && suffixes.includes(projectRel) ? [projectRel] : []
        const rel = [...preferred, ...suffixes.reverse()].find((s) => !clashes(s))
        if (rel) claims.push({ path, matched: line, mention: `@${rel}` })
        return
      }
      const esc = line.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
      if (new RegExp(`^${esc}[ \\t]*$`, 'm').test(text)) claims.push({ path, matched: line })
    })
  } else {
    const claimedN = new Set<number>()
    for (const m of text.matchAll(/^\[attached_file (\d+)\][^\S\n]+(\S+)[ \t]*$/gm)) {
      const n = parseInt(m[1], 10)
      if (n < 1 || claimedN.has(n) || !RESTORABLE_PATH_RE.test(m[2]) || IMG_EXT.test(m[2])) continue
      claimedN.add(n)
      claims.push({ path: m[2], matched: m[0] })
    }
  }
  const aliases: Record<string, string[]> = {}
  for (const c of claims) {
    staged.push(c.path)
    if (c.mention) {
      // Every occurrence becomes the mention, right to left so earlier
      // offsets stay valid. A separator touching the marker is always the
      // send's own (it emits one beside a user-typed hair space too), so
      // exactly one is dropped on each side, as `resolveFileSegment` does.
      for (const o of markerOccurrences(text, c.matched).reverse()) {
        const start = text[o.at - 1] === MARKER_TRAILER_SEP ? o.at - 1 : o.at
        const end = text[o.end] === MARKER_TRAILER_SEP ? o.end + 1 : o.end
        text = text.slice(0, start) + c.mention + text.slice(end)
      }
      aliases[c.path] = [c.mention]
      continue
    }
    const esc = c.matched.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    // Remove the marker line together with exactly ONE adjacent newline — the
    // producer's own separator (`[llmRaw, tokens].join('\n')` appends trailing
    // markers, so a marker at end-of-content takes its LEADING newline
    // instead). Consuming the separator here is what lets the surrounding
    // user text survive byte-exact, leading/trailing whitespace included.
    text = text.replace(new RegExp(`^${esc}\\n|\\n?${esc}$`, 'm'), '')
  }

  // FINAL ARBITER — the definition of lossless, applied literally: a claim
  // stands only if re-serializing the restored state reproduces the original
  // content BYTE-FOR-BYTE. Shape rules above are only candidate generators;
  // this gate is what actually proves the round trip. It rejects what no
  // shape rule can see locally: a marker the producer put mid-text (an
  // own-line @-mention) re-serializes as an APPENDED token, reordering the
  // user's words around the attachment; an index that cannot renumber
  // identically; any residue the removals left. Anything that fails the
  // round trip stays fully verbatim — never worse than the base behaviour.
  const dedupedFiles = [...new Set(staged)]
  if (dedupedFiles.length && prepareSendPayload(text, dedupedFiles).txt !== content) {
    return { text: content, files: [] }
  }
  return Object.keys(aliases).length ? { text, files: dedupedFiles, aliases } : { text, files: dedupedFiles }
}

/* ------------------------------------------------------------------------- */
/* Folder references                                                          */
/* ------------------------------------------------------------------------- */
/* A folder reference lives in the composer as an `@rel/` token (trailing
 * slash), inserted by the file picker or typed by hand. Unlike a file there
 * is no upload and no side state: the token IS the reference. Staged chips,
 * the serialized `[attached_dir N] /abs/path` prompt marker, and the
 * sent-bubble chip all derive from it. This module owns that marker the same
 * way it owns `[attached_file N]`, so send() and renderUserContent() can
 * never disagree about the wire format. */

export interface DirToken {
  /** Relative path exactly as it appears in the token, WITH trailing slash. */
  rel: string
  /** The exact composer token including the leading `@`. */
  token: string
}

/** Boundary-checked folder token: `@` preceded by start/whitespace, a
 *  non-whitespace body ending in `/`, followed by whitespace/end. The body
 *  excludes `@` so an email-like `a@b.c/` never matches mid-word. */
const DIR_TOKEN_RE = /(^|\s)@([^\s@]*\/)(?=\s|$)/g

/** True when `rel` cannot be a folder reference: URLs (`://`) and
 *  slash-only bodies (`/`, `//`) carry no path segments to reference. */
function isNonDirRel(rel: string): boolean {
  return rel.includes('://') || /^[/\\]+$/.test(rel)
}

/** Extract folder tokens from composer text, deduped by rel, in appearance
 *  order. The single source of truth for staged folder chips: what this
 *  returns is exactly what will serialize on send. */
export function parseDirTokens(text: string): DirToken[] {
  const seen = new Set<string>()
  const out: DirToken[] = []
  for (const m of text.matchAll(DIR_TOKEN_RE)) {
    const rel = m[2]
    if (isNonDirRel(rel) || seen.has(rel)) continue
    seen.add(rel)
    out.push({ rel, token: `@${rel}` })
  }
  return out
}

/** Absolute form of a folder token's rel path, WITHOUT trailing slash.
 *  Separator-aware join mirroring makeRelative in FilePickerMenu: a Windows
 *  project root joins with `\`. A rel that is already absolute (POSIX `/x` or
 *  Windows `C:\x` — the picker falls back to the absolute path when a result
 *  lies outside the project root) is returned as-is. */
export function dirFullPath(rel: string, project: string): string {
  const trimmed = rel.replace(/[/\\]+$/, '')
  if (/^([/\\]|[A-Za-z]:[/\\])/.test(trimmed) || !project) return trimmed || rel
  const sep = project.includes('\\') && !project.includes('/') ? '\\' : '/'
  return project.replace(/[/\\]+$/, '') + sep + trimmed
}

/** Splice `@rel/` folder tokens into composer text — the drop-a-folder
 *  counterpart of the picker's applyPickedToken insertion, sharing the exact
 *  token grammar chips and serialization already parse. Each rel gets the
 *  trailing slash the picker's selectionFor guarantees, rels whose token is
 *  already present in `value` are skipped (parseDirTokens dedupes chips, but
 *  a duplicate token in the TEXT would still read twice), and the tokens are
 *  inserted at `caret` — or appended when the caret is unknown (`null`), the
 *  same append fallback the dictation splice uses for a never-touched
 *  composer. Whitespace-padded on both sides so the token stays
 *  boundary-checked per DIR_TOKEN_RE. Returns the new value, the caret
 *  offset just past the inserted run, and `changed` — false when every rel
 *  was a duplicate, so callers can skip state/caret updates entirely (arming
 *  a caret restore against an unchanged value would leave it stale until an
 *  unrelated edit fires it). */
export function spliceDirTokens(
  value: string,
  caret: number | null,
  rels: string[],
): { value: string; caret: number; changed: boolean } {
  // Exact-string dedupe. NOT separator-canonicalized: `\` is a legal POSIX
  // filename character, and this function only ever sees bare RELATIVE
  // tokens with no platform context to confirm a `\` is a Windows separator
  // rather than part of a literal name (`src/a\b/` vs `src/a/b/` are then
  // genuinely different directories). A caller that CAN prove Windows shape
  // (an absolute path with a drive-letter/UNC prefix, via normalizeWindowsPath)
  // owns that widened comparison itself -- see handleAddToContext (ChatPage.tsx).
  const existing = new Set(parseDirTokens(value).map(t => t.rel))
  const fresh: string[] = []
  for (const raw of rels) {
    // Match selectionFor in FilePickerMenu: append `/` unless the rel already
    // ends in either separator, so a Windows path is not given a second one.
    const rel = /[/\\]$/.test(raw) ? raw : raw + '/'
    if (existing.has(rel) || fresh.includes(rel)) continue
    fresh.push(rel)
  }
  const at = caret == null ? value.length : Math.max(0, Math.min(caret, value.length))
  if (!fresh.length) return { value, caret: at, changed: false }
  const before = value.slice(0, at)
  const after = value.slice(at)
  // Pad so the token sits on whitespace boundaries: a leading space when text
  // precedes it, a trailing space always (the picker inserts `@rel/ ` too).
  const lead = before && !/\s$/.test(before) ? ' ' : ''
  const run = lead + fresh.map(r => `@${r}`).join(' ') + ' '
  return { value: before + run + after, caret: before.length + run.length, changed: true }
}

/** Serialize folder tokens for the LLM: each `@rel/` becomes
 *  `[attached_dir N] /abs/path` (N = 1-based appearance order; a repeated
 *  token gets the same N). Display text keeps the `@rel/` tokens — the same
 *  fresh-message split files use (`meta.files` + `@rel` display vs
 *  `[attached_file N]` wire form). Returns the ordered absolute paths for
 *  `meta.dirs`, so token N indexes dirPaths[N-1] losslessly on replay. */
export function serializeDirTokens(raw: string, project: string): { llm: string; dirPaths: string[] } {
  const tokens = parseDirTokens(raw)
  if (!tokens.length) return { llm: raw, dirPaths: [] }
  const dirPaths = tokens.map(t => dirFullPath(t.rel, project))
  let llm = raw
  tokens.forEach((t, i) => {
    const esc = t.token.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    // Replacement via callback so the PATH is inserted literally: a template
    // string would let `$1`/`$&`/`$$` inside the path expand as replacement
    // patterns and corrupt the marker (same rule replaceTokens follows for
    // file paths).
    llm = llm.replace(new RegExp(`(^|\\s)${esc}(?=\\s|$)`, 'g'), (_m, pre: string) => `${pre}[attached_dir ${i + 1}] ${dirPaths[i]}`)
  })
  return { llm, dirPaths }
}

/** Parse folder paths from message meta or `[attached_dir N]` markers in
 *  content — the dir counterpart of parseFiles, with the same precedence:
 *  meta wins (lossless, ordered), markers are the no-meta history fallback. */
export function parseDirs(content: string, meta?: Record<string, unknown>): string[] {
  const metaDirs = (meta?.dirs || []) as string[]
  return metaDirs.length
    ? metaDirs
    : (content.match(/\[attached_dir \d+\] (\S+)/g) || []).map(s => s.replace(/\[attached_dir \d+\] /, ''))
}

export interface ResolvedDirSegment {
  /** Content with every `[attached_dir N] /path` marker rewritten to `@label/`. */
  display: string
  /** `label/` (without the leading @, WITH trailing slash) -> full path. */
  dirMentionMap: Map<string, string>
}

/** Rewrite `[attached_dir N] /path` markers back to `@label/` display tokens.
 *  The dir counterpart of resolveFileSegment's marker pass, sharing its
 *  lossless indexing rule: N indexes `orderedDirs` 1-based, so a path with
 *  spaces recovers verbatim when it sits at the marker position; the
 *  whitespace-bounded capture is only the no-meta fallback. Every folder
 *  reference renders inline (folders are path references, never upload
 *  cards), so there is no embedded/standalone split. Labels are
 *  basename-first, widened until unique via the shared buildFileLabels. */
export function resolveDirSegment(content: string, orderedDirs: string[]): ResolvedDirSegment {
  const dirMentionMap = new Map<string, string>()
  if (!orderedDirs.length && !content.includes('[attached_dir ')) {
    return { display: content, dirMentionMap }
  }
  // Folder labels treat every `\` as a separator, relative paths included;
  // buildFileLabels alone does so only for Windows-shaped paths. Map values
  // and tooltips keep the original path untouched.
  const norm = (p: string) => p.replace(/\\/g, '/')
  const labels = buildFileLabels(orderedDirs.map(norm))
  const markerRe = /\[attached_dir (\d+)\][^\S\n]+/g
  let display = ''
  let lastIdx = 0
  let m: RegExpExecArray | null
  while ((m = markerRe.exec(content)) !== null) {
    const n = parseInt(m[1], 10)
    const pathStart = m.index + m[0].length
    const indexed = n >= 1 && n <= orderedDirs.length ? orderedDirs[n - 1] : undefined
    let path: string
    let pathEnd: number
    if (indexed && content.startsWith(indexed, pathStart)) {
      path = indexed
      pathEnd = pathStart + indexed.length
    } else {
      const rest = content.slice(pathStart)
      const wsIdx = rest.search(/\s/)
      path = wsIdx === -1 ? rest : rest.slice(0, wsIdx)
      pathEnd = pathStart + path.length
    }
    const label = (labels.get(norm(path)) || path.split(/[/\\]/).pop() || path) + '/'
    dirMentionMap.set(label, path)
    display += content.slice(lastIdx, m.index) + `@${label}`
    lastIdx = pathEnd
    markerRe.lastIndex = pathEnd
  }
  display += content.slice(lastIdx)

  // Recover `@rel/` tokens already in display form (fresh optimistic bubble:
  // meta.dirs present, no markers). Match each token to its meta path by
  // suffix so the chip opens the right absolute path.
  for (const t of parseDirTokens(display)) {
    if (dirMentionMap.has(t.rel)) continue
    const relNoSlash = t.rel.replace(/[/\\]+$/, '')
    const hit = orderedDirs.find(p => {
      const norm = p.replace(/[/\\]+$/, '')
      return norm === relNoSlash || norm.endsWith('/' + relNoSlash) || norm.endsWith('\\' + relNoSlash)
    })
    if (hit) dirMentionMap.set(t.rel, hit)
  }
  return { display, dirMentionMap }
}
